# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Compiler execution context and resource policy, independent of config loading."""

from __future__ import annotations

import math
from dataclasses import dataclass

from .constants import ASSUMED_JOB_MEM_GB, ASSUMED_OS_MEM_GB
from .paths import ProjectPaths
from .util import SystemInfo


@dataclass(frozen=True)
class Runtime:
    """Execution identity and local resource observations (none for deploy-only)."""

    project_paths: ProjectPaths
    in_container: bool
    unique_id: str
    system_info: SystemInfo | None


@dataclass(frozen=True)
class RuntimePolicy:
    """Worker limit, launch memory/swap limit, and diagnostics for the caller."""

    workers: int
    memory_gb: int
    warnings: tuple[str, ...]


def derive_runtime_policy(
    info: SystemInfo, *, sequential: bool, explicit_parallel: int | None,
    memory_cap_gb: int | None, memory_unlimited: bool, use_container: bool, in_container: bool,
) -> RuntimePolicy:
    """Size workers and launch limits from explicit requests and local observations."""
    if info.free_mem_gb is not None:
        available = float(info.free_mem_gb)
    elif info.total_mem_gb is not None:
        available = float(info.total_mem_gb) - float(ASSUMED_OS_MEM_GB)
    else:
        available = 6.0
    if available <= 0:
        available = 6.0

    launch_memory = available
    if memory_cap_gb is not None:
        launch_memory = memory_cap_gb
    elif explicit_parallel is not None:
        launch_memory = explicit_parallel * ASSUMED_JOB_MEM_GB
    memory_gb = max(2, math.ceil(launch_memory))

    # A Docker/Podman daemon need not share the launcher's cgroup. The inner
    # compiler probes again, and an explicitly requested cap still applies.
    memory_budget = available
    if info.memory_limit_bytes is not None:
        memory_budget = min(memory_budget, info.memory_limit_bytes / (1024**3))
    if memory_cap_gb is not None and (use_container or in_container):
        memory_budget = min(memory_budget, memory_gb)
    cpu_capacity = min(
        (value for value in (info.cpu_threads, info.cpu_quota) if value is not None),
        default=None,
    )
    # Leave one CPU slot free, but always allow at least one worker.
    cpu_workers = 32 if cpu_capacity is None else max(1, math.ceil(cpu_capacity) - 1)
    auto_workers = min(cpu_workers, max(1, int(memory_budget / ASSUMED_JOB_MEM_GB)))
    wanted = auto_workers if explicit_parallel is None else explicit_parallel
    workers = 1 if sequential else max(1, min(wanted, 128))

    warnings = []
    if use_container and not in_container:
        if (not memory_unlimited and (memory_cap_gb is not None or explicit_parallel is not None)
                and memory_gb >= available):
            warnings.append(f"Container memory ({memory_gb} GiB) is at or above estimated host "
                            f"memory available ({available:.1f} GiB); swapping or OOM kills are possible.")
    elif explicit_parallel is not None and not sequential:
        if workers * ASSUMED_JOB_MEM_GB > memory_budget:
            warnings.append(f"Configured max_parallel ({workers}) may exceed the effective memory "
                            f"budget ({memory_budget:.2f} GiB); reduce parallelism if jobs run out of memory.")
        if cpu_capacity is not None and workers > 1 and workers >= cpu_capacity:
            warnings.append(f"Configured max_parallel ({workers}) may saturate the available "
                            f"CPU capacity ({cpu_capacity:g} CPUs).")
    return RuntimePolicy(workers, memory_gb, tuple(warnings))
