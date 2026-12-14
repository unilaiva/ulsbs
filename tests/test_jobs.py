# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Variant selection, multikey companions, filenames, and UI labels."""

from __future__ import annotations

from contextlib import redirect_stdout
from io import StringIO
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ulsbs import cli, pipeline, toolchain
from ulsbs.config import Config
from ulsbs.constants import MULTIKEY_FNAMEPART, RESULT_TYPE_MULTIKEY_PDF
from ulsbs.diagnostics import JobDiagnostics
from ulsbs.jobs import Job, build_job_basename, build_job_queue as plan_jobs, build_variant_basename
from ulsbs.ui import UI


def build_job_queue(cfg):
    """Use the shared test settings as explicit planner inputs."""
    return plan_jobs(songbooks=cfg.songbooks, variants=cfg.variants, multikey_books=cfg.multikey_books,
                     output_options=cfg.output_options, temp_dir=cfg.runtime.project_paths.project_root / "temp")


class MultikeyJobTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.doc = self.root / "book_A5.tex"
        self.source = (
            "\\documentclass[variants={lyric,default,charango,bassclef},"
            "subtitle={A, B}]{ulsbs-songbook}\n"
        )
        self.doc.write_text(self.source, encoding="utf-8")
        self.cfg = replace(
            Config(),
            multikey_books=True,
            songbooks=(self.doc,),
            runtime=SimpleNamespace(project_paths=SimpleNamespace(project_root=self.root)),
        )

    def test_expansion_matrix_and_isolated_directories(self) -> None:
        for multikey in (False, True):
            for selection in ("all", ("default",), ("lyric",), ("bassclef", "default")):
                with self.subTest(multikey=multikey, selection=selection):
                    self.assert_queue(multikey, selection)
        self.assertEqual(self.doc.read_text(encoding="utf-8"), self.source)

    def assert_queue(self, multikey, selection):
        """Compare selected identities and registry-supported edition expansion."""
        jobs = build_job_queue(replace(
            self.cfg, multikey_books=multikey, variants=selection,
        ))
        variants = [name for name in ("default", "lyric", "charango", "bassclef")
                    if selection == "all" or name in selection]
        expected = [(variant, False) for variant in variants]
        if multikey:
            expected.extend((variant, True) for variant in variants if variant != "lyric")
        self.assertEqual([(job.variant, job.multikey) for job in jobs], expected)
        self.assertEqual(len({job.compile_dir for job in jobs}), len(jobs))
        self.assertEqual(len({build_job_basename(job) for job in jobs}), len(jobs))
        for job in jobs:
            edition_dir = job.variant + ("-multikey" if job.multikey else "")
            self.assertEqual(
                job.compile_dir.relative_to(self.root / "temp").parts,
                (self.doc.stem, edition_dir),
            )

    def test_subsets_follow_declaration_order_without_adding_default(self) -> None:
        self.doc.write_text(
            r"\documentclass[variants={bassclef,lyric,default,charango}]{ulsbs-songbook-custom}",
            encoding="utf-8",
        )
        for selection, expected in (
            ("all", ["default", "bassclef", "lyric", "charango"]),
            (("charango", "lyric"), ["lyric", "charango"]),
            (("bassclef",), ["bassclef"]),
        ):
            jobs = build_job_queue(replace(self.cfg, variants=selection, multikey_books=False))
            self.assertEqual([job.variant for job in jobs], expected)

    def test_collection_intersections_and_unmatched_requests_fail_before_outputs(self) -> None:
        other = self.root / "other.tex"
        other.write_text(r"\documentclass{ulsbs-songbook}", encoding="utf-8")
        cfg = replace(self.cfg, songbooks=(other, self.doc), variants=("lyric", "bassclef"))
        jobs = build_job_queue(cfg)
        self.assertEqual([job.variant for job in jobs], ["lyric", "bassclef", "bassclef"])
        self.assertTrue(all(job.doc_tex_abs == self.doc for job in jobs))
        from ulsbs.cli import print_variant_selections

        ui = UI(use_colors=False)
        with patch.object(ui, "info_line") as info:
            print_variant_selections(ui, cfg, jobs)
        self.assertEqual([call.args[0] for call in info.call_args_list], [
            "[other] selected: <none>; skipped: lyric, bassclef (unavailable)",
            "[book_A5] selected: lyric, bassclef",
        ])
        for docs in ((other,), (other, self.doc)):
            other.write_text(r"\documentclass{ulsbs-songbook}", encoding="utf-8")
            self.doc.write_text(r"\documentclass{ulsbs-songbook}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unavailable variants|available in none"):
                build_job_queue(replace(cfg, songbooks=docs))
        self.assertFalse((self.root / "temp").exists())

    def test_variant_selection_uses_job_label_colors(self) -> None:
        from ulsbs.cli import print_variant_selections

        jobs = build_job_queue(self.cfg)
        with patch.dict(os.environ, {"NO_COLOR": ""}), patch.object(
            UI, "_terminal_supports_colors", return_value=True,
        ):
            ui = UI()
        with patch.object(ui, "info_line") as info:
            print_variant_selections(ui, self.cfg, jobs)

        label = ui.fmt_doc(jobs[0]).split(":", 1)[0] + f"]{ui.C_RESET}"
        info.assert_called_once_with(
            f"{label} selected: {ui.C_GREEN}default{ui.C_RESET}, "
            f"{ui.C_YELLOW}lyric{ui.C_RESET}, {ui.C_MAGENTA}charango{ui.C_RESET}, "
            f"{ui.C_BROWN}bassclef{ui.C_RESET}"
        )

    def test_invalid_availability_and_selection_fail_before_outputs(self) -> None:
        for option in ("{}", "{lyric}", "{default,lyrics}", "{default,default}", r"\names"):
            self.doc.write_text(
                r"\documentclass[variants=" + option + "]{ulsbs-songbook}", encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                build_job_queue(self.cfg)
        for selection in (("lyrics",), ("default", "default"), ()):
            with self.assertRaises(ValueError):
                build_job_queue(replace(self.cfg, variants=selection))
        self.assertFalse((self.root / "temp").exists())

    def test_package_defaults_create_only_ordinary_jobs(self) -> None:
        cfg = replace(Config(), songbooks=(self.doc,), runtime=self.cfg.runtime)
        jobs = build_job_queue(cfg)
        self.assertEqual([(job.variant, job.multikey) for job in jobs], [
            ("default", False), ("lyric", False), ("charango", False), ("bassclef", False),
        ])

    def test_omission_and_legacy_markers_do_not_enable_companions(self) -> None:
        for marker in (
            "", "% ULSBS-EXTRA-VARIANTS: bassclef", "% ULSBS-EXTRA-VARIANTS: charango",
        ):
            with self.subTest(marker=marker):
                source = "\\documentclass{ulsbs-songbook}\n" + marker + "\n"
                self.doc.write_text(source, encoding="utf-8")
                jobs = build_job_queue(self.cfg)
                self.assertEqual([job.variant for job in jobs], ["default", "default"])
                self.assertEqual(self.doc.read_text(encoding="utf-8"), source)

    def test_non_songbook_does_not_gain_optional_variants(self) -> None:
        self.doc.write_text(
            "\\documentclass{article}\n% ULSBS-EXTRA-VARIANTS: charango,bassclef\n",
            encoding="utf-8",
        )
        jobs = build_job_queue(self.cfg)
        self.assertEqual([(job.variant, job.multikey) for job in jobs], [
            ("default", False),
        ])

    def test_multiple_documents_have_independent_unique_directories(self) -> None:
        other = self.root / "other_A4.tex"
        other.write_text(self.source, encoding="utf-8")
        jobs = build_job_queue(replace(self.cfg, songbooks=(self.doc, other)))
        self.assertEqual(len(jobs), 14)
        self.assertEqual(len({job.compile_dir for job in jobs}), 14)
        for doc in (self.doc, other):
            selected = [job for job in jobs if job.doc_tex_abs == doc]
            self.assertEqual([job.multikey for job in selected], [False] * 4 + [True] * 3)

    def test_multikey_stem_can_match_an_ordinary_document(self) -> None:
        """A shared stem is safe when the jobs own different publication paths."""
        other = self.root / "book_A5_MULTIKEY.tex"
        other.write_text("\\documentclass{article}\n", encoding="utf-8")
        for json in (False, True):
            with self.subTest(json=json):
                cfg = replace(self.cfg, songbooks=(self.doc, other), json=json)
                jobs = build_job_queue(cfg)
                matching = [job for job in jobs if job.edition.basename == "book_A5_MULTIKEY"]
                self.assertEqual({job.edition.primary.as_posix() for job in matching}, {
                    "book_A5_MULTIKEY.pdf", "multikey/book_A5_MULTIKEY_RANGES.json",
                })
                reservations = [set(job.planned_outputs.reservations()) for job in matching]
                self.assertTrue(reservations[0].isdisjoint(reservations[1]))
                self.assertFalse((self.root / "temp").exists())

    def test_planned_paths_cover_all_public_products_and_only_opted_in_media(self) -> None:
        cfg = replace(self.cfg, midifiles_allow_for_optional_variants=True)
        jobs = {(job.variant, job.multikey): job for job in build_job_queue(cfg)}
        ordinary = jobs["charango", False].planned_outputs
        self.assertEqual({path.as_posix() for path in ordinary.reservations()}, {
            "book_CHARANGO_A5.pdf", "book_CHARANGO_A5.synctex.gz", "json/book_CHARANGO_A5.json",
            "printouts/printout-BOOKLET_book_CHARANGO_A5-on-A4-doublesided-needs-cutting.pdf",
            "printouts/printout-EASY_book_CHARANGO_A5-on-A4-sidebyside-simple.pdf",
            "images/book_CHARANGO_A5.png", "images/book_CHARANGO_A5_MODIFIED.png",
            "midi/book_CHARANGO_A5",
        })
        self.assertEqual(jobs["default", False].planned_outputs.audio,
                         Path("audio/book_A5"))
        companion = jobs["charango", True].planned_outputs
        default = jobs["default", True].planned_outputs
        self.assertEqual(companion.reservations(), (Path("multikey/book_CHARANGO_A5_MULTIKEY_RANGES.json"),))
        self.assertEqual(companion.family.range_name(1, 50), "book_CHARANGO_A5_MULTIKEY_RANGE_1-50.pdf")
        self.assertNotEqual(companion.family.range_name(1, 50), default.family.range_name(1, 50))
        off = replace(cfg, create_printouts=False, json=False, coverimage=False, midifiles=False,
                      audiofiles=False, synctex=False)
        off_jobs = {(job.variant, job.multikey): job for job in build_job_queue(off)}
        self.assertEqual(off_jobs["charango", False].planned_outputs.reservations(), (Path("book_CHARANGO_A5.pdf"),))
        self.assertEqual(off_jobs["charango", True].planned_outputs, companion)

    def test_modified_cover_collision_is_static_but_disabled_cover_does_not_reserve(self) -> None:
        other = self.root / "book_A5_MODIFIED.tex"
        other.write_text(r"\documentclass{article}", encoding="utf-8")
        cfg = replace(self.cfg, songbooks=(self.doc, other), variants=("default",))
        with patch.object(pipeline, "which", side_effect=AssertionError("probing while planning")):
            with self.assertRaisesRegex(ValueError, r"Output filename collision.*images/book_A5_MODIFIED\.png"):
                build_job_queue(cfg)
            self.assertEqual(len(build_job_queue(replace(cfg, coverimage=False))), 3)
        self.assertFalse((self.root / "temp").exists())

    def test_optional_tools_can_skip_without_changing_planned_paths(self) -> None:
        cfg = replace(self.cfg, runtime=SimpleNamespace(
            project_paths=SimpleNamespace(project_root=self.root, result_dir=self.root / "result"),
        ))
        job = build_job_queue(cfg)[0]
        outputs = job.planned_outputs
        self.assertTrue(outputs.printouts)
        self.assertIsNotNone(outputs.modified_cover)
        records = []
        with patch.object(pipeline, "which", return_value=None), patch.object(pipeline, "run_cmd") as run:
            diagnostics = JobDiagnostics()
            self.assertEqual(pipeline.step_context_printouts(
                Mock(), cfg, job, job.edition.basename, {}, 2, records, diagnostics=diagnostics), 2)
            self.assertEqual(pipeline.step_coverimage_extraction(
                Mock(), cfg, job, job.edition.basename, {}, 2, records, diagnostics=diagnostics), 2)
        run.assert_not_called()
        self.assertEqual(records, [])
        self.assertIs(job.planned_outputs, outputs)
        self.assertFalse((self.root / "result").exists())

    def test_multikey_index_collisions_are_checked_without_json_export(self) -> None:
        # Duplicate only the multikey jobs to isolate their mandatory index path.
        from unittest.mock import patch

        job = Job(self.doc, self.doc.stem, "default", self.root / "default", multikey=True)
        for json in (False, True):
            with self.subTest(json=json):
                with patch("ulsbs.jobs.replace", return_value=job):
                    with self.assertRaisesRegex(
                        ValueError, r"Output filename collision.*multikey/book_A5_MULTIKEY_RANGES\.json"
                    ):
                        build_job_queue(replace(self.cfg, json=json))

    def test_variant_cannot_overwrite_another_selected_document(self) -> None:
        other = self.root / "book_CHARANGO_A5.tex"
        other.write_text("\\documentclass{article}\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, r"Output filename collision.*book_CHARANGO_A5\.pdf"):
            build_job_queue(replace(
                self.cfg, songbooks=(self.doc, other), multikey_books=False,
            ))

    def test_same_stem_in_different_directories_is_rejected(self) -> None:
        nested = self.root / "nested"
        nested.mkdir()
        other = nested / self.doc.name
        other.write_text(self.source, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, r"Output filename collision.*book_A5\.pdf"):
            build_job_queue(replace(self.cfg, songbooks=(self.doc, other)))

    def test_job_names_keep_standard_names_and_order_markers(self) -> None:
        markers = {
            "default": "", "lyric": "_LYRICS-ONLY",
            "charango": "_CHARANGO", "bassclef": "_BASSCLEF",
        }
        for stem in ("book", "book_A5", "book_A4", "book_NODEPLOY_A5"):
            for variant, marker in markers.items():
                with self.subTest(stem=stem, variant=variant):
                    job = Job(self.doc, stem, variant, self.root / variant)
                    self.assertFalse(job.multikey)
                    self.assertEqual(build_job_basename(job), build_variant_basename(stem, marker))
                    if variant != "lyric":
                        self.assertEqual(
                            build_job_basename(replace(job, multikey=True)),
                            build_variant_basename(stem, marker) + "_MULTIKEY",
                        )

    def test_multikey_constants_use_result_list_width(self) -> None:
        self.assertEqual(MULTIKEY_FNAMEPART, "_MULTIKEY")
        self.assertEqual(RESULT_TYPE_MULTIKEY_PDF.strip(), "MULTIKEYPDF")
        self.assertEqual(len(RESULT_TYPE_MULTIKEY_PDF), 14)

    def test_ui_labels_distinguish_companion_editions(self) -> None:
        ui = UI(use_colors=False)
        for variant in ("default", "charango", "bassclef"):
            with self.subTest(variant=variant):
                job = Job(self.doc, self.doc.stem, variant, self.root / variant)
                self.assertEqual(ui.fmt_doc(job), f"[book_A5:{variant}]")
                self.assertEqual(
                    ui.fmt_doc(replace(job, multikey=True)), f"[book_A5:{variant}:multikey]"
                )


class JobToolPreflightTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.doc = self.root / "book.tex"
        self.doc.write_text(r"\documentclass[variants={default,lyric}]{ulsbs-songbook}", encoding="utf-8")
        (self.root / "ulsbs-config.toml").write_text("multikey-books = true\n", encoding="utf-8")
        self.enterContext(patch.dict(os.environ, {
            "ULSBS_USE_SYSTEM_TMP_FOR_TEMP": "false",
            "ULSBS_INTERNAL_COMPILER_TICKET": "",
            "ULSBS_INTERNAL_RUNNING_IN_CONTAINER": "",
        }))

    def invoke(self, variant: str, *flags: str) -> int:
        with redirect_stdout(StringIO()):
            return cli.main(["--plain-output", "--no-deploy", "--variants", variant,
                             *flags, str(self.doc)])

    def test_compiler_environment_checks_qpdf_only_for_planned_companions(self) -> None:
        def finish(*, jobs, **kwargs):
            return pipeline.ParallelRunResult([pipeline.JobSuccess(job, 0) for job in jobs], [])

        for in_container in (False, True):
            with self.subTest(in_container=in_container), patch.dict(os.environ, {
                "ULSBS_INTERNAL_RUNNING_IN_CONTAINER": "true" if in_container else "",
            }), patch.object(toolchain, "which", return_value="/bin/tool"), patch.object(
                toolchain.importlib.metadata, "version", return_value="10.0.0",
            ), patch.object(toolchain, "qpdf_version", side_effect=FileNotFoundError("qpdf")) as version, \
                    patch.object(cli, "run_jobs_parallel", side_effect=finish) as run:
                flags = () if in_container else ("--no-container",)
                with self.assertRaisesRegex(SystemExit, "qpdf is required for MULTIKEY range packaging"):
                    self.invoke("default", *flags)
                version.assert_called_once_with()
                run.assert_not_called()

                version.reset_mock()
                self.assertEqual(self.invoke("lyric", *flags), 0)
                version.assert_not_called()
                self.assertTrue(run.call_args.kwargs["cfg"].multikey_books)
                self.assertEqual([(job.variant, job.multikey) for job in run.call_args.kwargs["jobs"]],
                                 [("lyric", False)])

    def test_delegating_host_does_not_probe_build_tools(self) -> None:
        with patch.object(cli, "run_self_in_container", return_value=0) as delegate, \
                patch.object(cli, "require_tools") as require:
            self.assertEqual(self.invoke("default"), 0)
        delegate.assert_called_once()
        require.assert_not_called()


if __name__ == "__main__":
    unittest.main()
