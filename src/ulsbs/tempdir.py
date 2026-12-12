# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Prepare and manage the temp directory used for compiles.
This file is part of the 'ulsbs' package.
"""

from __future__ import annotations

import os
import stat
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .config import Config
from .lock import ProjectLockError, alive_locks, find_lock_files
from .ui import UI
from .util import ensure_dir, safe_rm_tree, symlink_unsupported


_SYSTEM_TMP_BASE = Path("/tmp")


def _system_temp_root(project_root: Path) -> Path:
    """Key scratch space by user ID and canonical host project path, not by the temp link."""
    project_key = sha256(os.fsencode(project_root.resolve())).hexdigest()
    return _SYSTEM_TMP_BASE / f"ulsbs-{os.getuid()}" / project_key


def _ensure_private_dir(path: Path) -> None:
    """Create or validate an owned directory without accepting symlink redirects."""
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        pass
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise OSError(f"Refusing unsafe system temp directory {path}; expected a private, user-owned directory.")


def _clear_temp_root(temp_root: Path) -> None:
    """Clear an already validated temp root without following its child symlinks."""
    for child in temp_root.iterdir():
        if child.is_symlink():
            child.unlink()
        else:
            safe_rm_tree(child)


def _link_system_temp(project_temp: Path, system_root: Path) -> bool:
    """Install the link, or return False if symlink creation is unsupported here."""
    # Stage first so a failed symlink attempt does not discard an existing
    # local tree. Replacing an old link neither resolves nor deletes its target.
    with TemporaryDirectory(prefix=".ulsbs-temp-", dir=project_temp.parent) as stage:
        link = Path(stage) / "temp"
        try:
            link.symlink_to(system_root, target_is_directory=True)
        except (OSError, NotImplementedError) as error:
            if not symlink_unsupported(error):
                raise
            return False
        if not project_temp.is_symlink():
            safe_rm_tree(project_temp)
        link.replace(project_temp)
    return True


def setup_temp_dir(ui: UI, cfg: Config) -> None:
    """Prepare <project>/temp under the host project lease, clearing only owned scratch space."""
    project_temp = cfg.runtime.project_paths.temp_dir
    old_link = project_temp.readlink() if project_temp.is_symlink() else None
    system_root = _system_temp_root(project_temp.parent) if cfg.use_system_tmp else None

    def preserve_if_busy(root: Path, *, switching: bool) -> bool:
        live = alive_locks(find_lock_files(root, 2))
        if not live:
            return False
        if switching:
            raise ProjectLockError(f"Cannot switch this project's temp location: active job lock at {live[0]}")
        ui.info_line(f"Temp in use; preserving: {root}")
        return True

    # Check the real local tree before removing it. Never inspect a foreign
    # link target, including the old shared system temp (even if it is busy).
    if old_link is None and preserve_if_busy(project_temp, switching=system_root is not None):
        return

    if system_root is not None:
        _ensure_private_dir(system_root.parent)
        _ensure_private_dir(system_root)
        if preserve_if_busy(system_root, switching=old_link != system_root):
            return
        if old_link != system_root and not _link_system_temp(project_temp, system_root):
            ui.warning_line(
                "Symlinks are not supported for the project temp dir; "
                "falling back to project-local 'temp' directory."
            )
            system_root = None

    if system_root is None:
        if old_link is not None:
            project_temp.unlink()
        ensure_dir(project_temp)

    root = system_root if system_root is not None else project_temp
    if not cfg.shell:
        _clear_temp_root(root)
    if cfg.verbose:
        ui.info_line(f"Using {'system' if system_root is not None else 'project'} temp: {root}")
