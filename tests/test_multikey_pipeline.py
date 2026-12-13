# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Exercise the compilation/publication boundary and pair-ready orchestration.

Mock expensive subprocess and PDF operations while retaining real step/scheduler
logic. Event-driven tests control completion order without timing sleeps; the
separate TeX/LilyPond suites qualify actual PDF output. Conventional-build tests
at the end also check the generated source-disabled fallback using real TeX.
"""

from __future__ import annotations

import shutil
import json
import signal
import tempfile
import threading
import unittest
from dataclasses import FrozenInstanceError, replace
from contextlib import contextmanager
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ulsbs import multikey_publish, multikey_ranges, pipeline, variants
from ulsbs.config import Config
from ulsbs.constants import RESULT_MULTIKEY_SUBDIRNAME
from ulsbs.deploy import deploy_results
from ulsbs.diagnostics import Diagnostic, JobDiagnostics, ToolLog, advisory_count
from ulsbs.engine_assets import EngineAssets
from ulsbs.jobs import Job, build_job_basename
from ulsbs.lilypond_scores import ScoreBatch
from ulsbs.lock import JobLock
from ulsbs.multikey_publish import PublishedPackage
from ulsbs.resultlist import Artifact, ArtifactKind, CompanionReceipt, OrdinaryReceipt, RunInventory, file_sha256


class MultikeyPipelineTests(unittest.TestCase):
    """Keep parallel compilation distinct from final MULTIKEY job success."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.doc = self.root / "book_A5.tex"
        self.doc.write_text(
            "\\documentclass[variants={default,lyric,charango,bassclef}]{ulsbs-songbook}\n",
            encoding="utf-8",
        )
        self.result = self.root / "result"
        self.result.mkdir()
        self.inventory = self.new_inventory("pipeline-test")
        self.deploy = self.root / "deploy"
        self.deploy.mkdir()
        self.paths = SimpleNamespace(project_root=self.root, host_project_root=self.root, result_dir=self.result)
        self.cfg = replace(
            Config(),
            multikey_books=True,
            runtime=SimpleNamespace(project_paths=self.paths, in_container=False),
            deploy_dir=self.deploy,
            midifiles_allow_for_optional_variants=True,
            audiofiles_allow_for_optional_variants=True,
        )
        self.ui = Mock()
        self.ui.fmt_doc.side_effect = lambda job: f"[{job.doc_stem}:{job.variant}:{job.multikey}]"
        self.ui.colorize.side_effect = lambda text, color: text

    def job(self, variant="default", multikey=False) -> Job:
        """Create or reuse a variant/edition's isolated synthetic compile directory."""
        directory = self.root / (variant + ("-multikey" if multikey else ""))
        directory.mkdir(exist_ok=True)
        return Job(self.doc, self.doc.stem, variant, directory, multikey=multikey, is_songbook=True)

    def new_inventory(self, run_id):
        inventory = RunInventory(self.result, run_id)
        inventory.write_header()
        return inventory

    @contextmanager
    def packaging(self):
        """Keep pipeline publication logic real while replacing PDF-heavy helpers."""
        def stage_index(master, canonical, manifest_path, directory, **kwargs):
            directory.mkdir(exist_ok=True)
            index = directory / (master.stem + "_RANGES.json")
            index.write_text("{}", encoding="utf-8")
            return index

        package, publish = Mock(side_effect=stage_index), Mock()
        with patch.object(multikey_ranges, "stage_ranges_in_subprocess", package), \
                patch.object(multikey_publish, "publish_package", publish), \
                patch.object(multikey_publish, "remove_legacy_outputs"), \
                patch.object(multikey_publish, "remove_package"):
            yield package, publish

    def package_job(self, ui, cfg, job, ordinary_job, payload=None):
        """Exercise the real range step using a synthetic final-pass sidecar."""
        self.write_manifest(job, payload)
        basename = build_job_basename(job)
        return pipeline.step_multikey_ranges(ui, cfg, job, basename, ordinary_job, 5, self.inventory, [], emit=Mock())

    @staticmethod
    def ordinary_records(job, pdf, metadata=None):
        """Describe the exact artifacts that a synthetic ordinary job produced."""
        records = [Artifact(ArtifactKind.PDF, pdf.name)]
        if metadata is not None:
            records.append(Artifact(ArtifactKind.JSON, metadata.name))
        records.append(OrdinaryReceipt(pdf.name, job.variant, file_sha256(pdf),
                                       file_sha256(metadata) if metadata is not None else None))
        return records

    def write_manifest(self, job, payload=None):
        """Write compiler status; schema/content validation is mocked where needed."""
        basename = build_job_basename(job)
        manifest = job.compile_dir / f"{basename}.ulsbs-multikey.json"
        manifest.write_text(json.dumps({
            "has_multikey_info": True,
            "multikey_info": {"songs": []} if payload is None else payload,
        }))

    def test_lilypond_score_opt_in_only_reaches_multikey_non_lyric_jobs(self) -> None:
        for enabled, books, variant, multikey in product(
                (False, True), (False, True), ("default", "lyric", "charango", "bassclef"), (False, True)):
            with self.subTest(enabled=enabled, books=books, variant=variant, multikey=multikey):
                cfg = replace(self.cfg, multikey_lilypond_scores=enabled, multikey_books=books)
                job = self.job(variant, multikey)
                if variant == "lyric" and multikey:
                    with self.assertRaisesRegex(ValueError, "does not support multikey"):
                        pipeline.make_variant_tex(job, cfg)
                    continue
                text = pipeline.make_variant_tex(job, cfg).read_text(encoding="utf-8")
                expected = enabled and books and multikey
                self.assertIn(r"\newcommand{\ulMultikeyLilypondScores}{" + str(expected).lower() + "}", text)
                self.assertEqual(r"\providecommand{\ulScoreSystem}" in text, expected)

    def test_score_preparation_dispatches_by_recipe_without_changing_identity_or_media(self) -> None:
        assets = EngineAssets()
        with assets.ly_dir() as original:
            baseline = {path.name: path.read_bytes() for path in original.iterdir() if path.is_file()}
        for variant, recipe in (("default", "charango"), ("lyric", "charango"),
                                ("charango", "default"), ("charango", "bassclef"),
                                ("bassclef", "charango")):
            for multikey in (False, True):
                if variant == "lyric" and multikey:
                    continue
                with self.subTest(variant=variant, recipe=recipe, multikey=multikey):
                    job = self.job(variant, multikey)
                    pipeline.prepare_compile_dir(self.ui, assets, self.cfg, job)
                    registry = dict(variants.VARIANTS)
                    registry[variant] = replace(registry[variant], score_recipe=recipe)
                    with patch.object(variants, "VARIANTS", registry):
                        output = pipeline.make_variant_tex(job, self.cfg)
                        directory = job.compile_dir / "ulsbs-assets/ly"
                        first = {path.name: path.read_bytes() for path in directory.iterdir()}
                        pipeline.make_variant_tex(job, self.cfg)
                        self.assertEqual(first, {path.name: path.read_bytes() for path in directory.iterdir()})
                    self.assertTrue(output.read_text().endswith(self.doc.read_text()))
                    selector = rf"\def\ulBuildVariant{{{variant}}}"
                    self.assertEqual(selector in output.read_text(), variant != "default")
                    self.assertEqual(b"ul-chosen-tuning = #ul-charango-tuning" in first[
                        "ulsbs-internal-common-head.ly"], recipe == "charango")
                    for name, data in baseline.items():
                        if "_bassclef" in name:
                            plain = name.replace("_bassclef", "")
                            self.assertEqual(first[plain], data if recipe == "bassclef" else baseline[plain])
                    midi = first["ulsbs-internal-score-midi.ly"]
                    self.assertEqual(b"\\midi" in midi, not multikey)
                    # A retained compile starts from freshly copied assets, not
                    # the previous recipe's tuning/tails or MIDI suppression.
                    pipeline.prepare_compile_dir(self.ui, assets, self.cfg, job)
                    self.assertEqual((directory / "ulsbs-internal-common-head.ly").read_bytes(),
                                     baseline["ulsbs-internal-common-head.ly"])
                    self.assertEqual((directory / "ulsbs-include-tail.ly").read_bytes(),
                                     baseline["ulsbs-include-tail.ly"])

    def test_unknown_score_recipe_rejects_without_writing_source_or_mutating_assets(self) -> None:
        job = self.job("charango")
        pipeline.prepare_compile_dir(self.ui, EngineAssets(), self.cfg, job)
        directory = job.compile_dir / "ulsbs-assets/ly"
        before = {path.name: path.read_bytes() for path in directory.iterdir()}
        output = job.compile_dir / (build_job_basename(job) + ".tex")
        registry = dict(variants.VARIANTS)
        registry[job.variant] = replace(registry[job.variant], score_recipe="not-implemented")
        with patch.object(variants, "VARIANTS", registry):
            with self.assertRaisesRegex(ValueError, "Unimplemented score recipe: 'not-implemented'"):
                pipeline.make_variant_tex(job, self.cfg)
            self.assertFalse(output.exists())
            output.write_text("previous generated input")
            with self.assertRaisesRegex(ValueError, "Unimplemented score recipe"):
                pipeline.make_variant_tex(job, self.cfg)
        self.assertEqual(output.read_text(), "previous generated input")
        self.assertEqual(before, {path.name: path.read_bytes() for path in directory.iterdir()})

    def test_multikey_skips_all_ancillary_outputs_even_when_enabled(self) -> None:
        for variant in ("default", "charango", "bassclef"):
            with self.subTest(variant=variant):
                job = self.job(variant, multikey=True)
                basename = build_job_basename(job)
                staged = []
                with patch.object(pipeline, "run_cmd") as command, \
                        patch.object(pipeline, "which") as tool, \
                        patch.object(pipeline, "build_song_database") as database:
                    self.assertEqual(
                        pipeline.step_context_printouts(self.ui, self.cfg, job, basename, {}, 17, staged,
                                                        diagnostics=JobDiagnostics()), 17
                    )
                    self.assertEqual(
                        pipeline.step_coverimage_extraction(self.ui, self.cfg, job, basename, {}, 17, staged,
                                                            diagnostics=JobDiagnostics()), 17
                    )
                    self.assertEqual(
                        pipeline.step_build_song_db(self.ui, self.cfg, job, self.doc, [], 17, emit=Mock()),
                        (None, 17),
                    )
                    self.assertEqual(
                        pipeline.step_midi_audio(self.ui, Mock(), self.cfg, job, self.doc, Mock(), 17, staged,
                                                 diagnostics=JobDiagnostics()),
                        17,
                    )
                    self.assertEqual(
                        pipeline.step_write_song_db_json(self.ui, self.cfg, job, self.doc, Mock(), 17, staged),
                        17,
                    )
                    command.assert_not_called()
                    tool.assert_not_called()
                    database.assert_not_called()
                self.assertEqual(staged, [])
                self.assertEqual(self.inventory.read().artifacts, ())
                self.assertEqual(list(self.result.iterdir()), [self.inventory.path])

    def test_export_policy_honors_global_flags_and_optional_opt_ins(self) -> None:
        for variant in ("default", "lyric", "charango", "bassclef"):
            for multikey, midi, audio, allow_midi, allow_audio in product((False, True), repeat=5):
                if variant == "lyric" and multikey:
                    continue
                with self.subTest(variant=variant, multikey=multikey, flags=(midi, audio, allow_midi, allow_audio)):
                    cfg = replace(
                        self.cfg, midifiles=midi, audiofiles=audio,
                        midifiles_allow_for_optional_variants=allow_midi,
                        audiofiles_allow_for_optional_variants=allow_audio,
                    )
                    expected = (
                        not multikey and midi and (variant == "default" or allow_midi),
                        not multikey and audio and (variant == "default" or allow_audio),
                    )
                    self.assertEqual(pipeline._midi_audio_enabled(cfg, self.job(variant, multikey)), expected)

    def test_job_copy_suppresses_only_unneeded_intermediate_midi(self) -> None:
        assets = EngineAssets()
        cases = ((True, True, False, False), (False, True, True, True),
                 (True, False, True, False), (False, False, True, True))
        for variant in ("default", "lyric", "charango", "bassclef"):
            for multikey in (False, True):
                if variant == "lyric" and multikey:
                    continue
                for midi_export, audio_export, allow_midi, allow_audio in cases:
                    with self.subTest(variant=variant, multikey=multikey,
                                      flags=(midi_export, audio_export, allow_midi, allow_audio)):
                        job = self.job(variant, multikey)
                        cfg = replace(
                            self.cfg, midifiles=midi_export, audiofiles=audio_export,
                            midifiles_allow_for_optional_variants=allow_midi,
                            audiofiles_allow_for_optional_variants=allow_audio,
                        )
                        pipeline.prepare_compile_dir(self.ui, assets, cfg, job)
                        midi = job.compile_dir / "ulsbs-assets/ly/ulsbs-internal-score-midi.ly"
                        text = midi.read_text(encoding="utf-8")
                        needed = not multikey and (
                            variant == "default" or midi_export and allow_midi or audio_export and allow_audio
                        )
                        self.assertEqual("\\midi" in text, needed)
        with assets.ly_dir() as original:
            self.assertIn("\\midi", (original / midi.name).read_text(encoding="utf-8"))

    def test_audio_only_keeps_midi_and_metadata_without_exporting_either(self) -> None:
        job = self.job("charango")
        cfg = replace(
            self.cfg, json=False, midifiles=False, audiofiles=True,
            audiodir_readme_file=self.root / "removed-audio-readme.md",
        )
        pipeline.prepare_compile_dir(self.ui, EngineAssets(), cfg, job)
        processed = job.compile_dir / (build_job_basename(job) + ".tex")
        processed.write_text(self.doc.read_text(), encoding="utf-8")
        midi = job.compile_dir / "music.midi"
        midi.write_bytes(b"MThd-test")
        song = SimpleNamespace(
            id="song", midi_compile_file_relative=Path("music.midi"),
            chapter_slug="", number="1", order_index=1, title_slug="song", title="Song",
            options={}, chapter_title="", set_audio_result_file_relative=Mock(),
            set_midi_result_file_relative=Mock(),
        )
        db = SimpleNamespace(
            songs_without_chapter=[song], chapters=[], total_songs=1, songs_with_id=1,
            book_info=SimpleNamespace(maintitle="Test", subtitle=None, variant="charango"),
        )
        with patch.object(pipeline, "build_song_database", return_value=db) as build:
            diagnostics = JobDiagnostics()
            metadata, step = pipeline.step_build_song_db(self.ui, cfg, job, processed, [], 1,
                                                        emit=diagnostics.records.append)
            self.assertIs(metadata, db)
            build.assert_called_once()

        def encode(args, **kwargs):
            self.assertEqual(Path(args[-1]), midi)
            self.assertTrue(midi.is_file())
            target = Path(args[args.index("--outfile-basename") + 1]).with_suffix(".mp3")
            target.write_bytes(b"audio-test")

        staged = []
        with patch.object(pipeline, "run_cmd", side_effect=encode) as encoder:
            pipeline.step_midi_audio(self.ui, EngineAssets(), cfg, job, processed, db, step, staged,
                                     diagnostics=diagnostics)
            encoder.assert_called_once()
        self.assertEqual(staged, [Artifact(ArtifactKind.AUDIO, processed.stem)])
        self.assertEqual(self.inventory.read().artifacts, ())
        self.assertFalse((self.result / "midi").exists())
        self.assertFalse((self.result / "json").exists())
        self.assertEqual(len(list((self.result / "audio").rglob("*.mp3"))), 1)
        song.set_midi_result_file_relative.assert_not_called()
        song.set_audio_result_file_relative.assert_called_once()
        audio_log = job.compile_dir / f"{step:02d}_encode-audio.log"
        self.assertIn(str(cfg.audiodir_readme_file), audio_log.read_text(encoding="utf-8"))

    def test_compile_publishes_only_ordinary_pdf_and_keeps_master_private(self) -> None:
        inventory = self.new_inventory("multikey-test")
        try:
            expected = []
            variants = ("default", "lyric", "charango", "bassclef")
            cases = [(variant, False) for variant in variants]
            cases += [(variant, True) for variant in variants if variant != "lyric"]
            for variant, multikey in cases:
                with self.subTest(variant=variant, multikey=multikey):
                    job = self.job(variant, multikey)
                    # Mocked engraving and TeX do not produce SyncTeX inputs.
                    cfg = self.cfg if multikey else replace(
                        self.cfg, create_printouts=False, coverimage=False, json=False,
                        midifiles=False, audiofiles=False, synctex=False,
                    )
                    events = []
                    basename = build_job_basename(job)
                    output_dir = self.result / RESULT_MULTIKEY_SUBDIRNAME if multikey else self.result
                    output = output_dir / f"{basename}.pdf"

                    def optimize(args, *, cwd, job=job, basename=basename, events=events, output=output, **kwargs):
                        path = cwd / args[-1]
                        self.assertEqual(path, job.compile_dir / f"{basename}.pdf")
                        self.assertEqual(events, ["pass1", "pass2", "pass3"])
                        self.assertFalse(output.exists())
                        events.append("fonts")
                        path.write_bytes(b"%PDF-optimized\n")

                    def consume(*args, diagnostics, output=output, job=job,
                                basename=basename, events=events):
                        expected_pdf = b"%PDF-optimized\n"
                        if job.multikey:
                            self.assertFalse(output.exists())
                        else:
                            self.assertEqual(output.read_bytes(), expected_pdf)
                        self.assertEqual((job.compile_dir / f"{basename}.pdf").read_bytes(), expected_pdf)
                        self.assertEqual(events[:4], ["pass1", "pass2", "pass3", "fonts"])
                        return args[-2]

                    def lilypond(**kwargs):
                        return kwargs["input_tex"], kwargs["job"].compile_dir / "lilypond.log", kwargs["step"] + 1

                    def latex(ui, cfg, job, basename, env, step, *, pass_no, draftmode, diagnostics, events=events):
                        events.append(f"pass{pass_no}")
                        if job.multikey:
                            (job.compile_dir / f"{basename}.ulsbs-multikey.json").write_text(
                                '{"has_multikey_info": true, "multikey_info": {"songs": []}}'
                            )
                        if not draftmode:
                            (job.compile_dir / f"{basename}.pdf").write_bytes(b"%PDF-test\n")
                        return job.compile_dir / f"pass{pass_no}.log", step + 1

                    with patch.object(pipeline, "prepare_compile_dir"), \
                            patch.object(pipeline, "build_include_paths", return_value=({}, [], [])), \
                            patch.object(pipeline, "step_lilypond_book", side_effect=lilypond) as engraving, \
                            patch.object(pipeline, "step_lualatex_pass", side_effect=latex) as passes, \
                            patch.object(pipeline, "step_lualatex_convergence", side_effect=lambda *args, diagnostics: args[-2:]) as convergence, \
                            patch.object(pipeline, "run_cmd", side_effect=optimize) as optimizer, \
                            patch.object(pipeline, "step_multikey_ranges") as range_step, \
                            patch.object(pipeline, "step_context_printouts", side_effect=consume) as printouts, \
                            patch.object(pipeline, "step_coverimage_extraction", side_effect=consume) as covers:
                        self.ui.reset_mock()
                        before = inventory.read()
                        compilation = pipeline.compile_one_job(self.ui, Mock(), cfg, job, inventory)
                        self.assertIsInstance(compilation, pipeline.CompilationResult)
                        self.assertEqual(compilation.warning_count, 0)
                        self.assertGreater(compilation.next_step, 1)
                        engraving.assert_called_once()
                        printouts.assert_called_once()
                        covers.assert_called_once()
                        optimizer.assert_called_once()
                        range_step.assert_not_called()
                        convergence.assert_called_once()
                        if multikey:
                            self.assertEqual(inventory.read(), before)
                            self.ui.success_line.assert_not_called()
                            self.assertIn("awaiting", self.ui.info_line.call_args.args[0])
                        else:
                            self.ui.success_line.assert_called_once()
                    self.assertEqual(
                        [(call.kwargs["pass_no"], call.kwargs["draftmode"]) for call in passes.call_args_list],
                        [(1, True), (2, False), (3, False)],
                    )
                    directory = self.result / RESULT_MULTIKEY_SUBDIRNAME if multikey else self.result
                    self.assertEqual((directory / (basename + ".pdf")).is_file(), not multikey)
                    self.assertTrue((job.compile_dir / (basename + ".pdf")).is_file())
                    if not multikey:
                        self.ui.space_line.assert_called_with(f"-> result/{basename}.pdf")
                    released = JobLock(job.compile_dir)
                    released.acquire()
                    released.release()
                    if not multikey:
                        expected.append(Artifact(ArtifactKind.PDF, f"{basename}.pdf"))
                        self.assertEqual(inventory.read().artifacts, tuple(expected))

            snapshot = inventory.read()
            self.assertEqual(snapshot.artifacts, tuple(expected))
            self.assertEqual(snapshot.receipts(CompanionReceipt), {})
            receipts = snapshot.receipts(OrdinaryReceipt)
            self.assertEqual(len(receipts), len(variants))
            for variant in variants:
                name = build_job_basename(self.job(variant)) + ".pdf"
                self.assertEqual(receipts[name], OrdinaryReceipt(name, variant, file_sha256(self.result / name)))
            self.assertFalse((self.result / "json").exists())
            self.assertFalse(list((self.result / RESULT_MULTIKEY_SUBDIRNAME).glob("*")))
        finally:
            inventory.path.unlink()

    def test_resource_convergence_valid_pdf_needs_no_extra_pass(self) -> None:
        job = self.job(multikey=True)
        basename = build_job_basename(job)
        last_log = job.compile_dir / "06_lualatex-pass3.log"
        last_log.write_text("settled full pass", encoding="utf-8")
        with patch("ulsbs.multikey_ranges.check_pdf_property_resources") as check, \
                patch.object(pipeline, "step_lualatex_pass") as latex:
            self.assertEqual(pipeline.step_lualatex_convergence(
                self.ui, self.cfg, job, basename, {}, last_log, 7,
            ), (last_log, 7))
        check.assert_called_once_with(job.compile_dir / f"{basename}.pdf")
        latex.assert_not_called()

    def test_resource_convergence_unreadable_pdf_fails_without_retry(self) -> None:
        job = self.job(multikey=True)
        cause = OSError("unreadable PDF")
        with patch("ulsbs.multikey_ranges.check_pdf_property_resources", side_effect=cause), \
                patch.object(pipeline, "step_lualatex_pass") as latex:
            with self.assertRaisesRegex(pipeline.CompileError, "Cannot inspect") as error:
                pipeline.step_lualatex_convergence(
                    self.ui, self.cfg, job, build_job_basename(job), {}, self.doc, 7,
                )
        latex.assert_not_called()
        self.assertIs(error.exception.__cause__, cause)
        self.assertIn("unreadable PDF", error.exception.log_path.read_text())

    def test_resource_convergence_extra_full_passes_refresh_manifest_and_logs(self) -> None:
        for retries in (1, 2):
            with self.subTest(retries=retries):
                job = self.job(multikey=True)
                basename = build_job_basename(job)
                manifest = job.compile_dir / f"{basename}.ulsbs-multikey.json"
                manifest.write_text("stale status")
                env = {"TEXINPUTS": "fixture-assets"}
                commands = []

                def latex(args, *, manifest=manifest, basename=basename, expected_env=env,
                          job=job, commands=commands, **kwargs):
                    self.assertFalse(manifest.exists(), "retry retained the old manifest")
                    self.assertEqual(args, ["lualatex", "-file-line-error", "-halt-on-error",
                                            "-interaction=nonstopmode", f"{basename}.tex"])
                    self.assertEqual(kwargs["env"], expected_env)
                    self.assertEqual(kwargs["cwd"], job.compile_dir)
                    commands.append(kwargs["stdout_path"])
                    kwargs["stdout_path"].write_text("full pass")
                    manifest.write_text(json.dumps({"pass": 3 + len(commands)}))

                with patch("ulsbs.multikey_ranges.check_pdf_property_resources",
                           side_effect=[ValueError("stale property")] * retries + [None]) as check, \
                        patch.object(pipeline, "run_cmd", side_effect=latex):
                    last_log, step = pipeline.step_lualatex_convergence(
                        self.ui, self.cfg, job, basename, env, self.doc, 7,
                    )
                self.assertEqual(check.call_count, retries + 1)
                self.assertEqual(commands, [job.compile_dir / f"{7 + i:02d}_lualatex-pass{4 + i}.log"
                                            for i in range(retries)])
                self.assertEqual((last_log, step), (commands[-1], 7 + retries))
                self.assertEqual(json.loads(manifest.read_text()), {"pass": 3 + retries})

    def test_resource_convergence_caps_retries_and_logs_final_failure(self) -> None:
        job = self.job(multikey=True)
        basename = build_job_basename(job)
        with patch("ulsbs.multikey_ranges.check_pdf_property_resources",
                   side_effect=ValueError("Invalid property /rm@oc1: stream")) as check, \
                patch.object(pipeline, "step_lualatex_pass",
                             side_effect=[(self.doc, 8), (self.doc, 9)]) as latex:
            with self.assertRaisesRegex(pipeline.CompileError, "resources did not settle") as error:
                pipeline.step_lualatex_convergence(
                    self.ui, self.cfg, job, basename, {}, self.doc, 7,
                )
        self.assertEqual(check.call_count, 3)
        self.assertEqual([call.args[-2:] for call in latex.call_args_list], [(4, False), (5, False)])
        self.assertEqual(error.exception.log_path, job.compile_dir / "09_lualatex-convergence.log")
        self.assertIn("Invalid property /rm@oc1: stream", error.exception.log_path.read_text())

    def test_compile_converges_before_fonts_and_releases_lock_on_failure(self) -> None:
        for permanent in (False, True):
            with self.subTest(permanent=permanent):
                job = self.job(multikey=True)
                events = []

                def latex(ui, cfg, job, basename, env, step, pass_no, draftmode, *, diagnostics, events=events):
                    events.append(f"pass{pass_no}")
                    (job.compile_dir / f"{basename}.pdf").write_bytes(b"%PDF-test")
                    log = job.compile_dir / f"{step:02d}_lualatex-pass{pass_no}.log"
                    log.write_text(f"LaTeX Warning: Fixture warning from pass {pass_no}.\n", encoding="utf-8")
                    diagnostics.track(ToolLog(log, "TeX", "draft" if draftmode else "typeset",
                                              "lualatex", job.compile_dir))
                    return log, step + 1

                def fonts(*args, events=events):
                    self.assertEqual(events, ["pass1", "pass2", "pass3", "pass4"])
                    events.append("fonts")
                    return args[-1] + 1

                checks = ValueError("stale property") if permanent else [ValueError("stale property"), None]
                with patch.object(pipeline, "prepare_compile_dir"), \
                        patch.object(pipeline, "build_include_paths", return_value=({}, [], [])), \
                        patch.object(pipeline, "step_lilypond_book", return_value=(self.doc, self.doc, 2)), \
                        patch.object(pipeline, "step_lualatex_pass", side_effect=latex), \
                        patch("ulsbs.multikey_ranges.check_pdf_property_resources", side_effect=checks), \
                        patch.object(pipeline, "step_pdf_fonts", side_effect=fonts) as optimize:
                    if permanent:
                        with self.assertRaises(pipeline.CompileError) as error:
                            pipeline.compile_one_job(self.ui, Mock(), self.cfg, job, self.inventory)
                        self.assertEqual(events, ["pass1", "pass2", "pass3", "pass4", "pass5"])
                        optimize.assert_not_called()
                        self.assertEqual([item.log_path.name for item in error.exception.diagnostics],
                                         ["06_lualatex-pass5.log"])
                    else:
                        compilation = pipeline.compile_one_job(self.ui, Mock(), self.cfg, job, self.inventory)
                        self.assertEqual(compilation.next_step, 7)
                        self.assertEqual(compilation.warning_count, 1)
                        self.assertEqual([item.log_path.name for item in compilation.diagnostics],
                                         ["05_lualatex-pass4.log"])
                        optimize.assert_called_once()
                released = JobLock(job.compile_dir)
                released.acquire()
                released.release()

    def test_step_reads_fresh_renderer_payload_irrespective_json_export(self) -> None:
        job = self.job(multikey=True)
        ordinary = self.job()
        basename = build_job_basename(job)
        payload = {"schema_version": 2, "layer_protocol": "ulsbs:transpose:v1",
                   "coordinate_space": "pdf-user-space", "songs": []}
        (job.compile_dir / f"{basename}.pdf").write_bytes(b"%PDF-test")
        manifest = job.compile_dir / f"{basename}.ulsbs-multikey.json"
        canonical = self.result / (build_job_basename(ordinary) + ".pdf")
        canonical.write_bytes(b"ordinary")
        self.inventory.commit_job(self.ordinary_records(ordinary, canonical))
        ordinary_snapshot = self.inventory.read()
        with self.packaging() as (package, publish):
            publish.return_value = PublishedPackage([], False)
            for export_json in (False, True):
                with self.subTest(json=export_json):
                    envelope = {"has_multikey_info": True,
                                "multikey_info": dict(payload, fresh_pass=export_json)}
                    manifest.write_text(json.dumps(envelope))
                    staged = []
                    output, step, metadata = pipeline.step_multikey_ranges(
                        self.ui, replace(self.cfg, json=export_json), job, basename, ordinary, 5,
                        self.inventory, staged, emit=Mock(),
                    )
                    self.assertEqual((output, step, metadata), (
                        self.result / "multikey" / f"{basename}_RANGES.json", 6, None))
                    staged_index = job.compile_dir / "ranges" / output.name
                    self.assertEqual(staged, [CompanionReceipt(canonical.name, file_sha256(staged_index))])
                    self.assertEqual(self.inventory.read(), ordinary_snapshot)
                    self.assertEqual(package.call_args.args[2], manifest)
                    self.assertEqual(json.loads(package.call_args.args[2].read_text()), envelope)
                    self.assertFalse((self.result / "multikey" / f"{basename}.pdf").exists())
            manifest.unlink()
            with self.assertRaises(pipeline.CompileError):
                pipeline.step_multikey_ranges(self.ui, self.cfg, job, basename, ordinary, 5, self.inventory, [],
                                              emit=Mock())
            manifest.write_text('{"has_multikey_info": false, "multikey_info": {}}', encoding="utf-8")
            with self.assertRaisesRegex(pipeline.CompileError, "Invalid multikey metadata envelope"):
                pipeline.step_multikey_ranges(self.ui, self.cfg, job, basename, ordinary, 5, self.inventory, [],
                                              emit=Mock())
        self.assertFalse((self.result / "json").exists())

    def test_multikey_step_rejects_missing_or_mismatched_ordinary_job(self) -> None:
        job = self.job(multikey=True)
        ordinary = self.job()
        sources = (None, self.job("charango"), job,
                   replace(ordinary, doc_tex_abs=self.root / "another_A5.tex"))
        for source in sources:
            with self.subTest(source=source), self.packaging() as (package, publish):
                with self.assertRaises(pipeline.CompileError):
                    self.package_job(self.ui, self.cfg, job, source)
                package.assert_not_called()
                publish.assert_not_called()

    def test_compile_forwards_verbose_to_score_generation(self) -> None:
        job = self.job(multikey=True)
        pipeline.prepare_compile_dir(self.ui, EngineAssets(), self.cfg, job)
        basename = build_job_basename(job)
        manifest = job.compile_dir / f"{basename}.ulsbs-multikey.json"
        results_path = job.compile_dir / f"{basename}.ulsbs-score-results.json"
        results_path.write_text('{"scores": []}')

        def latex(*args, diagnostics, **kwargs):
            manifest.write_text('{"has_multikey_info": true, "multikey_info": {"songs": []}}')
            (job.compile_dir / f"{basename}.pdf").write_bytes(b"%PDF-test")
            return self.doc, 4

        for verbose in (False, True):
            assemble = Mock(return_value=())
            batch = ScoreBatch(chains=(), assemble=assemble, results_path=results_path)
            with self.subTest(verbose=verbose), \
                    patch.object(pipeline, "prepare_compile_dir"), \
                    patch.object(pipeline, "build_include_paths", return_value=({}, [], [])), \
                    patch.object(pipeline, "step_lilypond_book", return_value=(
                        job.compile_dir / f"{basename}.tex", self.doc, 2)), \
                    patch.object(pipeline, "step_lualatex_pass", side_effect=latex), \
                    patch.object(pipeline, "step_lualatex_convergence", side_effect=lambda *args, diagnostics: args[-2:]), \
                    patch.object(pipeline, "step_pdf_fonts", return_value=5), \
                    patch.object(pipeline, "step_multikey_ranges") as ranges, \
                    patch("ulsbs.lilypond_scores.prepare_scores", return_value={}), \
                    patch("ulsbs.lilypond_scores.prepare_score_batch", return_value=batch) as prepare:
                cfg = replace(self.cfg, multikey_lilypond_scores=True, verbose=verbose)
                compilation = pipeline.compile_one_job(self.ui, Mock(), cfg, job, self.inventory)
                self.assertEqual(compilation, pipeline.CompilationResult(0, 5))
                ranges.assert_not_called()
                prepare.assert_called_once()
                args = prepare.call_args.args
                self.assertIs(args[0], self.ui)
                self.assertEqual(args[1:], (job, basename, {}, {}, []))
                self.assertIs(prepare.call_args.kwargs["verbose"], verbose)
                self.assertTrue(callable(prepare.call_args.kwargs["emit"]))
                assemble.assert_called_once_with()

    def test_final_status_is_required_before_any_multikey_publication(self) -> None:
        payload = {"songs": []}
        statuses = (
            {"has_multikey_info": True, "multikey_info": payload},
            {"has_multikey_info": False, "multikey_info": None},
            {"has_multikey_info": False, "multikey_info": {}},
            {"has_multikey_info": True, "multikey_info": None},
            {"has_multikey_info": 1, "multikey_info": {}},
            {}, [], "invalid JSON", None,
        )
        for status, export_json in product(statuses, (False, True)):
            with self.subTest(status=status, json=export_json):
                job = self.job(multikey=True)
                ordinary = self.job()
                basename = build_job_basename(job)
                manifest = job.compile_dir / f"{basename}.ulsbs-multikey.json"
                output = self.result / "multikey" / f"{basename}.pdf"
                output.unlink(missing_ok=True)
                cfg = replace(self.cfg, json=export_json)
                passes = []

                def latex(args, *, manifest=manifest, passes=passes, status=status,
                          job=job, basename=basename, **kwargs):
                    self.assertFalse(manifest.exists(), "previous pass/run status was not purged")
                    passes.append(args)
                    kwargs["stdout_path"].write_text("Synthetic TeX output\n", encoding="utf-8")
                    if len(passes) < 3:
                        manifest.write_text(json.dumps(statuses[0]))
                    elif status is not None:
                        manifest.write_text(status if isinstance(status, str) else json.dumps(status))
                    (job.compile_dir / f"{basename}.pdf").write_bytes(b"%PDF-test")

                # Simulate a stale successful artifact left by an earlier run.
                manifest.write_text('{"has_multikey_info": true, "multikey_info": {}}')
                inventory = self.new_inventory("status")
                canonical = self.result / (build_job_basename(ordinary) + ".pdf")
                canonical.write_bytes(b"ordinary")
                inventory.commit_job(self.ordinary_records(ordinary, canonical))
                before = inventory.read()
                staged = []
                self.ui.reset_mock()
                try:
                    with self.packaging() as (package, publish), \
                            patch.object(pipeline, "prepare_compile_dir"), \
                            patch.object(pipeline, "build_include_paths", return_value=({}, [], [])), \
                            patch.object(pipeline, "step_lilypond_book", return_value=(job.compile_dir / f"{basename}.tex", self.doc, 2)) as engraving, \
                            patch.object(pipeline, "run_cmd", side_effect=latex), \
                            patch.object(pipeline, "step_lualatex_convergence", side_effect=lambda *args, diagnostics: args[-2:]), \
                            patch.object(pipeline, "step_pdf_fonts", return_value=7) as fonts:
                        publish.return_value = PublishedPackage([], False)
                        compilation = pipeline.compile_one_job(self.ui, Mock(), cfg, job, inventory)
                        self.assertEqual(compilation, pipeline.CompilationResult(0, 7))
                        package.assert_not_called()
                        self.ui.success_line.assert_not_called()
                        if status in statuses[:2]:
                            packaged = pipeline.finish_multikey_job(
                                self.ui, cfg, job, ordinary, compilation, inventory, staged,
                            )
                            disabled = status == statuses[1]
                            self.assertEqual(packaged, pipeline.PackagingResult(0, (), skipped=disabled))
                            self.assertFalse(output.exists())
                            if disabled:
                                self.ui.warning_line.assert_not_called()
                                self.ui.noexec_line.assert_not_called()
                                self.ui.success_line.assert_not_called()
                                package.assert_not_called()
                                multikey_publish.remove_package.assert_called_once_with(
                                    self.result / "multikey" / f"{basename}_RANGES.json",
                                )
                                multikey_publish.remove_legacy_outputs.assert_called_once()
                            else:
                                package.assert_called_once()
                                self.assertEqual(package.call_args.args[2], manifest)
                                self.assertEqual(json.loads(package.call_args.args[2].read_text()), status)
                                self.ui.success_line.assert_not_called()
                        else:
                            with self.assertRaises(pipeline.CompileError):
                                pipeline.finish_multikey_job(
                                    self.ui, cfg, job, ordinary, compilation, inventory, staged,
                                )
                            self.assertFalse(output.exists())
                            package.assert_not_called()
                        fonts.assert_called_once()
                        self.assertEqual(inventory.read(), before)
                        if status == statuses[0]:
                            receipt = CompanionReceipt(
                                canonical.name, file_sha256(job.compile_dir / "ranges" / f"{basename}_RANGES.json"),
                            )
                            self.assertEqual(staged, [receipt])
                            inventory.commit_job(staged, metadata=packaged.metadata)
                            self.assertEqual(inventory.read().receipts(CompanionReceipt), {canonical.name: receipt})
                        else:
                            self.assertEqual(staged, [])
                        self.assertEqual(inventory.read().artifacts, before.artifacts)
                        engraving.assert_called_once()
                        self.assertEqual(len(passes), 3)
                finally:
                    inventory.path.unlink()

    def test_step_skips_only_explicit_disabled_payload(self) -> None:
        ordinary, multikey = self.job(), self.job(multikey=True)
        multikey = replace(multikey, output_options=self.cfg.output_options)
        planned = multikey.planned_outputs
        self.assertEqual(planned.reservations(), (Path("multikey/book_A5_MULTIKEY_RANGES.json"),))
        directory = self.result / "json"
        directory.mkdir()
        for disabled in (True, False):
            with self.subTest(disabled=disabled):
                self.ui.reset_mock()
                companion = directory / (build_job_basename(multikey) + ".json")
                companion.write_text("stale companion")
                inventory = self.new_inventory("disabled-coordinator")
                try:
                    def compile_job(ui, assets, cfg, job, staged, *, diagnostics, disabled=disabled):
                        if job.multikey:
                            basename = build_job_basename(job)
                            manifest = job.compile_dir / f"{basename}.ulsbs-multikey.json"
                            if disabled:
                                manifest.write_text('{"has_multikey_info": false, "multikey_info": null}')
                            else:
                                manifest.unlink(missing_ok=True)
                        else:
                            pdf = self.result / (build_job_basename(job) + ".pdf")
                            pdf.write_bytes(b"ordinary")
                            metadata = directory / (build_job_basename(job) + ".json")
                            metadata.write_text('{"book_info": {}}')
                            staged.extend(self.ordinary_records(job, pdf, metadata))
                        return pipeline.CompilationResult(0, 5)

                    with self.packaging() as (package, publish), \
                            patch.object(pipeline, "_compile_one_job", side_effect=compile_job):
                        outcome = pipeline.run_jobs_parallel(self.ui, [ordinary, multikey], Mock(), self.cfg, inventory)
                    package.assert_not_called()
                    publish.assert_not_called()
                    self.assertEqual([failure.job for failure in outcome.failures],
                                     [] if disabled else [multikey])
                    self.assertEqual(outcome.total_warnings, 0)
                    self.assertEqual([record.job for record in outcome.skipped],
                                     [multikey] if disabled else [])
                    self.assertTrue(all(record.warning_count == 0 for record in outcome.skipped))
                    if disabled:
                        self.ui.noexec_line.assert_called_once()
                        self.assertIn("Multikey companion skipped", self.ui.noexec_line.call_args.args[0])
                    else:
                        self.ui.noexec_line.assert_not_called()
                    self.assertEqual(companion.read_text(), "stale companion")
                    snapshot = inventory.read()
                    self.assertNotIn(Artifact(ArtifactKind.JSON, companion.name), snapshot.artifacts)
                    self.assertEqual(snapshot.receipts(CompanionReceipt), {})
                    self.assertIs(multikey.planned_outputs, planned)
                finally:
                    inventory.path.unlink()

    def test_parallel_finishes_matching_pair_and_links_only_ordinary_json(self) -> None:
        for variant, enabled in product(("default", "charango", "bassclef"), (False, True)):
            with self.subTest(variant=variant, json=enabled):
                ordinary = self.job(variant)
                multikey = self.job(variant, multikey=True)
                mk_finished = threading.Event()
                ordinary_finished = threading.Event()
                canonical = self.result / (build_job_basename(ordinary) + ".pdf")
                master = multikey.compile_dir / (build_job_basename(multikey) + ".pdf")
                index_name = build_job_basename(ordinary) + "_MULTIKEY_RANGES.json"
                range_name = build_job_basename(multikey) + "_RANGE_1-2.pdf"
                staged_index = multikey.compile_dir / "ranges" / index_name
                staged_index.parent.mkdir(exist_ok=True)
                stale_range = staged_index.parent / "stale.pdf"
                stale_range.write_bytes(b"old range")
                payload = {"schema_version": 2, "layer_protocol": "ulsbs:transpose:v1",
                           "coordinate_space": "pdf-user-space", "songs": [
                               {"song_id": "song", "occurrence": 1, "original_key": "Am",
                                "key_labels": ["Am", "Bbm"], "layer_prefix": "ulsbs:transpose:v1:id:song",
                                "page_index": 3, "anchor": {"x": 12.5, "y": 300},
                                "layer_page_indices": [3, 4],
                                "has_transposable_content": True}]}
                metadata = {
                    "book_info": {"maintitle": "Full book", "variant": variant,
                                  "output_basename": build_job_basename(ordinary),
                                  "audio_links": [{"url": "https://example.org/album"}]},
                    "chapters": [{"title": "Chapter", "audio_links": [{"url": "chapter.mp3"}],
                                  "songs": [{"id": "song", "lyrics": [["Full lyrics"]],
                                             "translations": [{"language": "fi", "lyrics": [["Words"]]}],
                                             "audio_links": [{"url": "external.mp3"}],
                                             "midi_result_file_relative": "midi/ordinary/song.midi",
                                             "audio_result_file_relative": "audio/ordinary/song.mp3"}]}],
                    "songs_without_chapter": [], "total_songs": 1, "songs_with_id": 1,
                    "creation_time": "fixed", "source_file_relative": "book_A5.tex",
                    "has_multikey_info": False, "multikey_info": None,
                }

                inventory = self.new_inventory(f"parallel-{variant}-{enabled}")
                real_finish = pipeline.finish_multikey_job

                def compile_job(ui, assets, cfg, job, staged, *, diagnostics,
                                payload=payload, mk_finished=mk_finished, metadata=metadata,
                                master=master, canonical=canonical, ordinary=ordinary,
                                ordinary_finished=ordinary_finished):
                    if job.multikey:
                        master.write_bytes(b"private master")
                        self.write_manifest(job, payload)
                        mk_finished.set()
                        diagnostics.records.append(Diagnostic("TeX", "fonts", "Master font warning"))
                        return pipeline.CompilationResult(1, 11)
                    canonical.write_bytes(b"ordinary PDF")
                    metadata_path = None
                    if cfg.json:
                        directory = self.result / "json"
                        directory.mkdir(exist_ok=True)
                        name = build_job_basename(job) + ".json"
                        metadata_path = directory / name
                        metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
                    staged.extend(self.ordinary_records(job, canonical, metadata_path))
                    ordinary_finished.set()
                    diagnostics.records.append(Diagnostic("TeX", "fonts", "Ordinary font warning", occurrences=2))
                    return pipeline.CompilationResult(2, 9)

                def package_ranges(*args, mk_finished=mk_finished,
                                   ordinary_finished=ordinary_finished, master=master,
                                   canonical=canonical, staged_index=staged_index,
                                   stale_range=stale_range, **kwargs):
                    self.assertTrue(mk_finished.is_set())
                    self.assertTrue(ordinary_finished.is_set())
                    self.assertEqual(master.read_bytes(), b"private master")
                    self.assertEqual(canonical.read_bytes(), b"ordinary PDF")
                    self.assertFalse((self.result / "multikey" / master.name).exists())
                    self.assertFalse(stale_range.exists())
                    kwargs["warn"]("Range remains larger than requested target")
                    staged_index.parent.mkdir(exist_ok=True)
                    staged_index.write_text("{}", encoding="utf-8")
                    return staged_index

                def publish_package(*args, index_name=index_name, range_name=range_name,
                                    enabled=enabled, ordinary=ordinary, inventory=inventory, canonical=canonical):
                    snapshot = inventory.read()
                    self.assertIn(Artifact(ArtifactKind.PDF, canonical.name), snapshot.artifacts)
                    self.assertIn(canonical.name, snapshot.receipts(OrdinaryReceipt))
                    self.assertNotIn(Artifact(ArtifactKind.INDEX, index_name), snapshot.artifacts)
                    self.assertNotIn(Artifact(ArtifactKind.RANGE, range_name), snapshot.artifacts)
                    self.assertEqual(snapshot.receipts(CompanionReceipt), {})
                    if enabled:
                        ordinary_json = self.result / "json" / (build_job_basename(ordinary) + ".json")
                        self.assertNotIn("multikey_json_file", json.loads(ordinary_json.read_text())["book_info"])
                    output = self.result / "multikey"
                    output.mkdir(exist_ok=True)
                    (output / index_name).write_text("{}")
                    (output / range_name).write_bytes(b"range")
                    return PublishedPackage([range_name, index_name], True)

                def finish(ui, cfg, job, source, compilation, inventory, staged, ordinary_json, *,
                           real_finish=real_finish, range_name=range_name, index_name=index_name,
                           canonical=canonical, metadata=metadata):
                    before = inventory.read()
                    outcome = real_finish(ui, cfg, job, source, compilation, inventory, staged)
                    self.assertEqual(inventory.read(), before)
                    self.assertEqual(staged[:2], [Artifact(ArtifactKind.RANGE, range_name),
                                                  Artifact(ArtifactKind.INDEX, index_name)])
                    receipt, = staged[2:]
                    self.assertIsInstance(receipt, CompanionReceipt)
                    if cfg.json:
                        candidate, target = outcome.metadata
                        self.assertEqual(target, self.result / "json" / f"{canonical.stem}.json")
                        self.assertEqual(json.loads(target.read_text()), metadata)
                        self.assertEqual(json.loads(candidate.read_text())["book_info"]["multikey_json_file"],
                                         f"multikey/{index_name}")
                        self.assertEqual(receipt.json_sha256, file_sha256(candidate))
                    else:
                        self.assertIsNone(outcome.metadata)
                    return outcome

                def announce_success(message, canonical=canonical, inventory=inventory):
                    if "MULTIKEY packaging" in message:
                        self.assertIn(canonical.name, inventory.read().receipts(CompanionReceipt))
                        self.assertRegex(
                            message, r"MULTIKEY packaging successful in [0-9]+,[0-9]{2} s with 2 warnings!",
                        )

                try:
                    with self.packaging() as (package, publish), \
                            patch.object(pipeline, "_compile_one_job", side_effect=compile_job), \
                            patch.object(pipeline, "finish_multikey_job", side_effect=finish) as finish_mock, \
                            patch.object(self.ui, "success_line", side_effect=announce_success) as success_line:
                        package.side_effect = package_ranges
                        publish.side_effect = publish_package
                        cfg = replace(self.cfg, json=enabled, max_parallel=1,
                                      multikey_max_pages_per_range=7,
                                      multikey_target_max_range_bytes=123456)
                        outcome = pipeline.run_jobs_parallel(
                            self.ui, [multikey, ordinary], Mock(), cfg, inventory,
                        )
                    finish_mock.assert_called_once()
                    self.assertEqual(success_line.call_count, 2)
                    self.ui.space_line.assert_any_call(f"-> result/multikey/{index_name}")
                    package.assert_called_once_with(
                        master, canonical, master.with_suffix(".ulsbs-multikey.json"),
                        multikey.compile_dir / "ranges", max_pages=7, target_bytes=123456,
                        warn=package.call_args.kwargs["warn"],
                    )
                    self.assertTrue(callable(package.call_args.kwargs["warn"]))
                    self.assertIsNot(package.call_args.kwargs["warn"], self.ui.warning_line)
                    publish.assert_called_once_with(staged_index, self.result / "multikey", canonical)
                    self.assertEqual(outcome.failures, [])
                    self.assertEqual(outcome.total_warnings, 4)
                    packaged = next(record for record in outcome.successes if record.job == multikey)
                    self.assertFalse(packaged.skipped)
                    self.assertEqual(packaged.diagnostics[-1].source, "Packaging")
                    self.assertEqual(packaged.diagnostics[-1].category, "oversized-range")
                    self.assertIn("larger than requested", packaged.diagnostics[-1].message)
                    self.assertEqual(outcome.skipped, [])
                    self.assertEqual({success.job for success in outcome.successes}, {ordinary, multikey})
                    snapshot = inventory.read()
                    self.assertIn(Artifact(ArtifactKind.RANGE, range_name), snapshot.artifacts)
                    self.assertIn(Artifact(ArtifactKind.INDEX, index_name), snapshot.artifacts)
                    self.assertNotIn(Artifact(ArtifactKind.RANGE, master.name), snapshot.artifacts)
                    self.assertFalse((self.result / "multikey" / master.name).exists())
                    companion = self.result / "json" / (build_job_basename(multikey) + ".json")
                    self.assertFalse(companion.exists())
                    receipt = snapshot.receipts(CompanionReceipt)[canonical.name]
                    self.assertEqual(receipt.index_sha256, file_sha256(self.result / "multikey" / index_name))
                    if enabled:
                        ordinary_json = companion.parent / (build_job_basename(ordinary) + ".json")
                        data = json.loads(ordinary_json.read_text(encoding="utf-8"))
                        expected = json.loads(json.dumps(metadata))
                        expected["book_info"]["multikey_json_file"] = f"multikey/{index_name}"
                        self.assertEqual(data, expected)
                        self.assertIn(Artifact(ArtifactKind.JSON, ordinary_json.name), snapshot.artifacts)
                        self.assertEqual(receipt.json_sha256, file_sha256(ordinary_json))
                    else:
                        self.assertFalse((self.result / "json").exists())
                        self.assertIsNone(receipt.json_sha256)
                finally:
                    if (self.result / "json").exists():
                        shutil.rmtree(self.result / "json")

    def test_single_book_compiles_concurrently_and_finishes_in_same_pool_in_either_order(self) -> None:
        for first_multikey in (False, True):
            with self.subTest(first_multikey=first_multikey):
                ordinary, multikey = self.job(), self.job(multikey=True)
                started = {job: threading.Event() for job in (ordinary, multikey)}
                first_observed = threading.Event()
                packaged = threading.Event()
                workers = set()
                first = multikey if first_multikey else ordinary
                compilation = {ordinary: pipeline.CompilationResult(2, 7),
                               multikey: pipeline.CompilationResult(3, 19)}
                real_wait = pipeline.cf.wait
                real_success = pipeline.JobSuccess

                def compile_job(ui, assets, cfg, job, staged, *, diagnostics, workers=workers, started=started,
                                ordinary=ordinary, multikey=multikey, first=first,
                                first_observed=first_observed, compilation=compilation):
                    workers.add(threading.get_ident())
                    started[job].set()
                    other = ordinary if job.multikey else multikey
                    self.assertTrue(started[other].wait(5), "paired compilations did not overlap")
                    if job != first:
                        self.assertTrue(first_observed.wait(5), "first compilation never completed")
                    diagnostics.records.append(Diagnostic("TeX", "fonts", "Compile warning",
                                                          occurrences=compilation[job].warning_count))
                    return compilation[job]

                def wait(futures, real_wait=real_wait, first_observed=first_observed, **kwargs):
                    completed, pending = real_wait(futures, **kwargs)
                    # The other compile cannot complete until the first is observed.
                    if completed:
                        first_observed.set()
                    return completed, pending

                def success(*args, real_success=real_success, packaged=packaged, **kwargs):
                    record = real_success(*args, **kwargs)
                    if record.job.multikey:
                        self.assertTrue(packaged.is_set(), "compiled MK counted before packaging")
                    return record

                def finish(ui, cfg, job, source, result, inventory, staged, ordinary_json,
                           multikey=multikey, ordinary=ordinary,
                           workers=workers, first_observed=first_observed,
                           packaged=packaged):
                    self.assertEqual((job, source), (multikey, ordinary))
                    self.assertEqual((result.warning_count, result.next_step), (3, 19))
                    self.assertIn(threading.get_ident(), workers, "packaging ran outside compilation pool")
                    self.assertTrue(first_observed.is_set())
                    self.assertFalse(any(call.kwargs.get("job") == multikey
                                         for call in success_record.call_args_list))
                    packaged.set()
                    return pipeline.PackagingResult(result.warning_count + 1, result.diagnostics)

                with patch.object(pipeline, "_compile_one_job", side_effect=compile_job) as compile_mock, \
                        patch.object(pipeline, "finish_multikey_job", side_effect=finish) as finish_mock, \
                        patch.object(pipeline.cf, "wait", side_effect=wait), \
                        patch.object(pipeline, "JobSuccess", side_effect=success) as success_record:
                    outcome = pipeline.run_jobs_parallel(
                        self.ui, [multikey, ordinary], Mock(), replace(self.cfg, max_parallel=2), self.inventory,
                    )
                self.assertEqual(compile_mock.call_count, 2)
                finish_mock.assert_called_once()
                self.assertEqual(outcome.failures, [])
                self.assertEqual({record.job: record.warning_count for record in outcome.successes},
                                 {ordinary: 2, multikey: 4})
                self.assertEqual(outcome.total_warnings, 6)

    def test_failed_ordinary_blocks_running_or_completed_multikey_exactly_once(self) -> None:
        for ordinary_first, multikey_fails in product((False, True), repeat=2):
            with self.subTest(ordinary_first=ordinary_first, multikey_fails=multikey_fails):
                ordinary, multikey = self.job(), self.job(multikey=True)
                mk_started = threading.Event()
                first_observed = threading.Event()
                real_wait = pipeline.cf.wait

                def compile_job(ui, assets, cfg, job, staged, *, diagnostics, mk_started=mk_started,
                                ordinary_first=ordinary_first, first_observed=first_observed,
                                multikey_fails=multikey_fails):
                    if job.multikey:
                        mk_started.set()
                        if ordinary_first:
                            self.assertTrue(first_observed.wait(5), "ordinary failure not observed")
                        diagnostics.records.append(Diagnostic("TeX", "fonts", "MK font warning", occurrences=9))
                        if multikey_fails:
                            raise pipeline.CompileError("MK compile failed")
                        return pipeline.CompilationResult(9, 17)
                    self.assertTrue(mk_started.wait(5), "MK was not submitted concurrently")
                    if not ordinary_first:
                        self.assertTrue(first_observed.wait(5), "MK completion not observed")
                    diagnostics.records.append(Diagnostic("TeX", "references", "Ordinary reference warning"))
                    raise pipeline.CompileError("ordinary compile failed", self.doc)

                def wait(futures, real_wait=real_wait, first_observed=first_observed, **kwargs):
                    completed, pending = real_wait(futures, **kwargs)
                    first_observed.set()
                    return completed, pending

                with self.packaging() as (package, publish), \
                        patch.object(pipeline, "_compile_one_job", side_effect=compile_job), \
                        patch.object(pipeline, "finish_multikey_job") as finish, \
                        patch.object(pipeline.cf, "wait", side_effect=wait):
                    outcome = pipeline.run_jobs_parallel(
                        self.ui, [ordinary, multikey], Mock(), replace(self.cfg, max_parallel=2), self.inventory,
                    )
                finish.assert_not_called()
                package.assert_not_called()
                publish.assert_not_called()
                self.assertEqual(outcome.successes, [])
                self.assertCountEqual([record.job for record in outcome.failures], [ordinary, multikey])
                self.assertEqual(outcome.total_warnings, 10)
                self.assertEqual({record.job for record in outcome.errors},
                                 {ordinary, multikey} if multikey_fails else {ordinary})
                self.assertEqual([record.job for record in outcome.blocked],
                                 [] if multikey_fails else [multikey])
                for record in outcome.failures:
                    self.assertEqual(record.blocked, record.job == multikey and not multikey_fails)
                failed_ordinary = next(record for record in outcome.errors if record.job == ordinary)
                self.assertEqual(failed_ordinary.log_path, self.doc)
                self.assertEqual(failed_ordinary.warning_count, 1)

    def test_keyboard_interrupt_during_compile_or_finish_restores_signal_handler(self) -> None:
        ordinary, multikey = self.job(), self.job(multikey=True)
        for stage in ("compile", "finish", "abort"):
            with self.subTest(stage=stage):
                previous = signal.getsignal(signal.SIGINT)

                def compile_job(ui, assets, cfg, job, staged, *, diagnostics, stage=stage):
                    if stage == "compile":
                        raise KeyboardInterrupt()
                    if stage == "abort":
                        signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
                    return pipeline.CompilationResult(0, 5)

                try:
                    with patch.object(pipeline, "_compile_one_job", side_effect=compile_job), \
                            patch.object(pipeline, "finish_multikey_job", side_effect=KeyboardInterrupt) as finish:
                        with self.assertRaises(KeyboardInterrupt):
                            pipeline.run_jobs_parallel(
                                self.ui, [ordinary, multikey], Mock(), replace(self.cfg, max_parallel=1), self.inventory,
                            )
                    self.assertTrue(pipeline.ABORT_EVENT.is_set())
                    self.assertEqual(signal.getsignal(signal.SIGINT), previous)
                    if stage != "finish":
                        finish.assert_not_called()
                    else:
                        finish.assert_called_once()
                finally:
                    pipeline.ABORT_EVENT.clear()

    def test_finish_uses_frozen_compilation_result_without_announcing_success(self) -> None:
        ordinary, multikey = self.job(), self.job(multikey=True)
        diagnostics = (
            Diagnostic("TeX", "fonts", "Font substitution", occurrences=3),
            Diagnostic("TeX", "spacing", "Underfull \\hbox", occurrences=2, severity="advisory"),
        )
        compilation = pipeline.CompilationResult(warning_count=3, next_step=17,
                                                 diagnostics=diagnostics)
        with self.assertRaises(FrozenInstanceError):
            compilation.next_step = 99
        published_index = self.result / "multikey" / "book_A5_MULTIKEY_RANGES.json"
        for output in (None, published_index):
            with self.subTest(published=output is not None):
                self.ui.reset_mock()

                def ranges(ui, cfg, job, basename, source, step, inventory, staged, ordinary_json, *, emit,
                           output=output):
                    self.assertEqual((job, basename, source, step),
                                     (multikey, build_job_basename(multikey), ordinary, 17))
                    self.ui.success_line.assert_not_called()
                    contender = JobLock(multikey.compile_dir)
                    with self.assertRaisesRegex(RuntimeError, "Locked"):
                        contender.acquire()
                    return output, 18, None

                with patch.object(pipeline, "step_multikey_ranges", side_effect=ranges) as step:
                    count = pipeline.finish_multikey_job(
                        self.ui, self.cfg, multikey, ordinary, compilation, self.inventory, [],
                    )
                step.assert_called_once()
                self.assertEqual(count, pipeline.PackagingResult(3, diagnostics, skipped=output is None))
                report = json.loads((self.result / "diagnostics" /
                                     (build_job_basename(multikey) + "_DIAGNOSTICS.json")).read_text())
                self.assertEqual(report["status"], "skipped" if output is None else "success")
                self.assertEqual(report["warnings"][0]["occurrences"], 3)
                self.assertEqual(report["advisories"][0]["occurrences"], 2)
                self.assertEqual(advisory_count(count.diagnostics), 2)
                self.ui.success_line.assert_not_called()
                self.assertFalse(any("->" in call.args[0] for call in self.ui.space_line.call_args_list))
                released = JobLock(multikey.compile_dir)
                released.acquire()
                released.release()

    def test_parallel_requires_successful_ordinary_pdf_inventory_from_this_run(self) -> None:
        for mode, enabled in product(("absent", "failed", "missing-inventory", "wrong-variant"),
                                     (False, True)):
            with self.subTest(ordinary=mode, json=enabled):
                ordinary = self.job("charango" if mode == "wrong-variant" else "default")
                multikey = self.job(multikey=True)
                directory = self.result / "json"
                directory.mkdir(exist_ok=True)
                stale = directory / (build_job_basename(ordinary) + ".json")
                stale.write_text("stale invalid JSON")
                canonical = self.result / (build_job_basename(ordinary) + ".pdf")
                canonical.write_bytes(b"stale PDF")
                inventory = self.new_inventory("stale")
                before = inventory.read()
                try:
                    started = []

                    def compile_job(ui, assets, cfg, job, staged, *, diagnostics,
                                    mode=mode, canonical=canonical, stale=stale, started=started):
                        started.append(job)
                        if job.multikey:
                            self.write_manifest(job)
                        elif mode == "failed":
                            # Staging records before a later compile failure is not success.
                            staged.extend(self.ordinary_records(job, canonical, stale))
                            raise pipeline.CompileError("ordinary failed")
                        elif mode == "wrong-variant":
                            staged.extend(self.ordinary_records(job, canonical))
                        return pipeline.CompilationResult(0, 5)

                    jobs = [multikey] if mode == "absent" else [ordinary, multikey]
                    with self.packaging() as (package, publish), \
                            patch.object(pipeline, "_compile_one_job", side_effect=compile_job):
                        outcome = pipeline.run_jobs_parallel(
                            self.ui, jobs, Mock(), replace(self.cfg, json=enabled), inventory,
                        )
                    package.assert_not_called()
                    publish.assert_not_called()
                    expected = {ordinary, multikey} if mode == "failed" else {multikey}
                    self.assertEqual({failure.job for failure in outcome.failures}, expected)
                    if mode in ("absent", "failed", "wrong-variant"):
                        self.assertEqual([record.job for record in outcome.blocked], [multikey])
                        self.assertTrue(next(record for record in outcome.failures
                                             if record.job == multikey).blocked)
                    if mode == "failed":
                        self.assertEqual([record.job for record in outcome.errors], [ordinary])
                        self.assertEqual(inventory.read(), before)
                    if mode == "missing-inventory":
                        self.assertIn(multikey, started)
                    self.assertEqual(stale.read_text(), "stale invalid JSON")
                    self.assertFalse((directory / (build_job_basename(multikey) + ".json")).exists())
                finally:
                    inventory.path.unlink()

    def test_multikey_publishes_before_unrelated_ordinary_finishes(self) -> None:
        ordinary, multikey = self.job(), self.job(multikey=True)
        unrelated = self.job("charango")
        unrelated_started = threading.Event()
        unrelated_finished = threading.Event()
        published = threading.Event()
        def compile_job(ui, assets, cfg, job, staged, *, diagnostics):
            if job == unrelated:
                unrelated_started.set()
                self.assertTrue(published.wait(5), "publication waited for unrelated job")
                unrelated_finished.set()
            elif job.multikey:
                self.assertFalse(unrelated_finished.is_set())
                self.write_manifest(job)
                return pipeline.CompilationResult(0, 5)
            else:
                self.assertTrue(unrelated_started.wait(5), "unrelated job never started")
            canonical = self.result / (build_job_basename(job) + ".pdf")
            canonical.write_bytes(b"ordinary")
            staged.extend(self.ordinary_records(job, canonical))
            return pipeline.CompilationResult(0, 5)

        def publish(*args):
            self.assertFalse(unrelated_finished.is_set())
            published.set()
            return PublishedPackage([], False)

        with self.packaging() as (_, publisher), \
                patch.object(pipeline, "_compile_one_job", side_effect=compile_job):
            publisher.side_effect = publish
            outcome = pipeline.run_jobs_parallel(
                self.ui, [multikey, ordinary, unrelated], Mock(),
                replace(self.cfg, max_parallel=2), self.inventory,
            )
        self.assertEqual(outcome.failures, [])
        self.assertTrue(published.is_set())
        self.assertTrue(unrelated_finished.is_set())

    def test_independent_failure_does_not_block_other_multikey_variants(self) -> None:
        for failed_variant in (None, "default"):
            with self.subTest(failed_variant=failed_variant):
                ordinary = [self.job(variant) for variant in ("default", "charango")]
                multikey = [self.job(variant, multikey=True) for variant in ("default", "charango")]
                finished = set()
                started = set()
                inventory = self.new_inventory("variant-dependencies")
                try:
                    def compile_job(ui, assets, cfg, job, staged, *, diagnostics,
                                    started=started, ordinary=ordinary, multikey=multikey,
                                    finished=finished, failed_variant=failed_variant):
                        started.add(job)
                        if job.multikey:
                            self.write_manifest(job)
                        else:
                            if job.variant == failed_variant:
                                raise pipeline.CompileError("independent ordinary failure")
                            canonical = self.result / (build_job_basename(job) + ".pdf")
                            canonical.write_bytes(b"ordinary")
                            staged.extend(self.ordinary_records(job, canonical))
                            finished.add(job)
                        return pipeline.CompilationResult(0, 5)

                    with self.packaging() as (_, publish), \
                            patch.object(pipeline, "_compile_one_job", side_effect=compile_job):
                        publish.return_value = PublishedPackage([], False)
                        outcome = pipeline.run_jobs_parallel(
                            self.ui, multikey + ordinary, Mock(), replace(self.cfg, max_parallel=1), inventory,
                        )
                    self.assertEqual({failure.job for failure in outcome.failures},
                                     {ordinary[0], multikey[0]} if failed_variant else set())
                    self.assertIn(multikey[1], started)
                    self.assertIn(multikey[0], started)
                finally:
                    inventory.path.unlink()

    def test_parallel_failed_multikey_never_packages_successful_ordinary(self) -> None:
        ordinary, multikey = self.job(), self.job(multikey=True)
        canonical = self.result / (build_job_basename(ordinary) + ".pdf")
        def compile_job(ui, assets, cfg, job, staged, *, diagnostics):
            if job.multikey:
                raise pipeline.CompileError("master failed after metadata capture")
            canonical.write_bytes(b"ordinary")
            staged.extend(self.ordinary_records(job, canonical))
            diagnostics.records.append(Diagnostic("TeX", "fonts", "Ordinary font warning", occurrences=2))
            return pipeline.CompilationResult(2, 5)

        with self.packaging() as (package, publish), \
                patch.object(pipeline, "_compile_one_job", side_effect=compile_job):
            outcome = pipeline.run_jobs_parallel(self.ui, [ordinary, multikey], Mock(), self.cfg, self.inventory)
        package.assert_not_called()
        publish.assert_not_called()
        self.assertEqual([success.job for success in outcome.successes], [ordinary])
        self.assertEqual([failure.job for failure in outcome.failures], [multikey])
        self.assertEqual(outcome.total_warnings, 2)
        self.assertEqual(self.inventory.read().artifacts, (Artifact(ArtifactKind.PDF, canonical.name),))

    def test_scheduler_isolates_fake_compile_inventory_until_final_success(self) -> None:
        failed, successful = self.job(), self.job("charango")
        provisional = threading.Event()
        inspected = threading.Event()
        failed_record = Artifact(ArtifactKind.PDF, f"{build_job_basename(failed)}.pdf")
        successful_record = Artifact(ArtifactKind.PDF, f"{build_job_basename(successful)}.pdf")
        before = self.inventory.read()

        def compile_job(ui, assets, cfg, job, staged, *, diagnostics):
            if job == failed:
                staged.append(failed_record)
                self.assertEqual(self.inventory.read(), before)
                provisional.set()
                self.assertTrue(inspected.wait(5), "other worker never inspected provisional state")
                raise pipeline.CompileError("failed after provisional publication")
            self.assertTrue(provisional.wait(5), "failed worker never staged publication")
            self.assertEqual(staged, [])
            staged.append(successful_record)
            self.assertEqual(self.inventory.read(), before)
            inspected.set()
            return pipeline.CompilationResult(0, 5)

        with patch.object(pipeline, "_compile_one_job", side_effect=compile_job):
            outcome = pipeline.run_jobs_parallel(
                self.ui, [failed, successful], Mock(), replace(self.cfg, max_parallel=2), self.inventory,
            )
        self.assertEqual([record.job for record in outcome.errors], [failed])
        self.assertEqual([record.job for record in outcome.successes], [successful])
        self.assertEqual(outcome.blocked, [])
        self.assertEqual(self.inventory.read().records, before.records + (successful_record,))

    def test_parallel_packaging_does_not_read_uninventoried_stale_json(self) -> None:
        ordinary, multikey = self.job(), self.job(multikey=True)
        directory = self.result / "json"
        directory.mkdir()
        stale = directory / (build_job_basename(ordinary) + ".json")
        stale.write_text("stale invalid JSON")
        canonical = self.result / (build_job_basename(ordinary) + ".pdf")
        def compile_job(ui, assets, cfg, job, staged, *, diagnostics):
            if job.multikey:
                self.write_manifest(job)
            else:
                canonical.write_bytes(b"ordinary")
                staged.extend(self.ordinary_records(job, canonical))
            diagnostics.records.append(Diagnostic("TeX", "fonts", "Compile warning", occurrences=3))
            return pipeline.CompilationResult(3, 5)

        with self.packaging() as (package, publish), \
                patch.object(pipeline, "_compile_one_job", side_effect=compile_job):
            publish.return_value = PublishedPackage([build_job_basename(multikey) + "_RANGES.json"], True)
            outcome = pipeline.run_jobs_parallel(self.ui, [ordinary, multikey], Mock(), self.cfg, self.inventory)
        package.assert_called_once()
        publish.assert_called_once()
        self.assertEqual(outcome.failures, [])
        self.assertEqual(stale.read_text(), "stale invalid JSON")
        self.assertEqual(outcome.total_warnings, 6)

    def test_parallel_packaging_failure_does_not_commit_companion(self) -> None:
        for failure_stage in ("package", "publish", "after-publication"):
            with self.subTest(stage=failure_stage):
                ordinary, multikey = self.job(), self.job(multikey=True)
                canonical = self.result / (build_job_basename(ordinary) + ".pdf")
                output = self.result / "multikey"
                output.mkdir(exist_ok=True)
                old_index = output / (build_job_basename(multikey) + "_RANGES.json")
                old_index.write_text("stale index")
                directory = self.result / "json"
                directory.mkdir(exist_ok=True)
                ordinary_json = directory / (build_job_basename(ordinary) + ".json")
                original = '{"book_info": {"maintitle": "Ordinary"}}'

                def compile_job(ui, assets, cfg, job, staged, *, diagnostics,
                                canonical=canonical, ordinary_json=ordinary_json, original=original):
                    if job.multikey:
                        self.write_manifest(job)
                    else:
                        canonical.write_bytes(b"ordinary")
                        ordinary_json.write_text(original)
                        staged.extend(self.ordinary_records(job, canonical, ordinary_json))
                    diagnostics.records.append(Diagnostic("TeX", "fonts", "Compiler font warning", occurrences=3))
                    return pipeline.CompilationResult(3, 5)

                inventory = self.new_inventory("packaging-error")
                try:
                    with self.packaging() as (package, publish), \
                            patch.object(pipeline, "_compile_one_job", side_effect=compile_job):
                        if failure_stage == "after-publication":
                            def publish_index(*args, old_index=old_index):
                                old_index.write_text("{}")
                                return PublishedPackage([old_index.name], True)

                            publish.side_effect = publish_index
                            failing = multikey_publish.remove_legacy_outputs
                        else:
                            failing = package if failure_stage == "package" else publish
                        failing.side_effect = ValueError("invalid range package")
                        outcome = pipeline.run_jobs_parallel(self.ui, [ordinary, multikey], Mock(), self.cfg, inventory)
                        failing.assert_called_once()
                    package.assert_called_once()
                    if failure_stage == "package":
                        publish.assert_not_called()
                    else:
                        publish.assert_called_once()
                    self.assertEqual([success.job for success in outcome.successes], [ordinary])
                    self.assertEqual([failure.job for failure in outcome.failures], [multikey])
                    self.assertIn("invalid range package", outcome.failures[0].reason)
                    self.assertEqual(outcome.total_warnings, 6)
                    self.assertEqual(outcome.blocked, [])
                    self.assertEqual([record.job for record in outcome.errors], [multikey])
                    self.assertEqual(outcome.errors[0].warning_count, 3)
                    self.assertIsNotNone(outcome.errors[0].log_path)
                    if failure_stage == "after-publication":
                        self.assertEqual(old_index.read_text(), "{}")
                    else:
                        self.assertFalse(old_index.exists())
                    self.assertEqual(canonical.read_bytes(), b"ordinary")
                    self.assertEqual(ordinary_json.read_text(), original)
                    snapshot = inventory.read()
                    pdf, metadata, receipt = self.ordinary_records(ordinary, canonical, ordinary_json)
                    self.assertEqual(snapshot.artifacts, (pdf, metadata))
                    self.assertEqual(snapshot.receipts(OrdinaryReceipt), {canonical.name: receipt})
                    self.assertEqual(snapshot.receipts(CompanionReceipt), {})
                    released = JobLock(multikey.compile_dir)
                    released.acquire()
                    released.release()
                finally:
                    inventory.path.unlink()

    def test_packaging_failure_uses_compilation_next_step_and_releases_lock(self) -> None:
        ordinary, multikey = self.job(), self.job(multikey=True)
        basename = build_job_basename(multikey)
        manifest = multikey.compile_dir / f"{basename}.ulsbs-multikey.json"
        canonical = self.result / (build_job_basename(ordinary) + ".pdf")
        canonical.write_bytes(b"ordinary")
        self.inventory.commit_job(self.ordinary_records(ordinary, canonical))
        before = self.inventory.read()
        staged = []

        def latex(*args, pass_no, draftmode, diagnostics):
            manifest.write_text('{"has_multikey_info": true, "multikey_info": {"songs": []}}')
            (multikey.compile_dir / f"{basename}.pdf").write_bytes(b"%PDF-test")
            log = multikey.compile_dir / f"pass{pass_no}.log"
            log.write_text("LaTeX Font Warning: Font warning.\n\n" * 3, encoding="utf-8")
            diagnostics.track(ToolLog(log, "TeX", "draft" if draftmode else "typeset",
                                      "lualatex", multikey.compile_dir))
            return log, 4

        with self.packaging() as (package, publish), \
                patch.object(pipeline, "prepare_compile_dir"), \
                patch.object(pipeline, "build_include_paths", return_value=({}, [], [])), \
                patch.object(pipeline, "step_lilypond_book", return_value=(
                    multikey.compile_dir / f"{basename}.tex", self.doc, 2)), \
                patch.object(pipeline, "step_lualatex_pass", side_effect=latex), \
                patch.object(pipeline, "step_lualatex_convergence", side_effect=lambda *args, diagnostics: args[-2:]), \
                patch.object(pipeline, "step_pdf_fonts", return_value=7) as fonts:
            def fail(*args, **kwargs):
                fonts.assert_called_once()
                contender = JobLock(multikey.compile_dir)
                with self.assertRaisesRegex(RuntimeError, "Locked"):
                    contender.acquire()
                raise ValueError("invalid range package")

            package.side_effect = fail
            compilation = pipeline.compile_one_job(self.ui, Mock(), self.cfg, multikey, self.inventory)
            self.assertEqual((compilation.warning_count, compilation.next_step), (3, 7))
            self.assertEqual([(item.category, item.log_path.name, item.occurrences)
                              for item in compilation.diagnostics], [("fonts", "pass3.log", 3)])
            package.assert_not_called()
            self.ui.success_line.assert_not_called()
            released = JobLock(multikey.compile_dir)
            released.acquire()
            released.release()
            with self.assertRaisesRegex(pipeline.CompileError, "invalid range package") as error:
                pipeline.finish_multikey_job(self.ui, self.cfg, multikey, ordinary, compilation, self.inventory, staged)
            publish.assert_not_called()
            self.ui.success_line.assert_not_called()
        self.assertEqual(error.exception.log_path, multikey.compile_dir / "07_multikey-ranges.log")
        self.assertIn("invalid range package", error.exception.log_path.read_text())
        self.assertEqual(error.exception.diagnostics, compilation.diagnostics)
        self.assertEqual(staged, [])
        self.assertEqual(self.inventory.read(), before)
        lock = JobLock(multikey.compile_dir)
        lock.acquire()
        lock.release()

    def test_song_id_requirement_is_defined_before_documentclass(self) -> None:
        for required in (False, True):
            job = self.job(multikey=True)
            output = pipeline.make_variant_tex(job, replace(self.cfg, multikey_require_song_ids=required))
            text = output.read_text(encoding="utf-8")
            macro = r"\newcommand{\ulPdfTranspositionRequireSongIds}{" + str(required).lower() + "}"
            self.assertLess(text.index(macro), text.index(r"\documentclass"))

    def test_job_details_are_verbose_only_and_report_effective_outputs(self) -> None:
        for variant, multikey, verbose, enabled, optional in product(
            ("default", "lyric", "charango", "bassclef"), (False, True),
            (False, True), (False, True), (False, True),
        ):
            if variant == "lyric" and multikey:
                continue
            with self.subTest(variant=variant, multikey=multikey, verbose=verbose,
                              enabled=enabled, optional=optional):
                job = self.job(variant, multikey)
                cfg = replace(
                    self.cfg, verbose=verbose, create_printouts=enabled, coverimage=enabled,
                    json=enabled, midifiles=enabled, audiofiles=True,
                    midifiles_allow_for_optional_variants=optional,
                    audiofiles_allow_for_optional_variants=optional,
                )
                self.ui.reset_mock()
                with patch.object(pipeline, "prepare_compile_dir"), \
                        patch.object(pipeline, "which", return_value="/bin/pdftoppm"), \
                        patch.object(pipeline, "make_variant_tex", side_effect=RuntimeError("stop")):
                    with self.assertRaisesRegex(RuntimeError, "stop"):
                        pipeline.compile_one_job(self.ui, Mock(), cfg, job, self.inventory)
                if not verbose:
                    self.ui.debug_line.assert_not_called()
                    continue
                self.assertEqual(self.ui.debug_line.call_count, 1)
                source, outputs = self.ui.debug_line.call_args.args[0].split("\nOutputs:", 1)
                directory = self.result / RESULT_MULTIKEY_SUBDIRNAME if multikey else self.result
                artifact = (f"Index: {directory / (build_job_basename(job) + '_RANGES.json')}"
                            if multikey else f"PDF: {directory / (build_job_basename(job) + '.pdf')}")
                for detail in (f"Source: {self.doc}", f"variant: {variant}",
                               f"edition: {'multikey' if multikey else 'standard'}",
                               f"compile: {job.compile_dir}", artifact):
                    self.assertIn(detail, source)
                midi, audio = pipeline._midi_audio_enabled(cfg, job)
                self.assertIn(f"printouts={not multikey and enabled}", outputs)
                self.assertIn(f"MIDI={midi}, audio={audio}", outputs)
                self.assertIn(f"JSON={'range index' if multikey else enabled}", outputs)
                self.assertIn(f"covers={not multikey and enabled}", outputs)
                layers = cfg.multikey_books and multikey
                self.assertIn(f"layers={layers}", outputs)
                self.assertEqual("strict IDs=" in outputs, layers)
                self.assertEqual("layer UI=" in outputs, layers)

    def test_startup_paths_use_host_locations_and_artifact_has_its_own_line(self) -> None:
        for in_container, multikey in product((False, True), repeat=2):
            with self.subTest(in_container=in_container, multikey=multikey):
                root = Path("/songbook-data") if in_container else self.root
                paths = SimpleNamespace(project_root=root, host_project_root=self.root,
                                        result_dir=root / "result")
                cfg = replace(self.cfg, verbose=True, use_container=in_container,
                              runtime=SimpleNamespace(project_paths=paths, in_container=in_container))
                job = Job(root / self.doc.name, self.doc.stem, "default",
                          root / "temp" / "book" / "default", multikey)
                self.ui.reset_mock()
                with patch.object(pipeline, "which", return_value=None):
                    pipeline._announce_compilation(self.ui, cfg, job)
                settings, = self.ui.debug_line.call_args.args
                lines = settings.splitlines()
                self.assertEqual(len(lines), 3)
                self.assertTrue(lines[0].startswith(f"Source: {self.doc}"))
                self.assertIn(f"compile: {self.root / 'temp/book/default'}", lines[0])
                directory = self.result / RESULT_MULTIKEY_SUBDIRNAME if multikey else self.result
                artifact = directory / (build_job_basename(job) + ("_RANGES.json" if multikey else ".pdf"))
                self.assertEqual(lines[1], f"{'Index' if multikey else 'PDF'}: {artifact}")
                self.assertTrue(lines[2].startswith("Outputs:"))
                self.assertNotIn("/songbook-data/", settings)

    def test_deployment_skips_full_multikey_master_records_and_preserves_unowned_artifacts(self) -> None:
        (self.result / RESULT_MULTIKEY_SUBDIRNAME).mkdir()
        (self.result / "json").mkdir()
        old_result = self.result / "book_MULTIKEY_A5.pdf"
        old_deploy = self.deploy / old_result.name
        old_result.write_bytes(b"old result")
        old_deploy.write_bytes(b"old deploy")
        artifacts = [
            Artifact(ArtifactKind.PDF, "book_A5.pdf"),
            Artifact(ArtifactKind.RANGE, "book_MULTIKEY_A5.pdf"),
            Artifact(ArtifactKind.RANGE, "book_NODEPLOY_MULTIKEY_A5.pdf"),
            Artifact(ArtifactKind.JSON, "book_A5.json"),
        ]
        for artifact in artifacts:
            directory = self.result
            data = artifact.name.encode()
            if artifact.kind == ArtifactKind.RANGE:
                directory /= RESULT_MULTIKEY_SUBDIRNAME
            elif artifact.kind == ArtifactKind.JSON:
                directory /= "json"
                data = b'{"book_info": {"maintitle": "Ordinary"}}'
            (directory / artifact.name).write_bytes(data)
        self.inventory.commit_job(artifacts)
        deploy_results(self.ui, self.cfg, self.inventory)
        self.assertEqual(
            {path.name for path in self.deploy.iterdir()},
            {"book_A5.pdf", "book_MULTIKEY_A5.pdf", "json"},
        )
        self.assertEqual(old_result.read_bytes(), b"old result")
        self.assertEqual(old_deploy.read_bytes(), b"old deploy")
        self.assertFalse((self.deploy / "multikey").exists())
        self.assertEqual(
            (self.deploy / "json" / "book_A5.json").read_bytes(),
            (self.result / "json" / "book_A5.json").read_bytes(),
        )


@unittest.skipUnless(shutil.which("lualatex") and shutil.which("qpdf"), "PDF tools unavailable")
class ConventionalManualBuildTests(unittest.TestCase):
    def test_explicit_layer_capability_is_independent_of_identity_and_visible_ink(self) -> None:
        from test_pdf_transposition_layers import PdfStructure, rendered_pages, words_and_geometry
        from test_tex_integration import compile_fixture

        for variant, entry in (
            ("default", r"\documentclass{ulsbs-songbook}"),
            ("bassclef", r"\documentclass[variants={default,bassclef}]{ulsbs-songbook}"),
            ("lyric", r"\documentclass[variants={default,lyric}]{ulsbs-songbook}"),
            ("default", r"\documentclass{book}\usepackage{ulsbs}"),
        ):
            results = {}
            for enabled, ink in ((True, True), (False, True), (True, False)):
                with self.subTest(entry=entry, enabled=enabled, ink=ink):
                    # Manual layers are not a registry-selected compiler edition.
                    source = (pipeline.MULTIKEY_DISABLED_FALLBACK_TEX
                              + rf"\def\ulPdfTranspositionLayers{{{str(enabled).lower()}}}"
                              + (rf"\def\ulBuildVariant{{{variant}}}" if variant != "default" else "")
                              + entry + r"""
\makeatletter
\typeout{LAYER-EARLY:\ifulsbs@pdflayers on\else off\fi}
\ulShowChords{false}\ulShowBeats{false}\ulShowLilypond{false}\ulShowKey{false}
""" + rf"\ulShowNotes{{{str(ink).lower()}}}" + r"""
% Late renewal is deliberately too late to change imports or layer capability.
\renewcommand\ulPdfTranspositionLayers{false}
\begin{document}
\ulSongColumns{1}\ulSongPosition{0}
\ulIfVariant{VARIANT}{}{\errmessage{Wrong immutable identity}}
\begin{ulSongs}{}\beginsong{Independent layers}[id={explicit-layers},key={C}]
\beginverse*\[<C>]Opening anchor.\endverse
{\notesoff\beginverse*\[<D>]Hidden anchor.\endverse}
\beginverse*\[<E>]Restored anchor.\endverse
\endsong\end{ulSongs}
\typeout{LAYER-FINAL:\ifulsbs@pdflayers on\else off\fi}
\end{document}
""".replace("VARIANT", variant))
                    status = "source-effects.ulsbs-multikey.json"
                    artifacts = {status: None}
                    output, pdf = compile_fixture(
                        "source-effects", files={"source-effects.tex": source.encode()},
                        multikey=None, passes=3, draft_passes=1, artifacts=artifacts,
                    )
                    state = "on" if enabled else "off"
                    self.assertIn(f"LAYER-EARLY:{state}", output)
                    self.assertIn(f"LAYER-FINAL:{state}", output)
                    self.assertEqual("ocgx2.sty" in output, enabled)
                    envelope = json.loads(artifacts[status])
                    self.assertIs(envelope["has_multikey_info"], enabled)
                    structure = PdfStructure(pdf)
                    if enabled and ink:
                        self.assertEqual(set(structure.names.values()), {
                            f"ulsbs:transpose:v1:id:explicit-layers:t{offset:02d}"
                            for offset in range(12)
                        })
                        songs = envelope["multikey_info"]["songs"]
                        self.assertEqual(len(songs), 1)
                        self.assertIsNotNone(songs[0]["anchor"])
                        self.assertEqual(songs[0]["layer_page_indices"], [0])
                        selected = structure.selected_pdf(pdf, {1: 2})
                        self.assertNotEqual(rendered_pages(selected), rendered_pages(pdf))
                        anchors = {"Opening", "Hidden", "Restored", "anchor."}
                        self.assertEqual(
                            [row for row in words_and_geometry(pdf) if row[1] in anchors],
                            [row for row in words_and_geometry(selected) if row[1] in anchors],
                        )
                    else:
                        self.assertEqual(structure.layers, {})
                        self.assertNotIn("/OCProperties", structure.catalog)
                        if enabled:
                            self.assertEqual(envelope["multikey_info"]["songs"], [])
                        else:
                            self.assertIsNone(envelope["multikey_info"])
                    results[enabled, ink] = pdf
            self.assertEqual(rendered_pages(results[True, True]), rendered_pages(results[False, True]))
            self.assertEqual(words_and_geometry(results[True, True]), words_and_geometry(results[False, True]))

    def test_generated_fallback_reports_source_opt_out_and_generic_class_disabled(self) -> None:
        from test_pdf_transposition_layers import PdfStructure
        from test_tex_integration import FIXTURES, compile_fixture

        for name, source_mode in (
            ("repeat-basic", "\\def\\ulPdfTranspositionLayers{false}\n"),
            ("multikey-disabled-generic", ""),
        ):
            with self.subTest(source=name):
                original = (FIXTURES / f"{name}.tex").read_bytes()
                artifact_name = f"{name}.ulsbs-multikey.json"
                artifacts = {artifact_name: None}
                _, pdf = compile_fixture(
                    name, preamble=pipeline.MULTIKEY_DISABLED_FALLBACK_TEX + source_mode,
                    passes=3, draft_passes=1, artifacts=artifacts,
                    files={artifact_name: b'{"has_multikey_info": true, "multikey_info": {}}'},
                )
                self.assertEqual(json.loads(artifacts[artifact_name]),
                                 {"has_multikey_info": False, "multikey_info": None})
                structure = PdfStructure(pdf)
                self.assertNotIn("/OCProperties", structure.catalog)
                self.assertNotIn("/Metadata", structure.catalog)
                self.assertEqual((FIXTURES / f"{name}.tex").read_bytes(), original)

    def test_generated_fallback_leaves_enabled_style_finisher_unchanged(self) -> None:
        from test_tex_integration import compile_fixture

        artifact_name = "repeat-basic.ulsbs-multikey.json"
        artifacts = {artifact_name: None}
        compile_fixture("repeat-basic", preamble=pipeline.MULTIKEY_DISABLED_FALLBACK_TEX,
                        passes=3, draft_passes=1, artifacts=artifacts)
        envelope = json.loads(artifacts[artifact_name])
        self.assertIs(envelope["has_multikey_info"], True)
        self.assertIsInstance(envelope["multikey_info"], dict)

    def test_bare_style_defaults_to_conventional_pdf(self) -> None:
        from test_pdf_transposition_layers import PdfStructure
        from test_tex_integration import compile_fixture

        _, pdf = compile_fixture("pdf-transposition-layout", multikey=None, passes=2)
        structure = PdfStructure(pdf)
        self.assertEqual(structure.layers, {})
        self.assertNotIn("/OCProperties", structure.catalog)


if __name__ == "__main__":
    unittest.main()
