# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Focused song metadata export and lyric extraction tests."""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from ulsbs.songdb import (
    BookInfo,
    SongbookData,
    _extract_lyrics_from_song_block,
    build_song_database,
)
from ulsbs.tex_source import read_song_header
from ulsbs.tools import bookmeta


class SongbookJsonTests(unittest.TestCase):
    def test_ordinary_json_explicitly_has_no_multikey_info(self) -> None:
        database = SongbookData(BookInfo(maintitle="Book"), [], [], Path("book.tex"), 0, 0, "fixed")
        data = json.loads(database.to_json())
        self.assertIs(data["has_multikey_info"], False)
        self.assertIsNone(data["multikey_info"])
        self.assertEqual(data["book_info"]["maintitle"], "Book")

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
        for modifiers in ("", "*", "+", "*+"):
            for option in ("", "[2]"):
                with self.subTest(modifiers=modifiers, option=option):
                    source = f"\\beginverse{modifiers}{option}\nFirst line\\\\\nSecond line\n\\endverse"
                    self.assertEqual(
                        _extract_lyrics_from_song_block(source),
                        ([["First line", "Second line"]], "first line\nsecond line"),
                    )

    def test_whitespace_between_modifiers_and_option(self) -> None:
        source = "\\beginverse \n * \t + \n [2] \nWords\n\\endverse"
        self.assertEqual(_extract_lyrics_from_song_block(source), ([['Words']], 'words'))

    def test_only_endverse_closes_a_canonical_verse(self) -> None:
        source = (
            "\\beginverse+[2]\nFirst\n\\end{verse}\n\\endverseextra\nSecond\n\\endverse\n"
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
