# SPDX-License-Identifier: GPL-3.0-or-later

"""V3 selection, verse, alternate heading, and authoring name migration."""

from __future__ import annotations

import stat
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from ulsbs.tools import migrate_syntax_v3 as migration


LIST = r"\ulIncludeOnlySongIds{alpha,beta,alpha}"
OVERRIDE = r"\ulSelectionSongKey{alpha}{B&dor}"


class MigrateSyntaxV3Tests(unittest.TestCase):
    def assert_conversion(self, source: str, expected: str) -> None:
        result = migration.migrate_text(source)
        self.assertTrue(result.safe, result.diagnostics)
        self.assertEqual(result.text, expected)
        second = migration.migrate_text(result.text)
        self.assertTrue(second.safe, second.diagnostics)
        self.assertEqual(second.text, expected)
        self.assertFalse(second.converted)

    def test_preserves_comments_order_repeats_accidentals_and_layout(self) -> None:
        prefix = ("% preamble\n" + r"\documentclass[variants={default,lyric}]{ulsbs-songbook}"
                  "\n" + r"\ulSelectionNumbering{sequential}" + "\n")
        source = (
            "  \\ulSelectionSongKey{alpha}{~F#mix} % keep this note\n"
            "\\ulIncludeOnlySongIds% next line\n"
            "  { alpha , % preserve first alpha\n"
            "    sclearpage, beta, alpha, gamma, delta, } % list comment\n"
            "% keep this too\n"
            "\\ulSelectionSongKey{beta}{E&dor}\n"
            "\\ulSelectionSongKey{gamma}{D\\shrp{}dor}\n"
            "\\ulSelectionSongKey{delta}{B\\flt m}\n"
        )
        expected = (
            "   % keep this note\n"
            "\\ulIncludeOnlySongIds% next line\n"
            "  { alpha=~F#mix , % preserve first alpha\n"
            "    sclearpage, beta=E&dor, alpha=~F#mix, gamma=D\\shrp{}dor, delta=B\\flt m, } % list comment\n"
            "% keep this too\n"
        )
        suffix = "\\begin{document}\n\\input{songs.tex}\n\\end{document}\n"
        self.assert_conversion(prefix + source + suffix, prefix + expected + suffix)

    def test_direct_body_and_final_line_without_newline(self) -> None:
        self.assert_conversion("\\begin{document}\n" + LIST + "\n" + OVERRIDE,
                               "\\begin{document}\n\\ulIncludeOnlySongIds{alpha=B&dor,beta,alpha=B&dor}\n")

    def test_noop_for_current_syntax_and_opaque_regions(self) -> None:
        source = ("% " + OVERRIDE + "\n\\verb|" + OVERRIDE + "|\n"
                  "\\begin{verbatim}\n" + OVERRIDE + "\n\\end{verbatim}\n"
                  "\\url{https://example.test/" + OVERRIDE + "}\n"
                  "\\lilypond{ " + OVERRIDE + " }\n"
                  r"\ulSelectionSongKeyExtra{literal}\ulIncludeOnlySongIds{alpha=B&,alpha}")
        self.assert_conversion(source, source)

    def test_removes_verse_modifier_without_changing_other_syntax(self) -> None:
        for before, after in (
            (r"\beginverse+", r"\beginverse"),
            (r"\beginverse+[2]", r"\beginverse[2]"),
            (r"\beginverse*+", r"\beginverse*"),
            (r"\beginverse*+[2]\memorize", r"\beginverse*[2]\memorize"),
            (r"\beginverse+Lyrics", r"\beginverse Lyrics"),
            (r"\beginverse +Lyrics", r"\beginverse Lyrics"),
            ("\\beginverse * % keep this\r\n +\r\n[2]", "\\beginverse * % keep this\r\n %\r\n[2]"),
            (r"\beginverse++Lyrics", r"\beginverse\relax+Lyrics"),
            (r"\beginverse+ *Lyrics", r"\beginverse\relax *Lyrics"),
        ):
            with self.subTest(before=before):
                self.assert_conversion(before, after)

    def test_leaves_non_modifier_pluses_untouched(self) -> None:
        legacy = r"\beginverse*+[2]"
        source = (f"% {legacy}\n\\verb|{legacy}|\n"
                  f"\\begin{{lilypond}}\n{legacy}\n\\end{{lilypond}}\n"
                  f"\\url{{https://example.test/{legacy}}}\n"
                  r"\beginverseOther+ \beginverse[2]+ \beginverse\+ \beginverse*"
                  "\n\n+Lyrics\n\\beginverse% comment\n\n+Also lyrics")
        self.assert_conversion(source, source)

    def test_combines_verse_and_selection_migrations_transactionally(self) -> None:
        verse = r"\beginverse*+[2]\endverse"
        self.assert_conversion(LIST + "\n" + OVERRIDE + "\n" + verse,
                               "\\ulIncludeOnlySongIds{alpha=B&dor,beta,alpha=B&dor}\n"
                               r"\beginverse*[2]\endverse")
        source = OVERRIDE + "\n" + verse
        result = migration.migrate_text(source)
        self.assertFalse(result.safe)
        self.assertEqual(result.text, source)

    def test_renames_authoring_commands_and_literal_environment_references(self) -> None:
        self.assert_conversion(
            "\\begin% keep\r\n{ulChordDiagramGrid}[2pt]\r\n"
            r"\gtab{F#}{244222}\ulSpace\ulSpace*[1.5]word\end{ulChordDiagramGrid}"
            r"\renewcommand{\gtabtrans}[2]{\gtab{#1}{#2}}"
            r"\let\oldgrid\ulChordDiagramGrid\let\closegrid\endulChordDiagramGrid"
            r"\AtBeginEnvironment{ulChordDiagramGrid}{}\AddToHook{env/ulChordDiagramGrid/after}{}"
            r"\csname gtabtrans\endcsname\csname endulChordDiagramGrid\endcsname",
            "\\begin% keep\r\n{ulChordBoxGrid}[2pt]\r\n"
            r"\gchordbox{F#}{244222}\lyrspace\lyrspace*[1.5]word\end{ulChordBoxGrid}"
            r"\renewcommand{\ulRenderTransposedChordBox}[2]{\gchordbox{#1}{#2}}"
            r"\let\oldgrid\ulChordBoxGrid\let\closegrid\endulChordBoxGrid"
            r"\AtBeginEnvironment{ulChordBoxGrid}{}\AddToHook{env/ulChordBoxGrid/after}{}"
            r"\csname ulRenderTransposedChordBox\endcsname\csname endulChordBoxGrid\endcsname",
        )

    def test_authoring_renames_ignore_literal_text_and_opaque_regions(self) -> None:
        old = r"\ulSpace* \gtab{C}{X32010} \gtabtrans \begin{ulChordDiagramGrid}"
        source = (f"% {old}\n\\verb+{old}+\n\\url{{{old}}}\n"
                  f"\\begin{{lilypond}}\n{old}\n\\end{{lilypond}}\n"
                  f"\\begin{{verbatim}}\n{old}\n\\end{{verbatim}}\n"
                  f"\\begin{{% join\n verbatim}}\n{old}\n\\end{{verbatim}}\n"
                  f"\\begin{{verbatim*}}\n\\end {{verbatim*}}\n{old}\n\\end{{verbatim*}}\n"
                  f"\\begin{{lily% join\n pond}}\n{old}\n\\end{{lilypond}}\n"
                  r"\texttt{ulChordDiagramGrid}\begin{ulChordDiagramGridOther}"
                  r"\gtabOther\gtabtransOther\ulSpaceOther\makeatletter\gtab@private\makeatother")
        self.assert_conversion(source, source)

    def test_renames_authoring_commands_in_moved_heading(self) -> None:
        self.assert_conversion(r"\beginverse+\altchords{\id{(C) \gtab{C}{X32010}}|C}\ulSpace*",
                               r"\beginverse\altchords[label={\gchordbox{C}{X32010}}, key={C}]{|C}\lyrspace*")

    def test_unsafe_rename_prevents_structural_edits(self) -> None:
        for source, reason in (
            ("\\beginverse+\n\\csname gt% split\nab\\endcsname", "fragmented control-sequence"),
            ("\\begin{ulChordDiagram% split\n Grid}\\gtab{C}{X32010}\\end{ulChordDiagramGrid}",
             "fragmented environment name"),
            ("\\AddToHook{env/ulChordDiagram% split\n Grid/begin}{}\\ulSpace", "fragmented environment name"),
            ("\\ulSpace\n\\verb|unterminated\n\\gtab", "unterminated inline verbatim"),
        ):
            with self.subTest(source=source):
                result = migration.migrate_text(source)
                self.assertFalse(result.safe)
                self.assertEqual(result.text, source)
                self.assertIn(reason, result.diagnostics[0].message)

    def test_lifts_alternate_headings_without_changing_chord_material(self) -> None:
        for before, after in (
            (r"\altchords{\id{(Am)}|Am |\notrans{E}}",
             r"\altchords[key={Am}]{|Am |\notrans{E}}"),
            (r"\altchords{|\id[5]{MK (C/Am)}C |\ac{2}{G}}",
             r"\altchords[color=5, label={MK}, key={C/Am}]{|C |\ac{2}{G}}"),
            (r"\altchords{\id[2]{(B&m) \capo{5}}|B&m}",
             r"\altchords[color=2, label={\capo{5}}, key={B&m}]{|B&m}"),
            (r"\altchords{\id{alt. (F\shrp{}dor) (capo, [2])}|F#}",
             r"\altchords[label={alt. (capo, [2])}, key={F\shrp{}dor}]{|F#}"),
            (r"\altchords{\id{Am \emph{(C)} (take 2)}|Am}",
             r"\altchords[label={Am \emph{(C)} (take 2)}]{|Am}"),
            (r"\altchords{\id{One\ two\\ (C)}|C}",
             r"\altchords[label={One\ two\\}, key={C}]{|C}"),
            (r"\altchords{|C\id{} |G}", r"\altchords[color=1]{|C |G}"),
            (r"\altchords{|\e\id{(C)}C}", r"\altchords[key={C}]{|\e C}"),
            ("\\altchords% outside\r\n{\r\n  \\id% keep\r\n  {(Am)}\r\n  |Am\r\n}",
             "\\altchords[key={Am}]% outside\r\n{\r\n  % keep\r\n  %\r\n  |Am\r\n}"),
        ):
            with self.subTest(before=before):
                self.assert_conversion(before, after)

    def test_alternate_headings_respect_opaque_regions_and_reject_ambiguous_edits(self) -> None:
        legacy = r"\altchords{\id{(C)}|C}"
        source = (f"% {legacy}\n\\verb+{legacy}+\n"
                  f"\\lilypond{{ {legacy} }}\n" + r"\id{unrelated}")
        self.assert_conversion(source, source)
        for source in (r"\altchords{\id{(C)}|C\id[2]{(G)}}",
                       r"\altchords{\id{(C) (G)}|C}",
                       r"\altchords[color=5]{\id{(C)}|C}",
                       r"\altchords{\id[7]{(C)}|C}"):
            with self.subTest(source=source):
                result = migration.migrate_text(source)
                self.assertFalse(result.safe)
                self.assertEqual(result.text, source)

    def test_write_refuses_to_break_explicit_control_space_in_alternate_heading(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "book.tex"
            original = b"\\beginverse+\r\n\\altchords{\\id{Foo\\ (C)}|C}\r\n"
            path.write_bytes(original)
            with redirect_stderr(StringIO()) as errors:
                self.assertEqual(migration.main(["--write", str(path)]), 1)
            self.assertIn(f"{path}:2:12:", errors.getvalue())
            self.assertIn("control-space", errors.getvalue())
            self.assertEqual(path.read_bytes(), original)

    def test_scanner_error_does_not_allow_partial_verse_migration(self) -> None:
        source = "\\beginverse+\n\\verb|unterminated\n\\beginverse*+[2]"
        result = migration.migrate_text(source)
        self.assertFalse(result.safe)
        self.assertEqual(result.text, source)
        self.assertIn("unterminated inline verbatim", result.diagnostics[0].message)

    def test_unsafe_inputs_require_actionable_review_without_edits(self) -> None:
        cases = (
            (OVERRIDE, "exactly one"),
            (LIST + "\n" + OVERRIDE + "\n" + LIST, "exactly one"),
            (LIST + "\n" + OVERRIDE + "\n" + r"\ulIncludeOnlySongs{5}", "exactly one"),
            (r"\ulIncludeOnlySongIds{alpha=C,beta}" + "\n" + OVERRIDE, "existing inline targets"),
            (r"\ulIncludeOnlySongIds{\songIds}" + "\n" + OVERRIDE, "literal comma-separated"),
            (r"\ulIncludeOnlySongIds{alpha" + "\n" + OVERRIDE, "balanced literal"),
            (r"\ulIncludeOnlySongIds{other}" + "\n" + OVERRIDE, "does not appear"),
            (r"\ulIncludeOnlySongIds{sclearpage}" + "\n" +
             r"\ulSelectionSongKey{sclearpage}{D}", "layout directive"),
            (LIST + "\n" + OVERRIDE + "\n" + OVERRIDE, "more than one override"),
            (LIST + "\n" + r"\ulSelectionSongKey{alpha}{\computed}", "literal ID and target"),
            (LIST + "\n" + r"\ulSelectionSongKey{alpha}{D\shrpdor}", "literal ID and target"),
            (LIST + "\n" + r"\ulSelectionSongKey{alpha}{Dinvalid}", "literal ID and target"),
            (LIST + "\n" + r"\ulSelectionSongKey{ alpha }{C}", "literal ID and target"),
            (LIST + "\n" + r"\ulSelectionSongKey{alpha}{C% note" + "\n}", "one-line"),
            (LIST + "\n" + r"\input{other}" + "\n" + OVERRIDE, "adjacent"),
            (LIST + "\n" + OVERRIDE + r"\relax", "trailing comment"),
            (r"\def\myselection{" + "\n" + LIST + "\n" + OVERRIDE + "\n}", "direct initial"),
            (r"\iftrue" + "\n" + LIST + "\n" + OVERRIDE + "\n\\fi", "direct initial"),
            (r"\let\alias=" + "\n" + OVERRIDE + "\n" + LIST, "direct initial"),
            (r"\csname ulSelection% split" + "\nSongKey\\endcsname{alpha}{C}", "named control"),
            (LIST + "\n" + OVERRIDE + "\n" + r"\csname ulIncludeOnlySongIds\endcsname{alpha}",
             "named control"),
        )
        for source, reason in cases:
            with self.subTest(source=source):
                result = migration.migrate_text(source)
                self.assertFalse(result.safe)
                self.assertEqual(result.text, source)
                self.assertIn(reason, result.diagnostics[0].message)
                self.assertIn(r"\ulIncludeOnlySongIds{id=target,...}", result.diagnostics[0].message)

    def test_cli_modes_and_cross_file_review(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            safe, unsafe, separate = (root / f"{name}.tex" for name in ("safe", "unsafe", "list"))
            original = (LIST + "\r\n" + OVERRIDE + "\r\n\\beginverse+\r\n").encode()
            safe.write_bytes(original)
            safe.chmod(0o640)
            unsafe.write_bytes(("% separate file\r\n  " + OVERRIDE).encode())
            separate.write_text(LIST, encoding="utf-8")
            for mode, path, status in (
                ("--check", safe, 1), ("--diff", safe, 0), ("--diff", unsafe, 1),
                ("--write", root, 1), ("--check", safe, 0),
            ):
                with self.subTest(mode=mode, path=path):
                    with redirect_stdout(StringIO()) as diff, redirect_stderr(StringIO()) as errors:
                        self.assertEqual(migration.main([mode, str(path)]), status)
                    if path == safe and mode == "--diff":
                        self.assertIn(r"+\ulIncludeOnlySongIds{alpha=B&dor,beta,alpha=B&dor}", diff.getvalue())
                        self.assertEqual(safe.read_bytes(), original)
                    else:
                        self.assertEqual(diff.getvalue(), "")
                    if path in {unsafe, root}:
                        self.assertIn(f"{unsafe}:2:3:", errors.getvalue())
            self.assertEqual(safe.read_bytes(),
                             b"\\ulIncludeOnlySongIds{alpha=B&dor,beta,alpha=B&dor}\r\n\\beginverse\r\n")
            self.assertEqual(stat.S_IMODE(safe.stat().st_mode), 0o640)
            self.assertEqual(unsafe.read_bytes(), ("% separate file\r\n  " + OVERRIDE).encode())
            self.assertEqual(separate.read_text(encoding="utf-8"), LIST)
            self.assertEqual(set(root.iterdir()), {safe, unsafe, separate})

    def test_launcher_from_outside_checkout(self) -> None:
        launcher = Path(__file__).resolve().parents[1] / "ulsbs-migrate-syntax-v3"
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "book.tex").write_text(LIST + "\n" + OVERRIDE, encoding="utf-8")
            proc = subprocess.run([launcher, ".", "--diff"], cwd=root, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("+++ book.tex", proc.stdout)
            self.assertIn(r"\ No newline at end of file", proc.stdout)
