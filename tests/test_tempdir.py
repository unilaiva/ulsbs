# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Pin project isolation, migration, and recovery during host temp setup."""

import errno
import io
import os
import tempfile
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ulsbs import cli, resultlist, tempdir
from ulsbs.lock import LOCK_FILENAME, JobLock, ProjectLockError, alive_locks, project_run_lock
from ulsbs.pipeline import ParallelRunResult


class TempDirTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.system = self.base / "system-tmp"
        self.system.mkdir()
        self.enterContext(patch.object(tempdir, "_SYSTEM_TMP_BASE", self.system))
        self.enterContext(patch.dict(os.environ, {"ULSBS_USE_SYSTEM_TMP_FOR_TEMP": "true"}, clear=True))
        self.first, self.second = self.base / "first", self.base / "second"
        for root in (self.first, self.second):
            root.mkdir()
            (root / "book.tex").write_text("\\documentclass{article}\n")
            (root / "ulsbs-config.toml").write_text('songbooks = ["book.tex"]\n')
        self.addCleanup(lambda: resultlist.delete() if resultlist._initialized else None)

    def configure(self, project, *, system=True, shell=False):
        cfg = SimpleNamespace(
            runtime=SimpleNamespace(project_paths=SimpleNamespace(temp_dir=project / "temp")),
            use_system_tmp=system, shell=shell, verbose=False,
        )
        with project_run_lock(project):
            tempdir.setup_temp_dir(Mock(), cfg)

    def build(self):
        """Use actual CLI setup and publication; replace the toolchain for determinism."""
        def compile_jobs(**kwargs):
            root = kwargs["cfg"].runtime.project_paths.temp_dir
            (root / "compiled").write_bytes(b"second project's build data")
            return ParallelRunResult(successes=[], failures=[])

        with patch.object(cli, "require_tools"), patch.object(cli, "run_jobs_parallel", side_effect=compile_jobs), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return cli.main(["--plain-output", "--no-deploy", "--no-container", str(self.second)])

    @contextmanager
    def held_job(self, root):
        lock = JobLock(root / "book" / "default")
        lock.acquire(owner="active-run")
        try:
            marker = lock.lock_path / "active.aux"
            marker.write_bytes(b"active job data")
            yield marker, lock.lock_path / LOCK_FILENAME
        finally:
            lock.release()

    def assert_isolated_build(self):
        first_temp, second_temp = self.first / "temp", self.second / "temp"
        original_target = first_temp.readlink()
        with project_run_lock(self.first), self.held_job(first_temp) as files:
            def snapshot():
                return [(p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes()) for p in files]

            before = snapshot()
            self.configure(self.second)
            self.assertEqual(snapshot(), before)
            self.assertNotEqual(second_temp.readlink(), original_target)
            self.assertEqual(self.build(), 0)
            self.assertEqual(snapshot(), before)
            self.assertEqual(first_temp.readlink(), original_target)
            self.assertEqual(alive_locks([files[1]]), [files[1]])
            self.assertEqual((second_temp / "compiled").read_bytes(), b"second project's build data")
            self.assertFalse((first_temp / "compiled").exists())

    def test_second_project_configures_and_builds_without_disturbing_first(self):
        self.configure(self.first)
        self.assert_isolated_build()

    def test_both_legacy_links_can_coexist_during_migration(self):
        legacy = self.system / "ulsbs_legacy"
        legacy.mkdir()
        for project in (self.first, self.second):
            (project / "temp").symlink_to(legacy)
        self.assert_isolated_build()
        self.assertTrue((legacy / "book" / "default" / "active.aux").is_file())

    def test_checks_local_and_unlinked_destination_for_live_jobs(self):
        local = self.second / "temp"
        with self.held_job(local) as (active, _):
            with self.assertRaisesRegex(ProjectLockError, "active job lock"):
                self.configure(self.second)
            self.configure(self.second, system=False)
            self.assertTrue(active.is_file())
        self.configure(self.second)
        destination = local.readlink()
        with self.held_job(destination) as (active, _):
            self.configure(self.second)
            self.assertTrue(active.is_file())
            local.unlink()
            with self.assertRaisesRegex(ProjectLockError, "active job lock"):
                self.configure(self.second)
            self.assertFalse(local.exists())
            self.assertTrue(active.is_file())

    def test_aliases_use_same_owned_root_and_local_mode_does_not_clear_it(self):
        self.configure(self.second)
        local = self.second / "temp"
        root = local.readlink()
        alias = self.base / "alias"
        alias.symlink_to(self.second)
        self.assertEqual(tempdir._system_temp_root(alias), root)
        marker = root / "kept"
        marker.touch()
        self.configure(alias, shell=True)
        self.assertTrue(marker.exists())
        self.configure(self.second, system=False)
        self.assertFalse(local.is_symlink())
        self.assertTrue(marker.exists())

    def test_rejects_redirects_at_either_system_directory(self):
        root = tempdir._system_temp_root(self.second)
        victim = self.base / "unrelated"
        victim.mkdir()
        marker = victim / "kept"
        marker.touch()
        for path in (root.parent, root):
            with self.subTest(path=path):
                path.symlink_to(victim)
                self.assertEqual(self.build(), 1)
                self.assertTrue(marker.exists())
                self.assertFalse((self.second / "temp").is_symlink())
                path.unlink()
                path.mkdir(mode=0o700)

    def test_symlink_unsupported_falls_back_without_clearing_shell_files(self):
        local = self.second / "temp"
        local.mkdir()
        marker = local / "kept"
        marker.touch()
        with patch.object(Path, "symlink_to", side_effect=OSError(errno.EOPNOTSUPP, "no symlinks")):
            self.configure(self.second, shell=True)
            self.assertTrue(marker.exists())
            self.assertEqual(self.build(), 0)
        self.assertFalse(marker.exists())
        self.assertFalse(local.is_symlink())

    def test_cleanup_error_is_not_treated_as_unsupported_symlinks(self):
        self.configure(self.second)
        local = self.second / "temp"
        destination = local.readlink()
        with patch.object(tempdir, "_clear_temp_root", side_effect=PermissionError(errno.EPERM, "cleanup failed")):
            self.assertEqual(self.build(), 1)
        self.assertEqual(local.readlink(), destination)
        self.assertEqual(self.build(), 0)

    def test_failed_or_interrupted_link_replace_leaves_legacy_alias_for_retry(self):
        local = self.second / "temp"
        # A dangling legacy link must be replaceable too, without recreating its target.
        legacy = self.system / "ulsbs_missing"
        local.symlink_to(legacy)
        for error, status in ((OSError(errno.EIO, "replace failed"), 1), (KeyboardInterrupt(), 130)):
            with self.subTest(error=error), patch.object(Path, "replace", side_effect=error):
                self.assertEqual(self.build(), status)
                self.assertEqual(local.readlink(), legacy)
                self.assertFalse(list(self.second.glob(".ulsbs-temp-*")))
        self.assertEqual(self.build(), 0)
        self.assertNotEqual(local.readlink(), legacy)
        self.assertFalse(legacy.exists())
