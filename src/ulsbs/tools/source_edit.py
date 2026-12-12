# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Read and atomically replace regular UTF-8 sources without following symlinks."""

from __future__ import annotations

import os
import secrets
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator


class SymlinkSourceError(ValueError):
    """The selected path is not a direct route to a regular source."""


@contextmanager
def _source_parent(path: Path) -> Iterator[int]:
    """Open each lexical directory component without following links, even before '..'."""
    parts = path.absolute().parts
    fd = os.open(parts[0], os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in parts[1:-1]:
            if stat.S_ISLNK(os.stat(component, dir_fd=fd, follow_symlinks=False).st_mode):
                raise SymlinkSourceError(f"{path}: symlink source paths are not edited")
            parent = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = parent
        yield fd
    finally:
        os.close(fd)


def _identity(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _read_at(path: Path, parent: int) -> tuple[bytes, os.stat_result]:
    """Return bytes and identity only if a regular file stayed stable during the read."""
    named = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
    if stat.S_ISLNK(named.st_mode):
        raise SymlinkSourceError(f"{path}: symlink source paths are not edited")
    if not stat.S_ISREG(named.st_mode):
        raise ValueError(f"{path}: source must be a regular file")
    # A checked regular file may have become a FIFO before open.
    fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError(f"{path}: source must be a regular file")
        if _identity(before) != _identity(named):
            raise ValueError(f"{path}: source changed while reading")
        data = stream.read()
        current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if _identity(current) != _identity(before):
            raise ValueError(f"{path}: source changed while reading")
    return data, before


@dataclass(frozen=True)
class SourceSnapshot:
    """Exact text and identity that a source edit was planned against."""

    path: Path
    text: str
    _metadata: os.stat_result

    def _check_at(self, parent: int) -> None:
        data, metadata = _read_at(self.path, parent)
        if _identity(metadata) != _identity(self._metadata) or data != self.text.encode("utf-8"):
            raise ValueError(f"{self.path}: source changed since it was read; review the edit again")

    def check_current(self) -> None:
        """Reject edits planned against an earlier version of this path."""
        with _source_parent(self.path) as parent:
            self._check_at(parent)

    def replace(self, text: str) -> None:
        """Stage and sync beside the source, then replace only if it still matches."""
        with _source_parent(self.path) as parent:
            temporary = f".ulsbs-source-{secrets.token_hex(8)}"
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(text.encode("utf-8"))
                    stream.flush()
                    os.fchmod(fd, stat.S_IMODE(self._metadata.st_mode))
                    os.fsync(fd)
                with _source_parent(self.path) as current_parent:
                    if not os.path.samestat(os.fstat(parent), os.fstat(current_parent)):
                        raise ValueError(f"{self.path}: source directory changed during staging")
                    self._check_at(current_parent)
                    # The directory descriptors prevent a substituted directory symlink
                    # from redirecting the rename. This is not a filesystem CAS on the leaf.
                    os.replace(temporary, self.path.name, src_dir_fd=parent, dst_dir_fd=current_parent)
            finally:
                try:
                    os.unlink(temporary, dir_fd=parent)
                except FileNotFoundError:
                    pass  # Successful replacement consumed the stage.


def read_source(path: Path) -> SourceSnapshot:
    """Snapshot a regular file as strict UTF-8, leaving newline bytes intact."""
    path = path.absolute()
    with _source_parent(path) as parent:
        data, metadata = _read_at(path, parent)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{path}: invalid UTF-8 at byte {exc.start}") from exc
    return SourceSnapshot(path, text, metadata)
