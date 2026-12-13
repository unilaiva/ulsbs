# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Reporting/inventory boundaries with real UI and synthetic compiler logs."""

from __future__ import annotations

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ulsbs import cli, pipeline
from ulsbs.config import Config
from ulsbs.diagnostics import Diagnostic
from ulsbs.jobs import Job, build_job_basename
from ulsbs.resultlist import Artifact, ArtifactKind, RunInventory
from ulsbs.ui import UI


class CompilerReportingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ulsbs-reporting-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.compile_dir = self.root / "compile"
        self.compile_dir.mkdir()
        self.result_dir = self.root / "result"
        self.result_dir.mkdir()
        self.doc = self.root / "book_A5.tex"
        self.doc.write_text("\\documentclass{ulsbs-songbook}\n", encoding="utf-8")
        self.job = Job(self.doc, self.doc.stem, "default", self.compile_dir)
        self.basename = build_job_basename(self.job)
        self.cfg = replace(Config(), clean_temp=False, runtime=SimpleNamespace(
            project_paths=SimpleNamespace(project_root=self.root, host_project_root=self.root,
                                          result_dir=self.result_dir),
            in_container=False,
        ))
        self.ui = UI(use_colors=False)
        self.inventory = RunInventory(self.result_dir, "reporting-test")
        self.inventory.write_header()
        pipeline.ABORT_EVENT.clear()

    def log(self, name, text):
        path = self.compile_dir / name
        path.write_text(text, encoding="utf-8")
        return path

    @contextmanager
    def capture(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            yield stdout, stderr

    def report(self):
        path = self.result_dir / "diagnostics" / f"{self.basename}_DIAGNOSTICS.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_worker_warning_defers_output_and_retains_metadata(self):
        worker = pipeline._JobUI(self.ui, self.job)
        log = self.log("scores.log", "details\n")
        with self.capture() as (stdout, stderr):
            worker.warning_line(
                f"{self.ui.fmt_doc(self.job)} Warning: Three scores omitted",
                stderr=True, source="Scores", category="omitted-score",
                log_path=log, affected_count=3,
            )
        self.assertEqual(stdout.getvalue() + stderr.getvalue(), "")
        self.assertEqual(worker.diagnostics, [Diagnostic(
            "Scores", "omitted-score", "Three scores omitted", log, affected_count=3,
        )])
        self.assertEqual(self.ui.run_diagnostics, [])

    def test_only_final_tex_pass_contributes_records_and_counts(self):
        self.log("01_lualatex-pass1.log", "LaTeX Warning: Reference `early' undefined.\n")
        self.log("02_lualatex-pass2.log", "Missing character: There is no OLD in font example!\n")
        latest = self.log("03_lualatex-pass3.log", (
            "Package demo Warning: Final issue with warning in its message\n"
            "(demo)                and a continuation.\n\n"
        ) * 2)
        worker = pipeline._JobUI(self.ui, self.job)
        worker.last_tex_log = latest
        with self.capture() as (stdout, stderr):
            count = pipeline.analyze_warnings(worker, self.cfg, self.job, None, latest)
        self.assertEqual(count, 2)
        self.assertEqual(len(worker.diagnostics), 1)
        self.assertEqual(worker.diagnostics[0].occurrences, 2)
        self.assertEqual(worker.diagnostics[0].log_path, latest)
        self.assertNotIn("early", worker.diagnostics[0].message)
        self.assertNotIn("OLD", worker.diagnostics[0].message)
        self.assertEqual(stdout.getvalue() + stderr.getvalue(), "")

    def test_score_and_multiple_external_sources_count_once(self):
        worker = pipeline._JobUI(self.ui, self.job)
        log = self.log("scores.log", "score extraction details\n")
        worker.warning_line("Some supplemental scores omitted", source="Scores",
                            category="omitted-score", log_path=log, affected_count=7)
        lily = self.log("lilypond.log", "warning: barcheck failed\n" * 2)
        tex = self.log("final.log", "Missing character: There is no X in font example!\n")
        index = self.log("indices.log", "Index: warning: unknown entry\n")
        worker.tool_logs[index] = "Index"
        worker.tool_logs[lily] = "LilyPond"
        count = pipeline.analyze_warnings(worker, self.cfg, self.job, lily, tex)
        self.assertEqual(count, 5)
        self.assertEqual({item.source for item in worker.diagnostics}, {"Scores", "Index", "LilyPond", "TeX"})
        self.assertEqual(worker.diagnostics[0].affected_count, 7)
        self.assertEqual(worker.diagnostics[0].occurrences, 1)

    def test_lilypond_diagnostics_are_not_filtered_by_printed_variant_policy(self):
        lily = self.log("lilypond.log", "score.ly:4:2: warning: barcheck failed\n")
        missing = self.compile_dir / "missing-lilypond.log"
        tex = self.log("final.log", "Overfull \\vbox (1.24992pt too high)\n")
        for variant in ("default", "lyric", "charango", "bassclef"):
            for allow_media in (False, True):
                with self.subTest(variant=variant, allow_media=allow_media):
                    job = replace(self.job, variant=variant)
                    cfg = replace(self.cfg, midifiles_allow_for_optional_variants=allow_media,
                                  audiofiles_allow_for_optional_variants=allow_media)
                    worker = pipeline._JobUI(self.ui, job)
                    worker.tool_logs[lily] = "LilyPond"
                    worker.tool_logs[missing] = "LilyPond"
                    self.assertEqual(pipeline.analyze_warnings(worker, cfg, job, lily, tex), 3)
                    self.assertEqual({item.source for item in worker.diagnostics},
                                     {"LilyPond", "Reporting", "TeX"})
                    self.assertEqual([item.log_path for item in worker.diagnostics], [lily, missing, tex])
                    self.assertIn("1.24992pt", worker.diagnostics[-1].message)

    def test_unfamiliar_warning_messages_are_counted_and_reported_with_log_paths(self):
        self.log("early.log", "LaTeX Warning: An earlier unfamiliar diagnostic.\n")
        tex = self.log("final.log", "LaTeX Warning: An unfamiliar future diagnostic.\n" * 2)
        lily = self.log("lilypond.log", "score.ly:4:2: warning: An unfamiliar engraving issue\n")
        for verbose in (False, True):
            with self.subTest(verbose=verbose):
                worker = pipeline._JobUI(self.ui, self.job)
                cfg = replace(self.cfg, verbose=verbose)
                count = pipeline.analyze_warnings(worker, cfg, self.job, lily, tex)
                self.assertEqual(count, 3)
                self.assertEqual({item.category for item in worker.diagnostics}, {"other"})
                with self.capture() as (stdout, stderr):
                    pipeline._report_success(self.ui, cfg, self.job, worker.diagnostics, elapsed_seconds=12.34)
                text = stdout.getvalue() + stderr.getvalue()
                self.assertIn("Compilation successful in 12,34 s with 3 warnings!", text)
                self.assertIn("compile/final.log", text)
                self.assertIn("compile/lilypond.log", text)
                self.assertNotIn("earlier unfamiliar", text)
                if verbose:
                    self.assertIn("An unfamiliar future diagnostic", text)
                    self.assertIn("An unfamiliar engraving issue", text)
                else:
                    self.assertIn("TeX: 2 unclassified warnings", text)
                    self.assertIn("LilyPond: 1 unclassified warning", text)
                    self.assertNotIn("An unfamiliar future diagnostic", text)

    def test_default_cleanup_links_to_persistent_report_not_temp_log(self):
        cfg = replace(self.cfg, clean_temp=True)
        log = self.log("final.log", "tool details\n")
        diagnostics = (Diagnostic("TeX", "fonts", "Font warning", log),)
        pipeline.write_diagnostic_report(cfg, self.job, diagnostics, "success")
        with self.capture() as (stdout, stderr):
            pipeline._report_success(self.ui, cfg, self.job, diagnostics, elapsed_seconds=12.34)
        text = stdout.getvalue() + stderr.getvalue()
        self.assertIn(f"result/diagnostics/{self.basename}_DIAGNOSTICS.json", text)
        self.assertNotIn("compile/final.log", text)

    def test_readme_warning_is_not_recounted_from_media_log(self):
        worker = pipeline._JobUI(self.ui, self.job)
        log = self.log("midi.log", (
            "Warning: Readme for MIDI directories does not exist: missing.md\n"
            "warning: separate encoder warning\n"
        ))
        worker.warning_line("Readme for MIDI does not exist: missing.md", source="Media",
                            category="missing-readme", log_path=log)
        worker.tool_logs[log] = "Media"
        self.assertEqual(pipeline.analyze_warnings(worker, self.cfg, self.job, None, None), 2)
        self.assertEqual(len(worker.diagnostics), 2)

    def test_verbosity_does_not_change_analyzed_totals_or_records(self):
        tex = self.log("final.log", "LaTeX Warning: Reference `final' undefined.\n" * 2)
        lily = self.log("lilypond.log", (
            "warning: Unable to auto-detect default settings\n"
            "warning: visible LilyPond warning\n"
        ))
        records = []
        for verbose in (False, True):
            cfg = replace(self.cfg, verbose=verbose)
            worker = pipeline._JobUI(self.ui, self.job)
            worker.warning_line("Score omitted", source="Scores", category="omitted-score", affected_count=6)
            with self.capture() as (stdout, stderr):
                count = pipeline.analyze_warnings(worker, cfg, self.job, lily, tex)
                pipeline._report_success(self.ui, cfg, self.job, tuple(worker.diagnostics), elapsed_seconds=12.34)
            self.assertEqual(count, 4)
            self.assertIn("Compilation successful in 12,34 s with 4 warnings!", stdout.getvalue() + stderr.getvalue())
            self.assertNotIn("Unable to auto-detect", stdout.getvalue() + stderr.getvalue())
            records.append(tuple(worker.diagnostics))
        self.assertEqual(records[0], records[1])

    def test_missing_log_is_a_reporting_warning_not_clean_success(self):
        worker = pipeline._JobUI(self.ui, self.job)
        missing = self.compile_dir / "missing-final.log"
        self.assertEqual(pipeline.analyze_warnings(worker, self.cfg, self.job, None, missing), 1)
        self.assertEqual(worker.diagnostics[0].source, "Reporting")
        self.assertEqual(worker.diagnostics[0].category, "unreadable-log")
        self.assertEqual(worker.diagnostics[0].log_path, missing)
        with self.capture() as (stdout, stderr):
            pipeline._report_success(self.ui, self.cfg, self.job, tuple(worker.diagnostics), elapsed_seconds=12.34)
        text = stdout.getvalue() + stderr.getvalue()
        self.assertIn("Cannot inspect TeX log", text)
        self.assertIn("Compilation successful in 12,34 s with 1 warning!", text)
        self.assertNotIn("Compilation successful in 12,34 s!", text)

    def test_warning_details_and_paths_precede_success_at_both_verbosity_levels(self):
        tex = self.log("final.log", "details\n")
        scores = self.log("scores.log", "details\n")
        diagnostics = (
            Diagnostic("TeX", "fonts", "Specific final font warning", tex, occurrences=2),
            Diagnostic("Scores", "omitted-score", "Some scores omitted", scores, affected_count=4),
            Diagnostic("Scores", "other", "Another score issue", scores),
        )
        for verbose in (False, True):
            with self.subTest(verbose=verbose), self.capture() as (stdout, stderr):
                pipeline._report_success(self.ui, replace(self.cfg, verbose=verbose), self.job, diagnostics,
                                         elapsed_seconds=12.34)
            text = stdout.getvalue() + stderr.getvalue()
            self.assertIn("4 warnings", text)
            self.assertIn("Compilation successful in 12,34 s with 4 warnings!", text)
            self.assertLess(text.index("WARNING"), text.index("SUCCESS"))
            self.assertLess(text.index("Some scores omitted"), text.index("SUCCESS"))
            self.assertLess(text.index("SEE"), text.index("SUCCESS"))
            self.assertLess(text.index("compile/final.log"), text.index("SUCCESS"))
            self.assertEqual(text.count("compile/scores.log"), 1)
            self.assertLess(text.index("SUCCESS"), text.index(f"result/{self.basename}.pdf"))
            self.assertNotIn("Compilation successful in 12,34 s!", text)
            self.assertEqual(self.ui.run_diagnostics, [])

    def test_clean_success_has_no_warning_qualifier(self):
        with self.capture() as (stdout, stderr):
            pipeline._report_success(self.ui, self.cfg, self.job, (), elapsed_seconds=12.34)
        text = stdout.getvalue() + stderr.getvalue()
        self.assertIn("Compilation successful in 12,34 s!", text)
        self.assertNotIn("WARNING", text)
        self.assertNotIn("0 warnings", text)

    def test_spacing_advisories_are_visible_but_not_counted_as_warnings(self):
        self.log("01_lualatex-pass1.log", "Underfull \\hbox (badness 1111) at line 1\n")
        tex = self.log("final.log", "Underfull \\hbox (badness 10000) at line 9\n" * 2
                       + "Underfull \\vbox (badness 2229) detected at line 10\n")
        for verbose in (False, True):
            with self.subTest(verbose=verbose):
                cfg = replace(self.cfg, verbose=verbose)
                worker = pipeline._JobUI(self.ui, self.job)
                self.assertEqual(pipeline.analyze_warnings(worker, cfg, self.job, None, tex), 0)
                self.assertEqual(len(worker.diagnostics), 2)
                self.assertEqual(pipeline._advisory_count(worker.diagnostics), 3)
                self.assertTrue(all(record.log_path == tex for record in worker.diagnostics))
                pipeline.write_diagnostic_report(cfg, self.job, worker.diagnostics, "success")
                with self.capture() as (stdout, stderr):
                    pipeline._report_success(self.ui, cfg, self.job, worker.diagnostics, elapsed_seconds=12.34)
                text = stdout.getvalue() + stderr.getvalue()
                self.assertIn("3 spacing advisories (not counted as warnings)", text)
                self.assertIn("Compilation successful in 12,34 s!", text)
                self.assertNotIn("WARNING", text)
                self.assertNotIn("0 warnings", text)
                self.assertEqual(text.count("compile/final.log"), 1)
                self.assertLess(text.index("3 spacing advisories"), text.index("SUCCESS"))
                self.assertEqual("Underfull \\hbox" in text, verbose)
                self.assertEqual("(2 occurrences)" in text, verbose)
                self.assertEqual(self.ui.run_diagnostics, [])
                self.assertEqual(self.report()["warnings"], [])
                self.assertEqual(sum(item["occurrences"] for item in self.report()["advisories"]), 3)

    def test_layout_summary_includes_overfull_subset_without_changing_totals(self):
        tex = self.log("final.log", (
            "Overfull \\hbox (2.0pt too wide) at line 4\n" * 2
            + "Overfull \\vbox (3.0pt too high) at line 8\n"
            + "Package geometry Warning: Unexpected layout setting.\n\n"
            + "LaTeX Font Warning: An unavailable shape.\n\n"
            + "Underfull \\hbox (badness 10000) at line 9\n"
        ))
        for verbose in (False, True):
            with self.subTest(verbose=verbose):
                worker = pipeline._JobUI(self.ui, self.job)
                cfg = replace(self.cfg, verbose=verbose)
                self.assertEqual(pipeline.analyze_warnings(worker, cfg, self.job, None, tex), 5)
                with self.capture() as (stdout, stderr):
                    pipeline._report_success(self.ui, cfg, self.job, worker.diagnostics, elapsed_seconds=12.34)
                text = stdout.getvalue() + stderr.getvalue()
                self.assertIn("Compilation successful in 12,34 s with 5 warnings!", text)
                self.assertIn("compile/final.log", text)
                self.assertIn("1 spacing advisory (not counted as warnings)", text)
                if verbose:
                    self.assertIn("Overfull \\hbox", text)
                    self.assertIn("Overfull \\vbox", text)
                    self.assertIn("Underfull \\hbox", text)
                else:
                    self.assertIn("TeX: 4 layout (3 overfull)", text)
                    self.assertIn("TeX: 1 fonts", text)
                    self.assertNotIn("Underfull \\hbox", text)

    def test_layout_overfull_subset_is_source_local_and_zero_is_omitted(self):
        diagnostics = (
            Diagnostic("TeX", "layout", "Overfull \\hbox (2pt too wide)", occurrences=2),
            Diagnostic("LilyPond", "layout", "warning: Unexpected page break"),
        )
        with self.capture() as (stdout, stderr):
            pipeline._report_success(self.ui, self.cfg, self.job, diagnostics, elapsed_seconds=12.34)
        text = stdout.getvalue() + stderr.getvalue()
        self.assertIn("TeX: 2 layout (2 overfull)", text)
        self.assertIn("LilyPond: 1 layout", text)
        self.assertNotIn("LilyPond: 1 layout (", text)
        self.assertNotIn("0 overfull", text)

    def test_convergence_does_not_echo_earlier_warning_even_when_verbose(self):
        for verbose in (False, True):
            with self.subTest(verbose=verbose):
                cfg = replace(self.cfg, verbose=verbose)
                initial = self.log("03_lualatex-pass3.log", (
                    "LaTeX Warning: Label(s) may have changed. Rerun to get cross-references right.\n"
                ))
                worker = pipeline._JobUI(self.ui, self.job)

                def typeset(_args, **kwargs):
                    kwargs["stdout_path"].write_text("Settled final pass.\n", encoding="utf-8")

                with self.capture() as (stdout, stderr), patch.object(pipeline, "run_cmd", side_effect=typeset):
                    latest, step = pipeline.step_lualatex_convergence(
                        worker, cfg, self.job, self.basename, {}, initial, 4,
                    )
                    count = pipeline.analyze_warnings(worker, cfg, self.job, None, latest)
                    pipeline._report_success(self.ui, cfg, self.job, tuple(worker.diagnostics), elapsed_seconds=12.34)
                text = stdout.getvalue() + stderr.getvalue()
                self.assertEqual(step, 5)
                self.assertEqual(worker.last_tex_log, latest)
                self.assertEqual(count, 0)
                self.assertIn("Rerunning LuaLaTeX pass 4", text)
                self.assertNotIn("LaTeX Warning", text)
                self.assertNotIn("Label(s) may have changed", text)
                self.assertIn("Compilation successful in 12,34 s!", text)

    def test_tex_log_is_tracked_before_subprocess_failure(self):
        worker = pipeline._JobUI(self.ui, self.job)
        expected = self.compile_dir / "04_lualatex-pass3.log"

        def failing_command(_args, **kwargs):
            self.assertEqual(worker.last_tex_log, expected)
            self.assertEqual(kwargs["stdout_path"], expected)
            expected.write_text("LaTeX Warning: Final failure warning.\n", encoding="utf-8")
            raise RuntimeError("synthetic subprocess failure")

        with self.capture(), patch.object(pipeline, "run_cmd", side_effect=failing_command):
            with self.assertRaises(pipeline.CompileError) as caught:
                pipeline.step_lualatex_pass(worker, self.cfg, self.job, self.basename, {}, 4, 3, False)
        self.assertEqual(caught.exception.log_path, expected)
        self.assertEqual(worker.last_tex_log, expected)

    def test_success_wrapper_keeps_diagnostics_after_compile_directory_cleanup(self):
        latest = self.log("final.log", "LaTeX Font Warning: Font shape `example' undefined.\n" * 2
                          + "Underfull \\hbox (badness 10000) at line 9\n" * 2)

        artifact = Artifact(ArtifactKind.PDF, f"{self.basename}.pdf")

        def compile_synthetic(worker, _assets, cfg, job, staged):
            worker.warning_line("Supplemental score omitted", source="Scores",
                                category="omitted-score", affected_count=2)
            worker.last_tex_log = latest
            count = pipeline.analyze_warnings(worker, cfg, job, None, latest)
            worker.analyzed = True
            staged.append(artifact)
            self.assertEqual(self.inventory.read().artifacts, ())
            return pipeline.CompilationResult(count, 17)

        with self.capture() as (stdout, stderr), patch.object(pipeline, "_compile_one_job", side_effect=compile_synthetic):
            result = pipeline.compile_one_job(self.ui, object(), self.cfg, self.job, self.inventory)
        self.assertEqual((result.warning_count, result.next_step), (3, 17))
        self.assertEqual(len(result.diagnostics), 3)
        self.assertRegex(stdout.getvalue() + stderr.getvalue(),
                         r"Compilation successful in [0-9]+,[0-9]{2} s with 3 warnings!")
        self.assertEqual(self.inventory.read().artifacts, (artifact,))
        shutil.rmtree(self.compile_dir)
        report = self.report()
        self.assertEqual(report["status"], "success")
        self.assertEqual(report["variant"], "default")
        self.assertEqual(report["edition"], "standard")
        self.assertEqual(sum(item["occurrences"] for item in report["warnings"]), 3)
        self.assertEqual(report["warnings"][0]["affected_count"], 2)
        self.assertEqual(report["warnings"][1]["log"], str(latest))
        self.assertIn("Font shape", report["warnings"][1]["message"])
        self.assertEqual(result.diagnostics[1].occurrences, 2)
        self.assertEqual(result.diagnostics[2].severity, "advisory")
        self.assertEqual(report["advisories"][0]["occurrences"], 2)
        self.assertEqual(report["advisories"][0]["log"], str(latest))

    def test_failed_job_retains_spacing_advisories_without_warning_inflation(self):
        header = "Underfull \\hbox (badness 10000) in paragraph at lines 123456789--123456790\n"
        log = self.log("error.log", header * 2
                       + "./content/song.tex:7: Undefined control sequence.\nl.7 \\unknown\n")

        def compile_failure(worker, *_args):
            worker.last_tex_log = log
            raise pipeline.CompileError("Synthetic failure", log)

        with self.capture(), patch.object(pipeline, "_compile_one_job", side_effect=compile_failure):
            with self.assertRaises(pipeline.CompileError) as caught:
                pipeline.compile_one_job(self.ui, object(), self.cfg, self.job, self.inventory)
        failure = pipeline.JobFailure(self.job, "Synthetic failure", caught.exception.diagnostics, log)
        self.assertEqual(failure.warning_count, 0)
        self.assertEqual(pipeline._advisory_count(failure.diagnostics), 2)
        report = self.report()
        self.assertEqual(report["warnings"], [])
        self.assertEqual(report["advisories"][0]["occurrences"], 2)
        self.assertEqual(report["error"]["line"], 7)
        with self.capture() as (stdout, stderr):
            pipeline._report_failure(self.ui, self.cfg, failure, {})
        output = stdout.getvalue() + stderr.getvalue()
        self.assertIn("2 spacing advisories", output)
        self.assertIn("content/song.tex:7", output)
        self.assertNotIn("WARNING", output)
        self.assertNotIn("Underfull", output)

    def test_failure_retains_final_and_tracked_diagnostics_but_discards_inventory(self):
        early = self.log("01_lualatex-pass1.log", "LaTeX Warning: EARLY reference undefined.\n")
        latest = self.log("04_lualatex-pass3.log", "LaTeX Warning: Final failure warning.\n")
        lily = self.log("lilypond.log", "warning: barcheck failed\n")
        failure = pipeline.CompileError("Synthetic compilation failure", latest)
        self.inventory.commit_job([Artifact(ArtifactKind.PDF, "earlier-success.pdf")])
        committed = self.inventory.path.read_bytes()

        def compile_failure(worker, _assets, _cfg, job, staged):
            worker.warning_line("Score omitted before failure", source="Scores", category="omitted-score",
                                affected_count=5)
            worker.last_tex_log = latest
            worker.tool_logs[lily] = "LilyPond"
            staged.append(Artifact(ArtifactKind.PDF, "provisional.pdf"))
            self.assertEqual(self.inventory.path.read_bytes(), committed)
            raise failure

        with self.capture() as (stdout, stderr), patch.object(pipeline, "_compile_one_job", side_effect=compile_failure):
            with self.assertRaises(pipeline.CompileError) as caught:
                pipeline.compile_one_job(self.ui, object(), self.cfg, self.job, self.inventory)
        self.assertIs(caught.exception, failure)
        self.assertEqual(sum(item.occurrences for item in failure.diagnostics), 3)
        self.assertTrue(all(item.log_path != early for item in failure.diagnostics))
        self.assertEqual(failure.diagnostics[0].affected_count, 5)
        self.assertEqual(self.inventory.path.read_bytes(), committed)
        self.assertNotIn("SUCCESS", stdout.getvalue() + stderr.getvalue())
        shutil.rmtree(self.compile_dir)
        report = self.report()
        self.assertEqual(report["status"], "failed")
        self.assertEqual(len(report["warnings"]), 3)
        self.assertTrue(any("Final failure warning" in item["message"] for item in report["warnings"]))

    def test_failure_with_unreadable_log_still_has_durable_reporting_diagnostic(self):
        missing = self.compile_dir / "missing.log"

        def compile_failure(worker, *_args):
            worker.last_tex_log = missing
            raise pipeline.CompileError("Failed before log could be opened", missing)

        with self.capture(), patch.object(pipeline, "_compile_one_job", side_effect=compile_failure):
            with self.assertRaises(pipeline.CompileError) as caught:
                pipeline.compile_one_job(self.ui, object(), self.cfg, self.job, self.inventory)
        self.assertEqual(len(caught.exception.diagnostics), 1)
        self.assertEqual(caught.exception.diagnostics[0].category, "unreadable-log")
        self.assertEqual(self.report()["warnings"][0]["log"], str(missing))

    def test_repeated_concrete_source_error_is_compacted_but_each_job_remains_visible(self):
        text = "FULL ERROR CONTEXT\nbook_A5.tex:12: Undefined control sequence.\n"
        first_log = self.log("first-failure.log", text)
        second_log = self.log("second-failure.log", text)
        other_job = replace(self.job, variant="charango")
        failures = (
            pipeline.JobFailure(self.job, "Compiler failed", log_path=first_log),
            pipeline.JobFailure(other_job, "Compiler failed", log_path=second_log),
        )
        for verbose in (False, True):
            with self.subTest(verbose=verbose), self.capture() as (stdout, stderr):
                seen = {}
                for failure in failures:
                    pipeline._report_failure(self.ui, replace(self.cfg, verbose=verbose, max_log_lines=8), failure, seen)
            output = stdout.getvalue() + stderr.getvalue()
            self.assertEqual(output.count("FAIL"), 2)
            self.assertEqual(output.count("SEE"), 4)
            self.assertIn("compile/first-failure.log", output)
            self.assertIn("compile/second-failure.log", output)
            self.assertEqual(output.count("FULL ERROR CONTEXT"), 2 if verbose else 1)
            self.assertEqual("Same source error as" in output, not verbose)

    def test_generic_same_named_failures_are_not_treated_as_same_source_error(self):
        log = self.log("generic-failure.log", "GENERIC ERROR CONTEXT\nTool failed without source location.\n")
        failures = (
            pipeline.JobFailure(self.job, "Compiler failed", log_path=log),
            pipeline.JobFailure(replace(self.job, variant="charango"), "Compiler failed", log_path=log),
        )
        with self.capture() as (stdout, stderr):
            seen = {}
            for failure in failures:
                pipeline._report_failure(self.ui, replace(self.cfg, verbose=False, max_log_lines=8), failure, seen)
        output = stdout.getvalue() + stderr.getvalue()
        self.assertEqual(output.count("GENERIC ERROR CONTEXT"), 2)
        self.assertNotIn("Same source error as", output)

    def test_output_blocks_are_reentrant_and_not_interleaved(self):
        started, finished = threading.Event(), threading.Event()
        errors = []

        def other_block():
            started.set()
            try:
                with self.ui.output_block():
                    self.ui.info_line("second-block")
            except Exception as error:
                errors.append(error)
            finally:
                finished.set()

        thread = threading.Thread(target=other_block, daemon=True)
        with self.capture() as (stdout, stderr):
            with self.ui.output_block():
                self.ui.info_line("first-block-start")
                with self.ui.output_block():
                    self.ui.info_line("first-block-nested")
                thread.start()
                self.assertTrue(started.wait(timeout=5))
                self.assertFalse(finished.is_set())
                self.ui.info_line("first-block-end")
            thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        text = stdout.getvalue() + stderr.getvalue()
        self.assertLess(text.index("first-block-start"), text.index("first-block-nested"))
        self.assertLess(text.index("first-block-nested"), text.index("first-block-end"))
        self.assertLess(text.index("first-block-end"), text.index("second-block"))

    def _render_with_competing_exec(self, render, pause_prefix):
        ready, release = threading.Event(), threading.Event()
        attempted, finished = threading.Event(), threading.Event()
        errors = []
        print_line = self.ui._print_line

        def pause_line(text, **kwargs):
            print_line(text, **kwargs)
            if text.startswith(pause_prefix):
                ready.set()
                if not release.wait(timeout=5):
                    raise AssertionError("Timed out waiting to finish output block")

        def reporting_worker():
            try:
                render(finished)
            except Exception as error:
                errors.append(error)

        def other_worker():
            try:
                attempted.set()
                self.ui.exec_line("COMPETING EXEC")
            except Exception as error:
                errors.append(error)
            finally:
                finished.set()

        reporting = threading.Thread(target=reporting_worker, daemon=True)
        other = threading.Thread(target=other_worker, daemon=True)
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output), \
                patch.object(self.ui, "_print_line", side_effect=pause_line):
            reporting.start()
            try:
                self.assertTrue(ready.wait(timeout=5))
                other.start()
                self.assertTrue(attempted.wait(timeout=5))
                self.assertFalse(finished.wait(timeout=0.1), "exec_line split an output block")
            finally:
                release.set()
                reporting.join(timeout=5)
                if other.ident is not None:
                    other.join(timeout=5)
        self.assertFalse(reporting.is_alive())
        self.assertFalse(other.is_alive())
        self.assertEqual(errors, [])
        return output.getvalue()

    def test_start_and_verbose_settings_are_atomic_without_locking_preparation(self):
        def render(other_finished):
            def prepare(**kwargs):
                self.assertTrue(other_finished.wait(timeout=5), "Preparation holds the output lock")
                raise RuntimeError("stop after preparation")

            with patch.object(pipeline, "prepare_compile_dir", side_effect=prepare), \
                    patch.object(pipeline, "which", return_value=None):
                with self.assertRaisesRegex(pipeline.CompileError, "stop after preparation"):
                    pipeline.compile_one_job(self.ui, object(), replace(self.cfg, verbose=True), self.job,
                                             self.inventory)

        text = self._render_with_competing_exec(render, self.ui.PRETXT_START)
        self.assertEqual(text.count(self.ui.PRETXT_START), 1)
        self.assertIn(self.ui.PRETXT_DEBUG + "Source:", text)
        self.assertNotIn(self.ui.PRETXT_DEBUG + self.ui.fmt_doc(self.job), text)
        self.assertLess(text.index("START"), text.index("Source:"))
        self.assertLess(text.index("Source:"), text.index("Outputs:"))
        self.assertLess(text.index("layers=False"), text.index("COMPETING EXEC"))

    def test_failure_message_path_and_full_log_tail_are_atomic(self):
        log = self.log("atomic-failure.log", "FIRST TAIL LINE\nLAST TAIL LINE\n")
        failure = pipeline.JobFailure(self.job, "Failed atomically", log_path=log)

        def render(_other_finished):
            pipeline._report_failure(self.ui, replace(self.cfg, max_log_lines=2), failure, {})

        text = self._render_with_competing_exec(render, self.ui.PRETXT_FAIL)
        self.assertLess(text.index("Failed atomically"), text.index("compile/atomic-failure.log"))
        self.assertLess(text.index("compile/atomic-failure.log"), text.index("FIRST TAIL LINE"))
        self.assertLess(text.index("FIRST TAIL LINE"), text.index("LAST TAIL LINE"))
        self.assertLess(text.index("LAST TAIL LINE"), text.index("COMPETING EXEC"))

    def test_completion_failure_and_summary_links_are_relative_on_host_and_in_container(self):
        for in_container in (False, True):
            for multikey in (False, True):
                with self.subTest(in_container=in_container, multikey=multikey):
                    root = self.root / "container" if in_container else self.root
                    compile_dir = root / "temp" / "book" / "default"
                    compile_dir.mkdir(parents=True, exist_ok=True)
                    log = compile_dir / "final.log"
                    log.write_text("Error detail\n", encoding="utf-8")
                    paths = SimpleNamespace(project_root=root, host_project_root=self.root,
                                            result_dir=root / "result")
                    cfg = replace(self.cfg, use_container=in_container, runtime=SimpleNamespace(
                        project_paths=paths, in_container=in_container,
                    ))
                    job = replace(self.job, doc_tex_abs=root / self.doc.name,
                                  compile_dir=compile_dir, multikey=multikey)
                    diagnostic = Diagnostic("TeX", "other", "Example warning", log)
                    report = pipeline.write_diagnostic_report(cfg, job, (diagnostic,), "success")
                    with self.capture() as (stdout, stderr):
                        pipeline._report_success(self.ui, cfg, job, (diagnostic,),
                                                 elapsed_seconds=12.34, multikey=multikey)
                        pipeline._report_failure(self.ui, cfg, pipeline.JobFailure(
                            job, "Example failure", log_path=log,
                        ), {})
                        cli.print_run_summary(self.ui, cfg, pipeline.ParallelRunResult(
                            successes=[pipeline.JobSuccess(job, 1)], failures=[], total_warnings=1,
                        ), 1, elapsed_seconds=65.2)
                    text = stdout.getvalue() + stderr.getvalue()
                    basename = build_job_basename(job)
                    output = f"result/multikey/{basename}_RANGES.json" if multikey else f"result/{basename}.pdf"
                    self.assertIn(output, text)
                    self.assertIn("temp/book/default/final.log", text)
                    self.assertIn(str(report.relative_to(root)), text)
                    self.assertIn("result/diagnostics", text)
                    self.assertNotIn(str(root) + "/", text)

    def test_host_path_mapping_leaves_external_paths_unchanged(self):
        cfg = replace(self.cfg, runtime=SimpleNamespace(project_paths=SimpleNamespace(
            project_root=Path("/songbook-data"), host_project_root=self.root,
        )))
        external = Path("/songbook-data-other/external.tex")
        self.assertEqual(pipeline._host_path(external, cfg), external)

    def test_diagnostic_json_uses_explicit_suffix_and_host_paths(self):
        for in_container in (False, True):
            with self.subTest(in_container=in_container):
                root = Path("/songbook-data") if in_container else self.root
                cfg = replace(self.cfg, runtime=SimpleNamespace(
                    project_paths=SimpleNamespace(project_root=root, host_project_root=self.root,
                                                  result_dir=self.result_dir),
                    in_container=in_container,
                ))
                job = replace(self.job, doc_tex_abs=root / self.doc.name,
                              compile_dir=root / "temp/book/default")
                log = job.compile_dir / "final.log"
                diagnostics = (
                    Diagnostic("TeX", "other", f"Warning involving {root / 'content/song.tex'}", log),
                    Diagnostic("Compiler", "other", "No log available"),
                )
                report = pipeline.write_diagnostic_report(cfg, job, diagnostics, "success")
                self.assertEqual(report.name, f"{self.basename}_DIAGNOSTICS.json")
                data = json.loads(report.read_text(encoding="utf-8"))
                self.assertEqual(data["book"], str(self.doc))
                self.assertEqual(data["warnings"][0]["log"], str(self.root / "temp/book/default/final.log"))
                self.assertIn(str(self.root / "content/song.tex"), data["warnings"][0]["message"])
                self.assertIsNone(data["warnings"][1]["log"])
                self.assertNotIn("/songbook-data/", json.dumps(data))

    def test_tex_file_line_location_is_visible_without_tail_and_retained_in_json(self):
        for in_container in (False, True):
            with self.subTest(in_container=in_container):
                root = self.root / "container" if in_container else self.root
                compile_dir = root / "temp/book/default"
                compile_dir.mkdir(parents=True, exist_ok=True)
                log = compile_dir / "final.log"
                log.write_text(
                    "./content/song with spaces.tex:42: Undefined control sequence.\n"
                    "l.42 \\unknowncommand\n"
                    "TAIL THAT SHOULD NOT DISPLAY\n", encoding="utf-8",
                )
                cfg = replace(self.cfg, max_log_lines=0, runtime=SimpleNamespace(
                    project_paths=SimpleNamespace(project_root=root, host_project_root=self.root,
                                                  result_dir=root / "result"),
                    in_container=in_container,
                ))
                job = replace(self.job, doc_tex_abs=root / self.doc.name, compile_dir=compile_dir)
                error = pipeline.CompileError(f"Compilation failed in {compile_dir}", log)
                report = pipeline.write_diagnostic_report(cfg, job, (), "failed", error=error)
                data = json.loads(report.read_text(encoding="utf-8"))
                source = self.root / "temp/book/default/content/song with spaces.tex"
                self.assertEqual(data["error"]["file"], str(source))
                self.assertEqual(data["error"]["line"], 42)
                self.assertEqual(data["error"]["detail"], "Undefined control sequence.")
                self.assertEqual(data["error"]["log"], str(self.root / "temp/book/default/final.log"))
                self.assertIn(str(self.root / "temp/book/default"), data["error"]["message"])
                with self.capture() as (stdout, stderr):
                    pipeline._report_failure(self.ui, cfg, pipeline.JobFailure(
                        job, "Compilation failed", log_path=log,
                    ), {})
                text = stdout.getvalue() + stderr.getvalue()
                self.assertIn("temp/book/default/content/song with spaces.tex:42", text)
                self.assertIn("Undefined control sequence.", text)
                self.assertNotIn("TAIL THAT SHOULD NOT DISPLAY", text)

    def test_plain_tex_line_number_is_not_misrepresented_as_a_source_location(self):
        log = self.log("plain-error.log", "! Undefined control sequence.\nl.99 \\unknowncommand\n")
        error = pipeline.CompileError("Compilation failed", log)
        report = pipeline.write_diagnostic_report(self.cfg, self.job, (), "failed", error=error)
        data = json.loads(report.read_text(encoding="utf-8"))
        self.assertNotIn("file", data["error"])
        self.assertNotIn("line", data["error"])
        self.assertIsNone(pipeline._tex_error_location(log.read_text(), self.job))

    def test_failure_wrapper_retains_tex_error_location(self):
        log = self.log("error.log", "./input.tex:7: Undefined control sequence.\n")
        with self.capture(), patch.object(pipeline, "_compile_one_job", side_effect=pipeline.CompileError(
            "Compilation failed", log,
        )):
            with self.assertRaises(pipeline.CompileError):
                pipeline.compile_one_job(self.ui, object(), self.cfg, self.job, self.inventory)
        data = self.report()
        self.assertEqual(data["error"]["file"], str(self.compile_dir / "input.tex"))
        self.assertEqual(data["error"]["line"], 7)

    @unittest.skipUnless(shutil.which("lualatex"), "LuaLaTeX not installed")
    def test_lualatex_reports_the_included_files_local_line(self):
        content = self.compile_dir / "content"
        content.mkdir()
        included = content / "included.tex"
        included.write_text("% first line\n% second line\n\\ulsbsUndefinedTestCommand\n", encoding="utf-8")
        (self.compile_dir / "location.tex").write_text(
            "\\documentclass{article}\n\\begin{document}\n"
            "\\input{content/included.tex}\n\\end{document}\n", encoding="utf-8",
        )
        cache = self.root / "texmf-cache"
        cache.mkdir()
        env = dict(os.environ, TEXMFVAR=str(cache), TEXMFCACHE=str(cache))
        with self.capture(), self.assertRaises(pipeline.CompileError) as caught:
            pipeline.step_lualatex_pass(
                self.ui, self.cfg, self.job, "location", env, 1, 1, draftmode=False,
            )
        report = pipeline.write_diagnostic_report(
            self.cfg, self.job, (), "failed", error=caught.exception,
        )
        detail = json.loads(report.read_text(encoding="utf-8"))["error"]
        self.assertIn("file", detail, caught.exception.log_path.read_text(encoding="utf-8"))
        self.assertEqual(detail["file"], str(included), caught.exception.log_path.read_text(encoding="utf-8"))
        self.assertEqual(detail["line"], 3)
        self.assertIn("Undefined control sequence", detail["detail"])

    def test_ordinary_exec_line_cannot_split_warning_success_output_block(self):
        warning_ready = threading.Event()
        exec_attempted, exec_finished = threading.Event(), threading.Event()
        release_report = threading.Event()
        errors = []
        log = self.log("atomic-warning.log", "warning details\n")
        diagnostics = (Diagnostic("Scores", "other", "ATOMIC WARNING DETAIL", log),)
        report_warnings = pipeline._report_warnings

        def pause_after_warnings(*args, **kwargs):
            report_warnings(*args, **kwargs)
            # _report_success still owns output_block here, after WARNING/SEE
            # but before SUCCESS and the final artifact path.
            warning_ready.set()
            if not release_report.wait(timeout=5):
                raise AssertionError("Timed out waiting to finish warning-success block")

        def reporting_worker():
            try:
                pipeline._report_success(self.ui, self.cfg, self.job, diagnostics, elapsed_seconds=12.34)
            except Exception as error:
                errors.append(error)

        def ordinary_worker():
            try:
                exec_attempted.set()
                self.ui.exec_line("COMPETING ORDINARY EXEC")
            except Exception as error:
                errors.append(error)
            finally:
                exec_finished.set()

        reporting = threading.Thread(target=reporting_worker, daemon=True)
        ordinary = threading.Thread(target=ordinary_worker, daemon=True)
        with self.capture() as (stdout, stderr), patch.object(
            pipeline, "_report_warnings", side_effect=pause_after_warnings,
        ):
            reporting.start()
            try:
                self.assertTrue(warning_ready.wait(timeout=5))
                ordinary.start()
                self.assertTrue(exec_attempted.wait(timeout=5))
                self.assertFalse(exec_finished.wait(timeout=0.1),
                                 "Ordinary exec_line escaped a held output_block")
            finally:
                release_report.set()
                reporting.join(timeout=5)
                if ordinary.ident is not None:
                    ordinary.join(timeout=5)
        self.assertFalse(reporting.is_alive())
        self.assertFalse(ordinary.is_alive())
        self.assertEqual(errors, [])
        text = stdout.getvalue() + stderr.getvalue()
        self.assertLess(text.index("WARNING"), text.index("SEE"))
        self.assertLess(text.index("SEE"), text.index("SUCCESS"))
        self.assertLess(text.index("SUCCESS"), text.index(f"result/{self.basename}.pdf"))
        self.assertLess(text.index(f"result/{self.basename}.pdf"), text.index("COMPETING ORDINARY EXEC"))

    def test_two_concurrent_success_reports_keep_each_job_block_contiguous(self):
        first_ready, release_first = threading.Event(), threading.Event()
        second_attempted, second_finished = threading.Event(), threading.Event()
        errors = []
        other = replace(self.job, variant="charango")
        first_log = self.log("first-atomic.log", "first details\n")
        second_log = self.log("second-atomic.log", "second details\n")
        first_diagnostics = (Diagnostic("Scores", "other", "FIRST JOB DETAIL", first_log),)
        second_diagnostics = (Diagnostic("Scores", "other", "SECOND JOB DETAIL", second_log),)
        report_warnings = pipeline._report_warnings

        def pause_first_report(ui, cfg, job, diagnostics, **kwargs):
            report_warnings(ui, cfg, job, diagnostics, **kwargs)
            if job == self.job:
                first_ready.set()
                if not release_first.wait(timeout=5):
                    raise AssertionError("Timed out waiting to finish first report")

        def report_worker(job, diagnostics):
            try:
                if job == other:
                    second_attempted.set()
                pipeline._report_success(self.ui, self.cfg, job, diagnostics, elapsed_seconds=12.34)
            except Exception as error:
                errors.append(error)
            finally:
                if job == other:
                    second_finished.set()

        first = threading.Thread(target=report_worker, args=(self.job, first_diagnostics), daemon=True)
        second = threading.Thread(target=report_worker, args=(other, second_diagnostics), daemon=True)
        with self.capture() as (stdout, stderr), patch.object(
            pipeline, "_report_warnings", side_effect=pause_first_report,
        ):
            first.start()
            try:
                self.assertTrue(first_ready.wait(timeout=5))
                second.start()
                self.assertTrue(second_attempted.wait(timeout=5))
                self.assertFalse(second_finished.wait(timeout=0.1),
                                 "Second success report escaped the first output_block")
            finally:
                release_first.set()
                first.join(timeout=5)
                if second.ident is not None:
                    second.join(timeout=5)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(errors, [])
        text = stdout.getvalue() + stderr.getvalue()
        first_path = f"result/{self.basename}.pdf"
        second_path = f"result/{build_job_basename(other)}.pdf"
        self.assertEqual(text.count("WARNING"), 2)
        self.assertEqual(text.count("SUCCESS"), 2)
        self.assertEqual(text.count("SEE"), 2)
        self.assertLess(text.index("FIRST JOB DETAIL"), text.index("compile/first-atomic.log"))
        self.assertLess(text.index("compile/first-atomic.log"), text.index("SUCCESS"))
        self.assertLess(text.index("SUCCESS"), text.index(first_path))
        self.assertLess(text.index(first_path), text.rindex("WARNING"))
        self.assertLess(text.rindex("WARNING"), text.index("SECOND JOB DETAIL"))
        self.assertLess(text.index("SECOND JOB DETAIL"), text.index("compile/second-atomic.log"))
        self.assertLess(text.index("compile/second-atomic.log"), text.rindex("SUCCESS"))
        self.assertLess(text.rindex("SUCCESS"), text.index(second_path))


if __name__ == "__main__":
    unittest.main()
