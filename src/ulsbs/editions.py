# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Name edition outputs for the compiler and the retained publication protocol."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from . import constants as c

_PDF_SUFFIX = ".pdf"
_JSON_SUFFIX = ".json"
_INDEX_SUFFIX = c.MULTIKEY_FNAMEPART + "_RANGES.json"
_RANGE_PREFIX = c.MULTIKEY_FNAMEPART + "_RANGE_"
_RANGE_NAME = re.compile(r"(.+)" + re.escape(_RANGE_PREFIX)
                         + r"[1-9][0-9]*-[1-9][0-9]*" + re.escape(_PDF_SUFFIX))


def _read_stem(name: str, suffix: str) -> str | None:
    """Recover a nonempty stem from a safe, case-sensitive inventory basename."""
    if Path(name).name == name and "\0" not in name and name.endswith(suffix):
        return name.removesuffix(suffix) or None
    return None


@dataclass(frozen=True)
class RangeFamily:
    """A v1 index and its page-range filenames, keyed by the ordinary PDF stem."""

    ordinary_stem: str

    @property
    def master_stem(self) -> str:
        """Name the private layered master, never an inventoried full PDF."""
        return self.ordinary_stem + c.MULTIKEY_FNAMEPART

    @property
    def index(self) -> Path:
        """Return the result-root-relative entry point, also the family reservation."""
        return Path(c.RESULT_MULTIKEY_SUBDIRNAME) / (self.ordinary_stem + _INDEX_SUFFIX)

    def range_name(self, first: int, last: int) -> str:
        """Name a range using its inclusive, one-based physical page numbers."""
        return f"{self.range_prefix}{first}-{last}{_PDF_SUFFIX}"

    @property
    def range_prefix(self) -> str:
        """Return the literal prefix for all range PDFs of this family."""
        return self.ordinary_stem + _RANGE_PREFIX

    @staticmethod
    def index_stem(name: str) -> str | None:
        """Read an ordinary stem from a v1 index basename."""
        return _read_stem(name, _INDEX_SUFFIX)

    @staticmethod
    def range_stem(name: str) -> str | None:
        """Read the owner of a v1 range basename, not a legacy layered master."""
        match = _RANGE_NAME.fullmatch(name) if Path(name).name == name and "\0" not in name else None
        return match[1] if match else None


@dataclass(frozen=True)
class OrdinaryPaths:
    """Result paths keyed by the complete ordinary stem, including any variant."""

    stem: str

    @property
    def pdf(self) -> Path:
        return Path(self.stem + _PDF_SUFFIX)

    @property
    def synctex(self) -> Path:
        """Name the local source-navigation sidecar, which is not deployed."""
        return self.pdf.with_suffix(".synctex.gz")

    @property
    def metadata(self) -> Path:
        return Path(c.RESULT_JSON_SUBDIRNAME) / (self.stem + _JSON_SUFFIX)

    @property
    def companion(self) -> RangeFamily:
        return RangeFamily(self.stem)

    @staticmethod
    def pdf_stem(name: str) -> str | None:
        """Read the edition key from an ordinary PDF inventory basename."""
        return _read_stem(name, _PDF_SUFFIX)

    @staticmethod
    def metadata_stem(name: str) -> str | None:
        """Read the edition key from an ordinary JSON inventory basename."""
        return _read_stem(name, _JSON_SUFFIX)


@dataclass(frozen=True)
class OutputOptions:
    """Resolved export settings needed for planning, without runtime observations."""

    metadata: bool
    printouts: bool
    covers: bool
    midi: bool
    audio: bool
    optional_midi: bool
    optional_audio: bool
    synctex: bool = True


@dataclass(frozen=True)
class EditionOutputs:
    """Result-relative ownership, not a promise that optional tools produce files."""

    pdf: Path | None = None
    metadata: Path | None = None
    family: RangeFamily | None = None
    printouts: tuple[Path, ...] = ()
    cover: Path | None = None
    modified_cover: Path | None = None
    midi: Path | None = None
    audio: Path | None = None
    synctex: Path | None = None

    @property
    def primary(self) -> Path:
        """Return the public PDF or range-family entry point."""
        if self.family is not None:
            return self.family.index
        assert self.pdf is not None
        return self.pdf

    def reservations(self) -> tuple[Path, ...]:
        """Reserve files and media directory roots; an index keys exactly one family."""
        return (self.primary, *self.printouts, *(path for path in (
            self.metadata, self.cover, self.modified_cover, self.midi, self.audio, self.synctex,
        ) if path is not None))


@dataclass(frozen=True)
class Edition:
    """One compile identity, with public names and stable human labels."""

    source_stem: str
    variant: str
    ordinary: OrdinaryPaths
    multikey: bool

    @property
    def kind(self) -> str:
        return "multikey" if self.multikey else "standard"

    @property
    def label_parts(self) -> tuple[str, ...]:
        """Keep the source name and variant separate for terminal colors."""
        return (self.source_stem, self.variant) + ((self.kind,) if self.multikey else ())

    @property
    def basename(self) -> str:
        """Return the TeX jobname, including the edition marker after the paper suffix."""
        return self.ordinary.companion.master_stem if self.multikey else self.ordinary.stem

    @property
    def primary(self) -> Path:
        """Name the result used in success links, independently of optional settings."""
        return self.ordinary.companion.index if self.multikey else self.ordinary.pdf

    @property
    def diagnostics(self) -> Path:
        """Name the local diagnostics report, which is not an inventoried product."""
        return Path("diagnostics") / (self.basename + "_DIAGNOSTICS.json")

    def outputs(self, options: OutputOptions) -> EditionOutputs:
        """Select destinations using static settings, including potential tool outputs."""
        if self.multikey:
            return EditionOutputs(family=self.ordinary.companion)
        stem = self.ordinary.stem
        images = Path(c.RESULT_IMAGE_SUBDIRNAME)
        printouts = Path(c.RESULT_PRINTOUT_SUBDIRNAME)
        return EditionOutputs(
            pdf=self.ordinary.pdf,
            synctex=self.ordinary.synctex if options.synctex else None,
            metadata=self.ordinary.metadata if options.metadata else None,
            printouts=(
                printouts / f"printout-BOOKLET_{stem}-on-A4-doublesided-needs-cutting.pdf",
                printouts / f"printout-EASY_{stem}-on-A4-sidebyside-simple.pdf",
            ) if options.printouts and c.PAPERA5_FNAMEPART in stem else (),
            cover=images / f"{stem}.png" if options.covers else None,
            modified_cover=images / f"{stem}{c.COVERIMAGE_MODIFIED_FNAME_POSTFIX}.png" if options.covers else None,
            midi=(Path(c.RESULT_MIDI_SUBDIRNAME) / stem
                  if options.midi and (self.variant == "default" or options.optional_midi) else None),
            audio=(Path(c.RESULT_AUDIO_SUBDIRNAME) / stem
                   if options.audio and (self.variant == "default" or options.optional_audio) else None),
        )
