# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Focused song metadata export and lyric extraction tests."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from ulsbs.songdb import (
    BookInfo,
    SongbookData,
    _extract_lyrics_from_song_block,
    build_song_database,
)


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
