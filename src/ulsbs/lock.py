# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Simple file-based per-job lock handling for temp directories.
This file is part of the 'ulsbs' package.
"""

from __future__ import annotations

import errno
import fcntl  # Linux/Unix
import os
import tempfile
import time

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List

from .util import ensure_dir

LOCK_FILENAME = ".ulsbs.lock"


@dataclass
class JobLock:
    """Non-blocking exclusive lock within a job's compile directory."""

    lock_path: Path
    _fd: int | None = None

    def acquire(self, *, owner: str | None = None) -> None:
        """Acquire the job lock or raise if already held by another process."""
        try:
            fd = self._acquire_fd(create=True)
        except BlockingIOError:
            raise RuntimeError("Locked (another process is compiling this job)") from None
        # Record the owner before allowing any work in this tree. Cleanup relies
        # on this stamp to distinguish successive runs using the same path.
        try:
            os.ftruncate(fd, 0)
            info = f"pid={os.getpid()}\nstarted={int(time.time())}\n"
            if owner is not None:
                info += f"owner={owner}\n"
            os.write(fd, info.encode("utf-8"))
            os.fsync(fd)
        except Exception:
            if owner is not None:
                os.close(fd)
                raise

        self._fd = fd

    def _acquire_fd(self, *, create: bool) -> int:
        path = self.lock_path / LOCK_FILENAME
        while True:
            if create:
                ensure_dir(self.lock_path)
            try:
                fd = os.open(path, os.O_RDWR | (os.O_CREAT if create else 0), 0o666)
            except FileNotFoundError:
                if not create or path.is_symlink():
                    raise
                continue
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                # A contender may have opened the old inode just before the
                # successful job retired its directory. Do not use that lock.
                if os.path.samestat(os.fstat(fd), path.stat()):
                    return fd
            except FileNotFoundError:
                if not create:
                    os.close(fd)
                    raise
            except BaseException:
                os.close(fd)
                raise
            os.close(fd)

    def retire(self, owner: str) -> None:
        """Remove a completed tree only if this run still owns its existing lock."""
        try:
            fd = self._acquire_fd(create=False)
        except (BlockingIOError, FileNotFoundError):
            return
        parent = self.lock_path.parent
        try:
            if f"owner={owner}".encode() not in os.read(fd, 4096).splitlines():
                return
            # Detach the whole tree while the lock is held. The recursive
            # removal can never reach a replacement tree at the original path.
            with tempfile.TemporaryDirectory(prefix=".ulsbs-clean-", dir=parent) as trash:
                self.lock_path.rename(Path(trash) / "job")
        finally:
            os.close(fd)
        try:
            parent.rmdir()
        except OSError as error:
            if error.errno not in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOENT):
                raise

    def release(self) -> None:
        """Release the job lock if held."""
        if self._fd is None:
            return
        try:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            os.close(self._fd)
        except Exception:
            pass
        self._fd = None


def find_lock_files(temp_root: Path, max_depth: int = 0) -> List[Path]:
    """
    Find lock files under temp_root.

    max_depth:
      <= 0 -> unlimited depth (recursive)
      >  0 -> only that many levels below temp_root

    Depth is counted by dirs:
      1 -> temp_root/*/
      2 -> temp_root/*/*/
    """
    if not temp_root.exists():
        return []
    results: List[Path] = []
    # Unlimited depth -> use rglob
    if max_depth <= 0:
        for p in temp_root.rglob(LOCK_FILENAME):
            if p.is_file():
                results.append(p)
        return results
    # Depth-limited search
    current_level = [temp_root]
    for _ in range(max_depth):
        next_level = []
        for base in current_level:
            try:
                for child in base.iterdir():
                    if not child.is_dir():
                        continue
                    next_level.append(child)

                    lock_file = child / LOCK_FILENAME
                    if lock_file.is_file():
                        results.append(lock_file)
            except Exception:
                continue
        current_level = next_level
        if not current_level:
            break
    return results


def alive_locks(lock_files: Iterable[Path]) -> List[Path]:
    """Return the subset of lock files that are currently held by others."""
    alive: List[Path] = []
    for lf in lock_files:
        try:
            fd = os.open(lf, os.O_RDWR)
        except FileNotFoundError:
            continue
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                alive.append(lf)
        finally:
            os.close(fd)
    return alive
