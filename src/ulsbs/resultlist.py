# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Maintain a text file listing compilation results for deploy steps.
This file is part of the 'ulsbs' package.
"""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from threading import RLock
from typing import TYPE_CHECKING

from .constants import (
    RESULTLIST_SEPARATOR,
    RESULT_TYPE_INFO,
    RESULTLIST_BASENAME,
)
from .util import ensure_dir, read_text, create_unique_id, current_time_human_readable

if TYPE_CHECKING:
    from .pipeline import ParallelRunResult

# Module-level variables, all initialized by initialize()
_initialized: bool = False
_unique_id: str | None = None
_dir: Path | None = None
_resultlist_file: Path | None = None  # with path
_resultlist_filename: Path | None = None
_finalized: bool = False
_moved: bool = False
_lock = RLock()
_unscoped = object()
_job_key: ContextVar[object] = ContextVar("resultlist_job_key", default=_unscoped)
_pending: dict[object, list[str]] = {}


def file_sha256(path: Path) -> str:
    """Fingerprint an artifact without loading it all into memory."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def record_edition(kind: str, pdf: str, **fields) -> None:
    """Buffer the fingerprints for an ordinary or completed companion job."""
    append_line(kind, json.dumps({"pdf": pdf, **fields}, separators=(",", ":")))


def edition_records(records: list[str], kind: str) -> dict[str, dict]:
    """Read edition receipts from this run only; ambiguous duplicates are unusable."""
    editions = {}
    ambiguous = set()
    for line in records:
        record_kind, _, payload = line.partition(RESULTLIST_SEPARATOR)
        if record_kind != kind:
            continue
        try:
            receipt = json.loads(payload)
            pdf = receipt["pdf"]
        except (ValueError, TypeError, KeyError):
            continue
        if isinstance(pdf, str):
            if pdf in editions:
                ambiguous.add(pdf)
            editions[pdf] = receipt
    return {pdf: receipt for pdf, receipt in editions.items() if pdf not in ambiguous}


def _synchronized(function):
    @wraps(function)
    def locked(*args, **kwargs):
        with _lock:
            return function(*args, **kwargs)

    return locked


@contextmanager
def job_scope(job_key: object):
    """Expose committed records plus this job's provisional records locally.

    Keys must be hashable. Leaving the scope does not commit or discard records,
    so separate compilation and packaging workers can share the same key.
    """
    hash(job_key)
    token = _job_key.set(job_key)
    try:
        yield
    finally:
        _job_key.reset(token)


@_synchronized
def commit_job(job_key: object) -> None:
    """Publish a job's buffered records once, atomically to inventory readers."""
    if not _initialized:
        raise RuntimeError("resultlist not initialized. Call initialize() first.")
    records = _pending.get(job_key)
    if records:
        with _resultlist_file.open("a", encoding="utf-8") as f:
            f.write("".join(f"{line}\n" for line in records))
        del _pending[job_key]


@_synchronized
def discard_job(job_key: object) -> None:
    """Drop all provisional records belonging to a failed or blocked job."""
    _pending.pop(job_key, None)


@_synchronized
def initialize(directory: Path, unique_id: str = "") -> None:
    """Initialize the result list under 'directory'."""

    global _initialized, _dir, _unique_id
    global _resultlist_file, _resultlist_filename
    global _finalized, _moved

    _dir = directory
    if unique_id is None or unique_id == "":
        _unique_id = create_unique_id()
    else:
        _unique_id = unique_id

    _resultlist_filename = f"{RESULTLIST_BASENAME}_{_unique_id}.txt"
    _resultlist_file = (_dir / _resultlist_filename).resolve()
    _initialized = True
    _finalized = False
    _moved = False
    _pending.clear()


@_synchronized
def initialize_with_file(reslist_file: Path) -> None:
    """Initialize using an existing result list file path."""

    global _initialized, _unique_id, _dir
    global _resultlist_file, _resultlist_filename
    global _finalized, _moved

    if not reslist_file.name.startswith(RESULTLIST_BASENAME):
        raise Exception(f"Result list file candidate is incorrecly named: {reslist_file}")

    if not (reslist_file.exists() and reslist_file.is_file()):
        raise Exception(
            f"Result list file candidate does not exist or is not a file: {reslist_file}"
        )

    _resultlist_file = reslist_file.resolve()
    _dir = _resultlist_file.parent
    _resultlist_filename = reslist_file.name
    _initialized = True
    _finalized = False
    _moved = False
    _pending.clear()


@_synchronized
def unique_id() -> str:
    """Return the unique ID for this run."""

    if not _initialized:
        raise RuntimeError("resultlist not initialized. Call initialize() first.")

    return _unique_id


@_synchronized
def exists() -> bool:
    """Return whether committed or scope-local result records exist."""
    if not _initialized:
        raise RuntimeError("resultlist not initialized. Call initialize() first.")

    return _resultlist_file.exists() or bool(_pending.get(_job_key.get()))


@_synchronized
def lines() -> list[str]:
    """Return committed lines plus only the current job's provisional lines."""
    if not _initialized:
        raise RuntimeError("resultlist not initialized. Call initialize() first.")

    key = _job_key.get()
    records = (
        read_text(_resultlist_file).splitlines()
        if key is _unscoped or _resultlist_file.exists()
        else []
    )
    return records + _pending.get(key, [])


@_synchronized
def append_line(rtype: str, name: str) -> None:
    """Buffer a scoped result, or immediately persist an unscoped result."""

    if not _initialized:
        raise RuntimeError("resultlist not initialized. Call initialize() first.")

    line = f"{rtype}{RESULTLIST_SEPARATOR}{name}"
    key = _job_key.get()
    if key is _unscoped:
        _append_committed(line)
    else:
        _pending.setdefault(key, []).append(line)


def _append_committed(line: str) -> None:
    with _resultlist_file.open("a", encoding="utf-8") as f:
        f.write(f"{line}\n")


def append_line_if_missing(rtype: str, name: str) -> None:
    """Append one result unless the exact record is already visible."""
    append_lines_if_missing(((rtype, name),))


@_synchronized
def append_lines_if_missing(candidates: Iterable[tuple[str, str]]) -> list[str]:
    """Append unseen (type, name) pairs in order and return the visible records."""
    records = lines() if exists() else []
    seen = set(records)
    for rtype, name in candidates:
        line = f"{rtype}{RESULTLIST_SEPARATOR}{name}"
        if line not in seen:
            append_line(rtype, name)
            records.append(line)
            seen.add(line)
    return records


@_synchronized
def write_header(remove_existing_file: bool = True) -> None:
    """Write the compilation header to the result file."""

    if not _initialized:
        raise RuntimeError("resultlist not initialized. Call initialize() first.")

    if remove_existing_file and _resultlist_file.exists():
        _resultlist_file.unlink()

    started = current_time_human_readable()
    append_line(RESULT_TYPE_INFO, f"Compilation started at: {started}")


def _publish_inventory(dst_dir: Path, *, retire_previous: bool = False) -> None:
    """Expose a complete inventory before retiring any predecessors."""
    global _dir, _resultlist_file, _moved

    ensure_dir(dst_dir)
    destination = dst_dir.resolve() / _resultlist_filename
    if destination != _resultlist_file:
        with tempfile.TemporaryDirectory(prefix=".ulsbs-inventory-", dir=dst_dir) as stage:
            staged = Path(stage) / destination.name
            shutil.copyfile(_resultlist_file, staged)
            os.replace(staged, destination)
    _dir = dst_dir
    _resultlist_file = destination
    _moved = True
    if retire_previous:
        for file in resultfiles_in_dir(dst_dir):
            if file.resolve() != destination:
                file.unlink()


@_synchronized
def finalize(
    dst_dir: Path | None = None,
    runresult: ParallelRunResult | None = None,
    delete_existing_resultlists_in_dst: bool = False,
) -> None:
    """
    Finalize the list and optionally copy it to dst_dir, deleting old ones.
    """

    global _finalized

    if not _initialized:
        raise RuntimeError("resultlist not initialized. Call initialize() first.")

    if runresult:
        _append_committed(
            f"{RESULT_TYPE_INFO}{RESULTLIST_SEPARATOR}"
            f"Jobs succeeded: {len(runresult.successes)} (with {runresult.total_warnings} warnings)"
        )
        errors = getattr(runresult, "errors", runresult.failures)
        _append_committed(f"{RESULT_TYPE_INFO}{RESULTLIST_SEPARATOR}Jobs failed: {len(errors)}")
        for status in ("blocked", "skipped"):
            jobs = getattr(runresult, status, None)
            if jobs is not None:
                _append_committed(
                    f"{RESULT_TYPE_INFO}{RESULTLIST_SEPARATOR}Jobs {status}: {len(jobs)}"
                )

    ended = current_time_human_readable()
    _append_committed(f"{RESULT_TYPE_INFO}{RESULTLIST_SEPARATOR}Compilation ended at: {ended}")
    _finalized = True

    if dst_dir is not None:
        _publish_inventory(dst_dir, retire_previous=delete_existing_resultlists_in_dst)


@_synchronized
def abort(dst_dir: Path | None = None) -> None:
    """Write the compilation abort message to the result file."""

    global _finalized

    if not _initialized:
        raise RuntimeError("resultlist not initialized. Call initialize() first.")

    ended = current_time_human_readable()
    _pending.clear()
    _append_committed(f"{RESULT_TYPE_INFO}{RESULTLIST_SEPARATOR}Compilation ABORTED at: {ended}")
    _finalized = True

    if dst_dir is not None:
        _publish_inventory(dst_dir)


@_synchronized
def delete():
    """Delete the result list file and reset internal state."""

    global _initialized, _unique_id, _dir
    global _resultlist_file, _resultlist_filename
    global _finalized, _moved

    if not _initialized:
        raise RuntimeError("resultlist not initialized. Call initialize() first.")

    if _resultlist_file.exists() and _resultlist_file.is_file():
        _resultlist_file.unlink()

    _initialized = False
    _unique_id = None
    _dir = None
    _resultlist_file = None
    _resultlist_filename = None
    _finalized = False
    _moved = False
    _pending.clear()


def resultfiles_in_dir(dir_path: Path) -> list[Path]:
    """Return all result list files in dir_path (non-recursive)."""

    if not dir_path.exists() or not dir_path.is_dir():
        return []

    pattern = f"{RESULTLIST_BASENAME}_*.txt"
    return [p for p in dir_path.glob(pattern) if p.is_file()]
