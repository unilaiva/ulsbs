# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Song/chapter metadata extraction from a TeX tree.

This module parses a main .tex file (preferably already processed with
lilypond-book to get the MIDI files it has produced), recursively follows
\\input and \\include directives, and builds a small in-memory database of the
songbook's metadata.

This file is part of the 'ulsbs' package.

JSON schema
-----------

The JSON produced by 'SongbookData.to_json_file()' conforms to the
following JSON Schema (draft-07):

    {
      "$schema": "http://json-schema.org/draft-07/schema#",
      "title": "ulsbs SongbookData",
      "type": "object",
      "required": [
        "book_info",
        "chapters",
        "songs_without_chapter",
        "source_file_relative",
        "total_songs",
        "songs_with_id",
        "has_multikey_info",
        "multikey_info",
        "creation_time"
      ],
      "properties": {
        "has_multikey_info": {"type": "boolean"},
        "multikey_info": {"type": ["object", "null"]},
        "book_info": {"$ref": "#/definitions/BookInfo"},
        "chapters": {
          "type": "array",
          "items": {"$ref": "#/definitions/ChapterInfo"}
        },
        "songs_without_chapter": {
          "type": "array",
          "items": {"$ref": "#/definitions/SongInfo"}
        },
        "source_file_relative": {
          "type": "string",
          "description": "Path to the main TeX source file relative to the main document directory (POSIX string)"
        },
        "total_songs": {
          "type": "integer",
          "minimum": 0
        },
        "songs_with_id": {
          "type": "integer",
          "minimum": 0,
          "description": "Count of songs that have a non-null SongInfo.id"
        },
        "creation_time": {
          "type": "string",
          "description": "ISO 8601 timestamp when this database was created"
        }
      },
      "additionalProperties": false,
      "definitions": {
        "AudioLink": {
          "type": "object",
          "required": ["url"],
          "properties": {
            "url": {"type": "string"},
            "title": {"type": ["string", "null"]},
            "key": {"type": ["string", "null"]},
            "pitch": {"type": ["string", "null"]}
          },
          "additionalProperties": false
        },
        "Translation": {
          "type": "object",
          "required": [
            "language",
            "lyrics"
          ],
          "properties": {
            "language": {"type": ["string", "null"]},
            "lyrics": {
              "type": "array",
              "items": {
                "type": "array",
                "items": {"type": "string"},
                "description": "One verse as an array of translation lines"
              },
              "description": "Structured translated lyrics as [verses][lines] of plain text"
            },
            "lyrics_plain_lowercase": {
              "type": "string",
              "description": "Lowercased plain-text translated lyrics with \\n between lines and \\n\\n between verses. Only present when the database was built with plain_lowercase_lyrics=True."
            }
          },
          "additionalProperties": false
        },
        "BookInfo": {
          "type": "object",
          "required": [
            "document_class",
            "paper",
            "maintitle",
            "subtitle",
            "subsubtitle",
            "motto",
            "variant",
            "wwwlink",
            "wwwqr",
            "imprintnote",
            "author",
            "subject",
            "keywords",
            "language",
            "bindingoffset",
            "bookbynote",
            "audio_links"
          ],
          "properties": {
            "document_class": {"type": ["string", "null"]},
            "paper": {"type": ["string", "null"]},
            "maintitle": {"type": ["string", "null"]},
            "subtitle": {"type": ["string", "null"]},
            "subsubtitle": {"type": ["string", "null"]},
            "motto": {"type": ["string", "null"]},
            "variant": {"type": ["string", "null"]},
            "wwwlink": {"type": ["string", "null"]},
            "wwwqr": {"type": ["string", "null"]},
            "imprintnote": {"type": ["string", "null"]},
            "author": {"type": ["string", "null"]},
            "subject": {"type": ["string", "null"]},
            "keywords": {"type": ["string", "null"]},
            "language": {"type": ["string", "null"]},
            "bindingoffset": {"type": ["string", "null"]},
            "bookbynote": {"type": ["string", "null"]},
            "multikey_json_file": {
              "type": "string",
              "description": "Optional result-root-relative range-index pointer; omitted until range packaging succeeds, not an embedded manifest or full-PDF link"
            },
            "audio_links": {
              "type": "array",
              "items": {"$ref": "#/definitions/AudioLink"}
            }
          },
          "additionalProperties": false
        },
        "ChapterInfo": {
          "type": "object",
          "required": ["title", "slug", "source_file_relative", "songs", "audio_links"],
          "properties": {
            "title": {"type": "string"},
            "slug": {"type": "string"},
            "source_file_relative": {
              "type": "string",
              "description": "Path to the TeX source file relative to the main document directory (POSIX string)"
            },
            "songs": {
              "type": "array",
              "items": {"$ref": "#/definitions/SongInfo"}
            },
            "audio_links": {
              "type": "array",
              "items": {"$ref": "#/definitions/AudioLink"}
            }
          },
          "additionalProperties": false
        },
        "SongInfo": {
          "type": "object",
          "required": [
            "title",
            "title_slug",
            "number",
            "options",
            "source_file_relative",
            "order_index",
            "chapter_title",
            "chapter_slug",
            "alt_titles",
            "audio_links",
            "lyrics",
            "translations"
          ],
          "properties": {
            "title": {"type": "string"},
            "title_slug": {"type": "string"},
            "id": {
              "type": ["string", "null"],
              "description": "Optional stable song identifier taken from beginsong option 'id'. Duplicate ids are de-duplicated in document order as 'id', 'id-2', 'id-3', ... to match .ulsbs.psv parsing."
            },
            "number": {"type": ["string", "null"]},
            "page": {
              "type": ["integer", "null"],
              "description": "Optional page number."
            },
            "page_y_sp": {
              "type": ["integer", "null"],
              "description": "Optional vertical position on the page in TeX scaled points, when available from .ulsbs.psv."
            },
            "page_y_pdf_bp": {
              "type": ["number", "null"],
              "description": "Optional vertical position on the page in PDF user units (bp) from the bottom edge, derived from page_y_sp and the paper size when known."
            },
            "options": {
              "type": "object",
              "additionalProperties": {"type": "string"}
            },
            "source_file_relative": {
              "type": "string",
              "description": "Path to the TeX source file where the song is defined, relative to the main document directory (POSIX string)"
            },
            "midi_compile_file_relative": {
              "type": "string",
              "description": "MIDI file path in the compile tree, relative to the main document directory (POSIX string). Only present when known."
            },
            "midi_result_file_relative": {
              "type": "string",
              "description": "MIDI result file path relative to the global result directory (POSIX string). Only present when known."
            },
            "audio_result_file_relative": {
              "type": "string",
              "description": "Audio result file path relative to the global result directory (POSIX string). Only present when known."
            },
            "order_index": {
              "type": "integer",
              "minimum": 1,
              "description": "Monotonic index reflecting document order"
            },
            "chapter_title": {"type": ["string", "null"]},
            "chapter_slug": {"type": ["string", "null"]},
            "alt_titles": {
              "type": "array",
              "items": {"type": "string"}
            },
            "audio_links": {
              "type": "array",
              "items": {"$ref": "#/definitions/AudioLink"}
            },
            "lyrics": {
              "type": ["array", "null"],
              "items": {
                "type": "array",
                "items": {"type": "string"},
                "description": "One verse as an array of lyric lines"
              },
              "description": "Structured lyrics as [verses][lines] of plain text"
            },
            "lyrics_plain_lowercase": {
              "type": "string",
              "description": "Lowercased plain-text lyrics with \n between lines and \n\n between verses. Only present when the database was built with plain_lowercase_lyrics=True."
            },
            "translations": {
              "type": "array",
              "items": {"$ref": "#/definitions/Translation"}
            }
          },
          "additionalProperties": false
        }
      }
    }
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any, Callable, Dict, List, Sequence, Tuple

from .constants import TEX_SUFFIXES
from .util import slugify


# Data structures
# ===============


@dataclass(slots=True)
class AudioLink:
    """
    A single \\audio[key=X,title=X,pitch=X]{url} invocation.

    Attributes
    ----------
    - url:
        Mandatory argument of \\audio
    - title:
        Optional title for this link
    - key:
        Optional key parameter (musical key, e.g. Am).
    - pitch:
        Optional pitch parameter (ought to define A in Hz).
    """

    url: str
    title: str | None = None
    key: str | None = None
    pitch: str | None = None


@dataclass(slots=True)
class Translation:
    """One translated lyrics block for a song.

    Attributes
    ----------
    - language:
        Optional language code (e.g. "en"), taken from the optional
        argument to the translation environment or macro and lowercased.
    - lyrics:
        Plain-text translated lyrics structured as verses and lines.
    - lyrics_plain_lowercase:
        Lowercased plain-text translated lyrics with verse and line breaks
        encoded as newlines. Intended for case-insensitive search.
        Only populated when plain_lowercase_lyrics=True is passed to
        build_song_database().
    """

    language: str | None
    lyrics: List[List[str]]
    lyrics_plain_lowercase: str | None = None


@dataclass(slots=True)
class SongInfo:
    """Metadata for a single song.

    Attributes
    ----------
    - title:
        Primary song title (the first part before any \\ line breaks).
    - title_slug:
        ASCII filename-friendly stem derived from the primary title.
    - number:
        Song number taken from the current ulSongNumber counter, if known.
    - options:
        Parsed optional key/value arguments given to \\beginsong[..].
    - source_file_relative:
        Path to the TeX file where the song is defined, relative to the main document directory.
    - midi_compile_file_relative:
        MIDI file path in the compile tree, relative to the main document directory, if detected.
    - midi_result_file_relative:
        Path to the MIDI file in the result directory, relative to the global result directory.
    - audio_result_file_relative:
        Path to the audio file in the result directory, relative to the global result directory.
    - order_index:
        Monotonic index reflecting document order across the whole tree.
    - chapter_title:
        Title of the chapter the song belongs to, or None if outside
        any chapter.
    - chapter_slug:
        Normalized chapter slug, or None.
    - alt_titles:
        Alternative titles extracted from subsequent \\-separated parts
        of the \\beginsong{...} title, if any.
    - audio_links:
        \\audio invocations found inside the song block, in order.
    - lyrics:
        Plain-text lyrics structured as verses and lines.
    - lyrics_plain_lowercase:
        Lowercased plain-text lyrics with verse and line breaks encoded as
        newlines. Intended for case-insensitive search.
        Only populated when plain_lowercase_lyrics=True is passed to
        build_song_database().
    - translations:
        Zero or more translated lyric blocks, each with an optional
        language code and lyrics structured as verses and lines.
    - id:
        Optional stable song identifier taken from beginsong option 'id'.
        When the same id is used more than once in the document, later
        occurrences are de-duplicated in document order as 'id-2', 'id-3',
        and so on, matching .ulsbs.psv parsing.
    - page_y_sp:
        Optional vertical position on the page, in TeX scaled points,
        when available from the .ulsbs.psv file.
    - page_y_pdf_bp:
        Optional vertical position on the page, in PDF user units (bp),
        measured from the bottom edge of the physical page. This is
        derived from page_y_sp and the paper size when known. It will be
        None when page_y_sp is missing or the paper size cannot be
        resolved.
    """

    title: str
    title_slug: str
    number: str | None
    options: Dict[str, str]
    source_file_relative: Path
    midi_compile_file_relative: Path | None
    order_index: int
    chapter_title: str | None
    chapter_slug: str | None
    id: str | None = None
    page: int | None = None
    page_y_sp: int | None = None
    page_y_pdf_bp: float | None = None

    # Internal fields (not included in any JSON output)
    source_file_absolute: Path | None = None
    beginsong_line: int | None = None
    beginsong_start: int | None = None
    beginsong_header_end: int | None = None

    midi_result_file_relative: Path | None = None
    audio_result_file_relative: Path | None = None
    alt_titles: List[str] = field(default_factory=list)
    audio_links: List[AudioLink] = field(default_factory=list)
    lyrics: List[List[str]] | None = None
    lyrics_plain_lowercase: str | None = None
    translations: List[Translation] = field(default_factory=list)

    def set_midi_result_file_relative(self, path: Path) -> None:
        """Set the MIDI output path relative to the global result directory."""
        self.midi_result_file_relative = path

    def set_audio_result_file_relative(self, path: Path) -> None:
        """Set the audio output path relative to the global result directory."""
        self.audio_result_file_relative = path


@dataclass(slots=True)
class ChapterInfo:
    """Metadata for a chapter and its songs."""

    title: str
    slug: str
    source_file_relative: Path
    songs: List[SongInfo] = field(default_factory=list)
    audio_links: List[AudioLink] = field(default_factory=list)


@dataclass(slots=True)
class BookInfo:
    """
    Metadata about the songbook itself, extracted from \\documentclass
    options and \\renewcommand / \\newcommand definitions.

    All fields default to None and are filled in opportunistically while
    walking the TeX tree. Fields correspond to the key=value options accepted
    by ulsbs-songbook.cls and the LaTeX commands they map to.

    Attributes
    ----------
    - document_class:
        The class name given to \\documentclass{...}.
    - paper:
        Paper size identifier (cls option paper / \\ulPaperSize).
    - maintitle:
        Main book title (cls option maintitle / \\ulMainBookTitle).
    - subtitle:
        Book subtitle (cls option subtitle / \\ulSubBookTitle).
    - subsubtitle:
        Secondary subtitle (cls option subsubtitle / \\ulSubSubBookTitle).
    - motto:
        Book motto (cls option motto / \\ulBookMotto).
    - wwwlink:
        Website URL (cls option wwwlink / \\ulBookWebsiteLink).
    - wwwqr:
        QR-code image name for website (cls option wwwqr /
        \\ulBookWebsiteLinkQrImage).
    - imprintnote:
        Imprint page footnote (cls option imprintnote /
        \\ulImprintPageFootnote).
    - author:
        Author/PDF metadata (cls option author / \\ulBookAuthor).
    - subject:
        Subject/PDF metadata (cls option subject / \\ulBookSubject).
    - keywords:
        Keywords/PDF metadata (cls option keywords / \\ulBookKeywords).
    - language:
        Document language (cls option language / \\ulPreliminaryLanguage).
    - bindingoffset:
        Binding offset dimension (cls option bindingoffset /
        \\ulBindingOffset).
    - bookbynote:
        "Book by" attribution text (\\ulBookByText).
    """

    document_class: str | None = None
    paper: str | None = None
    maintitle: str | None = None
    subtitle: str | None = None
    subsubtitle: str | None = None
    motto: str | None = None
    variant: str | None = "unknown"  # not parsed, but given to build_song_database()
    wwwlink: str | None = None
    wwwqr: str | None = None
    imprintnote: str | None = None
    author: str | None = None
    subject: str | None = None
    keywords: str | None = None
    language: str | None = None
    bindingoffset: str | None = None
    bookbynote: str | None = None
    audio_links: List[AudioLink] = field(default_factory=list)


# Map from LaTeX command name (without leading backslash) to BookInfo field name.
_BOOK_COMMAND_TO_FIELD: Dict[str, str] = {
    "ulPaperSize": "paper",
    "ulMainBookTitle": "maintitle",
    "ulSubBookTitle": "subtitle",
    "ulSubSubBookTitle": "subsubtitle",
    "ulBookMotto": "motto",
    "ulBookWebsiteLink": "wwwlink",
    "ulBookWebsiteLinkQrImage": "wwwqr",
    "ulImprintPageFootnote": "imprintnote",
    "ulBookAuthor": "author",
    "ulBookSubject": "subject",
    "ulBookKeywords": "keywords",
    "ulPreliminaryLanguage": "language",
    "ulBindingOffset": "bindingoffset",
    "ulBookByText": "bookbynote",
}

# Map from \documentclass key=value option name to BookInfo field name.
_BOOK_OPTION_TO_FIELD: Dict[str, str] = {
    "paper": "paper",
    "maintitle": "maintitle",
    "subtitle": "subtitle",
    "subsubtitle": "subsubtitle",
    "motto": "motto",
    "wwwlink": "wwwlink",
    "wwwqr": "wwwqr",
    "imprintnote": "imprintnote",
    "author": "author",
    "subject": "subject",
    "keywords": "keywords",
    "language": "language",
    "bindingoffset": "bindingoffset",
}

# NOTE: not used currently
_BOOK_TITLE_FIELDS: set[str] = {"maintitle", "subtitle", "subsubtitle", "motto"}


@dataclass(slots=True)
class SongbookData:
    """Container for all chapters and songs discovered in a TeX tree.

    Attributes
    ----------
    - book_info:
        Global metadata about the songbook.
    - chapters:
        Chapters discovered in the TeX tree, in document order.
    - songs_without_chapter:
        Songs that are not inside any chapter.
    - source_file_relative:
        Path to the main TeX file for this songbook, relative to the main document directory.
    - total_songs:
        Total number of songs discovered across the entire document tree.
        This matches the highest order_index assigned to any song.
    - songs_with_id:
        Number of songs that have an explicit SongInfo.id.
    - creation_time:
        ISO 8601 timestamp when this database instance was created.

    Notes
    -----
    SongbookData instances are primarily created by build_song_database().

    The helper methods filter_by_song_ids() and to_text() can be used by CLI
    tools to post-process/serialise a database without re-parsing the TeX
    sources.
    """

    book_info: BookInfo
    chapters: List[ChapterInfo]
    songs_without_chapter: List[SongInfo]
    source_file_relative: Path
    total_songs: int
    songs_with_id: int
    creation_time: str

    def to_json(self, *, indent: int = 2) -> str:
        """Serialise the database to a JSON string.

        Uses only the Python standard library. Path objects are serialised as
        POSIX strings; None values are preserved as JSON null, except that
        certain optional fields with value None are omitted entirely
        (lyrics_plain_lowercase, midi_compile_file_relative,
         midi_result_file_relative, audio_result_file_relative).
        """

        def _default(obj: Any) -> Any:
            """Serialize paths as POSIX strings and reject other unsupported JSON values."""
            if isinstance(obj, Path):
                return obj.as_posix()
            raise TypeError("Object of type %s is not JSON-serialisable" % type(obj).__name__)

        OPTIONAL_NULL_FIELDS = {
            "lyrics_plain_lowercase",
            "midi_compile_file_relative",
            "midi_result_file_relative",
            "audio_result_file_relative",
            "id",
            "page",
            "page_y_sp",
            "page_y_pdf_bp",
        }

        ALWAYS_STRIP_FIELDS = {
            "source_file_absolute",
            "beginsong_line",
            "beginsong_start",
            "beginsong_header_end",
        }

        def _strip_optional_null_fields(obj: Any) -> Any:
            """Recursively remove selected optional keys whose value is None."""
            if isinstance(obj, dict):
                return {
                    k: _strip_optional_null_fields(v)
                    for k, v in obj.items()
                    if k not in ALWAYS_STRIP_FIELDS and not (k in OPTIONAL_NULL_FIELDS and v is None)
                }
            if isinstance(obj, list):
                return [_strip_optional_null_fields(item) for item in obj]
            return obj

        raw = _strip_optional_null_fields(asdict(self))
        raw.update(has_multikey_info=False, multikey_info=None)
        return json.dumps(raw, default=_default, indent=indent, ensure_ascii=False) + "\n"

    def to_json_file(self, dest: Path, *, indent: int = 2) -> None:
        """Write the database to *dest* as a JSON file.

        This simply writes the result of to_json() to *dest*.

        Parameters
        ----------
        - dest:
            Output file path. Parent directories must already exist.
        - indent:
            JSON indentation level (default 2).
        """
        dest.write_text(
            self.to_json(indent=indent),
            encoding="utf-8",
        )

    def filter_by_song_ids(self, only_song_ids: Sequence[str] | None) -> "SongbookData":
        """Return a reduced SongbookData containing only songs whose id matches.

        Parameters
        ----------
        - only_song_ids:
            Iterable/sequence of SongInfo.id values to keep. Songs with id=None
            can never match and are therefore removed.

        Returns
        -------
        A new SongbookData instance with:

        - chapters filtered to only include chapters that still contain at
          least one song
        - songs_without_chapter filtered similarly
        - total_songs and songs_with_id recomputed for the reduced dataset

        Notes
        -----
        - Document order (SongInfo.order_index) is preserved.
        - BookInfo and per-chapter metadata are kept as-is.
        """

        if not only_song_ids:
            return self

        wanted = {s for s in only_song_ids if s}
        if not wanted:
            return self

        def _keep(song: SongInfo) -> bool:
            """Return whether the song has an ID in the requested set."""
            return song.id is not None and song.id in wanted

        new_songs_without = [s for s in self.songs_without_chapter if _keep(s)]

        new_chapters: List[ChapterInfo] = []
        for chap in self.chapters:
            kept_songs = [s for s in chap.songs if _keep(s)]
            if not kept_songs:
                continue
            new_chapters.append(
                ChapterInfo(
                    title=chap.title,
                    slug=chap.slug,
                    source_file_relative=chap.source_file_relative,
                    songs=kept_songs,
                    audio_links=list(chap.audio_links),
                )
            )

        total = len(new_songs_without) + sum(len(c.songs) for c in new_chapters)
        songs_with_id = total  # by construction all kept songs have a non-null id

        return SongbookData(
            book_info=self.book_info,
            chapters=new_chapters,
            songs_without_chapter=new_songs_without,
            source_file_relative=self.source_file_relative,
            total_songs=total,
            songs_with_id=songs_with_id,
            creation_time=self.creation_time,
        )

    def to_text(self, *, markdown: bool = False) -> str:
        """Serialise selected metadata as plain text or Markdown.

        This is intended for human-friendly CLI output (ulsbs-bookmeta --plain
        / --markdown). The output is intentionally compact and prints only:

        - book title (+ song count)
        - chapter titles (+ song count) and chapter audio links
        - for each song: title, id, song key (from beginsong option 'key' when
          present), song audio links, lyrics and translations

        Formatting rules
        ----------------
        - Fields that are not set are omitted entirely.
        - Verse line divisions are preserved: each array element in
          SongInfo.lyrics[verse] and Translation.lyrics[verse] is printed as
          its own line.
        - Verses are separated by a blank line.
        - There are two blank lines between songs.
        - If there are no songs inside any chapter (i.e. all songs are in
          songs_without_chapter), chapter headings are omitted.

        Parameters
        ----------
        - markdown:
            When True, output is formatted as Markdown.

        Returns
        -------
        A single string that (when non-empty) ends with a trailing newline.
        """

        def _song_count() -> int:
            """Count songs across chapters and the unchaptered collection."""
            return len(self.songs_without_chapter) + sum(len(c.songs) for c in self.chapters)

        def _format_audio_link_plain(link: AudioLink) -> str:
            """Format a plain-text audio URL with its available title, key, and pitch."""
            extras: List[str] = []
            if link.title:
                extras.append(link.title)
            if link.key:
                extras.append(f"key={link.key}")
            if link.pitch:
                extras.append(f"pitch={link.pitch}")
            if extras:
                return f"{link.url} ({', '.join(extras)})"
            return link.url

        def _format_audio_link_md(link: AudioLink) -> str:
            """Format a clickable Markdown audio URL with optional title, key, and pitch."""
            # Use angle brackets to make bare URLs clickable.
            url = f"<{link.url}>"
            extras: List[str] = []
            if link.key:
                extras.append(f"key={link.key}")
            if link.pitch:
                extras.append(f"pitch={link.pitch}")
            extras_str = f" ({', '.join(extras)})" if extras else ""
            if link.title:
                return f"**{link.title}**: {url}{extras_str}"
            return f"{url}{extras_str}"

        def _append_verses_plain(lines: List[str], verses: List[List[str]]) -> None:
            """Append lyric lines with a blank line between verses."""
            for vi, verse in enumerate(verses):
                lines.extend(verse)
                if vi != len(verses) - 1:
                    lines.append("")

        def _verses_to_text_block(verses: List[List[str]]) -> str:
            """Join lyric lines into a text block with blank lines between verses."""
            blocks: List[str] = []
            for verse in verses:
                blocks.append("\n".join(verse))
            return "\n\n".join(blocks)

        def _append_song(lines: List[str], song: SongInfo) -> None:
            """Append a song's metadata, lyrics, and translations in the selected format."""
            # Title
            if markdown:
                lines.append(f"### SONG: {song.title}")
            else:
                lines.append(f"SONG: {song.title}")
                # Extra spacing requested for plain mode.
                lines.append("")

            # Metadata block (id/key/audio)
            meta_emitted = False

            if song.id:
                meta_emitted = True
                if markdown:
                    lines.append(f"- **id:** `{song.id}`")
                else:
                    lines.append(f"id: {song.id}")

            song_key = song.options.get("key")
            if song_key:
                meta_emitted = True
                if markdown:
                    lines.append(f"- **key:** `{song_key}`")
                else:
                    lines.append(f"key: {song_key}")

            if song.audio_links:
                meta_emitted = True
                if markdown:
                    lines.append("- **audio links:**")
                    for link in song.audio_links:
                        lines.append(f"  - {_format_audio_link_md(link)}")
                else:
                    for link in song.audio_links:
                        lines.append(f"audio: {_format_audio_link_plain(link)}")

            if (not markdown) and meta_emitted and (song.lyrics or song.translations):
                # Extra spacing requested for plain mode.
                lines.append("")

            # Lyrics
            if song.lyrics:
                if markdown:
                    lines.append("")
                    lines.append("#### Lyrics")
                    lines.append("```text")
                    lines.append(_verses_to_text_block(song.lyrics))
                    lines.append("```")
                else:
                    lines.append("LYRICS:")
                    lines.append("")
                    _append_verses_plain(lines, song.lyrics)

            # Translations
            if song.translations:
                if not markdown:
                    # Add a blank line between lyrics and translations.
                    if song.lyrics:
                        lines.append("")

                for tr in song.translations:
                    if markdown:
                        lines.append("")
                        if tr.language:
                            lines.append(f"#### Translation ({tr.language})")
                        else:
                            lines.append("#### Translation")
                        lines.append("```text")
                        lines.append(_verses_to_text_block(tr.lyrics))
                        lines.append("```")
                    else:
                        if tr.language:
                            lines.append(f"TRANSLATION ({tr.language}):")
                        else:
                            lines.append("TRANSLATION:")
                        lines.append("")
                        _append_verses_plain(lines, tr.lyrics)
                        # Blank line between translation blocks.
                        lines.append("")

                if not markdown and lines and lines[-1] == "":
                    # Remove the final extra blank line after the last
                    # translation block, if we added one.
                    lines.pop()

        out_lines: List[str] = []

        book_title = self.book_info.maintitle or self.book_info.subtitle
        if book_title:
            count = _song_count()
            if markdown:
                out_lines.append(f"# {book_title} ({count} song{'s' if count != 1 else ''})")
            else:
                out_lines.append(f"{book_title} ({count} song{'s' if count != 1 else ''})")

        if self.book_info.audio_links:
            if markdown:
                if book_title:
                    out_lines.append("")
                out_lines.append("## Audio links")
                for link in self.book_info.audio_links:
                    out_lines.append(f"- {_format_audio_link_md(link)}")
            else:
                for link in self.book_info.audio_links:
                    out_lines.append(f"audio: {_format_audio_link_plain(link)}")

        has_chapter_songs = any(c.songs for c in self.chapters)

        songs_to_print: List[Tuple[str | None, ChapterInfo | None, SongInfo]] = []
        # songs_without_chapter are printed first (as-is), then chapters.
        for s in self.songs_without_chapter:
            songs_to_print.append((None, None, s))
        if has_chapter_songs:
            for chap in self.chapters:
                if not chap.songs:
                    continue
                songs_to_print.append(("__chapter_header__", chap, None))  # type: ignore[arg-type]
                for s in chap.songs:
                    songs_to_print.append((None, chap, s))

        # Build output.
        first_song_emitted = False
        pending_chapter_first_song_gap_plain = False
        for kind, chap, song in songs_to_print:
            if kind == "__chapter_header__":
                if out_lines:
                    out_lines.append("")
                chap_song_count = len(chap.songs) if chap else 0
                if markdown:
                    out_lines.append(
                        f"## CHAPTER: {chap.title} ({chap_song_count} song{'s' if chap_song_count != 1 else ''})"
                    )
                    if chap.audio_links:
                        for link in chap.audio_links:
                            out_lines.append(f"- {_format_audio_link_md(link)}")
                else:
                    out_lines.append(
                        f"CHAPTER: {chap.title} ({chap_song_count} song{'s' if chap_song_count != 1 else ''})"
                    )
                    for link in chap.audio_links:
                        out_lines.append(f"audio: {_format_audio_link_plain(link)}")
                    pending_chapter_first_song_gap_plain = True
                continue

            if song is None:
                continue

            blanks_before_song = 2 if first_song_emitted else 0
            if pending_chapter_first_song_gap_plain and (not markdown):
                blanks_before_song = max(blanks_before_song, 2)

            out_lines.extend([""] * blanks_before_song)

            pending_chapter_first_song_gap_plain = False
            first_song_emitted = True

            _append_song(out_lines, song)

        if not out_lines:
            return ""
        return "\n".join(out_lines).rstrip() + "\n"


# Helpers
# =======


_INPUT_MACROS = ("\\input", "\\include")
_CHAPTER_MACROS = ("\\ulMainChapter", "\\chapter", "\\ulSongChapter")

# Consume comments and the two control symbols that could otherwise start a
# false match: \% (literal percent) and \\ (line break).
_SONG_END_TOKENS = re.compile(r"\\(?:[%\\]|(?P<terminator>endsong))|%[^\r\n]*")

# Macros whose braced argument should be preserved in lyrics (name without
# leading backslash). For these, the macro name and braces are stripped but
# the inner text is kept.
_LYRICS_TEXT_MACROS_KEEP_ARG: set[str] = {"text", "textit", "emph"}


def _replace_common_tex_punctuation(text: str) -> str:
    """Replace a small subset of common TeX punctuation with Unicode.

    Notes
    -----
    - Quote tokens are only converted when they are not preceded by a
      backslash, to avoid interfering with accent macros like \\`a.
    """

    # Dashes (order matters: em dash first)
    text = text.replace("---", "—")
    text = text.replace("--", "–")

    # TeX-style quotes
    text = re.sub(r"(?<!\\)``", "“", text)
    text = re.sub(r"(?<!\\)''", "”", text)
    text = re.sub(r"(?<!\\)`", "‘", text)

    # Other small helpers
    text = re.sub(r"\\(?:ldots|dots)(?:\{\})?", "…", text)
    text = re.sub(r"\\textendash(?:\{\})?", "–", text)
    text = re.sub(r"\\textemdash(?:\{\})?", "—", text)
    text = re.sub(r"(?<!\\)~", " ", text)

    return text


def _replace_unescaped_key_accidentals(text: str) -> str:
    """Replace unescaped '#' and '&' with music accidentals.

    Intended for fields that represent musical keys/pitches where plain '#'
    and '&' are used as ASCII shorthands.

    Note: '\\#' and '\\&' are *not* treated as accidentals.
    """

    text = re.sub(r"(?<!\\)#", "♯", text)
    text = re.sub(r"(?<!\\)&", "♭", text)
    return text


def _tex_to_plain_text_keylike(text: str) -> str:
    """Like _tex_to_plain_text(), but also converts unescaped #/& to ♯/♭."""

    return _tex_to_plain_text(_replace_unescaped_key_accidentals(text))


def _tex_to_plain_text(text: str) -> str:
    """Replace simple TeX constructs with Unicode symbols and strip TeX markup.

    - \\flt and \\shrp are converted to ♭ and ♯
    - Escaped control symbols \\#, \\& and \\% are unescaped to '#', '&' and '%'
    - Common TeX punctuation is converted (---/--, ``/''/`)
    - TeX comments (%) are removed (but \\% is kept as a literal %)
    - TeX macros are stripped; their mandatory {...} arguments are kept,
      except when they contain only a TeX length (e.g. 0.5pt, 2ex)
    - Optional arguments [...] are discarded
    - All braces/brackets and control sequences are removed
    - All newline styles are normalized and whitespace collapses to a single space
    """

    # 1. Replace music accidentals (ulsbs-specific TeX macros)
    text = re.sub(r"\\flt(?:\{\})?", "♭", text)
    text = re.sub(r"\\shrp(?:\{\})?", "♯", text)

    # 1b. Replace common TeX punctuation
    text = _replace_common_tex_punctuation(text)

    # 2. Remove TeX comments: % to end-of-line, except when escaped as \%
    text = re.sub(r"(?<!\\)%[^\r\n]*", "", text)

    # 3. Normalize all newline styles to a space
    text = re.sub(r"[\r\n]+", " ", text)

    # 4. Replace macros with mandatory args by just their arg contents
    length_re = re.compile(
        r"""
        ^\s*
        [+-]?(
            (?:\d+(?:\.\d*)?)  # 1, 1., 1.23
            |
            (?:\.\d+)          # .5
        )
        \s*
        (?:pt|bp|in|cm|mm|pc|dd|cc|sp|ex|em|mu)
        \s*$
        """,
        re.IGNORECASE | re.VERBOSE,
    )

    def _macro_with_args_repl(match: re.Match) -> str:
        """Replace a matched macro with nonempty arguments that are not TeX lengths."""
        braces = match.group("braces")
        if not braces:
            return " "
        contents = re.findall(r"\{([^}]*)\}", braces)
        # Keep non-empty args that are not pure TeX lengths
        kept = [c.strip() for c in contents if c.strip() and not length_re.match(c)]
        return " ".join(kept) if kept else " "

    macro_with_args_re = re.compile(
        r"""
        \\[A-Za-z]+                    # command name
        (?:\s*\[[^\]]*\])?             # optional argument [ ... ], discarded
        (?P<braces>(?:\s*\{[^}]*\})+)  # one or more mandatory { ... } args
        """,
        re.VERBOSE,
    )
    text = macro_with_args_re.sub(_macro_with_args_repl, text)

    # 5. Unescape common TeX control symbols
    text = text.replace(r"\%", "%")
    text = text.replace(r"\#", "#")
    text = text.replace(r"\&", "&")

    # 6. Drop remaining control sequences without mandatory args (e.g. \foo, \\, \&)
    text = re.sub(r"\\[A-Za-z]+|\\.", " ", text)

    # 7. Drop any remaining braces/brackets
    text = re.sub(r"[{}\[\]]", "", text)

    # 8. Collapse all runs of whitespace to a single space
    text = re.sub(r"\s+", " ", text).strip()

    return text


def _unescape_tex_url(text: str) -> str:
    """Undo simple TeX escaping used inside URLs.

    This normalises common TeX-escaped control symbols back to literals.
    """

    return text.replace(r"\%", "%").replace(r"\#", "#").replace(r"\&", "&")


def _parse_braced_argument(src: str, start: int) -> Tuple[str, int]:
    """
    Parse a single {...} argument starting at start.

    Returns (content, next_index_after_argument).
    Raises ValueError if the braces are unbalanced.
    """

    if start >= len(src) or src[start] != "{":
        raise ValueError("Expected '{' at position %d" % start)
    depth = 0
    i = start
    out_chars: List[str] = []
    while i < len(src):
        ch = src[i]
        if ch == "{":
            if depth > 0:
                out_chars.append(ch)
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return ("".join(out_chars), i + 1)
            out_chars.append(ch)
        else:
            out_chars.append(ch)
        i += 1
    raise ValueError("Unterminated '{' starting at %d" % start)


def _parse_optional_bracket_argument(src: str, start: int) -> Tuple[str | None, int]:
    """
    Parse an optional [ ... ] argument starting at start.

    If there is no [ at start, returns (None, start).
    Nested brackets are handled.
    """

    if start >= len(src) or src[start] != "[":
        return None, start
    depth = 0
    i = start
    out_chars: List[str] = []
    while i < len(src):
        ch = src[i]
        if ch == "[":
            if depth > 0:
                out_chars.append(ch)
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return "".join(out_chars), i + 1
            out_chars.append(ch)
        else:
            out_chars.append(ch)
        i += 1
    raise ValueError("Unterminated '[' starting at %d" % start)


def _parse_beginsong_header(src: str, start: int) -> Tuple[str, Dict[str, str], int]:
    """
    Parse \\beginsong{Title}[options] starting at start.

    Returns (title, options_dict, next_index).
    """

    # Skip the macro name itself, which is known by the caller
    i = start
    # Consume macro token \\beginsong
    assert src.startswith("\\beginsong", i)
    i += len("\\beginsong")

    # Skip whitespace
    while i < len(src) and src[i].isspace():
        i += 1

    # Required {title}
    if i >= len(src) or src[i] != "{":
        raise ValueError("\\beginsong without {title} at position %d" % i)
    title, i = _parse_braced_argument(src, i)

    # Skip whitespace
    while i < len(src) and src[i].isspace():
        i += 1

    # Optional [options]
    opts_raw, i = _parse_optional_bracket_argument(src, i)
    options: Dict[str, str] = {}
    if opts_raw:
        options = _parse_keyval_options(opts_raw)

    return title, options, i


def _parse_keyval_options(raw: str) -> Dict[str, str]:
    """
    Parse a simple comma-separated key=val list used in \\beginsong.

    Values may use braces, e.g. by={Someone}.  Commas inside braces are
    preserved and do not split options.
    """

    result: Dict[str, str] = {}
    i = 0
    n = len(raw)
    while i < n:
        # Skip whitespace and commas
        while i < n and raw[i] in " \t\r\n,":
            i += 1
        if i >= n:
            break

        # Parse key
        key_start = i
        while i < n and re.match(r"[A-Za-z0-9_*]", raw[i]):
            i += 1
        key = raw[key_start:i].strip()
        if not key:
            # Skip junk until next comma
            while i < n and raw[i] != ",":
                i += 1
            continue

        # Skip whitespace
        while i < n and raw[i].isspace():
            i += 1

        if i >= n or raw[i] != "=":
            # Flag-style option without explicit value
            result[key] = ""
            continue
        i += 1  # skip '='

        # Skip whitespace before value
        while i < n and raw[i].isspace():
            i += 1

        # Parse value
        if i < n and raw[i] == "{":
            val, i = _parse_braced_argument(raw, i)
        else:
            # Read until next comma
            val_start = i
            while i < n and raw[i] != ",":
                i += 1
            val = raw[val_start:i].strip()

        result[key] = val
    return result


def _resolve_include(name: str, current_file: Path, search_paths: Sequence[Path]) -> Path | None:
    """Resolve an \\input / \\include target to an actual file.

    The search order is:
      1. Path relative to the current file directory
      2. Each directory in search_paths (as-is and with common TeX suffixes
         appended)
    """

    candidates: List[Path] = []
    name = name.strip()
    if not name:
        return None

    # If the name already has an extension, try it as-is first
    explicit = Path(name)

    # Skip ulsbs .ly files as they contain no info we need.
    if explicit.suffix == ".ly" and re.match(r"ulsbs-(?:include|internal)", explicit.stem):
        return None

    # Try the given name as-is in current dir first
    # Keep the selected spelling so a source editor can reject symlink components.
    candidates.append(current_file.parent / explicit)

    # Then try common TeX suffixes in current dir
    for suffix in TEX_SUFFIXES:
        if explicit.suffix != suffix:
            candidates.append(current_file.parent / (name + suffix))

    # Then loop through given search paths
    for base in search_paths:
        # First with the name as-is
        candidates.append(base / explicit)
        # And then with common TeX suffixes
        for suffix in TEX_SUFFIXES:
            if explicit.suffix != suffix:
                candidates.append(base / (name + suffix))

    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _resolve_documentclass(
    classname: str, current_file: Path, search_paths: Sequence[Path]
) -> Path | None:
    """Resolve a \\documentclass{...} argument to a .cls file.

    The search order is:
      1. Path relative to the current file directory
      2. Each directory in search_paths
    """

    name = classname.strip()
    if not name:
        return None

    explicit = Path(name)
    candidates: List[Path] = []

    if explicit.suffix:
        # Name already includes an extension (e.g. .cls)
        candidates.append(current_file.parent / explicit)
        for base in search_paths:
            candidates.append(base / explicit)
    else:
        explicit_cls = explicit.with_suffix(".cls")
        candidates.append(current_file.parent / explicit_cls)
        for base in search_paths:
            candidates.append(base / explicit_cls)

    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _parse_audio_command(src: str, start: int) -> Tuple[AudioLink | None, int]:
    """
    Parse \\audio invocations starting at *start*.

    Supported forms are::

        \audio{url}[key=...,title=...,pitch=...]
        \audio[key=...,title=...,pitch=...]{url}

    *start* must point to the \\ of \\audio.

    Returns (AudioLink, next_index) on success, or (None, start) on
    failure. The optional bracket argument may contain key, title
    and/or pitch in any order.
    """

    i = start
    assert src.startswith("\\audio", i)
    i += len("\\audio")

    n = len(src)

    # Skip whitespace
    while i < n and src[i].isspace():
        i += 1

    if i >= n or src[i] not in "[{":
        return None, start

    opts_raw: str | None = None
    url: str | None = None

    # Two supported syntaxes: {url}[opts] or [opts]{url}
    if src[i] == "{":
        # {url}[opts]
        try:
            url, i = _parse_braced_argument(src, i)
        except ValueError:
            return None, start

        # Skip whitespace before optional [...]
        j = i
        while j < n and src[j].isspace():
            j += 1
        if j < n and src[j] == "[":
            try:
                opts_raw, i = _parse_optional_bracket_argument(src, j)
            except ValueError:
                # Treat as if there were no options
                opts_raw = None
    else:
        # [opts]{url}
        try:
            opts_raw, i = _parse_optional_bracket_argument(src, i)
        except ValueError:
            return None, start

        while i < n and src[i].isspace():
            i += 1
        if i >= n or src[i] != "{":
            return None, start
        try:
            url, i = _parse_braced_argument(src, i)
        except ValueError:
            return None, start

    if url is None:
        return None, start

    key: str | None = None
    title: str | None = None
    pitch: str | None = None
    if opts_raw is not None:
        kv = _parse_keyval_options(opts_raw)
        key = kv.get("key") or None
        title = kv.get("title") or None
        pitch = kv.get("pitch") or None

    # Normalise simple TeX constructs in option values
    if key is not None:
        key = _tex_to_plain_text_keylike(key)
    if title is not None:
        title = _tex_to_plain_text(title)
    if pitch is not None:
        pitch = _tex_to_plain_text_keylike(pitch)

    normalised_url = _unescape_tex_url(url.strip())

    return AudioLink(url=normalised_url, key=key, title=title, pitch=pitch), i


def _collect_audio_links_from_block(raw_block: str) -> List[AudioLink]:
    """Return all \\audio invocations found inside raw_block, in order."""

    links: List[AudioLink] = []
    i = 0
    n = len(raw_block)
    while i < n:
        idx = raw_block.find("\\audio", i)
        if idx == -1:
            break
        # Make sure it's not e.g. \audiolink or similar
        after = idx + len("\\audio")
        if after < n and raw_block[after].isalpha():
            i = after
            continue
        link, i = _parse_audio_command(raw_block, idx)
        if link is not None:
            links.append(link)
        else:
            i = idx + len("\\audio")
    return links


def _find_midi_in_song_block(raw_song: str, doc_root: Path) -> Path | None:
    """
    Infer the MIDI file path for a song block, if any.

    Looks for a substring produced by lilypond-book containing lilypondbook and
    an \\input{...-systems.tex} call.

    Returns the MIDI file path relative to *doc_root*, or None if not found.
    """

    if "lilypondbook" not in raw_song:
        return None

    try:
        after = raw_song.split("lilypondbook", 1)[1]
        after_input = after.split("\\input{", 1)[1]
        input_arg = after_input.split("}", 1)[0].strip()
    except Exception:
        return None

    if not input_arg:
        return None

    # Derive MIDI filename from the "-systems.tex" helper filename
    midi_rel_str = input_arg.split("-systems.tex", 1)[0] + ".midi"
    return Path(midi_rel_str)


def _collapse_standalone_brace_groups(text: str) -> str:
    """Collapse non-macro '{...}' groups while keeping their contents.

    Braces that are not part of a macro call are removed, but their inner
    text is kept. Empty / whitespace-only groups are dropped entirely.
    """

    out: List[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch != "{":
            out.append(ch)
            i += 1
            continue
        try:
            inner, j = _parse_braced_argument(text, i)
        except ValueError:
            # Unbalanced brace; keep it verbatim and move on.
            out.append(ch)
            i += 1
            continue
        if inner.strip():
            out.append(inner)
        i = j
    return "".join(out)


def _skip_macro_arguments(src: str, start: int) -> int:
    """Skip typical macro arguments starting at *start*.

    This skips any immediate sequences of '(...)', '[...]' or '{...}'
    (including nested brackets/braces).

    Important: this helper deliberately does *not* consume trailing
    whitespace after the last argument, so that removing a macro does not
    accidentally join words together.

    Returns the index of the first character after the skipped arguments.
    """

    i = start
    n = len(src)

    while i < n:
        # Look ahead: only consume whitespace if it is followed by another
        # argument we intend to skip. Otherwise keep whitespace intact.
        j = i
        while j < n and src[j].isspace():
            j += 1
        if j >= n:
            return i

        ch = src[j]

        if ch == "[":
            try:
                _, i = _parse_optional_bracket_argument(src, j)
            except ValueError:
                return i
            continue

        if ch == "(":
            i = j + 1
            depth = 1
            while i < n and depth > 0:
                if src[i] == "(":
                    depth += 1
                elif src[i] == ")":
                    depth -= 1
                i += 1
            continue

        if ch == "{":
            try:
                _, i = _parse_braced_argument(src, j)
            except ValueError:
                return i
            continue

        return i

    return i


def _strip_macros_for_lyrics(text: str) -> str:
    """Strip TeX macros and chord markup from a verse block for lyrics.

    Rules:
    - Remove the literal characters '|' and '^' everywhere.
    - Remove all TeX macros and their arguments, **except** macros listed in
      '_LYRICS_TEXT_MACROS_KEEP_ARG', for which the first braced argument's
      content is preserved.
    - Treat '\\[ ... ]' as a single chord macro whose entire body is
      discarded.
    - '\\\\' is converted to a newline character.
    - After macro removal, standalone '{...}' groups are collapsed by
      '_collapse_standalone_brace_groups()'.
    """

    # Remove barlines and caret markers used for repeated chords/notes.
    text = text.replace("|", "").replace("^", "")

    out: List[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch != "\\":
            out.append(ch)
            i += 1
            continue

        # Special case: chord macro \[ ... ]
        if text.startswith("\\[", i):
            i += 2
            depth_brace = 0
            while i < n:
                t = text[i]
                if t == "{":
                    depth_brace += 1
                elif t == "}":
                    if depth_brace > 0:
                        depth_brace -= 1
                elif t == "]" and depth_brace == 0:
                    i += 1
                    break
                i += 1
            continue

        # Special case: line break \\
        if text.startswith("\\\\", i):
            out.append("\n")
            i += 2
            continue

        # Control word (alphabetic macro name)
        j = i + 1
        if j < n and text[j].isalpha():
            while j < n and text[j].isalpha():
                j += 1
            macro_name = text[i + 1 : j]
            i = j
            # Optional star
            if i < n and text[i] == "*":
                i += 1

            if macro_name in _LYRICS_TEXT_MACROS_KEEP_ARG:
                # Preserve the first braced argument, stripping the macro
                # name and braces, and recursively cleaning its contents.
                while i < n and text[i].isspace():
                    i += 1
                if i < n and text[i] == "{":
                    try:
                        inner, j2 = _parse_braced_argument(text, i)
                    except ValueError:
                        i = _skip_macro_arguments(text, i)
                        continue
                    cleaned_inner = _strip_macros_for_lyrics(inner)
                    if cleaned_inner.strip():
                        out.append(cleaned_inner)
                    i = _skip_macro_arguments(text, j2)
                else:
                    # No braced argument; just skip macro name and any
                    # following arguments.
                    i = _skip_macro_arguments(text, i)
            elif macro_name == "jw":
                # Special case: \jw acts as a word separator. Emit a single
                # space regardless of how much whitespace follows it.
                out.append(" ")
                i = _skip_macro_arguments(text, i)
            else:
                # Uninteresting macro: remove it and its arguments entirely.
                i = _skip_macro_arguments(text, i)
            continue

        # Control symbol (non-alphabetic after backslash), e.g. \%.
        k = i + 1
        if k < n:
            esc = text[k]
            if esc == "%":
                out.append("%")
            else:
                out.append(esc)
            i = k + 1
        else:
            i = k

    # Second pass: collapse remaining standalone { ... } groups.
    out_txt = _collapse_standalone_brace_groups("".join(out))

    # Final pass: strip any remaining literal braces. This is done *after*
    # macro/argument handling so that braces can still be used for grouping
    # while parsing.
    out_txt = out_txt.replace("{", "").replace("}", "")

    return out_txt


def _normalise_verses(
    verses_raw: List[str], *, include_plain_lowercase: bool = True
) -> Tuple[List[List[str]] | None, str | None]:
    """Normalise raw verse blocks into structured lines and a flat lowercase form.

    When *include_plain_lowercase* is False the second element of the returned
    tuple is always None, skipping the join/lower work.

    Shared by both lyrics and translation extraction.
    """

    if not verses_raw:
        return None, None

    verses: List[List[str]] = []
    for verse_src in verses_raw:
        # Drop TeX comments first.
        cleaned = re.sub(r"(?<!\\)%[^\r\n]*", "", verse_src)
        cleaned = _strip_macros_for_lyrics(cleaned)
        cleaned = _replace_common_tex_punctuation(cleaned)

        verse_lines: List[str] = []
        for raw_line in cleaned.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            # Collapse internal whitespace to a single space.
            line = re.sub(r"\s+", " ", line)
            if line:
                verse_lines.append(line)
        if verse_lines:
            verses.append(verse_lines)

    if not verses:
        return None, None

    if not include_plain_lowercase:
        return verses, None

    verse_blocks = ["\n".join(v) for v in verses]
    joined = "\n\n".join(verse_blocks)
    return verses, joined.lower()


def _extract_lyrics_from_song_block(
    raw_song: str,
    *,
    include_plain_lowercase: bool = True,
) -> Tuple[List[List[str]] | None, str | None]:
    """Extract structured lyrics from a '\\beginsong..\\endsong' block.

    Returns '(lyrics, lyrics_plain_lowercase)' where

    - 'lyrics' is a list of verses, each a list of cleaned lyric lines.
    - 'lyrics_plain_lowercase' is the same lyrics flattened into a single
      lowercase string, with '\n' between lines and '\n\n' between
      verses, or None when *include_plain_lowercase* is False.

    On any parsing error, '(None, None)' is returned.
    """

    try:
        verses_raw: List[str] = []
        i = 0
        n = len(raw_song)
        endverse_pattern = re.compile(r"\\endverse(?![A-Za-z])")
        while i < n:
            if raw_song.startswith("\\beginverse", i) and (
                i + len("\\beginverse") == n
                or not raw_song[i + len("\\beginverse")].isalpha()
            ):
                start = i + len("\\beginverse")

                # TeX's star/plus modifiers precede the optional indentation.
                j = start
                while j < n and raw_song[j].isspace():
                    j += 1
                if j < n and raw_song[j] == "*":
                    j += 1
                    while j < n and raw_song[j].isspace():
                        j += 1
                if j < n and raw_song[j] == "+":
                    j += 1
                    while j < n and raw_song[j].isspace():
                        j += 1
                if j < n and raw_song[j] == "[":
                    try:
                        _, start = _parse_optional_bracket_argument(raw_song, j)
                    except ValueError:
                        start = j
                else:
                    start = j

                end_match = endverse_pattern.search(raw_song, start)
                if end_match is None:
                    break
                end = end_match.start()
                verses_raw.append(raw_song[start:end])
                i = end_match.end()
                continue

            if raw_song.startswith("\\begin{verse}", i):
                start = i + len("\\begin{verse}")

                # Optional [..] argument (e.g. \begin{verse}[1]) should not be
                # treated as lyric content.
                j = start
                while j < n and raw_song[j].isspace():
                    j += 1
                if j < n and raw_song[j] == "[":
                    try:
                        _, start = _parse_optional_bracket_argument(raw_song, j)
                    except ValueError:
                        start = j

                end = raw_song.find("\\end{verse}", start)
                if end == -1:
                    break
                verses_raw.append(raw_song[start:end])
                i = end + len("\\end{verse}")
                continue

            i += 1

        if not verses_raw:
            return None, None

        return _normalise_verses(verses_raw, include_plain_lowercase=include_plain_lowercase)

    except Exception:
        # Be conservative: if anything goes wrong, do not propagate errors
        # outside this module.
        return None, None


def _extract_translations_from_song_block(
    raw_song: str,
    *,
    include_plain_lowercase: bool = True,
) -> List[Translation]:
    """Extract all translation blocks from a '\\beginsong..\\endsong' block.

    Each translation block is either::

        \\begin{translation}[LC] ... \\end{translation}
        \\begintranslation[LC] ... \\endtranslation

    where 'LC' is an optional language code. Verses inside a translation
    block are separated with '\\nextverse'.

    Returns a list of Translation instances. On any parsing error, an
    empty list is returned.
    """

    translations: List[Translation] = []
    try:
        i = 0
        n = len(raw_song)
        while i < n:
            if raw_song.startswith("\\begin{translation}", i):
                start = i + len("\\begin{translation}")
                j = start
                while j < n and raw_song[j].isspace():
                    j += 1
                lang: str | None = None
                if j < n and raw_song[j] == "[":
                    lang_raw, j = _parse_optional_bracket_argument(raw_song, j)
                    if lang_raw is not None:
                        lang_raw = lang_raw.strip()
                        if lang_raw:
                            lang = lang_raw.lower()
                content_start = j
                end_token = "\\end{translation}"
                end = raw_song.find(end_token, content_start)
                if end == -1:
                    break
                body = raw_song[content_start:end]
                i = end + len(end_token)
            elif raw_song.startswith("\\begintranslation", i):
                start = i + len("\\begintranslation")
                j = start
                while j < n and raw_song[j].isspace():
                    j += 1
                lang: str | None = None
                if j < n and raw_song[j] == "[":
                    lang_raw, j = _parse_optional_bracket_argument(raw_song, j)
                    if lang_raw is not None:
                        lang_raw = lang_raw.strip()
                        if lang_raw:
                            lang = lang_raw.lower()
                content_start = j
                end_token = "\\endtranslation"
                end = raw_song.find(end_token, content_start)
                if end == -1:
                    break
                body = raw_song[content_start:end]
                i = end + len(end_token)
            else:
                i += 1
                continue

            # Drop TeX comments so that commented-out \\nextverse markers do
            # not split verses.
            body = re.sub(r"(?<!\\)%[^\r\n]*", "", body)
            verses_raw = body.split("\\nextverse")

            verses, plain_lower = _normalise_verses(verses_raw, include_plain_lowercase=include_plain_lowercase)
            if verses is None:
                continue
            translations.append(
                Translation(language=lang, lyrics=verses, lyrics_plain_lowercase=plain_lower)
            )
        return translations
    except Exception:
        return []


# Main walker
# ===========


def _relative_to_doc_root(path: Path, doc_root: Path) -> Path:
    """Return *path* relative to *doc_root* when possible.

    Falls back to the absolute path when *path* is not inside *doc_root*.
    """

    try:
        return path.resolve().relative_to(doc_root.resolve())
    except Exception:
        return path


def _apply_book_field(book_info: BookInfo, field_name: str, value: str) -> None:
    """
    Set field_name on book_info, normalising simple TeX constructs.
    """

    cleaned = _tex_to_plain_text(value)
    object.__setattr__(book_info, field_name, cleaned)


# Conversion helpers for TeX/PDF coordinate systems
_PT_PER_SP = 1.0 / 65536.0
_BP_PER_PT = 72.0 / 72.27  # TeX pt -> PDF bp
_MM_TO_BP = 72.0 / 25.4    # millimetres -> PDF bp


def _paper_height_bp(paper: str | None) -> float | None:
    """Return physical page height in PDF user units (bp) for a given paper.

    Supports common LaTeX/geometry paper options such as "a4paper",
    "a5paper", "a6paper", "a3paper" and "letter"/"letterpaper". For
    unknown or unset paper sizes, returns None.
    """

    if not paper:
        return None
    p = paper.lower()

    # Heights are for portrait orientation (width x height).
    height_mm_by_option: dict[str, float] = {
        "a3": 420.0,        # 297 x 420 mm
        "a3paper": 420.0,
        "a4": 297.0,        # 210 x 297 mm
        "a4paper": 297.0,
        "a5": 210.0,        # 148 x 210 mm
        "a5paper": 210.0,
        "a6": 148.0,        # 105 x 148 mm
        "a6paper": 148.0,
        "letter": 279.4,    # 8.5 x 11 in
        "letterpaper": 279.4,
    }

    height_mm = height_mm_by_option.get(p)
    if height_mm is None:
        # Fallback: unknown paper size
        return None
    return height_mm * _MM_TO_BP


def _page_y_sp_to_pdf_bp(page_y_sp: int, page_height_bp: float) -> float:
    """Convert TeX y position (sp from TeX origin) to PDF y (bp from bottom).

    TeX's \\pdfsavepos / \\pdflastypos report y in scaled points (sp) from an
    internal origin that is 1 inch below the top edge of the page, with y
    increasing downwards. PDF destinations, in contrast, use user units
    (bp) from the *bottom* edge of the page, with y increasing upwards.

    This helper performs the unit conversion and vertical flip, assuming a
    known physical page height in bp.
    """

    # Convert scaled points -> TeX points -> bp
    y_pt = page_y_sp * _PT_PER_SP
    y_from_top_bp = 72.0 + y_pt * _BP_PER_PT  # 1in offset + content
    y_from_bottom_bp = page_height_bp - y_from_top_bp
    return y_from_bottom_bp


_PSV_ID_RE = re.compile(r"^[a-z0-9-]+$")


def _deduplicate_imported_id(imported_id: str, existing_ids: set[str]) -> str:
    """Return a unique ID, postfixing '-2', '-3', ... if needed.

    The first occurrence of a given imported_id is kept as-is; subsequent
    duplicates receive a numeric suffix, matching the behaviour used when
    parsing .ulsbs.psv files.
    """

    final_id = imported_id
    if final_id in existing_ids:
        suffix = 2
        while f"{imported_id}-{suffix}" in existing_ids:
            suffix += 1
        final_id = f"{imported_id}-{suffix}"
    existing_ids.add(final_id)
    return final_id


def _parse_ulsbs_psv_file(psv_file: Path) -> Dict[str, Tuple[str, int, int | None]]:
    """Parse a .ulsbs.psv file containing song IDs, numbers, pages and optional y-positions.

    Supported non-comment line formats are:

        ID-NR-PAGE|<id>|<songnumber>|<page>
        ID-NR-PAGE-Y|<id>|<songnumber>|<page>|<y-pos-sp>

    Lines whose first non-whitespace character is '#' are ignored.

    Returns a mapping from (possibly de-duplicated) id to
    (songnumber, page, y_pos_sp) where *y_pos_sp* is an integer TeX
    scaled-point value or None when the file uses the older 4-field
    format.

    Raises FileNotFoundError / ValueError on any problem.
    """

    psv_file = psv_file.expanduser().resolve()
    if not psv_file.exists():
        raise FileNotFoundError(f"PSV file not found: {psv_file}")
    if not psv_file.is_file():
        raise ValueError(f"PSV path is not a regular file: {psv_file}")

    try:
        txt = psv_file.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise ValueError(f"PSV file is not valid UTF-8: {psv_file}") from e

    id_to_nr_page: Dict[str, Tuple[str, int, int | None]] = {}
    seen_ids: set[str] = set()

    for lineno, line in enumerate(txt.splitlines(), start=1):
        stripped = line.lstrip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            continue

        if not stripped.startswith("ID-NR-PAGE"):
            raise ValueError(f"{psv_file}:{lineno}: Unknown record type")

        parts = stripped.split("|")
        if len(parts) == 4:
            _tag, id_raw, songnr_raw, page_raw = parts
            y_raw: str | None = None
        elif len(parts) == 5:
            _tag, id_raw, songnr_raw, page_raw, y_raw = parts
        else:
            raise ValueError(
                f"{psv_file}:{lineno}: Malformed ID-NR-PAGE record (expected 4 or 5 pipe-separated fields)"
            )

        # Validate tag for the two supported formats.
        if _tag not in {"ID-NR-PAGE", "ID-NR-PAGE-Y"}:
            raise ValueError(f"{psv_file}:{lineno}: Unsupported record tag '{_tag}'")

        imported_id = id_raw.strip()
        if not imported_id or _PSV_ID_RE.fullmatch(imported_id) is None:
            raise ValueError(
                f"{psv_file}:{lineno}: Invalid id '{imported_id}' (expected only lowercase a-z, 0-9, '-')"
            )

        songnr = songnr_raw.strip()
        if not songnr:
            raise ValueError(f"{psv_file}:{lineno}: Empty song number")

        try:
            page = int(page_raw.strip())
        except ValueError as e:
            raise ValueError(f"{psv_file}:{lineno}: Invalid page '{page_raw.strip()}'") from e

        y_pos_sp: int | None = None
        if y_raw is not None:
            y_raw_stripped = y_raw.strip()
            if y_raw_stripped:
                try:
                    y_pos_sp = int(y_raw_stripped)
                except ValueError as e:
                    raise ValueError(
                        f"{psv_file}:{lineno}: Invalid y-pos '{y_raw_stripped}'"
                    ) from e

        # Note that the exact same deduplication is already done by LaTeX when
        # creating the .psv file, so this shouldn't really be needed here.
        # It is done just to be extra safe. :)
        final_id = _deduplicate_imported_id(imported_id, seen_ids)
        id_to_nr_page[final_id] = (songnr, page, y_pos_sp)

    return id_to_nr_page


def build_song_database(
    processed_tex: Path,
    include_search_paths: Sequence[Path],
    variant: str = "unknown",
    plain_lowercase_lyrics: bool = False,
    ulsbs_psv_file: Path | None = None,
    *,
    source_reader: Callable[[Path, Path, Path | None], tuple[str, Path | None]] | None = None,
) -> SongbookData:
    """
    Parse processed_tex and all its inputs into a SongbookData class.

    Parameters
    ----------
    - processed_tex:
        Main LaTeX document, typically already processed with lilypond-book.
    - include_search_paths:
        Directories where \\input / \\include should be resolved.
    - variant:
        Arbitrary variant string stored in BookInfo (default "unknown").
    - plain_lowercase_lyrics:
        When True, populate lyrics_plain_lowercase on every SongInfo and
        Translation.  When False (the default) those fields are omitted from
        the data structures and from any JSON output.
    - ulsbs_psv_file:
        Optional path to a .ulsbs.psv file containing ID/number/page overrides.
        When provided, it is parsed and matching SongInfo entries are updated
        based on their beginsong option 'id'.
    - source_reader:
        Optional source-edit reader. It receives the selected spelling, resolved
        file, and inherited read-only route, and returns text and the route to
        carry into nested includes. The default reader retains forgiving UTF-8.

    Returns SongbookData (Complete chapter + song information for this document).
    """

    processed_tex = processed_tex.resolve() if source_reader is None else processed_tex.absolute()
    if not processed_tex.is_file():
        raise FileNotFoundError(processed_tex)

    doc_root = processed_tex.parent
    search_paths = [p.resolve() if source_reader is None else p.absolute() for p in include_search_paths]

    psv_id_to_nr_page: Dict[str, Tuple[str, int, int | None]] | None = None
    if ulsbs_psv_file is not None:
        psv_id_to_nr_page = _parse_ulsbs_psv_file(ulsbs_psv_file)

    book_info = BookInfo()
    book_info.variant = variant
    chapters: List[ChapterInfo] = []
    songs_without_chapter: List[SongInfo] = []
    visiting: set[Path] = set()

    seen_song_ids: set[str] = set()
    current_chapter: ChapterInfo | None = None
    current_songnum: int | None = None
    current_song_in_progress: bool | None = None
    order_counter = 0

    def add_song(
        *,
        title: str,
        options: Dict[str, str],
        tex_file: Path,
        beginsong_line: int,
        beginsong_start: int,
        beginsong_header_end: int,
        raw_block: str,
    ) -> None:
        """Extract and normalize a song block, then append it to the current collection."""
        nonlocal current_songnum, order_counter

        raw_title = title.strip()
        # Split possible alternative titles on explicit TeX line breaks.
        parts = [p.strip() for p in re.split(r"\\\\", raw_title) if p.strip()]
        if parts:
            main_title = _tex_to_plain_text(parts[0])
            alt_titles = [_tex_to_plain_text(p) for p in parts[1:]]
        else:
            main_title = ""
            alt_titles = []

        title_slug = slugify(main_title, default="song")
        if current_songnum is None:
            number: str | None = None
        else:
            number = str(current_songnum)
            current_songnum += 1

        # Normalise simple TeX constructs in \beginsong options as well.
        #
        # Special case for music-key-like fields: treat plain '#' and '&' as
        # accidental shorthands.
        _keylike_fields = {"key", "gk", "pitch"}
        normalised_options: Dict[str, str] = {}
        for k, v in options.items():
            if k.lower() in _keylike_fields:
                normalised_options[k] = _tex_to_plain_text_keylike(v)
            else:
                normalised_options[k] = _tex_to_plain_text(v)

        song_id = normalised_options.get("id")
        if song_id is not None:
            song_id = song_id.strip() or None
        if song_id is not None:
            song_id = _deduplicate_imported_id(song_id, seen_song_ids)

        page: int | None = None
        page_y_sp: int | None = None
        page_y_pdf_bp: float | None = None
        if psv_id_to_nr_page is not None and song_id is not None:
            nr_page = psv_id_to_nr_page.get(song_id)
            if nr_page is not None:
                number, page, page_y_sp = nr_page
                if page_y_sp is not None:
                    height_bp = _paper_height_bp(book_info.paper)
                    if height_bp is not None:
                        page_y_pdf_bp = _page_y_sp_to_pdf_bp(page_y_sp, height_bp)

        midi_compile_file_relative = _find_midi_in_song_block(raw_block, doc_root)
        audio_links = _collect_audio_links_from_block(raw_block)
        lyrics, lyrics_plain_lowercase = _extract_lyrics_from_song_block(
            raw_block, include_plain_lowercase=plain_lowercase_lyrics
        )
        translations = _extract_translations_from_song_block(
            raw_block, include_plain_lowercase=plain_lowercase_lyrics
        )

        source_file_relative = _relative_to_doc_root(tex_file, doc_root)

        order_counter += 1
        song = SongInfo(
            title=main_title,
            title_slug=title_slug,
            number=number,
            options=normalised_options,
            source_file_relative=source_file_relative,
            midi_compile_file_relative=midi_compile_file_relative,
            order_index=order_counter,
            chapter_title=current_chapter.title if current_chapter else None,
            chapter_slug=current_chapter.slug if current_chapter else None,
            id=song_id,
            page=page,
            page_y_sp=page_y_sp,
            page_y_pdf_bp=page_y_pdf_bp,
            source_file_absolute=tex_file,
            beginsong_line=beginsong_line,
            beginsong_start=beginsong_start,
            beginsong_header_end=beginsong_header_end,
            alt_titles=alt_titles,
            audio_links=audio_links,
            lyrics=lyrics,
            lyrics_plain_lowercase=lyrics_plain_lowercase,
            translations=translations,
        )

        if current_chapter is None:
            songs_without_chapter.append(song)
        else:
            current_chapter.songs.append(song)

    def process_file(path: Path, *, via_link: Path | None = None) -> None:  # noqa: C901
        """Collect metadata recursively from a TeX file, skipping cyclic include chains."""
        nonlocal current_chapter, current_songnum, current_song_in_progress, order_counter

        selected = path
        path = path.resolve()
        if path in visiting:
            # Prevent infinite recursion on cyclic includes/documentclass chains,
            # but allow the same file to be included multiple times in different
            # places in the document tree.
            return
        visiting.add(path)

        if source_reader is None:
            try:
                src = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                # Fallback with replacement to stay robust in read-only exports.
                src = path.read_text(encoding="utf-8", errors="replace")
        else:
            src, via_link = source_reader(selected, path, via_link)

        i = 0
        n = len(src)
        while i < n:
            ch = src[i]
            if ch == "%":
                backslashes = 0
                j = i - 1
                while j >= 0 and src[j] == "\\":
                    backslashes += 1
                    j -= 1
                if backslashes % 2 == 0:
                    newline = src.find("\n", i)
                    i = newline + 1 if newline != -1 else n
                    continue
            if ch != "\\":
                i += 1
                continue

            # \documentclass
            # \\PassOptionsToClass{options}{class}
            if src.startswith("\\PassOptionsToClass", i):
                i += len("\\PassOptionsToClass")
                while i < n and src[i].isspace():
                    i += 1
                if i >= n or src[i] != "{":
                    continue
                try:
                    opts_raw, i = _parse_braced_argument(src, i)
                except ValueError:
                    continue
                # Skip whitespace before class-name argument and parse it to
                # advance the cursor, but we don't currently use it.
                while i < n and src[i].isspace():
                    i += 1
                if i < n and src[i] == "{":
                    try:
                        _, i = _parse_braced_argument(src, i)
                    except ValueError:
                        pass
                if opts_raw:
                    for opt_key, opt_val in _parse_keyval_options(opts_raw).items():
                        field_name = _BOOK_OPTION_TO_FIELD.get(opt_key)
                        if field_name is not None:
                            _apply_book_field(book_info, field_name, opt_val)
                continue

            # \\documentclass
            if src.startswith("\\documentclass", i):
                i += len("\\documentclass")
                while i < n and src[i].isspace():
                    i += 1
                # Optional [key=val,...] options
                opts_raw, i = _parse_optional_bracket_argument(src, i)
                while i < n and src[i].isspace():
                    i += 1
                # Required {classname}
                classname: str | None = None
                if i < n and src[i] == "{":
                    try:
                        classname, i = _parse_braced_argument(src, i)
                    except ValueError:
                        classname = None
                if classname:
                    classname = classname.strip()
                    # The first encountered document class is the most specific
                    # one; keep it.
                    if book_info.document_class is None:
                        book_info.document_class = classname
                    # Also process the corresponding .cls file recursively so
                    # that any \renewcommand definitions it contains are seen.
                    cls_path = _resolve_documentclass(classname, path, search_paths)
                    if cls_path is not None:
                        process_file(cls_path, via_link=via_link)
                if opts_raw:
                    for opt_key, opt_val in _parse_keyval_options(opts_raw).items():
                        field_name = _BOOK_OPTION_TO_FIELD.get(opt_key)
                        if field_name is not None:
                            _apply_book_field(book_info, field_name, opt_val)
                continue

            # \renewcommand / \newcommand / \providecommand for known book macros
            for cmd_macro in ("\\renewcommand", "\\newcommand", "\\providecommand"):
                if src.startswith(cmd_macro, i):
                    j = i + len(cmd_macro)
                    while j < n and src[j].isspace():
                        j += 1
                    # Argument can be \macroname or {\macroname}
                    macro_name: str | None = None
                    if j < n and src[j] == "{":
                        # {\macroname}
                        if j + 1 < n and src[j + 1] == "\\":
                            try:
                                inner, j2 = _parse_braced_argument(src, j)
                                macro_name = inner.strip().lstrip("\\")
                                j = j2
                            except ValueError:
                                pass
                    elif j < n and src[j] == "\\":
                        # \macroname (unbraced)
                        j += 1  # skip leading backslash
                        name_start = j
                        while j < n and src[j].isalpha():
                            j += 1
                        macro_name = src[name_start:j]
                    if macro_name and macro_name in _BOOK_COMMAND_TO_FIELD:
                        # Skip optional [nargs] or [nargs][default]
                        while j < n and src[j].isspace():
                            j += 1
                        if j < n and src[j] == "[":
                            _, j = _parse_optional_bracket_argument(src, j)
                            while j < n and src[j].isspace():
                                j += 1
                            if j < n and src[j] == "[":
                                _, j = _parse_optional_bracket_argument(src, j)
                                while j < n and src[j].isspace():
                                    j += 1
                        # The replacement text
                        if j < n and src[j] == "{":
                            try:
                                value, j = _parse_braced_argument(src, j)
                                field_name = _BOOK_COMMAND_TO_FIELD[macro_name]
                                _apply_book_field(book_info, field_name, value)
                                i = j
                            except ValueError:
                                pass
                    break  # matched one of the cmd_macros prefixes

            # Try inputs/includes
            if any(src.startswith(m, i) for m in _INPUT_MACROS):
                if src.startswith("\\input", i):
                    i += len("\\input")
                else:
                    i += len("\\include")

                # Skip whitespace
                while i < n and src[i].isspace():
                    i += 1
                if i >= n or src[i] != "{":
                    continue
                try:
                    target, i = _parse_braced_argument(src, i)
                except ValueError:
                    continue
                target_path = _resolve_include(target, path, search_paths)
                if target_path is not None:
                    process_file(target_path, via_link=via_link)
                continue

            # Chapters
            if any(src.startswith(m, i) for m in _CHAPTER_MACROS):
                if src.startswith("\\ulMainChapter", i):
                    macro = "\\ulMainChapter"
                elif src.startswith("\\ulSongChapter", i):
                    macro = "\\ulSongChapter"
                else:
                    macro = "\\chapter"
                i += len(macro)

                # For ulMainChapter, the syntax is
                #   \ulMainChapter[short]{long}{colorname}
                # For chapter/songchapter we only care about the first {title}.

                # Optional [..]
                while i < n and src[i].isspace():
                    i += 1
                if i < n and src[i] == "[":
                    _, i = _parse_optional_bracket_argument(src, i)
                    while i < n and src[i].isspace():
                        i += 1

                if i >= n or src[i] != "{":
                    continue
                try:
                    raw_title, i = _parse_braced_argument(src, i)
                except ValueError:
                    continue

                display_title = _tex_to_plain_text(raw_title.strip())
                slug = slugify(display_title, default="chapter")
                source_file_relative = _relative_to_doc_root(path, doc_root)
                chap = ChapterInfo(
                    title=display_title,
                    slug=slug,
                    source_file_relative=source_file_relative,
                )
                chapters.append(chap)
                current_chapter = chap
                # Do *not* reset ulSongNumber; we follow whatever \setcounter does
                continue

            # ulSongNumber counter
            if src.startswith("\\setcounter", i):
                i += len("\\setcounter")
                while i < n and src[i].isspace():
                    i += 1
                if i >= n or src[i] != "{":
                    continue
                try:
                    counter_name, i2 = _parse_braced_argument(src, i)
                except ValueError:
                    i += 1
                    continue
                counter_name = counter_name.strip()
                i = i2
                while i < n and src[i].isspace():
                    i += 1
                if i >= n or src[i] != "{":
                    continue
                try:
                    val_str, i = _parse_braced_argument(src, i)
                except ValueError:
                    continue
                if counter_name == "ulSongNumber":
                    try:
                        current_songnum = int(val_str.strip())
                    except ValueError:
                        current_songnum = None
                continue

            # \audio outside a song block
            if src.startswith("\\audio", i):
                audio_link, i_after = _parse_audio_command(src, i)
                if audio_link is not None:
                    if current_song_in_progress is None:
                        # Outside any song: attach to chapter or book
                        if current_chapter is not None:
                            current_chapter.audio_links.append(audio_link)
                        else:
                            book_info.audio_links.append(audio_link)
                    # If inside a song block the link is collected via
                    # _collect_audio_links_from_block after \endsong.
                    i = i_after
                    continue
                i += 1
                continue

            # Songs
            if src.startswith("\\beginsong", i):
                song_start = i
                try:
                    title, options, i_after_header = _parse_beginsong_header(src, i)
                except ValueError:
                    i += len("\\beginsong")
                    continue

                # The outer scanner skips comments, but this search jumps over
                # the body. Scan its tokens without rewriting source offsets.
                end_idx = i_after_end = n
                for token in _SONG_END_TOKENS.finditer(src, i_after_header):
                    if token["terminator"] and (token.end() == n or not src[token.end()].isalpha()):
                        end_idx, i_after_end = token.span()
                        break
                raw_block = src[song_start:end_idx]

                current_song_in_progress = True
                beginsong_line = src.count("\n", 0, song_start) + 1
                add_song(
                    title=title.strip(),
                    options=options,
                    tex_file=path,
                    beginsong_line=beginsong_line,
                    beginsong_start=song_start,
                    beginsong_header_end=i_after_header,
                    raw_block=raw_block,
                )
                current_song_in_progress = None

                i = i_after_end
                continue

            # Default: skip this backslash and continue
            i += 1

        visiting.remove(path)

    process_file(processed_tex)

    db_source_file_relative = _relative_to_doc_root(processed_tex, doc_root)
    creation_time = datetime.now(timezone.utc).isoformat()

    all_songs: List[SongInfo] = list(songs_without_chapter)
    for chap in chapters:
        all_songs.extend(chap.songs)
    songs_with_id = sum(1 for s in all_songs if s.id is not None)

    return SongbookData(
        book_info=book_info,
        chapters=chapters,
        songs_without_chapter=songs_without_chapter,
        source_file_relative=db_source_file_relative,
        total_songs=order_counter,
        songs_with_id=songs_with_id,
        creation_time=creation_time,
    )
