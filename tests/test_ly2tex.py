# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Regression tests for LilyPond key and metadata conversion to TeX."""

import io
import unittest
from contextlib import redirect_stderr

from ulsbs.tools.ly2tex import convert_ly_to_tex, parse_header, parse_key_and_time


class Ly2TexTests(unittest.TestCase):
    def test_supported_key_spellings(self):
        cases = (
            (r"\key fis \major", "F#"),
            (r'\language "nederlands" \key bes \minor', "B&m"),
            (r"\key aes \major", "A&"),
            (r"\key as \major", "A&"),
            (r"\key ees \minor", "E&m"),
            (r"\key es \minor", "E&m"),
            (r"\key a \minor", "Am"),
            (r"\key fs \major", "F#"),
            (r"\key bf \minor", "B&m"),
            (r"\key b-flat \minor", "B&m"),
            (r'\language "english" \key as \major', "A#"),
            (r'\language "english" \key bf \minor', "B&m"),
            (r'\include "english.ly" \key b-flat \minor', "B&m"),
            (r'\language "english" \key f-sharp \major', "F#"),
            (r'\language "english" \key e-natural \minor', "Em"),
            (r"\key c \ionian", "Cion"),
            (r"\key ees \dorian", "E&dor"),
            (r"\key e \phrygian", "Ephr"),
            (r"\key f \lydian", "Flyd"),
            (r"\key g \mixolydian", "Gmix"),
            (r"\key a \aeolian", "Aael"),
            (r"\key b \locrian", "Bloc"),
        )
        for source, expected in cases:
            with self.subTest(source=source):
                with redirect_stderr(io.StringIO()) as stderr:
                    result = parse_key_and_time(source, debug=False)
                self.assertEqual(result, (expected, None))
                self.assertEqual(stderr.getvalue(), "")

    def test_key_uses_preceding_active_language_and_ignores_comments_and_strings(self):
        source = r'''
% \language "deutsch"
% \key d \major
%{ \key e \major
   \language "english" %}
\language "deutsch"
\language % select the text below
 "nederlands"
"This is not a command: \\\key f \\\minor"
{ \key fis % keep parsing after the comment
  \major \time 4/4 }
\language "english"
{ \key bf \minor }
'''
        self.assertEqual(parse_key_and_time(source, debug=False), ("F#", (4, 4)))

    def test_unsupported_keys_are_omitted_and_warn_without_debug(self):
        cases = (
            (r'\language "deutsch" \key b \major', "note language 'deutsch'"),
            (r'\include "deutsch.ly" \key b \major', "note language 'deutsch'"),
            (r'\language "english" \key fis \major', "key note 'fis'"),
            (r'\language "nederlands" \key fs \major', "key note 'fs'"),
            (r"\key h \minor", "key note 'h'"),
            (r"\key cisis \minor", "key note 'cisis'"),
            (r"\key cih \minor", "key note 'cih'"),
            (r"\key d \customMode", "key mode"),
            (r"\key d \majorSuffix", "key mode"),
        )
        for source, diagnostic in cases:
            with self.subTest(source=source):
                with redirect_stderr(io.StringIO()) as stderr:
                    tex = convert_ly_to_tex(source + r" \time 3/4 \key c \major")
                self.assertIn(diagnostic, stderr.getvalue())
                self.assertIn("key omitted", stderr.getvalue())
                self.assertNotIn("key=", tex)
                self.assertIn(r"\meter{3}{4}", tex)

    def test_missing_key_is_not_a_warning(self):
        with redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(parse_key_and_time(r"\time 6/8", debug=False), (None, (6, 8)))
        self.assertEqual(stderr.getvalue(), "")

    def test_literal_metadata_is_escaped_without_escaping_generated_tex(self):
        source = r'''
% \header {
%   title = "Bread & Butter 100%: {mix}_#~^$"
%   composer = "A & B 50%, \"alias\" \\meter"
% }
{ \key bes \minor \time 3/4 }
theLyricsOne = \lyricmode {
  \repeat volta 2 { Join~these | }
  \alternative { { first } { second } }
}
'''
        self.assertEqual(parse_header(source, debug=False), (
            "Bread & Butter 100%: {mix}_#~^$", r'A & B 50%, "alias" \meter',
        ))
        tex = convert_ly_to_tex(source)
        self.assertEqual(tex.splitlines()[0], (
            r"\beginsong{Bread \& Butter 100\%: \{mix\}\_\#\textasciitilde{}\textasciicircum{}\$}"
            r'[by={A \& B 50\%, "alias" \textbackslash{}meter}, key={B&m}]'
        ))
        for markup in (r"\meter{3}{4}", r"\beginrep", r"Join\jw these | \e",
                       r"\endrep", r"\up{1}(first)", r"\up{2}(second)", r"\endsong"):
            self.assertIn(markup, tex)


if __name__ == "__main__":
    unittest.main()
