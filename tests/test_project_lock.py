# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Exercise run ownership at CLI phase boundaries and across container handoff."""

import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

from ulsbs import cli, resultlist
from ulsbs.deploy import DeploymentResult
from ulsbs.lock import ProjectLockError, project_run_lock
from ulsbs.pipeline import ParallelRunResult


class ProjectLockTests(unittest.TestCase):
    def setUp(self):
        # Ignore the developer's production settings, including opt-in system temp.
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "ulsbs-config.toml").write_text('songbooks = ["book.tex"]\ndeploy = true\n')
        (self.root / "book.tex").write_text("\\documentclass{article}\n")

    def invoke(self, *args, select_root=True):
        ui = Mock()
        ui.colorize.side_effect = lambda text, color: str(text)
        ui.fmt_variant.side_effect = str
        status = cli._run_cli(ui, Mock(), [*args, *([str(self.root)] if select_root else [])])
        return status, ui

    def assert_busy(self, *args):
        status, ui = self.invoke(*args)
        self.assertEqual(status, 1)
        self.assertIn("Another ULSBS build or deployment is active", ui.error_line.call_args.args[0])

    def test_contention_precedes_setup_and_all_deploy_modes(self):
        with project_run_lock(self.root), patch.object(cli, "setup_temp_dir") as setup, \
                patch.object(cli, "deploy_results") as deploy:
            self.assert_busy("--no-container", "--no-deploy")
            self.assert_busy("--deploy-last")
            self.assert_busy("--deploy-common")
            self.assert_busy("--shell")
            setup.assert_not_called()
            deploy.assert_not_called()
            # The lock does not serialize different project roots.
            other = self.root / "other"
            other.mkdir()
            with project_run_lock(other):
                pass
        self.assertEqual(self.invoke("--deploy-last")[0], 0)

    def test_host_owns_project_during_workers_finalization_and_deployment(self):
        finalize = resultlist.RunInventory.finalize

        def guarded_finalize(inventory, *args, **kwargs):
            self.assert_busy("--deploy-last")
            return finalize(inventory, *args, **kwargs)

        def compile_jobs(**kwargs):
            self.assert_busy("--no-deploy", "--no-container")
            return ParallelRunResult(successes=[], failures=[])

        def deploy(*args, **kwargs):
            self.assert_busy("--no-deploy", "--no-container")
            return DeploymentResult()

        for delegated in (False, True):
            with self.subTest(delegated=delegated):
                def container(*, cfg, compiler_ticket, passthrough_args, **kwargs):
                    self.assert_busy("--no-deploy", "--no-container")
                    with patch.dict(os.environ, {
                        "ULSBS_INTERNAL_RUNNING_IN_CONTAINER": "true",
                        "ULSBS_INTERNAL_UNIQUE_ID": cfg.runtime.unique_id,
                        "ULSBS_INTERNAL_COMPILER_TICKET": compiler_ticket,
                    }), patch.object(Path, "cwd", return_value=self.root):
                        return self.invoke(*passthrough_args, select_root=False)[0]

                # The host-side contenders are host invocations even when the
                # test executes the delegated CLI inline rather than in Docker.
                def run_jobs(**kwargs):
                    with patch.dict(os.environ, {"ULSBS_INTERNAL_RUNNING_IN_CONTAINER": ""}):
                        return compile_jobs(**kwargs)

                def finalize_run(*args, **kwargs):
                    with patch.dict(os.environ, {"ULSBS_INTERNAL_RUNNING_IN_CONTAINER": ""}):
                        return guarded_finalize(*args, **kwargs)

                with patch.object(cli, "run_self_in_container", side_effect=container), \
                        patch.object(cli, "require_tools"), \
                        patch.object(cli, "run_jobs_parallel", side_effect=run_jobs), \
                        patch.object(resultlist.RunInventory, "finalize", autospec=True,
                                     side_effect=finalize_run) as finalization, \
                        patch.object(cli, "deploy_results", side_effect=deploy) as deployment:
                    status, ui = self.invoke(*([] if delegated else ["--no-container"]))
                    self.assertEqual(status, 0, ui.error_line.call_args)
                    finalization.assert_called_once()
                    deployment.assert_called_once()
                with project_run_lock(self.root):
                    pass

    def test_interruption_releases_host_after_recording_abort(self):
        abort = resultlist.RunInventory.abort

        def guarded_abort(*args, **kwargs):
            self.assert_busy("--deploy-last")
            return abort(*args, **kwargs)

        with patch.object(cli, "require_tools"), \
                patch.object(cli, "run_jobs_parallel", side_effect=KeyboardInterrupt), \
                patch.object(resultlist.RunInventory, "abort", autospec=True, side_effect=guarded_abort):
            self.assertEqual(self.invoke("--no-container", "--no-deploy")[0], 130)
        with project_run_lock(self.root):
            path, = resultlist.resultfiles_in_dir(self.root / "result")
            last_note = resultlist.InventoryFile(path).read().records[-1]
            self.assertIsInstance(last_note, resultlist.RunNote)
            self.assertTrue(last_note.text.startswith("Compilation ABORTED at:"))

    def test_failed_or_interrupted_container_releases_host_without_deploy(self):
        for outcome, status in ((1, 1), (RuntimeError("launch failed"), 1), (KeyboardInterrupt(), 130)):
            with self.subTest(outcome=outcome), \
                    patch.object(cli, "run_self_in_container", side_effect=[outcome]), \
                    patch.object(cli, "UI", return_value=Mock()), \
                    patch.object(cli, "deploy_results") as deploy:
                self.assertEqual(cli.main(["--plain-output", str(self.root)]), status)
                deploy.assert_not_called()
                with project_run_lock(self.root):
                    pass

    def test_orphaned_worker_blocks_reentry_and_old_ticket_cannot_join_new_run(self):
        with ExitStack() as worker:
            with project_run_lock(self.root, delegate="old-ticket"):
                worker.enter_context(project_run_lock(self.root, worker="old-ticket"))
            # The host exited, but the worker still owns shared compile files.
            self.assert_busy("--deploy-last")

        with project_run_lock(self.root, delegate="new-ticket"):
            with self.assertRaisesRegex(ProjectLockError, "handoff expired"):
                with project_run_lock(self.root, worker="old-ticket"):
                    self.fail("stale compiler entered a newer invocation")
            with project_run_lock(self.root, worker="new-ticket"):
                pass
            with self.assertRaisesRegex(ProjectLockError, "handoff expired"):
                with project_run_lock(self.root, worker="new-ticket"):
                    self.fail("compiler ticket was reusable during host deploy")
