# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Scan authored book directives and walk literal includes in document order."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
import re

from .constants import TEX_SUFFIXES
from .tex_source import (
    SongHeader, next_argument, next_command, read_audio, read_braced, read_optional,
    read_song_header, song_body_end,
)


SourceReader = Callable[[Path, Path, Path | None], tuple[str, Path | None]]


@dataclass(frozen=True, slots=True)
class SourceCommand:
    """A recognized book directive with opaque arguments, not evaluated TeX."""

    name: str
    arguments: tuple[str, ...]
    options: str | None = None


@dataclass(frozen=True, slots=True)
class SourceSong:
    """One song occurrence before title, lyric or ID normalization."""

    header: SongHeader
    line: int
    body: str


def _file_records(src: str, book_macros: Collection[str]) -> Iterator[SourceCommand | SourceSong]:
    """Read only the directives that book metadata consumes or follows."""
    pos = 0
    previous_song_start = 0
    line = 1
    while (command := next_command(src, pos)) is not None:
        name = command["name"]
        pos = command.end()
        try:
            if name == "beginsong":
                header = read_song_header(src, command.start())
                body_end, pos = song_body_end(src, header.end)
                prefix = src[previous_song_start:header.start]
                line += prefix.count("\n") + prefix.count("\r") - prefix.count("\r\n")
                previous_song_start = header.start
                yield SourceSong(header, line, src[header.end:body_end])
            elif name in {"input", "include", "PassOptionsToClass"}:
                value, pos = read_braced(src, next_argument(src, pos))
                if name == "PassOptionsToClass":
                    # Preserve the exporter convention of accumulating options
                    # regardless of the named target class.
                    target = next_argument(src, pos)
                    if src[target:target + 1] == "{":
                        try:
                            _, pos = read_braced(src, target)
                        except ValueError:
                            pass
                    yield SourceCommand("class_options", (), value)
                else:
                    yield SourceCommand(name, (value,))
            elif name == "documentclass":
                options, pos = read_optional(src, next_argument(src, pos))
                try:
                    classname, pos = read_braced(src, next_argument(src, pos))
                except ValueError:
                    classname = ""
                yield SourceCommand(name, (classname,), options)
            elif name in {"renewcommand", "newcommand", "providecommand"}:
                target = next_argument(src, pos)
                if src[target:target + 1] == "{":
                    macro, args = read_braced(src, target)
                    macro = macro.strip()
                else:
                    token = next_command(src, target)
                    if token is None or token.start() != target:
                        continue
                    macro, args = token[0], token.end()
                if not macro.startswith("\\") or macro[1:] not in book_macros:
                    continue
                # Optional nargs and default arguments are not metadata.
                for _ in range(2):
                    _, args = read_optional(src, next_argument(src, args))
                value, pos = read_braced(src, next_argument(src, args))
                yield SourceCommand("book_macro", (macro[1:], value))
            elif name in {"chapter", "ulMainChapter", "ulSongChapter"}:
                _, pos = read_optional(src, next_argument(src, pos))
                title, pos = read_braced(src, next_argument(src, pos))
                yield SourceCommand("chapter", (title,))
            elif name == "setcounter":
                counter, pos = read_braced(src, next_argument(src, pos))
                value, pos = read_braced(src, next_argument(src, pos))
                if counter.strip() == "ulSongNumber":
                    yield SourceCommand(name, (value,))
            elif name == "audio":
                url, options, pos = read_audio(src, pos)
                yield SourceCommand(name, (url,), options)
        except ValueError:
            # A malformed literal is not a record or an editable song header.
            # Resume looking for commands after what was successfully consumed.
            continue


def _find_target(
    name: str, path: Path, search_paths: Sequence[Path], *, documentclass: bool,
) -> Path | None:
    """Find the first match, retaining the spelling (including symlinks)."""
    name = name.strip()
    if not name:
        return None
    target = Path(name)
    if documentclass:
        candidates = [target if target.suffix else target.with_suffix(".cls")]
    else:
        if target.suffix == ".ly" and re.match(r"ulsbs-(?:include|internal)", target.stem):
            return None  # Engine LilyPond includes carry no book metadata.
        candidates = [target, *(Path(name + suffix) for suffix in TEX_SUFFIXES if target.suffix != suffix)]
    for base in (path.parent, *search_paths):
        for candidate in candidates:
            selected = base / candidate
            if selected.is_file():
                return selected
    return None


def walk_book_source(
    main: Path, search_paths: Sequence[Path], book_macros: Collection[str],
    *, source_reader: SourceReader | None = None,
) -> Iterator[tuple[Path, SourceCommand | SourceSong]]:
    """Yield source records depth-first, skipping cycles but not repeated imports.

    The optional snapshot reader owns edit safety and can carry a read-only
    route through nested imports. Read-only scans tolerate malformed UTF-8.
    """
    visiting: set[Path] = set()

    def walk(selected: Path, route: Path | None = None) -> Iterator[tuple[Path, SourceCommand | SourceSong]]:
        path = selected.resolve()
        if path in visiting:
            return
        visiting.add(path)
        try:
            if source_reader is None:
                with path.open(encoding="utf-8", errors="replace", newline="") as file:
                    src = file.read()
            else:
                src, route = source_reader(selected, path, route)
            for record in _file_records(src, book_macros):
                if isinstance(record, SourceCommand) and record.name in {"input", "include", "documentclass"}:
                    is_class = record.name == "documentclass"
                    if is_class:
                        yield path, record  # The first class declaration identifies the book.
                    target = _find_target(record.arguments[0], path, search_paths, documentclass=is_class)
                    if target is not None:
                        yield from walk(target, route)
                    if is_class and record.options:
                        # The caller's options take precedence over class-file defaults.
                        yield path, SourceCommand("class_options", (), record.options)
                else:
                    yield path, record
        finally:
            visiting.remove(path)

    yield from walk(main)
