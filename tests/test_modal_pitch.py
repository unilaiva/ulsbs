# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Independent relative-major oracle and end-to-end modal notation fixtures."""

import json
import re
import shutil
import unittest

from test_pdf_key_spelling import LETTERS, MAJOR_TONICS, NATURAL, normalize, notation_at, pitch, signed
from test_pdf_transposition_layers import PdfStructure, words_and_geometry
from test_tex_integration import compile_fixture


SUFFIXES = ("ion", "dor", "phr", "lyd", "mix", "ael", "loc")
NOTES = tuple(letter + accidental for letter in LETTERS for accidental in ("", "#", "b"))


def modal_tonic(mode, pc):
    relative = MAJOR_TONICS[(pc - NATURAL[mode]) % 12]
    return spell(pc, (LETTERS.index(relative[0]) + mode) % 7)


def spell(pc, letter):
    accidental = signed(pc - NATURAL[letter])
    return LETTERS[letter] + "#" * max(0, accidental) + "b" * max(0, -accidental)


def tex_tonic(mode, pc):
    return modal_tonic(mode, pc).replace("#", r"\shrp{}").replace("b", r"\flt{}")


def matrix():
    commands = r"""
\ExplSyntaxOn
\cs_new_protected:Npn \ULModalProbe #1#2#3
  {\group_begin:
   \bool_set_true:N \g__ulsbs_song_active_bool
   \tl_set:Nn \l_tmpa_tl {#3}
   \__ulsbs_pitch_parse:NTF \l_tmpa_tl
     {\tl_set:Nx \g__ulsbs_pdf_transpose_key_tl {\__ulsbs_pitch_tuple:}}
     {\errmessage{Failed~to~parse~#3}}
   \int_step_inline:nnn {0}{11}
     {\__ulsbs_music_transpose_alternative:nnN {##1}
       {NOTES}\l_tmpa_tl
      \cs_set:Npn \shrp {+} \cs_set:Npn \flt {-}
      \typeout{ULM:#1:#2:##1:\l_tmpa_tl}}
   \group_end:}
\cs_new_protected:Npn \ULModalParse #1#2
  {\tl_set:Nn \l_tmpa_tl {#2}
   \__ulsbs_pitch_parse:NTF \l_tmpa_tl
     {\typeout{ULPARSE:#1:\__ulsbs_pitch_tuple:}}
     {\typeout{ULPARSE:#1:invalid}}}
\cs_new_protected:Npn \ULModalPitchMatrix
  {CALLS
   \ULModalParse{mix}{Gmix}
   \ULModalParse{minor}{Gm}
   \ULModalParse{flat}{E\flt{}dor}
   \ULModalParse{raw-tilde}{\~Am}
   \ULModalParse{trailing}{Ddorx}
   \ULModalParse{b-flat}{Bb}
   \typeout{ULNEG:\__ulsbs_pitch_mod:nn {-25}{12}:\__ulsbs_pitch_pc:n {-5}:\__ulsbs_pitch_letter:n {-5}}
   \typeout{ULOCT:\__ulsbs_pitch_target:nnn {-6}{0}{-12}:\__ulsbs_pitch_target:nnn {-6}{0}{12}}}
\ExplSyntaxOff
"""
    calls = "\n".join(
        rf"\ULModalProbe{{{mode}}}{{{pc}}}{{{tex_tonic(mode, pc)}{suffix}}}"
        for mode, suffix in enumerate(SUFFIXES) for pc in range(12)
    )
    notes = "|".join(note.replace("#", r"\shrp").replace("b", r"\flt") for note in NOTES)
    return commands.replace("CALLS", calls).replace("NOTES", notes)


@unittest.skipUnless(all(shutil.which(x) for x in ("lualatex", "qpdf", "pdftotext")),
                     "requires LuaLaTeX, qpdf and Poppler")
class ModalPitchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        artifacts = {"pdf-modal-keys.ulsbs-multikey.json": None}
        cls.log, cls.pdf = compile_fixture("pdf-modal-keys", preamble=matrix(), passes=3,
                                           artifacts=artifacts)
        cls.songs = json.loads(artifacts["pdf-modal-keys.ulsbs-multikey.json"])["multikey_info"]["songs"]

    def selected(self, offset):
        return words_and_geometry(PdfStructure(self.pdf).selected_pdf(
            self.pdf, dict.fromkeys(range(1, 6), offset)))

    @staticmethod
    def text(words):
        return " ".join(normalize(word[1]) for word in words)

    def test_all_modal_tonics_and_chromatic_notes(self):
        actual = re.findall(r"^ULM:(\d+):(\d+):(\d+):([^\n]+)", self.log, re.M)
        self.assertEqual(len(actual), 84 * 12)
        for mode, pc, offset, batch in actual:
            mode, pc, offset = map(int, (mode, pc, offset))
            src = modal_tonic(mode, pc)
            dst = modal_tonic(mode, (pc + offset) % 12)
            letters = LETTERS.index(dst[0]) - LETTERS.index(src[0])
            output = batch.replace("+", "#").replace("-", "b").split("|")
            for note, rendered in zip(NOTES, output, strict=True):
                target_pc = (pitch(note) + offset) % 12
                self.assertEqual(pitch(rendered), target_pc, (src, dst, note))
                exact = spell(target_pc, (LETTERS.index(note[0]) + letters) % 7)
                self.assertLessEqual(len(rendered), 2)
                if len(exact) <= 2:
                    self.assertEqual(rendered, exact, (src, dst, note))
        self.assertIn("ULNEG:11:1:1", self.log)
        self.assertIn("ULOCT:-6:-6", self.log)
        self.assertIn("ULPARSE:mix:{1}{mix}{-1}{0}", self.log)
        self.assertIn("ULPARSE:minor:{1}{m}{-3}{0}", self.log)
        self.assertIn("ULPARSE:flat:{-3}{dor}{-2}{0}", self.log)
        self.assertIn("ULPARSE:raw-tilde:{3}{m}{-3}{1}", self.log)
        self.assertIn("ULPARSE:trailing:invalid", self.log)
        self.assertIn("ULPARSE:b-flat:invalid", self.log)

    def test_modal_pdf_and_exact_layer_baseline(self):
        plus_one = self.selected(1)
        original = self.selected(0)
        self.assertEqual(notation_at(plus_one, "DorianSlash"), "Ebm/Gb")
        self.assertEqual(notation_at(original, "OrdinarySlash"), "Ebm/Gb")
        self.assertEqual(notation_at(original, "ExactSlash"), "D/D")
        # C -> D makes B-sharp a C-double-sharp, printed D. D -> E-flat then
        # makes that *exact* C-double-sharp a D-sharp, not E-flat.
        self.assertEqual(notation_at(plus_one, "ExactSlash"), "D#/D#")
        self.assertEqual(notation_at(plus_one, "ExactHint"), "d#")
        self.assertEqual(notation_at(original, "ExactHint"), "d")
        self.assertEqual(notation_at(self.selected(5), "MinorSlash"), "C#/Db")
        self.assertEqual(notation_at(self.selected(11), "MinorSlash"), "G/G")
        self.assertEqual(notation_at(self.selected(11), "AeolianSlash"), "G/G")

    def test_labels_keep_uncertainty_and_declaration(self):
        dorian, _, ionian, minor, aeolian = self.songs
        self.assertEqual(dorian["key_labels"],
                         "Ddor E♭dor Edor Fdor F♯dor Gdor G♯dor Ador B♭dor Bdor Cdor C♯dor".split())
        self.assertEqual(dorian["tonic_fifths_by_offset"], [2, -3, 4, -1, 6, 1, 8, 3, -2, 5, 0, 7])
        self.assertEqual(ionian["key_labels"][:3], ["Dion", "E♭ion", "Eion"])
        self.assertEqual(minor["key_labels"][0], "~Am")
        self.assertEqual(aeolian["key_labels"][-1], "~G♯ael")
        self.assertEqual(minor["key_info"]["declared_mode"], "minor")
        self.assertEqual(aeolian["key_info"]["declared_mode"], "aeolian")
        self.assertEqual(minor["tonic_fifths_by_offset"], aeolian["tonic_fifths_by_offset"])
        text = self.text(self.selected(0))
        self.assertIn("~Am", text)
        self.assertIn("~Aael", text)

    def test_key_notes_stay_visible_without_affecting_metadata(self):
        dorian, _, _, minor, _ = self.songs
        self.assertEqual(dorian["original_key"].strip(), r"Ddor \ULBadgeNote")
        self.assertEqual(minor["original_key"], "~Am (2 oct)")
        self.assertEqual(minor["key_labels"][:2], ["~Am", "~B♭m"])
        self.assertNotIn("unsupported key=", self.log)
        self.assertEqual(self.log.count("ULBADGE:note"), 1)
        for offset, label, tentative in [(0, "Ddor", "~Am"), (1, "E ?b ?dor", "~B ?b ?m")]:
            text = self.text(self.selected(offset))
            self.assertRegex(text, rf"{label} range note")
            self.assertRegex(text, rf"{tentative} \(2 oct\)")
            self.assertEqual(text.count("range note"), 1)

    def test_default_and_override_without_layers(self):
        _, plain = compile_fixture("pdf-modal-keys", multikey=False)
        words = words_and_geometry(plain)
        self.assertEqual(notation_at(words, "OrdinarySlash"), "Ebm/Gb")
        self.assertIn("Ddor range note", self.text(words))
        self.assertIn("~Am (2 oct)", self.text(words))
        self.assertFalse(PdfStructure(plain).layers)
        select = r"\def\ULModalSelect{\ulIncludeOnlySongIds{fixture-1}\ulSelectionSongKey{fixture-1}{D\shrp{}dor}}"
        _, override = compile_fixture("pdf-modal-keys", multikey=False, preamble=select)
        words = words_and_geometry(override)
        self.assertEqual(notation_at(words, "DorianSlash"), "D#m/F#")
        self.assertRegex(self.text(words), r"D ?# ?dor range note")
        bad = select.replace(r"D\shrp{}dor", "Dmix")
        log, _ = compile_fixture("pdf-modal-keys", multikey=False, preamble=bad, expect_success=False)
        self.assertIn("cannot change the song's mode", " ".join(log.split()))
