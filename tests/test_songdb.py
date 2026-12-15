# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Focused song metadata export and lyric extraction tests."""

from __future__ import annotations

import io
import json
import re
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from ulsbs import songdb
from ulsbs.pitch_metadata import NATURAL_FIFTHS, MODE_BY_SUFFIX, parse_key_info
from ulsbs.songdb import (
    BookInfo,
    SongbookData,
    _extract_lyrics_from_song_block,
    build_song_database,
)
from ulsbs.tex_source import read_song_header
from ulsbs.tools import bookmeta


class PitchMetadataTests(unittest.TestCase):
    def test_declarative_registries_and_schema_agree(self) -> None:
        pitch = Path(__file__).resolve().parents[1] / "src/ulsbs/assets/tex/ulsbs-pitch.code.tex"
        tex = pitch.read_text(encoding="utf-8")
        modes = re.findall(r"^\s*\\__ulsbs_pitch_mode:nnn\s*\{(\w*)\}\s*\{(\w+)\}\s*\{(-?\d+)\}",
                           tex, re.MULTILINE)
        self.assertEqual(MODE_BY_SUFFIX, {suffix: (name, int(adj)) for suffix, name, adj in modes})
        natural = re.search(r"natural\w*_clist\s*\{([\d,\s-]+)\}", tex)
        self.assertIsNotNone(natural)
        self.assertEqual(NATURAL_FIFTHS, tuple(map(int, natural[1].split(","))))
        schema = json.loads(songdb.__doc__.split("following JSON Schema (draft-07):", 1)[1])
        key_info = schema["definitions"]["KeyInfo"]
        self.assertEqual(set(key_info["properties"]["declared_mode"]["enum"]),
                         {name for name, _ in MODE_BY_SUFFIX.values()})
        self.assertFalse(key_info["additionalProperties"])

    def test_literal_forms_and_pitch_arithmetic(self) -> None:
        for label, mode, pc, fifths, signature in (
            ("C", "major", 0, 0, 0), ("Cion", "ionian", 0, 0, 0),
            ("Ddor", "dorian", 2, 2, 0), ("Ephr", "phrygian", 4, 4, 0),
            ("Flyd", "lydian", 5, -1, 0), ("Gmix", "mixolydian", 7, 1, 0),
            ("~Am", "minor", 9, 3, 0), (r"\~Am", "minor", 9, 3, 0),
            ("Aael", "aeolian", 9, 3, 0), ("Bloc", "locrian", 11, 5, 0),
            ("F#", "major", 6, 6, 6), ("G&", "major", 6, -6, -6),
            (r"D\shrp{}dor", "dorian", 3, 9, 7), (r"E\flt{}dor", "dorian", 3, -3, -5),
        ):
            with self.subTest(label=label):
                self.assertEqual(parse_key_info(label), dict(declared_mode=mode, tonic_pc=pc,
                                 tonic_fifths=fifths, signature_fifths=signature))
        for label in (None, "", "Amixm", "AM", "Bb", "a", "B##", "Cmaj", "Ador!", r"\text{Am}", "E\u266ddor"):
            self.assertIsNone(parse_key_info(label), label)
        self.assertEqual(parse_key_info("E\u266ddor", display=True), parse_key_info("E&dor"))

    def test_display_notes_do_not_change_the_key(self) -> None:
        for label, key in (
            ("Em (2 oct)", "Em"), ("~Am\t(uncertain)", "Am"),
            (r"D \& C", "D"), (r"E\flt{}dor \emph{range note}", "E&dor"),
            (r"E\flt dor (range note)", "E&dor"), (r"E\flt{} (range note)", "E&"),
            ("D dor", "D"),
        ):
            with self.subTest(label=label):
                self.assertEqual(parse_key_info(label), parse_key_info(key))
        self.assertIsNone(parse_key_info("Eminor (comment)"))
        self.assertIsNone(parse_key_info(r"E\flt (no separator)"))


class SongbookJsonTests(unittest.TestCase):
    def test_ordinary_json_explicitly_has_no_multikey_info(self) -> None:
        database = SongbookData(BookInfo(maintitle="Book"), [], [], Path("book.tex"), 0, 0, "fixed")
        data = json.loads(database.to_json())
        self.assertIs(data["has_multikey_info"], False)
        self.assertIsNone(data["multikey_info"])
        self.assertEqual(data["book_info"]["maintitle"], "Book")

    def test_structured_keys_preserve_options_and_audio_and_reconcile_by_occurrence(self) -> None:
        with TemporaryDirectory() as tmp:
            main, psv = Path(tmp) / "book.tex", Path(tmp) / "book.ulsbs.psv"
            main.write_text(
                "\\beginsong{First}[id=repeat,key=~Am]\n"
                "\\audio[key=B&m]{https://example.test/recording}\n\\endsong\n"
                "\\beginsong{Second}[id=repeat,key={Ddor (2 oct)}]\\endsong\n"
                "\\beginsong{Third}[id=other,key=Cion]\\endsong\n"
                "\\beginsong{Invalid}[key=Bb]\\endsong\n"
                "\\beginsong{Opaque}[key=\\text{Am}]\\endsong\n"
                "\\beginsong{Missing}\\endsong\n", encoding="utf-8",
            )

            def songs(shipout=None):
                data = build_song_database(main, [], ulsbs_psv_file=shipout)
                return json.loads(data.to_json())["songs_without_chapter"]

            declared = songs()
            self.assertEqual([song["key_info"]["declared_mode"] for song in declared[:3]],
                             ["minor", "dorian", "ionian"])
            self.assertTrue(all("key_info" not in song for song in declared[3:]))
            self.assertEqual(declared[0]["options"]["key"], "Am")
            self.assertEqual(declared[1]["options"]["key"], "Ddor (2 oct)")
            self.assertEqual(declared[0]["audio_links"][0]["key"], "B\u266dm")

            psv.write_text("ID-NR-PAGE-Y|repeat-2|2|5|100\n# ID-KEY|repeat-2|D\u266fdor\n"
                           "ID-NR-PAGE-Y|repeat|1|5|200\n# ID-KEY|repeat|~B\u266dm\n"
                           "ID-NR-PAGE|other|3|9\n# ID-KEY|other|\n", encoding="utf-8")
            compiled = songs(psv)
            self.assertEqual([song.get("effective_key") for song in compiled],
                             ["~B\u266dm", "D\u266fdor", None, None, None, None])
            self.assertEqual(compiled[0]["key_info"]["tonic_fifths"], -2)
            self.assertEqual(compiled[1]["key_info"]["signature_fifths"], 7)
            self.assertNotIn("key_info", compiled[2])
            self.assertEqual([song["options"] for song in compiled], [song["options"] for song in declared])

            # The lone shipped 'repeat' might actually be the second authored occurrence.
            psv.write_text("ID-NR-PAGE|repeat|2|5\n# ID-KEY|repeat|D\u266fdor\n", encoding="utf-8")
            compiled = songs(psv)
            self.assertEqual([song["key_info"] for song in compiled[:2]],
                             [song["key_info"] for song in declared[:2]])
            self.assertNotIn("effective_key", compiled[0])

    def test_only_exact_uncommented_endsong_terminates_metadata(self) -> None:
        false_ends = {
            "comment": r"% \endsong",
            "longer command": r"\endsongExtra",
            "escaped backslash": r"\\endsong",
            "comment after a line break": r"\\% \endsong",
            "comment and longer command": "% \\endsong\n\\endsongExtra",
        }
        header = r"\beginsong{Boundary}[id={boundary}]"
        next_header = r"\beginsong{Next}[id={next}]"
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.tex"
            for case, false_end in false_ends.items():
                with self.subTest(case=case):
                    source = (
                        f"% \\beginsong{{Commented out}}\n{header}\n"
                        f"\\beginverse\nFirst\n\\endverse\n{false_end}\n"
                        "\\beginverse\nSecond\n\\endverse\n"
                        "\\begintranslation[EN]\nLater translation\n\\endtranslation\n"
                        "\\audio{https://example.test/song.mp3}\n"
                        # Escaped percent does not hide the real terminator.
                        "\\% \\endsong% trailing comment\n"
                        "\\audio{https://example.test/book.mp3}\n"
                        f"{next_header}\n\\beginverse\nNext song\n\\endverse\n\\endsong"
                    )
                    path.write_text(source, encoding="utf-8")
                    database = build_song_database(path, [], plain_lowercase_lyrics=True)
                    data = json.loads(database.to_json())
                    song, following = data["songs_without_chapter"]
                    self.assertEqual(song["lyrics"], [["First"], ["Second"]])
                    self.assertEqual(song["lyrics_plain_lowercase"], "first\n\nsecond")
                    self.assertEqual(song["translations"], [
                        {
                            "language": "en",
                            "lyrics": [["Later translation"]],
                            "lyrics_plain_lowercase": "later translation",
                        },
                    ])
                    self.assertEqual(
                        [link["url"] for link in song["audio_links"]],
                        ["https://example.test/song.mp3"],
                    )
                    self.assertEqual(
                        [link["url"] for link in data["book_info"]["audio_links"]],
                        ["https://example.test/book.mp3"],
                    )
                    self.assertEqual(following["lyrics"], [["Next song"]])
                    for entry, expected in zip(database.songs_without_chapter, (header, next_header)):
                        start = source.index(expected)
                        self.assertEqual(entry.beginsong_start, start)
                        self.assertEqual(entry.beginsong_header_end, start + len(expected))
                        self.assertEqual(entry.beginsong_line, source.count("\n", 0, start) + 1)

    def test_depth_first_imports_chapters_and_shipout_exports(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            main = root / "book.tex"
            (root / "local.cls").write_text(
                r"\documentclass{base}\renewcommand{\ulMainBookTitle}{Class title}"
                r"\renewcommand\ulSubBookTitle{Class subtitle}", encoding="utf-8",
            )
            main.write_text(
                r"\documentclass[maintitle={Caller title},paper=a4paper]{local}"
                r"\input{lead}\chapter[Short]{First}\setcounter{ulSongNumber}{3}"
                r"\include{chapter}\ulSongChapter{Second}\include{chapter}"
                r"\beginsong{Tail}\endsong", encoding="utf-8",
            )
            search = root / "search"
            search.mkdir()
            (search / "lead.tex").write_text(r"\beginsong{Lead}[id=lead]\endsong", encoding="utf-8")
            (search / "chapter.tex").write_text(r"\beginsong{Wrong search order}\endsong", encoding="utf-8")
            (root / "chapter.tex").write_text(
                r"\input{book}\input{search/shared}\beginsong{Marker}\endsong", encoding="utf-8",
            )
            (search / "shared.tex").write_text(
                "\\beginsong{Shared\\\\Alias}[id=shared,key=C#]\n"
                "\\beginverse\n\\[C]Words\n\\endverse\n"
                "\\begintranslation[EN]\nFirst\n\\nextverse\nSecond\n\\endtranslation\n\\endsong\n",
                encoding="utf-8",
            )
            psv = root / "book.ulsbs.psv"
            psv.write_text(
                "# runtime order need not match source order\n"
                "ID-NR-PAGE-Y|shared|I|4|65536\nID-NR-PAGE|lead|0|2\n"
                "ID-NR-PAGE|shared|II|8\nID-NR-PAGE|unused|42|9\n", encoding="utf-8",
            )

            authored = build_song_database(main, [search])
            compiled = build_song_database(main, [search], plain_lowercase_lyrics=True, ulsbs_psv_file=psv)
            source_songs = authored.songs_without_chapter + [s for c in authored.chapters for s in c.songs]
            self.assertEqual([s.number for s in source_songs], [None, "3", "4", "5", "6", "7"])
            self.assertTrue(all(s.page is None for s in source_songs))
            data = json.loads(compiled.to_json())
            self.assertEqual(data["book_info"]["document_class"], "local")
            self.assertEqual(data["book_info"]["maintitle"], "Caller title")
            self.assertEqual(data["book_info"]["subtitle"], "Class subtitle")
            self.assertEqual([c["title"] for c in data["chapters"]], ["First", "Second"])
            songs = data["songs_without_chapter"] + [s for c in data["chapters"] for s in c["songs"]]
            self.assertEqual([s["title"] for s in songs], ["Lead", "Shared", "Marker", "Shared", "Marker", "Tail"])
            self.assertEqual([s["order_index"] for s in songs], list(range(1, 7)))
            self.assertEqual([s.get("id") for s in songs], ["lead", "shared", None, "shared-2", None, None])
            self.assertEqual([s["number"] for s in songs], ["0", "I", "4", "II", "6", "7"])
            self.assertEqual([s.get("page") for s in songs], [2, 4, None, 8, None, None])
            shared = songs[1]
            self.assertEqual(shared["source_file_relative"], "search/shared.tex")
            self.assertEqual(shared["page_y_sp"], 65536)
            self.assertAlmostEqual(shared["page_y_pdf_bp"], 297 * 72 / 25.4 - 72 - 72 / 72.27)
            self.assertNotIn("page_y_sp", songs[3])
            self.assertNotIn("_source_header", shared)
            self.assertEqual(shared["alt_titles"], ["Alias"])
            self.assertEqual(shared["options"]["key"], "C\N{MUSIC SHARP SIGN}")
            self.assertEqual(shared["lyrics"], [["Words"]])
            self.assertEqual(shared["translations"], [dict(language="en", lyrics=[["First"], ["Second"]],
                                                          lyrics_plain_lowercase="first\n\nsecond")])
            self.assertIn("CHAPTER: First (2 songs)", compiled.to_text())
            self.assertEqual(compiled.to_text().count("TRANSLATION (en):"), 2)
            self.assertIn("## CHAPTER: Second (3 songs)", compiled.to_text(markdown=True))
            self.assertIn("#### Translation (en)\n```text\nFirst\n\nSecond\n```", compiled.to_text(markdown=True))


class SharedHeaderTests(unittest.TestCase):
    def test_read_and_edit_share_original_header_and_ordered_field_spans(self) -> None:
        prefix = "% caf\N{LATIN SMALL LETTER E WITH ACUTE} \\beginsong{Fake}\r\n\\\\beginsong{Escaped}\r"
        raw = (
            "\\beginsong% } ignored\r\n{T{est} \\% \\}}% [ ignored\n"
            "[by={A, {B]}, C}, % id={fake}, ]\r\n"
            " id % retain comment\r\n = {first}, ititle, id=BAD % retain trailing\n , key=C]"
        )
        suffix = "\r\n\\endsong\r"
        source = prefix + raw + suffix
        header = read_song_header(source, len(prefix))
        self.assertEqual((header.start, header.end, header.raw), (len(prefix), len(prefix) + len(raw), raw))
        self.assertEqual(header.title, r"T{est} \% \}")
        self.assertEqual([(f.key, f.value, source[f.start:f.end]) for f in header.fields], [
            ("by", "A, {B]}, C", "by={A, {B]}, C}"),
            ("id", "first", "id % retain comment\r\n = {first}"),
            ("ititle", "", "ititle"),
            ("id", "BAD", "id=BAD"),
            ("key", "C", "key=C"),
        ])
        with TemporaryDirectory() as tmp:
            main = Path(tmp) / "book.tex"
            main.write_bytes(source.encode("utf-8"))
            song, = build_song_database(main, []).songs_without_chapter
            self.assertEqual(song.id, "BAD")
            self.assertEqual(song._source_header, header)
            self.assertEqual(song.beginsong_line, 3)
            with redirect_stdout(io.StringIO()), patch("builtins.input", return_value="yes"), patch(
                "ulsbs.tools.bookmeta.slugify", return_value="test",
            ), patch("ulsbs.tools.bookmeta._random_id_suffix", return_value="abc123"):
                self.assertEqual(bookmeta.main(["--create-song-ids", str(main)]), 0)
            expected = raw.replace("id % retain comment\r\n = {first}", "id={test-abc123}% retain comment\r\n")
            expected = expected.replace("id=BAD % retain trailing\n ,", " % retain trailing\n ")
            self.assertEqual(main.read_bytes(), (prefix + expected + suffix).encode("utf-8"))
            repaired, = build_song_database(main, []).songs_without_chapter
            self.assertEqual(repaired.id, "test-abc123")
            self.assertEqual([f.key for f in repaired._source_header.fields], ["by", "id", "ititle", "key"])

    def test_unbalanced_headers_are_neither_exported_nor_edited(self) -> None:
        for broken in (r"\beginsong{Unterminated", r"\beginsong{Broken}[by={Missing brace]",
                       r"\beginsong{Broken}[id=no-bracket", r"\beginsongExtra{Not a song}"):
            with self.subTest(broken=broken), TemporaryDirectory() as tmp:
                main = Path(tmp) / "book.tex"
                source = broken + "\r\n\\endsong\n\\beginsong{Good}  % keep\r\n\\endsong\n"
                main.write_bytes(source.encode("utf-8"))
                with self.assertRaises(ValueError):
                    read_song_header(source, 0)
                song, = build_song_database(main, []).songs_without_chapter
                self.assertEqual(source[song.beginsong_start:song.beginsong_header_end], r"\beginsong{Good}")
                with redirect_stdout(io.StringIO()) as out, patch("builtins.input", return_value="yes"), patch(
                    "ulsbs.tools.bookmeta._random_id_suffix", return_value="abc123",
                ):
                    self.assertEqual(bookmeta.main(["--create-song-ids", str(main)]), 0)
                self.assertIn("Apply these 1 changes?", out.getvalue())
                expected = source.replace("{Good}", "{Good}[id={good-abc123}]")
                self.assertEqual(main.read_bytes(), expected.encode("utf-8"))


class VerseExtractionTests(unittest.TestCase):
    def test_canonical_beginverse_variants(self) -> None:
        for modifiers in ("", "*"):
            for option in ("", "[2]"):
                with self.subTest(modifiers=modifiers, option=option):
                    source = f"\\beginverse{modifiers}{option}\nFirst line\\\\\nSecond line\n\\endverse"
                    self.assertEqual(
                        _extract_lyrics_from_song_block(source),
                        ([["First line", "Second line"]], "first line\nsecond line"),
                    )

    def test_whitespace_between_modifiers_and_option(self) -> None:
        source = "\\beginverse \n * \t \n [2] \nWords\n\\endverse"
        self.assertEqual(_extract_lyrics_from_song_block(source), ([['Words']], 'words'))

    def test_plus_is_lyric_content(self) -> None:
        source = r"\beginverse*+Words\endverse"
        self.assertEqual(_extract_lyrics_from_song_block(source), ([["+Words"]], "+words"))

    def test_only_endverse_closes_a_canonical_verse(self) -> None:
        source = (
            "\\beginverse[2]\nFirst\n\\end{verse}\n\\endverseextra\nSecond\n\\endverse\n"
            "\\beginverse*\nThird\n\\endverse"
        )
        self.assertEqual(
            _extract_lyrics_from_song_block(source),
            ([["First", "Second"], ["Third"]], "first\nsecond\n\nthird"),
        )

    def test_verse_environment_and_disabled_plain_text(self) -> None:
        source = "\\begin{verse}[1]\nEnvironment\n\\end{verse}"
        self.assertEqual(
            _extract_lyrics_from_song_block(source, include_plain_lowercase=False),
            ([['Environment']], None),
        )


if __name__ == "__main__":
    unittest.main()
