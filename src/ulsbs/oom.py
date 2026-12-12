# SPDX-FileCopyrightText: 2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Best-effort compiler OOM diagnostics using Linux cgroup v2 counters."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from .cgroup import group_mounts
from .ui import UI

_COUNTERS = ("oom_kill", "oom")


def _event_paths(cgroups: str, mountinfo: str) -> Iterator[Path]:
    """Yield candidate memory.events files for this process's unified cgroup."""
    for controller, directory, _ in group_mounts(cgroups, mountinfo):
        if not controller:
            yield directory / "memory.events"


def _read_counters(path: Path) -> dict[str, int]:
    """Read only valid OOM counters, ignoring missing or unreadable data."""
    try:
        lines = path.read_text(encoding="ascii").splitlines()
    except (OSError, UnicodeError):
        return {}
    counters = {}
    for line in lines:
        fields = line.split()
        if len(fields) == 2 and fields[0] in _COUNTERS and fields[1].isdigit():
            try:
                counters[fields[0]] = int(fields[1])
            except ValueError:
                continue
    return counters


@dataclass(frozen=True)
class OOMBaseline:
    """Run-start snapshot of the container cgroup's OOM counters."""

    path: Path
    counters: dict[str, int]

    @classmethod
    def capture(cls) -> OOMBaseline | None:
        """Capture a baseline if Linux exposes readable cgroup v2 OOM counters."""
        if not sys.platform.startswith("linux"):
            return None
        try:
            cgroups = Path("/proc/self/cgroup").read_text()
            mountinfo = Path("/proc/self/mountinfo").read_text()
        except (OSError, UnicodeError):
            return None
        for path in _event_paths(cgroups, mountinfo):
            counters = _read_counters(path)
            if counters:
                return cls(path, counters)
        return None

    def evidence(self) -> str | None:
        """Describe positive run-time deltas without assigning a victim or cause."""
        current = _read_counters(self.path)
        for key in _COUNTERS:
            if key in current and key in self.counters:
                delta = current[key] - self.counters[key]
                if delta > 0:
                    kind = "OOM kill" if key == "oom_kill" else "OOM event"
                    plural = "s" if delta != 1 else ""
                    return f"Linux cgroup v2 recorded {delta} {kind}{plural} during this run ({key} +{delta})."
        return None


def report_oom(ui: UI, evidence: str, *, in_container: bool) -> None:
    """Print evidence and memory guidance without changing the failed run's status."""
    guidance = "Reduce parallelism with --max-parallel N or --sequential."
    if in_container:
        guidance += "\nIf more RAM is available, raise ULSBS_MAX_CONTAINER_MEM_GB."
    try:
        ui.error_line(f"Out of memory: {evidence}\n{guidance}")
    except (OSError, MemoryError):
        pass
