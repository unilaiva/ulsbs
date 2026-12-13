# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Read retained deployment inventories and write one compiler run's records."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from enum import Enum
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import TYPE_CHECKING, TypeVar

from . import constants as c
from .editions import OrdinaryPaths, RangeFamily
from .util import create_unique_id, current_time_human_readable, read_text

if TYPE_CHECKING:
    from .pipeline import ParallelRunResult


class ArtifactKind(str, Enum):
    """Deployable kinds in the historical result-list format (not SyncTeX)."""

    PDF = c.RESULT_TYPE_MAIN_PDF
    JSON = c.RESULT_TYPE_JSON
    RANGE = c.RESULT_TYPE_MULTIKEY_PDF
    INDEX = c.RESULT_TYPE_MULTIKEY_JSON
    PRINTOUT = c.RESULT_TYPE_PRINTOUT_PDF
    IMAGE = c.RESULT_TYPE_IMAGE
    MIDI = c.RESULT_TYPE_MIDIDIR
    AUDIO = c.RESULT_TYPE_AUDIODIR
    COMMON_ICON = c.RESULT_TYPE_COMMONICON
    COMMON_SOCIAL = c.RESULT_TYPE_COMMONSOCIAL
    COMMON_METADATA = c.RESULT_TYPE_COMMONMETADATA
    COMMON_OTHER = c.RESULT_TYPE_COMMONOTHER


_EDITION_STEMS = {
    ArtifactKind.PDF: OrdinaryPaths.pdf_stem,
    ArtifactKind.JSON: OrdinaryPaths.metadata_stem,
    ArtifactKind.INDEX: RangeFamily.index_stem,
    ArtifactKind.RANGE: RangeFamily.range_stem,
}


@dataclass(frozen=True)
class Artifact:
    """An output name, or a source path for common assets."""

    kind: ArtifactKind
    name: str

    @property
    def is_edition_product(self) -> bool:
        """Whether the record kind is paired by edition rather than copied independently."""
        return self.kind in _EDITION_STEMS

    @property
    def edition_stem(self) -> str | None:
        """Identify the owner of a current-format product without changing legacy records."""
        reader = _EDITION_STEMS.get(self.kind)
        return reader(self.name) if reader is not None else None


@dataclass(frozen=True)
class OrdinaryReceipt:
    """Ordinary edition eligibility and fingerprints before companion linking."""

    pdf: str
    variant: str | None
    pdf_sha256: str | None
    json_sha256: str | None = None


@dataclass(frozen=True)
class CompanionReceipt:
    """Fingerprints of the range index and the linked ordinary metadata."""

    pdf: str
    index_sha256: str | None
    json_sha256: str | None = None


@dataclass(frozen=True)
class RunNote:
    """Human-readable status, not an artifact."""

    text: str


@dataclass(frozen=True)
class UnrecognizedLine:
    """Keep unknown or malformed lines verbatim when adding common records."""

    text: str


JobRecord = Artifact | OrdinaryReceipt | CompanionReceipt
InventoryRecord = JobRecord | RunNote | UnrecognizedLine
Receipt = TypeVar("Receipt", OrdinaryReceipt, CompanionReceipt)


def file_sha256(path: Path) -> str:
    """Fingerprint an artifact without loading it all into memory."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _decode(line: str) -> InventoryRecord:
    kind, sep, payload = line.partition(c.RESULTLIST_SEPARATOR)
    if sep and kind == c.RESULT_TYPE_INFO:
        return RunNote(payload)
    if sep and kind in (c.RESULT_TYPE_EDITION, c.RESULT_TYPE_EDITION_MULTIKEY):
        try:
            data = json.loads(payload)
            pdf = data["pdf"]
            if not isinstance(pdf, str):
                return UnrecognizedLine(line)
            def digest(key: str) -> str | None:
                value = data.get(key)
                return value if isinstance(value, str) else None
            if kind == c.RESULT_TYPE_EDITION:
                # Count even invalid receipts for duplicate detection. An empty
                # variant is invalid, unlike null (a document, not a songbook).
                variant = data.get("variant", "")
                if variant is not None and not isinstance(variant, str):
                    variant = ""
                return OrdinaryReceipt(pdf, variant, digest("pdf_sha256"), digest("json_sha256"))
            else:
                return CompanionReceipt(pdf, digest("index_sha256"), digest("json_sha256"))
        except (ValueError, KeyError, TypeError):
            pass
    elif sep:
        try:
            return Artifact(ArtifactKind(kind), payload)
        except ValueError:
            pass
    return UnrecognizedLine(line)


def _encode(record: InventoryRecord) -> str:
    if isinstance(record, UnrecognizedLine):
        return record.text
    if isinstance(record, RunNote):
        kind, payload = c.RESULT_TYPE_INFO, record.text
    elif isinstance(record, Artifact):
        kind, payload = record.kind.value, record.name
    else:
        kind = c.RESULT_TYPE_EDITION if isinstance(record, OrdinaryReceipt) else c.RESULT_TYPE_EDITION_MULTIKEY
        payload = json.dumps(asdict(record), separators=(",", ":"))
    if payload and payload.splitlines() != [payload]:
        raise ValueError("An inventory record cannot span lines")
    return f"{kind}{c.RESULTLIST_SEPARATOR}{payload}"


@dataclass(frozen=True)
class InventorySnapshot:
    """A typed, read-only view over one inventory, in its on-disk order."""

    records: tuple[InventoryRecord, ...] = ()

    @property
    def artifacts(self) -> tuple[Artifact, ...]:
        """Return artifacts, excluding receipts and status lines."""
        return tuple(record for record in self.records if isinstance(record, Artifact))

    def receipts(self, kind: type[Receipt]) -> dict[str, Receipt]:
        """Index unambiguous receipts by ordinary PDF name."""
        found = {}
        ambiguous = set()
        for record in self.records:
            if isinstance(record, kind):
                if record.pdf in found:
                    ambiguous.add(record.pdf)
                found[record.pdf] = record
        return {name: record for name, record in found.items() if name not in ambiguous}


def _write_records(path: Path, records: Iterable[InventoryRecord], *, previous: Path | None = None) -> None:
    """Serialize complete new records; callers own visibility and rollback."""
    with path.open("wb") as stream:
        if previous is not None:
            with previous.open("rb") as prefix:
                shutil.copyfileobj(prefix, stream)
                if prefix.tell():
                    prefix.seek(-1, os.SEEK_END)
                    if prefix.read(1) != b"\n":
                        stream.write(b"\n")
        for record in records:
            stream.write((_encode(record) + "\n").encode("utf-8"))


def _replace_records(path: Path, records: Iterable[InventoryRecord], *, append: bool = False) -> None:
    with tempfile.TemporaryDirectory(prefix=".ulsbs-inventory-", dir=path.parent) as stage:
        candidate = Path(stage) / path.name
        _write_records(candidate, records, previous=path if append else None)
        os.replace(candidate, path)


@dataclass(frozen=True)
class InventoryFile:
    """A selected inventory file; its project lease serializes all writers."""

    path: Path

    def read(self) -> InventorySnapshot:
        """Read the selected file, including inventories from older compilers."""
        return InventorySnapshot(tuple(map(_decode, read_text(self.path).splitlines())))

    def add_common(self, snapshot: InventorySnapshot, candidates: Iterable[Artifact]) -> InventorySnapshot:
        """Persist only unseen exact common records, reading the inventory once."""
        additions = tuple(dict.fromkeys(candidates))
        seen = set(snapshot.artifacts)
        additions = tuple(record for record in additions if record not in seen)
        if not additions:
            return snapshot
        # Append to a copy, preserving the original bytes (including unknown receipts).
        _replace_records(self.path, additions, append=True)
        return InventorySnapshot(snapshot.records + additions)


class RunInventory(InventoryFile):
    """Scratch inventory for one run: workers read, the coordinator commits."""

    def __init__(self, directory: Path, unique_id: str = "") -> None:
        super().__init__(directory / f"{c.RESULTLIST_BASENAME}_{unique_id or create_unique_id()}.txt")

    def write_header(self) -> None:
        """Start a new inventory, replacing scratch from a retained debug run."""
        _replace_records(self.path, [RunNote(f"Compilation started at: {current_time_human_readable()}")])

    def commit_job(self, records: Iterable[JobRecord], *, metadata: tuple[Path, Path] | None = None) -> None:
        """Commit a successful job's records and any deferred companion metadata.

        Workers may already have written result artifacts. A failed commit does
        not undo those writes. Install deferred metadata and its receipt with
        rollback for ordinary I/O failures, not multi-file atomic visibility.
        """
        records = tuple(records)
        if not records and metadata is None:
            return
        with tempfile.TemporaryDirectory(prefix=".ulsbs-inventory-", dir=self.path.parent,
                                         ignore_cleanup_errors=True) as stage:
            candidate = Path(stage) / self.path.name
            _write_records(candidate, records, previous=self.path if self.path.is_file() else None)
            if metadata is None:
                os.replace(candidate, self.path)
            else:
                from .multikey_publish import install_files

                # Put the receipt in scratch first. If that fails, JSON stays
                # untouched; if JSON fails, roll back scratch before finalization.
                install_files([(candidate, self.path), metadata])

    def _publish(self, directory: Path, notes: list[RunNote], *, retire_previous: bool) -> InventoryFile:
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / self.path.name
        # Keep a complete scratch inventory for diagnostics, even if publishing fails.
        _replace_records(self.path, (*self.read().records, *notes))
        if destination.resolve() != self.path.resolve():
            with tempfile.TemporaryDirectory(prefix=".ulsbs-inventory-", dir=directory) as stage:
                staged = Path(stage) / destination.name
                shutil.copyfile(self.path, staged)
                os.replace(staged, destination)
        if retire_previous:
            for path in resultfiles_in_dir(directory):
                if path != destination:
                    path.unlink()
        return InventoryFile(destination)

    def finalize(self, directory: Path, outcome: ParallelRunResult) -> InventoryFile:
        """Publish the completed inventory before retiring any predecessors."""
        notes = [RunNote(f"Jobs succeeded: {len(outcome.successes)} (with {outcome.total_warnings} warnings)"),
                 RunNote(f"Jobs failed: {len(outcome.errors)}"),
                 RunNote(f"Jobs blocked: {len(outcome.blocked)}"),
                 RunNote(f"Jobs skipped: {len(outcome.skipped)}"),
                 RunNote(f"Compilation ended at: {current_time_human_readable()}")]
        return self._publish(directory, notes, retire_previous=True)

    def abort(self, directory: Path) -> InventoryFile:
        """Publish only decisions made before cancellation, without retiring older lists."""
        return self._publish(directory, [RunNote(f"Compilation ABORTED at: {current_time_human_readable()}")],
                             retire_previous=False)


def resultfiles_in_dir(directory: Path) -> list[Path]:
    """List visible inventories, never scratch staging directories."""
    return [path for path in directory.glob(f"{c.RESULTLIST_BASENAME}_*.txt") if path.is_file()]
