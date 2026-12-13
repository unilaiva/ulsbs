# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Synthetic scheduler-to-deployment tests for incomplete compilation runs."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from threading import Event, get_ident
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ulsbs import cli, pipeline, resultlist
from ulsbs.config import Config
from ulsbs.constants import (
    DEPLOY_COMMONOTHER_SUBDIRNAME,
    RESULTLIST_SEPARATOR,
    RESULT_TYPE_EDITION,
    RESULT_TYPE_AUDIODIR,
    RESULT_TYPE_COMMONOTHER,
    RESULT_TYPE_JSON,
    RESULT_TYPE_MAIN_PDF,
    RESULT_TYPE_MULTIKEY_JSON,
    RESULT_TYPE_MULTIKEY_PDF,
)
from ulsbs.deploy import deploy_results
from ulsbs.diagnostics import Diagnostic
from ulsbs.jobs import Job, build_job_basename
from ulsbs.ui import UI


class PartialDeploymentTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.result_dir = self.root / "result"
        self.deploy_dir = self.root / "deploy"
        self.result_dir.mkdir()
        self.deploy_dir.mkdir()
        self.paths = SimpleNamespace(
            project_root=self.root, host_project_root=self.root, result_dir=self.result_dir,
            config_file=self.root / "config.json", temp_dir=self.root / "temp",
        )
        self.cfg = replace(
            Config(), max_parallel=2, deploy_dir=self.deploy_dir,
            runtime=SimpleNamespace(project_paths=self.paths, in_container=False, unique_id="automatic"),
        )
        self.ui = Mock()
        self.ui.fmt_doc.side_effect = build_job_basename
        self.ui.colorize.side_effect = lambda text, *args: str(text)
        resultlist.initialize(self.result_dir, "partial")
        resultlist.write_header()
        self.addCleanup(self.cleanup_inventory)
        self.addCleanup(pipeline.ABORT_EVENT.clear)

    @staticmethod
    def cleanup_inventory() -> None:
        if resultlist._initialized:
            resultlist.delete()

    def job(self, name: str, *, multikey: bool = False) -> Job:
        directory = self.root / (name + ("-multikey" if multikey else "-ordinary"))
        directory.mkdir(exist_ok=True)
        return Job(self.root / f"{name}.tex", name, "default", directory, multikey)

    def artifact(self, kind: str, name: str, subdir: str = "") -> Path:
        path = self.result_dir / subdir / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"synthetic artifact")
        resultlist.append_line(kind, name)
        return path

    @staticmethod
    def record(kind: str, name: str) -> str:
        return f"{kind}{RESULTLIST_SEPARATOR}{name}"

    def artifact_records(self) -> list[str]:
        kinds = {RESULT_TYPE_MAIN_PDF, RESULT_TYPE_JSON,
                 RESULT_TYPE_MULTIKEY_PDF, RESULT_TYPE_MULTIKEY_JSON}
        return [line for line in resultlist.lines()
                if line.split(RESULTLIST_SEPARATOR, 1)[0] in kinds]

    def finish_and_deploy(self, outcome) -> None:
        resultlist.finalize(runresult=outcome)
        deploy_results(self.ui, self.cfg)

    def edition(self, stem, variant="default", *, metadata=True):
        pdf = self.artifact(RESULT_TYPE_MAIN_PDF, stem + ".pdf")
        book_json = self.artifact(RESULT_TYPE_JSON, stem + ".json", "json") if metadata else None
        resultlist.record_edition(
            RESULT_TYPE_EDITION, pdf.name, variant=variant,
            pdf_sha256=resultlist.file_sha256(pdf),
            json_sha256=resultlist.file_sha256(book_json) if book_json else None,
        )
        return pdf, book_json

    def run_deploy_cli(self, flag, **settings):
        cfg = replace(self.cfg, **{flag: True, **settings})
        with patch.object(cli.ProjectPaths, "from_docs", return_value=self.paths), \
                patch.object(cli, "build_config", return_value=cfg):
            return cli._run_cli(self.ui, Mock(), ["--" + flag.replace("_", "-")])

    def test_requirements_skip_each_incomplete_edition_and_keep_independent_outputs(self):
        self.edition("book")
        self.edition("book_LYRICS-ONLY", "lyric")
        self.edition("incomplete_LYRICS-ONLY", "lyric", metadata=False)
        self.edition("unrelated", None, metadata=False)
        self.artifact(RESULT_TYPE_MULTIKEY_JSON, "orphan_MULTIKEY_RANGES.json", "multikey")
        audio = self.result_dir / "audio/book"
        audio.mkdir(parents=True)
        (audio / "track.mp3").write_bytes(b"audio")
        resultlist.append_line(RESULT_TYPE_AUDIODIR, "book")
        old_pdf = self.deploy_dir / "book.pdf"
        old_pdf.write_bytes(b"old PDF")
        old_json = self.deploy_dir / "json/book.json"
        old_json.parent.mkdir()
        old_json.write_bytes(b"old JSON")
        # A file left under result/ is not evidence that it was built in this run.
        (self.result_dir / "multikey/book_MULTIKEY_RANGES.json").write_bytes(b"stale index")
        outcome = deploy_results(self.ui, replace(self.cfg, require_multikey_for_pdf_deploy=True,
                                                  require_json_for_pdf_deploy=True))
        self.assertEqual(outcome.installed, ["book_LYRICS-ONLY.pdf", "unrelated.pdf"])
        self.assertEqual([entry.name for entry in outcome.rejected],
                         ["book.pdf", "incomplete_LYRICS-ONLY.pdf", "orphan.pdf"])
        self.assertTrue(all(not entry.retryable for entry in outcome.rejected))
        self.assertFalse(outcome.successful)
        self.assertTrue(resultlist.exists())
        self.assertEqual(old_pdf.read_bytes(), b"old PDF")
        self.assertEqual(old_json.read_bytes(), b"old JSON")
        self.assertTrue((self.deploy_dir / "book_LYRICS-ONLY.pdf").is_file())
        self.assertTrue((self.deploy_dir / "json/book_LYRICS-ONLY.json").is_file())
        self.assertTrue((self.deploy_dir / "unrelated.pdf").is_file())
        self.assertTrue((self.deploy_dir / "audio/book/track.mp3").is_file())
        self.assertFalse((self.deploy_dir / "incomplete_LYRICS-ONLY.pdf").exists())
        notices = [call.args[0] for call in self.ui.nodeploy_line.call_args_list]
        self.assertEqual(len(notices), 3)
        self.assertTrue(any("book.pdf" in notice and "required multikey" in notice for notice in notices))
        self.assertTrue(any("orphan.pdf" in notice and "ordinary PDF missing" in notice for notice in notices))

    def test_deploy_last_checks_receipts_instead_of_current_generation_settings(self):
        self.edition("good")
        changed_pdf, _ = self.edition("changed-pdf")
        original_pdf = changed_pdf.read_bytes()
        changed_pdf.write_bytes(b"newer PDF")
        _, changed_json = self.edition("changed-json")
        original_json = changed_json.read_bytes()
        changed_json.write_bytes(b"newer JSON")
        self.artifact(RESULT_TYPE_MAIN_PDF, "legacy.pdf")
        resultlist.finalize()
        self.assertEqual(self.run_deploy_cli("deploy_last", require_json_for_pdf_deploy=True, json=False), 1)
        self.assertEqual(list(self.deploy_dir.glob("*.pdf")), [self.deploy_dir / "good.pdf"])
        self.assertTrue((self.deploy_dir / "json/good.json").is_file())
        self.assertEqual(self.ui.nodeploy_line.call_count, 3)
        self.assertTrue(resultlist.exists())
        self.ui.error_line.assert_called_once_with(
            "Edition deployment: 1 installed, 0 unchanged, 0 excluded, 3 rejected.")
        self.ui.info_line.assert_any_call("Editions with missing or invalid inventory records require a rebuild.")

        changed_pdf.write_bytes(original_pdf)
        changed_json.write_bytes(original_json)
        self.assertEqual(self.run_deploy_cli("deploy_last", require_json_for_pdf_deploy=True, json=False), 1)
        self.ui.error_line.assert_called_with(
            "Edition deployment: 2 installed, 1 unchanged, 0 excluded, 1 rejected.")
        self.assertFalse((self.deploy_dir / "legacy.pdf").exists())

    def test_all_rejected_keeps_only_newest_inventory_for_retry_with_exact_bytes(self):
        self.edition("older")
        older = resultlist._resultlist_file
        os.utime(older, ns=(1_000_000_000, 1_000_000_000))
        resultlist.initialize(self.result_dir, "newer")
        pdf, metadata = self.edition("newer")
        resultlist.finalize()
        newest = resultlist._resultlist_file
        original_inventory = newest.read_bytes()
        original_pdf = pdf.read_bytes()
        pdf.unlink()
        old_deployment = self.deploy_dir / pdf.name
        old_deployment.write_bytes(b"previously deployed")

        strict = {"require_json_for_pdf_deploy": True}
        self.assertEqual(self.run_deploy_cli("deploy_last", **strict), 1)
        self.assertFalse(older.exists())
        self.assertEqual(newest.read_bytes(), original_inventory)
        self.assertEqual(old_deployment.read_bytes(), b"previously deployed")
        self.ui.error_line.assert_called_once_with(
            "Edition deployment: 0 installed, 0 unchanged, 0 excluded, 1 rejected.")
        self.ui.info_line.assert_any_call(
            "If you can restore the exact artifacts from this run, retry with --deploy-last. Otherwise, rebuild.")

        pdf.write_bytes(b"not the bytes recorded for this run")
        self.assertEqual(self.run_deploy_cli("deploy_last", **strict), 1)
        self.assertEqual(old_deployment.read_bytes(), b"previously deployed")
        self.assertEqual(newest.read_bytes(), original_inventory)

        pdf.write_bytes(original_pdf)
        self.assertEqual(self.run_deploy_cli("deploy_last", **strict), 0)
        self.assertEqual(old_deployment.read_bytes(), original_pdf)
        self.assertTrue((self.deploy_dir / "json" / metadata.name).is_file())
        self.assertFalse((self.deploy_dir / "older.pdf").exists())
        self.assertFalse(newest.exists())
        self.assertEqual(self.run_deploy_cli("deploy_last", **strict), 0)

    def test_unchanged_and_intentionally_excluded_editions_are_successful(self):
        pdf, metadata = self.edition("unchanged")
        self.artifact(RESULT_TYPE_MAIN_PDF, "draft_NODEPLOY.pdf")  # Does not need a receipt.
        deployed_pdf = self.deploy_dir / pdf.name
        deployed_json = self.deploy_dir / "json" / metadata.name
        deployed_json.parent.mkdir()
        for source, target in ((pdf, deployed_pdf), (metadata, deployed_json)):
            target.write_bytes(source.read_bytes())
            os.utime(target, ns=(1_000_000_000, 1_000_000_000))
        inventory = resultlist._resultlist_file
        self.assertEqual(self.run_deploy_cli("deploy_last", require_json_for_pdf_deploy=True), 0)
        self.ui.info_line.assert_any_call(
            "Edition deployment: 0 installed, 1 unchanged, 1 excluded, 0 rejected.")
        self.ui.deploy_line.assert_not_called()
        self.assertEqual(deployed_pdf.stat().st_mtime_ns, 1_000_000_000)
        self.assertEqual(deployed_json.stat().st_mtime_ns, 1_000_000_000)
        self.assertFalse((self.deploy_dir / "draft_NODEPLOY.pdf").exists())
        self.assertFalse(inventory.exists())

    def test_missing_deployment_directory_is_retryable_and_common_mode_leaves_no_inventory(self):
        self.edition("book")
        inventory = resultlist._resultlist_file
        self.deploy_dir.rmdir()
        self.assertEqual(self.run_deploy_cli("deploy_common"), 1)
        self.assertEqual(self.run_deploy_cli("deploy_last"), 1)
        self.assertEqual(resultlist.resultfiles_in_dir(self.result_dir), [inventory])
        self.deploy_dir.mkdir()
        asset = self.root / "shared.txt"
        asset.write_text("common asset", encoding="utf-8")
        self.assertEqual(self.run_deploy_cli("deploy_common", common_deploy_other=[asset]), 0)
        self.assertTrue(any(path.name == asset.name for path in self.deploy_dir.rglob("*.txt")))
        self.assertFalse((self.deploy_dir / "book.pdf").exists())
        self.assertEqual(resultlist.resultfiles_in_dir(self.result_dir), [inventory])
        self.assertEqual(self.run_deploy_cli("deploy_last"), 0)
        self.assertTrue((self.deploy_dir / "book.pdf").exists())

    def test_common_assets_with_shared_prefixes_publish_from_retained_inventory(self):
        pdf, _ = self.edition("book")
        pdf.unlink()  # Keep the inventory on strict rejection.
        longer, shorter = (self.root / name for name in ("theme.css.map", "theme.css"))
        for asset in (longer, shorter):
            asset.write_text(asset.name, encoding="utf-8")
        strict = replace(self.cfg, require_json_for_pdf_deploy=True, common_deploy_other=(longer,))
        self.assertFalse(deploy_results(self.ui, strict).successful)
        original = resultlist.lines()

        retry = replace(strict, common_deploy_other=(shorter, longer, shorter))
        with patch.object(resultlist, "read_text", wraps=resultlist.read_text) as read:
            outcome = deploy_results(self.ui, retry)
        self.assertFalse(outcome.successful)
        for asset in (longer, shorter):
            target = self.deploy_dir / DEPLOY_COMMONOTHER_SUBDIRNAME / asset.name
            self.assertTrue(target.is_file(), f"Common asset was not published: {asset.name}")
            self.assertEqual(target.read_text(encoding="utf-8"), asset.name)
        self.assertEqual(resultlist.lines(), original + [self.record(RESULT_TYPE_COMMONOTHER, str(shorter))])
        read.assert_called_once()

    def test_automatic_host_deploy_checks_status_after_local_or_container_build(self):
        job = self.job("book")
        run = pipeline.ParallelRunResult(successes=[pipeline.JobSuccess(job, 0)], failures=[])
        for use_container in (False, True):
            with self.subTest(use_container=use_container):
                cfg = replace(self.cfg, deploy=True, use_container=use_container,
                              require_json_for_pdf_deploy=True, clean_temp=True)

                def compile_jobs(**kwargs):
                    self.edition("book", metadata=False)
                    return run

                def compile_in_container(**kwargs):
                    resultlist.initialize(self.result_dir, "automatic")
                    compile_jobs()
                    resultlist.finalize()
                    return 0

                with patch.dict(os.environ, {"ULSBS_INTERNAL_UNIQUE_ID": "automatic"}), \
                        patch.object(cli.ProjectPaths, "from_docs", return_value=self.paths), \
                        patch.multiple(cli, build_config=Mock(return_value=cfg), setup_temp_dir=Mock(),
                                       build_job_queue=Mock(return_value=[job]), require_tools=Mock(),
                                       print_plan_summary=Mock(), print_variant_selections=Mock(),
                                       run_jobs_parallel=Mock(side_effect=compile_jobs),
                                       run_self_in_container=Mock(side_effect=compile_in_container)):
                    self.assertEqual(cli._run_cli(self.ui, Mock(), []), 1)
                self.assertTrue(resultlist.exists())
                self.assertFalse((self.deploy_dir / "book.pdf").exists())
                resultlist.delete()

    def test_failed_ordinary_pdf_is_not_inventoried_or_deployed(self) -> None:
        failed, successful = self.job("failed"), self.job("successful")

        def compile_job(ui, assets, cfg, job):
            self.artifact(RESULT_TYPE_MAIN_PDF, f"{job.doc_stem}.pdf")
            if job == failed:
                raise pipeline.CompileError("failure after publishing PDF")
            return pipeline.CompilationResult(2, 8)

        with patch.object(pipeline, "_start_compilation", side_effect=compile_job):
            outcome = pipeline.run_jobs_parallel(self.ui, [failed, successful], Mock(), self.cfg)
        self.assertEqual([item.job for item in outcome.errors], [failed])
        self.assertEqual([item.job for item in outcome.successes], [successful])
        self.assertTrue((self.result_dir / "failed.pdf").exists())
        self.assertEqual(self.artifact_records(), [self.record(RESULT_TYPE_MAIN_PDF, "successful.pdf")])
        self.finish_and_deploy(outcome)
        self.assertFalse((self.deploy_dir / "failed.pdf").exists())
        self.assertEqual((self.deploy_dir / "successful.pdf").read_bytes(), b"synthetic artifact")

    def test_failed_supplemental_step_excludes_all_outputs_of_that_job(self) -> None:
        failed, successful = self.job("supplemental"), self.job("independent")

        def compile_job(ui, assets, cfg, job):
            self.artifact(RESULT_TYPE_MAIN_PDF, f"{job.doc_stem}.pdf")
            if job == failed:
                self.artifact(RESULT_TYPE_JSON, "supplemental.json", "json")
                raise pipeline.CompileError("supplemental metadata step failed")
            return pipeline.CompilationResult(0, 8)

        with patch.object(pipeline, "_start_compilation", side_effect=compile_job):
            outcome = pipeline.run_jobs_parallel(self.ui, [failed, successful], Mock(), self.cfg)
        self.assertTrue((self.result_dir / "json/supplemental.json").exists())
        self.assertTrue((self.result_dir / "supplemental.pdf").exists())
        self.assertEqual(self.artifact_records(), [self.record(RESULT_TYPE_MAIN_PDF, "independent.pdf")])
        self.finish_and_deploy(outcome)
        self.assertFalse((self.deploy_dir / "supplemental.pdf").exists())
        self.assertFalse((self.deploy_dir / "json/supplemental.json").exists())
        self.assertTrue((self.deploy_dir / "independent.pdf").exists())

    def test_packaging_failure_across_threads_discards_all_companion_records(self) -> None:
        ordinary, companion = self.job("book"), self.job("book", multikey=True)
        threads = {}
        provisional = "book-companion-provisional.pdf"
        range_name = "book_MULTIKEY_RANGE_1-2.pdf"
        index_name = "book_MULTIKEY_RANGES.json"

        def compile_job(ui, assets, cfg, job):
            threads[job] = get_ident()
            self.artifact(RESULT_TYPE_MAIN_PDF, provisional if job.multikey else "book.pdf")
            return pipeline.CompilationResult(1, 8)

        def finish_job(ui, cfg, job, source, compilation):
            threads["packaging"] = get_ident()
            self.assertNotEqual(threads[job], threads["packaging"])
            self.assertEqual(source, ordinary)
            self.assertEqual(compilation.next_step, 8)
            self.assertIn(self.record(RESULT_TYPE_MAIN_PDF, provisional), resultlist.lines())
            self.assertIn(self.record(RESULT_TYPE_MAIN_PDF, "book.pdf"), resultlist.lines())
            self.artifact(RESULT_TYPE_MULTIKEY_PDF, range_name, "multikey")
            self.artifact(RESULT_TYPE_MULTIKEY_JSON, index_name, "multikey")
            raise pipeline.CompileError("packaging failed after partial range publication")

        # Guarantee distinct worker threads without depending on pool reuse timing.
        class PhaseExecutor:
            def __init__(self, max_workers):
                self.compilation = ThreadPoolExecutor(max_workers=max_workers)
                self.packaging = ThreadPoolExecutor(max_workers=1)

            def __enter__(self):
                return self

            def submit(self, phase, function, *args):
                pool = self.packaging if function is finish_mock else self.compilation
                return pool.submit(phase, function, *args)

            def __exit__(self, *args):
                self.compilation.shutdown(wait=True)
                self.packaging.shutdown(wait=True)

        with patch.object(pipeline, "_start_compilation", side_effect=compile_job), \
                patch.object(pipeline, "finish_multikey_job", side_effect=finish_job) as finish_mock, \
                patch.object(pipeline.cf, "ThreadPoolExecutor", PhaseExecutor):
            outcome = pipeline.run_jobs_parallel(self.ui, [companion, ordinary], Mock(), self.cfg)
        finish_mock.assert_called_once()
        self.assertEqual([item.job for item in outcome.successes], [ordinary])
        self.assertEqual([item.job for item in outcome.errors], [companion])
        self.assertEqual(self.artifact_records(), [self.record(RESULT_TYPE_MAIN_PDF, "book.pdf")])
        for name in (range_name, index_name):
            self.assertTrue((self.result_dir / "multikey" / name).exists())
        self.finish_and_deploy(outcome)
        self.assertTrue((self.deploy_dir / "book.pdf").exists())
        self.assertFalse((self.deploy_dir / provisional).exists())
        self.assertFalse((self.deploy_dir / "multikey" / range_name).exists())
        self.assertFalse((self.deploy_dir / "multikey" / index_name).exists())

    def test_successful_packaging_uses_packaging_result_and_commits_pending(self) -> None:
        ordinary, companion = self.job("book"), self.job("book", multikey=True)

        def compile_job(ui, assets, cfg, job):
            self.artifact(RESULT_TYPE_MAIN_PDF, "companion.pdf" if job.multikey else "book.pdf")
            return pipeline.CompilationResult(1, 8)

        def finish_job(ui, cfg, job, source, compilation):
            self.assertIn(self.record(RESULT_TYPE_MAIN_PDF, "companion.pdf"), resultlist.lines())
            return pipeline.PackagingResult(2)

        with patch.object(pipeline, "_start_compilation", side_effect=compile_job), \
                patch.object(pipeline, "finish_multikey_job", side_effect=finish_job):
            outcome = pipeline.run_jobs_parallel(self.ui, [companion, ordinary], Mock(), self.cfg)
        self.assertEqual(outcome.failures, [])
        self.assertEqual({item.job: item.warning_count for item in outcome.successes},
                         {ordinary: 1, companion: 2})
        self.assertEqual(outcome.total_warnings, 3)
        self.assertEqual(set(self.artifact_records()), {
            self.record(RESULT_TYPE_MAIN_PDF, "book.pdf"),
            self.record(RESULT_TYPE_MAIN_PDF, "companion.pdf"),
        })
        self.finish_and_deploy(outcome)
        self.assertTrue((self.deploy_dir / "book.pdf").exists())
        self.assertTrue((self.deploy_dir / "companion.pdf").exists())

    def test_blocked_companion_never_deploys_or_double_counts_failure(self) -> None:
        ordinary, companion = self.job("book"), self.job("book", multikey=True)
        independent = self.job("independent")
        for companion_first in (True, False):
            with self.subTest(companion_first=companion_first):
                resultlist.initialize(self.result_dir, f"blocked-{companion_first}")
                resultlist.write_header()

                def compile_job(ui, assets, cfg, job):
                    self.artifact(RESULT_TYPE_MAIN_PDF, build_job_basename(job) + ".pdf")
                    if job == ordinary:
                        raise pipeline.CompileError("ordinary failed")
                    return pipeline.CompilationResult(0, 8)

                pair = [companion, ordinary] if companion_first else [ordinary, companion]
                with patch.object(pipeline, "_start_compilation", side_effect=compile_job), \
                        patch.object(pipeline, "finish_multikey_job") as finish:
                    outcome = pipeline.run_jobs_parallel(
                        self.ui, pair + [independent], Mock(), replace(self.cfg, max_parallel=1),
                    )
                finish.assert_not_called()
                self.assertEqual(len(outcome.failures), 2)
                self.assertEqual([item.job for item in outcome.errors], [ordinary])
                self.assertEqual([item.job for item in outcome.blocked], [companion])
                self.assertTrue(outcome.blocked[0].blocked)
                self.assertEqual([item.job for item in outcome.successes], [independent])
                self.assertEqual(self.artifact_records(), [
                    self.record(RESULT_TYPE_MAIN_PDF, "independent.pdf"),
                ])
                companion_name = build_job_basename(companion) + ".pdf"
                self.assertTrue((self.result_dir / companion_name).exists())
                resultlist.finalize(runresult=outcome)
                self.assertTrue(any(line.endswith("Jobs failed: 1") for line in resultlist.lines()))
                self.assertTrue(any(line.endswith("Jobs blocked: 1") for line in resultlist.lines()))
                deploy_results(self.ui, self.cfg)
                self.assertFalse((self.deploy_dir / "book.pdf").exists())
                self.assertFalse((self.deploy_dir / companion_name).exists())
                self.assertTrue((self.deploy_dir / "independent.pdf").exists())

    def test_scheduler_abort_serializes_and_deploys_only_already_committed_job(self) -> None:
        successful, interrupted = self.job("successful"), self.job("interrupted")
        committed = Event()
        commit_job = resultlist.commit_job

        def commit_and_signal(job):
            commit_job(job)
            if job == successful:
                committed.set()

        def compile_job(ui, assets, cfg, job):
            self.artifact(RESULT_TYPE_MAIN_PDF, job.doc_stem + ".pdf")
            if job == interrupted:
                self.assertTrue(committed.wait(timeout=5))
                raise KeyboardInterrupt()
            return pipeline.CompilationResult(0, 8)

        with patch.object(pipeline, "_start_compilation", side_effect=compile_job), \
                patch.object(resultlist, "commit_job", side_effect=commit_and_signal):
            with self.assertRaises(KeyboardInterrupt):
                pipeline.run_jobs_parallel(
                    self.ui, [successful, interrupted], Mock(), replace(self.cfg, max_parallel=1),
                )
        resultlist.abort(self.result_dir)
        self.assertTrue(any("Compilation ABORTED" in line for line in resultlist.lines()))
        self.assertEqual(self.artifact_records(), [self.record(RESULT_TYPE_MAIN_PDF, "successful.pdf")])
        self.assertTrue((self.result_dir / "interrupted.pdf").exists())
        deploy_results(self.ui, self.cfg)
        self.assertTrue((self.deploy_dir / "successful.pdf").exists())
        self.assertFalse((self.deploy_dir / "interrupted.pdf").exists())

    def test_deploy_last_selects_only_newest_mtime_and_reports_partial_deployment(self) -> None:
        resultlist.delete()
        resultlist.initialize(self.result_dir, "z-older")
        self.artifact(RESULT_TYPE_MAIN_PDF, "older.pdf")
        resultlist.finalize()
        older = resultlist._resultlist_file
        resultlist.initialize(self.result_dir, "a-newer")
        self.artifact(RESULT_TYPE_MAIN_PDF, "newer.pdf")
        resultlist.finalize(runresult=pipeline.ParallelRunResult(
            successes=[], failures=[pipeline.JobFailure(self.job("failed"), "failed")],
        ))
        newer = resultlist._resultlist_file
        os.utime(older, ns=(1_000_000_000, 1_000_000_000))
        os.utime(newer, ns=(2_000_000_000, 2_000_000_000))
        cfg = replace(self.cfg, deploy_last=True)
        with patch.object(cli.ProjectPaths, "from_docs", return_value=self.paths), \
                patch.object(cli, "build_config", return_value=cfg), \
                patch.object(cli, "deploy_results", wraps=deploy_results) as deploy:
            status = cli._run_cli(self.ui, Mock(), ["--deploy-last"])
        self.assertEqual(status, 0)
        deploy.assert_called_once()
        notices = "\n".join(str(call.args[0]) for call in self.ui.info_line.call_args_list)
        self.assertIn("Explicit partial deployment", notices)
        self.assertIn("successful jobs", notices)
        self.assertTrue((self.deploy_dir / "newer.pdf").exists())
        self.assertFalse((self.deploy_dir / "older.pdf").exists())
        self.assertFalse(older.exists())
        self.assertFalse(newer.exists())
        self.assertEqual(resultlist.resultfiles_in_dir(self.result_dir), [])

    def test_summary_distinguishes_warned_success_failures_blocked_and_advisories(self) -> None:
        successful, clean = self.job("successful"), self.job("clean")
        failed, blocked = self.job("failed"), self.job("failed", multikey=True)
        result = pipeline.ParallelRunResult(
            successes=[pipeline.JobSuccess(successful, 2), pipeline.JobSuccess(clean, 0)],
            failures=[
                pipeline.JobFailure(failed, "compile failed", (
                    Diagnostic("LuaLaTeX", "fonts", "failed-job warning"),
                )),
                pipeline.JobFailure(blocked, "ordinary unavailable", blocked=True),
            ],
            total_warnings=3,
        )
        ui = UI(use_colors=False)
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            ui.warning_line("Optional tool unavailable", source="Environment")
            cli.print_run_summary(ui, self.cfg, result, jobs_count=4, elapsed_seconds=65.2)
        text = output.getvalue()
        self.assertIn("Finished in 1 min 5 sec: 4 jobs; 2 succeeded (1 with warnings), "
                      "1 failed, 1 blocked, 0 skipped.", text)
        self.assertIn("3 warning diagnostics across all job outcomes", text)
        self.assertNotIn("2 warnings", text)
        self.assertIn("FAILED", text)
        self.assertIn("compile failed", text)
        self.assertIn("BLOCKED", text)
        self.assertIn("ordinary unavailable", text)
        self.assertIn("Run-level advisories: 1 (separate from job warnings)", text)
        self.assertEqual(len(ui.run_diagnostics), 1)

    def test_summary_warned_job_recap_is_verbose_only(self) -> None:
        job = self.job("warned")
        result = pipeline.ParallelRunResult(
            successes=[pipeline.JobSuccess(job, 2)], failures=[], total_warnings=2,
        )
        for verbose in (False, True):
            with self.subTest(verbose=verbose):
                ui = Mock()
                ui.fmt_doc.return_value = "warned-book"
                cli.print_run_summary(ui, replace(self.cfg, verbose=verbose), result, 1, elapsed_seconds=65.2)
                ui.success_line.assert_called_once_with(
                    "Finished in 1 min 5 sec: 1 jobs; 1 succeeded (1 with warnings), 0 failed, 0 blocked, 0 skipped."
                )
                ui.warning_line.assert_called_once_with(
                    "2 warning diagnostics across all job outcomes.", record=False,
                )
                details = [call.args[0] for call in ui.space_line.call_args_list]
                self.assertEqual("warned-book: 2 warnings" in details, verbose)
                ui.see_line.assert_called_once_with("result/diagnostics")

    def test_summary_diagnostics_link_is_relative_inside_container(self) -> None:
        paths = SimpleNamespace(
            project_root=Path("/songbook-data"), result_dir=Path("/songbook-data/result"),
        )
        cfg = replace(self.cfg, runtime=SimpleNamespace(project_paths=paths, in_container=True))
        result = pipeline.ParallelRunResult(
            successes=[pipeline.JobSuccess(self.job("warned"), 1)],
            failures=[], total_warnings=1,
        )
        cli.print_run_summary(self.ui, cfg, result, 1, elapsed_seconds=65.2)
        self.ui.see_line.assert_called_once_with("result/diagnostics")

    def test_summary_advisory_only_success_is_not_warned_at_either_verbosity(self) -> None:
        job = self.job("spacing")
        advisory = Diagnostic("TeX", "spacing", "Underfull \\hbox", occurrences=3,
                              severity="advisory")
        result = pipeline.ParallelRunResult(
            successes=[pipeline.JobSuccess(job, 0, (advisory,))], failures=[],
        )
        self.assertEqual(result.total_advisories, 3)
        for verbose in (False, True):
            with self.subTest(verbose=verbose):
                ui = Mock()
                cli.print_run_summary(ui, replace(self.cfg, verbose=verbose, clean_temp=True),
                                      result, 1, elapsed_seconds=65.2)
                ui.success_line.assert_called_once_with(
                    "Finished in 1 min 5 sec: 1 jobs; 1 succeeded (0 with warnings), 0 failed, 0 blocked, 0 skipped."
                )
                ui.warning_line.assert_not_called()
                ui.info_line.assert_called_once_with(
                    "3 spacing advisories across all job outcomes (not counted as warnings)."
                )
                ui.see_line.assert_called_once_with("result/diagnostics")
                ui.space_line.assert_called_once_with(
                    "Diagnostic reports are retained; use --keep-temp for full tool logs from successful jobs."
                )

    def test_summary_counts_advisory_occurrences_across_mixed_outcomes(self) -> None:
        successful, failed = self.job("successful"), self.job("failed")
        advisory = Diagnostic("TeX", "spacing", "Underfull \\vbox", occurrences=2,
                              severity="advisory")
        warning = Diagnostic("TeX", "fonts", "Font warning", occurrences=3)
        result = pipeline.ParallelRunResult(
            successes=[pipeline.JobSuccess(successful, 0, (advisory,))],
            failures=[pipeline.JobFailure(failed, "compile failed", (
                replace(advisory, occurrences=4), warning,
            ))],
            total_warnings=3,
        )
        self.assertEqual(result.total_advisories, 6)
        self.assertEqual(result.failures[0].warning_count, 3)
        for verbose in (False, True):
            with self.subTest(verbose=verbose):
                ui = Mock()
                cli.print_run_summary(ui, replace(self.cfg, verbose=verbose, clean_temp=True),
                                      result, 2, elapsed_seconds=65.2)
                ui.fail_line.assert_called_once_with(
                    "Finished in 1 min 5 sec: 2 jobs; 1 succeeded (0 with warnings), 1 failed, 0 blocked, 0 skipped."
                )
                ui.warning_line.assert_called_once_with(
                    "3 warning diagnostics across all job outcomes.", record=False,
                )
                ui.info_line.assert_called_once_with(
                    "6 spacing advisories across all job outcomes (not counted as warnings)."
                )
                ui.see_line.assert_called_once_with("result/diagnostics")
                details = [call.args[0] for call in ui.space_line.call_args_list]
                self.assertTrue(any("full tool logs from successful jobs" in text for text in details))

    def test_advisory_reports_use_host_paths_and_keep_run_level_advisories_separate(self) -> None:
        original = self.job("spacing")
        for in_container in (False, True):
            with self.subTest(in_container=in_container):
                root = Path("/songbook-data") if in_container else self.root
                paths = SimpleNamespace(project_root=root, host_project_root=self.root,
                                        result_dir=self.result_dir)
                cfg = replace(self.cfg, clean_temp=True, runtime=SimpleNamespace(
                    project_paths=paths, in_container=in_container,
                ))
                job = replace(original, doc_tex_abs=root / "spacing.tex",
                              compile_dir=root / "temp/spacing/default")
                log = job.compile_dir / "final.log"
                diagnostics = (
                    Diagnostic("TeX", "fonts", "Font warning", log),
                    Diagnostic("TeX", "spacing", f"Underfull \\hbox in {root / 'content/song.tex'}",
                               log, occurrences=2, severity="advisory"),
                )
                report = pipeline.write_diagnostic_report(cfg, job, diagnostics, "success")
                data = json.loads(report.read_text(encoding="utf-8"))
                self.assertEqual(len(data["warnings"]), 1)
                self.assertEqual(len(data["advisories"]), 1)
                self.assertEqual(data["warnings"][0]["category"], "fonts")
                self.assertEqual(data["advisories"][0]["category"], "spacing")
                self.assertEqual(data["advisories"][0]["occurrences"], 2)
                self.assertEqual(set(data["warnings"][0]), set(data["advisories"][0]))
                self.assertEqual(data["advisories"][0]["log"],
                                 str(self.root / "temp/spacing/default/final.log"))
                self.assertIn(str(self.root / "content/song.tex"),
                              data["advisories"][0]["message"])
                self.assertNotIn("/songbook-data/", json.dumps(data))
                result = pipeline.ParallelRunResult(
                    successes=[pipeline.JobSuccess(job, 1, diagnostics)], failures=[],
                    total_warnings=1,
                )
                ui = UI(use_colors=False)
                output = io.StringIO()
                # Reports are written on the host; the CLI sees container-local paths.
                summary_cfg = replace(cfg, runtime=SimpleNamespace(project_paths=SimpleNamespace(
                    project_root=root, result_dir=root / "result",
                ), in_container=in_container))
                with redirect_stdout(output), redirect_stderr(output):
                    ui.warning_line("Optional tool unavailable", source="Environment")
                    cli.print_run_summary(ui, summary_cfg, result, 1, elapsed_seconds=65.2)
                text = output.getvalue()
                self.assertIn("2 spacing advisories across all job outcomes", text)
                self.assertIn("Run-level advisories: 1 (separate from job warnings)", text)
                self.assertIn("result/diagnostics", text)
                self.assertIn("Diagnostic reports are retained", text)
                self.assertEqual(len(ui.run_diagnostics), 1)
                self.assertEqual(result.total_advisories, 2)


if __name__ == "__main__":
    unittest.main()
