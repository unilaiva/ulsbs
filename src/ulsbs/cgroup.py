# SPDX-FileCopyrightText: 2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Best-effort Linux cgroup discovery and resource limits for this process."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path


def _read(path: Path) -> str:
    """Treat unreadable or missing cgroup data as unavailable."""
    try:
        return path.read_text().strip()
    except (OSError, UnicodeError):
        return ""


def _mount_path(value: str) -> Path:
    """Decode the octal escapes in the path fields of /proc/self/mountinfo."""
    return Path(re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), value))


def group_mounts(cgroups: str, mountinfo: str) -> Iterator[tuple[str, Path, Path]]:
    """Yield (controller, group directory, mount point); '' denotes unified v2."""
    groups = {}
    for line in cgroups.splitlines():
        fields = line.split(":", 2)
        if len(fields) != 3:
            continue
        group = Path(fields[2])
        if group.is_absolute() and ".." not in group.parts:
            for controller in fields[1].split(","):
                groups[controller] = group

    for line in mountinfo.splitlines():
        mount, _, filesystem = line.partition(" - ")
        fields, fs = mount.split(), filesystem.split()
        if len(fields) < 5 or len(fs) < 3:
            continue
        if fs[0] == "cgroup2":
            controllers = ("",)
        elif fs[0] == "cgroup":
            controllers = set(fs[2].split(",")) & {"cpu", "memory"}
        else:
            continue
        root, point = map(_mount_path, fields[3:5])
        if not root.is_absolute() or not point.is_absolute():
            continue
        for controller in controllers:
            group = groups.get(controller)
            if group is None:
                continue
            if group.is_relative_to(root):
                yield controller, point / group.relative_to(root), point
            else:
                # An inherited mount can name its root outside the cgroup namespace.
                # Verify membership rather than guessing that its root is ours.
                directory = point / group.relative_to("/")
                if str(os.getpid()) in _read(directory / "cgroup.procs").split():
                    yield controller, directory, point


def _integer(value: str) -> int | None:
    """Parse a numeric controller value; 'max' and invalid data are not limits."""
    try:
        return int(value)
    except ValueError:
        return None


def resource_limits() -> tuple[int | None, float | None]:
    """Return the tightest visible hard RAM limit (bytes) and CPU quota (cores)."""
    memory_limits = []
    cpu_limits = []
    for controller, group, mount in group_mounts(
        _read(Path("/proc/self/cgroup")), _read(Path("/proc/self/mountinfo"))
    ):
        if controller == "memory":
            # v1 can report an inherited RAM cap even above the visible mount.
            for line in _read(group / "memory.stat").splitlines():
                key, _, value = line.partition(" ")
                if key == "hierarchical_memory_limit":
                    limit = _integer(value)
                    if limit is not None and 0 <= limit < 2**60:
                        memory_limits.append(limit)
                    break
        # A leaf can be unlimited even though an enclosing group limits it.
        # Do not walk above the cgroup mount into the surrounding filesystem.
        for directory in (group, *group.parents):
            if controller in ("", "memory"):
                filename = "memory.max" if not controller else "memory.limit_in_bytes"
                limit = _integer(_read(directory / filename))
                # v1 represents unlimited memory with a page-rounded LONG_MAX.
                if limit is not None and limit >= 0 and (not controller or limit < 2**60):
                    memory_limits.append(limit)
            if controller in ("", "cpu"):
                if not controller:
                    fields = _read(directory / "cpu.max").split()
                else:
                    fields = [_read(directory / name) for name in ("cpu.cfs_quota_us", "cpu.cfs_period_us")]
                if len(fields) == 2:
                    quota, period = map(_integer, fields)
                    if quota and quota > 0 and period and period > 0:
                        cpu_limits.append(quota / period)
            if directory == mount:
                break
    return min(memory_limits, default=None), min(cpu_limits, default=None)
