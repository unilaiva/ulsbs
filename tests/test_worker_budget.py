# SPDX-FileCopyrightText: 2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Compiler worker sizing and Linux resource discovery without real limits."""

import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ulsbs.cgroup import resource_limits
from ulsbs.cli import build_arg_parser
from ulsbs.config import build_config
from ulsbs.ui import UI
from ulsbs.util import SystemInfo, _collect_system_info


class WorkerBudgetTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / "ulsbs-config.toml"
        self.config.touch()
        self.info = SystemInfo("linux", None, 64, 48, 24, None)

    def build(self, *args, inner=False, cap=None, parallel=None):
        env = {}
        if cap is not None:
            env["ULSBS_MAX_CONTAINER_MEM_GB"] = str(cap)
        if parallel is not None:
            env["ULSBS_MAX_PARALLEL"] = str(parallel)
        ui = UI(use_colors=False, use_spinner=False)
        output = StringIO()
        with patch("ulsbs.config.system_info", return_value=self.info), redirect_stdout(output):
            cfg = build_config(
                args_ns=build_arg_parser(ui).parse_args(["--plain-output", "--no-deploy", *args]),
                config_path=self.config, env=env, runtime_in_container=inner,
                runtime_project_paths=SimpleNamespace(project_root=self.root),
                runtime_unique_id="test", ui=ui,
            )
        return cfg, output.getvalue()

    def test_explicit_container_cap_sizes_both_plans_but_not_host_only_builds(self):
        for inner in (False, True):
            with self.subTest(inner=inner):
                cfg, output = self.build(inner=inner, cap=2)
                self.assertEqual(cfg.max_parallel, 1)
                self.assertEqual((cfg.container_memory_gb, cfg.container_memory_plus_swap_gb), (2, 2))
                self.assertEqual(output, "")
        self.assertEqual(self.build("--no-container", cap=2)[0].max_parallel, 23)

    def test_no_requested_memory_cap_and_unlimited_still_honor_cgroups(self):
        for cap in (None, 0, -1):
            for inner in (False, True):
                for limit, expected in ((None, 23), (2 * 1024**3, 1)):
                    with self.subTest(cap=cap, inner=inner, detected_limit=limit):
                        self.info = replace(self.info, memory_limit_bytes=limit)
                        cfg, _ = self.build(inner=inner, cap=cap)
                        self.assertEqual(cfg.container_memory_unlimited, cap is not None)
                        self.assertEqual(cfg.container_memory_gb, 48)
                        self.assertEqual(cfg.max_parallel, expected)

    def test_effective_memory_is_smallest_budget_and_allows_progress(self):
        self.info = replace(self.info, free_mem_gb=8, memory_limit_bytes=5 * 1024**3 // 2)
        self.assertEqual(self.build(inner=True, cap=16)[0].max_parallel, 2)
        self.assertEqual(self.build(inner=True, cap=2)[0].max_parallel, 1)
        self.info = replace(self.info, memory_limit_bytes=16 * 1024**3)
        self.assertEqual(self.build(inner=True)[0].max_parallel, 6)
        self.info = replace(self.info, memory_limit_bytes=0)
        self.assertEqual(self.build(inner=True)[0].max_parallel, 1)

    def test_cpu_affinity_quota_and_unknown_capacity(self):
        for cpus, quota, expected in ((1, None, 1), (24, 0.5, 1), (24, 1.0, 1), (24, 4.5, 4),
                                      (2, 8.0, 1), (None, 4.0, 3), (None, None, 32)):
            with self.subTest(cpus=cpus, quota=quota):
                self.info = replace(self.info, cpu_threads=cpus, cpu_quota=quota)
                self.assertEqual(self.build()[0].max_parallel, expected)

    def test_risky_explicit_workers_warn_without_clamping_sequential_still_wins(self):
        self.info = replace(self.info, cpu_quota=1.5, memory_limit_bytes=2 * 1024**3)
        for args, inner in (((), True), (("--no-container",), False)):
            with self.subTest(inner=inner):
                cfg, output = self.build(*args, "--max-parallel", "5", inner=inner, parallel=4)
                self.assertEqual(cfg.max_parallel, 5)
                self.assertEqual(cfg.container_memory_gb, 6)
                self.assertIn("effective memory budget (2.00 GiB)", output)
                self.assertIn("CPU capacity (1.5 CPUs)", output)
                self.assertEqual(self.build(*args, inner=inner, parallel=4)[0].max_parallel, 4)
                cfg, output = self.build(*args, "--sequential", inner=inner, parallel=4)
                self.assertEqual(cfg.max_parallel, 1)
                self.assertEqual(cfg.container_memory_gb, 5)
                self.assertEqual(output, "")
        self.info = replace(self.info, memory_limit_bytes=None)
        cfg, output = self.build(inner=True, cap=2, parallel=4)
        self.assertEqual(cfg.max_parallel, 4)
        self.assertIn("effective memory budget (2.00 GiB)", output)


class CgroupLimitTests(unittest.TestCase):
    def probe(self, groups, mounts, files):
        """Simulate a proc/cgroup filesystem; omitted or unreadable files cannot limit us."""
        paths = {"/proc/self/cgroup": groups, "/proc/self/mountinfo": mounts, **files}

        def read(path, *args, **kwargs):
            value = paths.get(str(path))
            if value is None:
                raise FileNotFoundError(path)
            if isinstance(value, OSError):
                raise value
            return value

        with patch.object(Path, "read_text", read):
            return resource_limits()

    def test_v2_walks_to_mount_root_and_picks_tightest_caps_independently(self):
        mount = r"10 2 0:12 /mounted\040slice /cg/mounted\040slice ro - cgroup2 cgroup rw"
        base = "/cg/mounted slice"
        files = {
            f"{base}/parent/leaf/memory.max": "max",
            f"{base}/parent/leaf/cpu.max": "350000 100000",
            f"{base}/parent/memory.max": str(2 * 1024**3),
            f"{base}/parent/cpu.max": "max 100000",
            f"{base}/memory.max": str(8 * 1024**3),
            f"{base}/cpu.max": "150000 100000",
            "/cg/memory.max": "1",
            "/cg/cpu.max": "1000 100000",
        }
        self.assertEqual(self.probe("0::/mounted slice/parent/leaf", mount, files), (2 * 1024**3, 1.5))

    def test_absent_unlimited_or_unusable_v2_limits(self):
        mount = "10 2 0:12 / /cg ro - cgroup2 cgroup rw"
        for groups, files in (
            ("", {}), ("0::/", {}), ("0::/", {"/cg/memory.max": "max", "/cg/cpu.max": "max 100000"}),
            ("0::/", {"/cg/memory.max": PermissionError(), "/cg/cpu.max": "120000 0"}),
            ("0::/../other", {"/cg/memory.max": "1", "/cg/cpu.max": "1000 100000"}),
        ):
            with self.subTest(groups=groups, files=files):
                self.assertEqual(self.probe(groups, mount, files), (None, None))

    def test_v1_split_controllers_and_unlimited_sentinels(self):
        mounts = ("10 2 0:12 / /cg/mem ro - cgroup cgroup rw,memory\n"
                  "11 2 0:13 / /cg/cpu ro - cgroup cgroup rw,cpu,cpuacct")
        groups = "12:memory:/parent/leaf\n11:cpu,cpuacct:/other/leaf"
        files = {
            "/cg/mem/parent/leaf/memory.limit_in_bytes": "9223372036854771712",
            "/cg/cpu/other/leaf/cpu.cfs_quota_us": "-1",
            "/cg/cpu/other/leaf/cpu.cfs_period_us": "100000",
        }
        self.assertEqual(self.probe(groups, mounts, files), (None, None))
        files.update({
            "/cg/mem/parent/memory.limit_in_bytes": str(3 * 1024**3),
            "/cg/cpu/other/cpu.cfs_quota_us": "80000",
            "/cg/cpu/other/cpu.cfs_period_us": "100000",
        })
        self.assertEqual(self.probe(groups, mounts, files), (3 * 1024**3, 0.8))
        files["/cg/mem/parent/leaf/memory.stat"] = "hierarchical_memory_limit 2147483648"
        self.assertEqual(self.probe(groups, mounts, files), (2 * 1024**3, 0.8))

    def test_system_probe_keeps_affinity_separate_from_limits(self):
        with patch("ulsbs.util.platform.system", return_value="Linux"), \
                patch("ulsbs.util.os.sched_getaffinity", return_value={7}, create=True), \
                patch("ulsbs.util.resource_limits", return_value=(2 * 1024**3, 1.5)):
            info = _collect_system_info()
        self.assertEqual((info.cpu_threads, info.memory_limit_bytes, info.cpu_quota), (1, 2 * 1024**3, 1.5))
