# SPDX-FileCopyrightText: 2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Run-level compiler OOM reporting uses evidence, not subprocess status alone."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from ulsbs import cli, container, oom, pipeline


class CgroupTests(unittest.TestCase):
    def test_finds_unified_group_beneath_mount_not_the_mount_root(self):
        cgroups = "4:memory:/legacy\n0::/parent scope/child\n"
        mounts = (
            "10 2 0:12 / /old rw - cgroup cgroup rw,memory\n"
            r"11 2 0:13 /parent\040scope /unified\040mount rw - cgroup2 cgroup rw" "\n"
        )
        self.assertEqual(list(oom._event_paths(cgroups, mounts)),
                         [Path("/unified mount/child/memory.events")])
        self.assertEqual(list(oom._event_paths("0::/\n", "11 2 0:13 / /sys/fs/cgroup rw "
                                               "- cgroup2 cgroup rw\n")),
                         [Path("/sys/fs/cgroup/memory.events")])

    def test_namespace_relative_mount_fallback_requires_membership(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            procs = root / "cgroup.procs"
            mounts = f"11 2 0:13 /outside/engine/cid {root} rw - cgroup2 cgroup rw\n"
            self.assertEqual(list(oom._event_paths("0::/\n", mounts)), [])
            procs.write_text(f"{os.getpid()}\n")
            self.assertEqual(list(oom._event_paths("0::/\n", mounts)), [root / "memory.events"])

    def test_uses_only_positive_oom_deltas_and_prefers_kill_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            events = Path(directory) / "memory.events"
            baseline = oom.OOMBaseline(events, {"oom": 4, "oom_kill": 3})
            self.assertIsNone(baseline.evidence())  # unavailable final read
            for contents, expected in (
                ("high 81\nmax 30\noom 4\noom_kill 3\n", None),
                ("oom 2\noom_kill 1\n", None),
                ("oom invalid\noom_kill -1\n", None),
                ("oom 6\noom_kill 3\n", "oom +2"),
                ("oom 6\noom_kill 4\n", "oom_kill +1"),
            ):
                with self.subTest(contents=contents):
                    events.write_text(contents)
                    if expected is None:
                        self.assertIsNone(baseline.evidence())
                    else:
                        self.assertIn(expected, baseline.evidence() or "")

    def test_no_baseline_when_not_linux_or_without_unified_memory_events(self):
        with patch.object(oom.sys, "platform", "darwin"), patch.object(Path, "read_text") as read:
            self.assertIsNone(oom.OOMBaseline.capture())
            read.assert_not_called()
        with patch.object(oom.sys, "platform", "linux"), \
                patch.object(Path, "read_text", side_effect=PermissionError):
            self.assertIsNone(oom.OOMBaseline.capture())
        with patch.object(oom.sys, "platform", "linux"), \
                patch.object(Path, "read_text", side_effect=["3:memory:/legacy\n", ""]):
            self.assertIsNone(oom.OOMBaseline.capture())


class CompilerTests(unittest.TestCase):
    def test_reports_killed_subprocess_after_failed_job_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "ulsbs-config.toml").write_text("")
            source = root / "book.tex"
            source.write_text(r"\documentclass{article}\begin{document}Test\end{document}")
            events = root / "memory.events"
            events.write_text("oom 9\noom_kill 8\n")
            output = StringIO()

            def read(path, *args, **kwargs):
                if path == Path("/proc/self/cgroup"):
                    return "0::/\n"
                if path == Path("/proc/self/mountinfo"):
                    return f"11 2 0:13 / {root} rw - cgroup2 cgroup rw\n"
                return original_read(path, *args, **kwargs)

            def run_jobs(**kwargs):
                events.write_text("oom 10\noom_kill 9\n")
                return pipeline.ParallelRunResult([], [
                    pipeline.JobFailure(kwargs["jobs"][0], "Tool terminated by signal 9"),
                ])

            original_read = Path.read_text
            with patch.dict(os.environ, {"ULSBS_INTERNAL_RUNNING_IN_CONTAINER": "true"}), \
                    patch.object(oom.sys, "platform", "linux"), \
                    patch.object(Path, "read_text", read), patch.object(cli, "require_tools"), \
                    patch.object(cli, "run_jobs_parallel", side_effect=run_jobs), \
                    redirect_stdout(output), redirect_stderr(output):
                rc = cli.main(["--plain-output", "--no-deploy", "--no-multikey", str(source)])
            self.assertEqual(rc, 1)
            text = output.getvalue()
            self.assertIn("1 failed", text)
            self.assertIn("oom_kill +1", text)
            self.assertIn("ULSBS_MAX_CONTAINER_MEM_GB", text)
            self.assertIn("--max-parallel N or --sequential", text)
            self.assertLess(text.index("1 failed"), text.index("Out of memory"))

    def test_success_and_interrupt_do_not_check_for_oom(self):
        for outcome, status in ((0, 0), (130, 130), (KeyboardInterrupt(), 130)):
            with self.subTest(outcome=outcome), \
                    patch.dict(os.environ, {"ULSBS_INTERNAL_RUNNING_IN_CONTAINER": "true"}), \
                    patch.object(oom.OOMBaseline, "capture") as capture, \
                    patch.object(cli, "_run_cli", side_effect=[outcome]):
                self.assertEqual(cli.main(["--plain-output"]), status)
                capture.return_value.evidence.assert_not_called()

    def test_host_only_reports_explicit_memoryerror_not_shared_cgroup(self):
        output = StringIO()
        with patch.dict(os.environ, {"ULSBS_INTERNAL_RUNNING_IN_CONTAINER": ""}), \
                patch.object(oom.OOMBaseline, "capture") as capture, \
                patch.object(cli, "_run_cli", side_effect=[137, MemoryError()]), \
                redirect_stderr(output):
            self.assertEqual(cli.main(["--plain-output"]), 137)
            self.assertEqual(output.getvalue(), "")
            with self.assertRaises(MemoryError):
                cli.main(["--plain-output"])
        capture.assert_not_called()
        self.assertIn("MemoryError", output.getvalue())
        self.assertIn("--sequential", output.getvalue())
        self.assertNotIn("ULSBS_MAX_CONTAINER_MEM_GB", output.getvalue())


class RuntimeTests(unittest.TestCase):
    def test_probes_runtime_state_before_cleanup_only_for_signal_shaped_exit(self):
        for engine, rc, inspection, diagnosed in (
            ("docker", 137, subprocess.CompletedProcess([], 0, b"true\n"), True),
            ("podman", 137, subprocess.CompletedProcess([], 0, b"true\n"), True),
            ("docker", 137, subprocess.CompletedProcess([], 0, b"false\n"), False),
            ("docker", 137, subprocess.CompletedProcess([], 1, b"true\n"), False),
            ("docker", 137, subprocess.TimeoutExpired([], 5), False),
            ("docker", 1, None, False),
            ("docker", -9, None, False),
            ("docker", 0, None, False),
        ):
            with self.subTest(engine=engine, rc=rc, inspection=inspection):
                command = [engine, "run", "--name", "test", "compiler"]
                ui = Mock()
                effects = [subprocess.CompletedProcess(command, rc)]
                if inspection is not None:
                    effects.append(inspection)
                effects.append(subprocess.CompletedProcess([], 0))
                with patch.object(container.subprocess, "run", side_effect=effects) as run:
                    status = container._run_named_container(command, "test", oom_ui=ui)
                expected = [command]
                if inspection is not None:
                    expected.append([engine, "container", "inspect", "--format",
                                     "{{.State.OOMKilled}}", "test"])
                expected.append([engine, "rm", "--force", "--volumes", "test"])
                self.assertEqual(status, rc)
                self.assertEqual([call.args[0] for call in run.call_args_list], expected)
                self.assertEqual(ui.error_line.called, diagnosed)

    def test_interrupt_stops_then_removes_compiler_container(self):
        command = ["docker", "run", "--name", "test", "compiler"]
        with patch.object(container.subprocess, "run", side_effect=[
            KeyboardInterrupt(), subprocess.TimeoutExpired([], 5), subprocess.CompletedProcess([], 0),
        ]) as run, self.assertRaises(KeyboardInterrupt):
            container._run_named_container(command, "test", oom_ui=Mock())
        self.assertEqual([call.args[0] for call in run.call_args_list], [
            command, ["docker", "stop", "--time", "2", "test"],
            ["docker", "rm", "--force", "--volumes", "test"],
        ])
