# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Read literal book metadata syntax without expanding or executing TeX.

Offsets are half-open character offsets in the original decoded source, even
when a parsed value excludes comments. This is not a migration or runtime parser.
"""

from __future__ import annotations

from dataclasses import dataclass
import re


_NEWLINE = re.compile(r"\r\n?|\n")
_COMMENT = re.compile(r"%[^\r\n]*(?:\r\n?|\n)?")
_COMMENT_OR_SYMBOL = re.compile(r"(?P<comment>%[^\r\n]*(?:\r\n?|\n)?)|\\[^\r\n]")
_COMMAND_OR_COMMENT = re.compile(r"\\(?:(?P<name>[^\W\d_]+)|[^\r\n])|%[^\r\n]*")
_FIELD_KEY = re.compile(r"[A-Za-z0-9_*]+")


def comment_spans(src: str) -> list[tuple[int, int]]:
    """Return comment spans including their original line endings, not control symbols."""
    return [m.span() for m in _COMMENT_OR_SYMBOL.finditer(src) if m["comment"]]


def literal_text(src: str) -> str:
    """Drop comments and normalize newlines in a value, leaving other TeX opaque."""
    return _NEWLINE.sub("\n", _COMMENT_OR_SYMBOL.sub(lambda m: "" if m["comment"] else m[0], src))


def next_argument(src: str, pos: int, limit: int | None = None) -> int:
    """Look past whitespace and comments, without touching the source."""
    limit = len(src) if limit is None else limit
    while pos < limit:
        if src[pos].isspace():
            pos += 1
        elif src[pos] == "%":
            pos = _COMMENT.match(src, pos, limit).end()
        else:
            break
    return pos


def _group_end(src: str, start: int, opener: str) -> int:
    if src[start:start + 1] != opener:
        raise ValueError(f"Expected {opener!r} at position {start}")
    # Braces protect brackets inside an optional argument. A literal control
    # symbol (e.g. \} or \%) is not an argument delimiter or a comment.
    pending = ["}" if opener == "{" else "]"]
    pos = start + 1
    while pos < len(src):
        char = src[pos]
        if char == "%":
            pos = _COMMENT.match(src, pos).end()
            continue
        if char == "\\" and pos + 1 < len(src) and not src[pos + 1].isalpha():
            pos += 2
            continue
        if char == pending[-1]:
            pending.pop()
            if not pending:
                return pos + 1
        elif char == "{":
            pending.append("}")
        elif char == "[" and pending[-1] == "]":
            pending.append("]")
        elif char == "}":
            raise ValueError(f"Unmatched '}}' at position {pos}")
        pos += 1
    raise ValueError(f"Unterminated {opener!r} starting at {start}")


def read_braced(src: str, start: int) -> tuple[str, int]:
    """Read a required braced value and return its text and exclusive end."""
    end = _group_end(src, start, "{")
    return literal_text(src[start + 1:end - 1]), end


def read_optional(src: str, start: int) -> tuple[str | None, int]:
    """Read a bracketed value, or return (None, start) if it is absent."""
    if src[start:start + 1] != "[":
        return None, start
    end = _group_end(src, start, "[")
    return literal_text(src[start + 1:end - 1]), end


@dataclass(frozen=True, slots=True)
class KeyValue:
    """A literal field and the exact source range excluding surrounding trivia."""

    key: str
    value: str
    start: int
    end: int


def _to_comma(src: str, pos: int, limit: int) -> int:
    """Find the next comma outside a comment, control symbol or brace group."""
    while pos < limit and src[pos] != ",":
        if src[pos] == "%":
            pos = _COMMENT.match(src, pos, limit).end()
        elif src[pos] == "\\" and pos + 1 < limit and not src[pos + 1].isalpha():
            pos += 2
        elif src[pos] == "{":
            pos = _group_end(src, pos, "{")
        else:
            pos += 1
    return pos


def read_fields(src: str, start: int = 0, end: int | None = None) -> tuple[KeyValue, ...]:
    """Read the literal comma-separated fields, in order and with duplicates."""
    limit = len(src) if end is None else end
    fields = []
    pos = start
    while (pos := next_argument(src, pos, limit)) < limit:
        if src[pos] == ",":
            pos += 1
            continue
        key = _FIELD_KEY.match(src, pos, limit)
        if key is None:
            pos = _to_comma(src, pos, limit)
            continue
        field_end = key.end()
        pos = next_argument(src, field_end, limit)
        value = ""
        if pos < limit and src[pos] == "=":
            field_end = pos + 1
            pos = next_argument(src, field_end, limit)
            if pos < limit and src[pos] == "{":
                value, pos = read_braced(src, pos)
                field_end = pos
            else:
                value_start = pos
                pos = _to_comma(src, pos, limit)
                raw = src[value_start:pos]
                value = literal_text(raw).strip()
                # Do not include trailing comments or whitespace in the edit.
                end_of_value = 0
                after = 0
                for begin, after_comment in comment_spans(raw):
                    portion = raw[after:begin].rstrip()
                    if portion:
                        end_of_value = after + len(portion)
                    after = after_comment
                portion = raw[after:].rstrip()
                if portion:
                    end_of_value = after + len(portion)
                if end_of_value:
                    field_end = value_start + end_of_value
        fields.append(KeyValue(key[0], value, key.start(), field_end))
    return tuple(fields)


def option_values(raw: str) -> dict[str, str]:
    """Project a literal options list onto the metadata convention: last value wins."""
    return {field.key: field.value for field in read_fields(raw)}


@dataclass(frozen=True, slots=True)
class SongHeader:
    """Parsed beginsong header; all offsets (including fields) are file-relative."""

    start: int
    end: int
    raw: str
    title: str
    options_start: int | None  # First character inside [...], not the opening bracket.
    fields: tuple[KeyValue, ...]


def read_song_header(src: str, start: int) -> SongHeader:
    """Read one literal beginsong header; raise ValueError for unbalanced arguments."""
    command = _COMMAND_OR_COMMENT.match(src, start)
    if command is None or command["name"] != "beginsong":
        raise ValueError(f"Expected \\beginsong at position {start}")
    title, end = read_braced(src, next_argument(src, command.end()))
    opts = next_argument(src, end)
    if src[opts:opts + 1] == "[":
        end = _group_end(src, opts, "[")
        fields = read_fields(src, opts + 1, end - 1)
        return SongHeader(start, end, src[start:end], title, opts + 1, fields)
    return SongHeader(start, end, src[start:end], title, None, ())


def next_command(src: str, pos: int) -> re.Match[str] | None:
    """Find the next literal control word, skipping comments and control symbols."""
    for token in _COMMAND_OR_COMMENT.finditer(src, pos):
        if token["name"]:
            return token
    return None


def song_body_end(src: str, start: int) -> tuple[int, int]:
    """Return the start/end of the exact endsong token, or EOF for both."""
    for token in _COMMAND_OR_COMMENT.finditer(src, start):
        if token["name"] == "endsong":
            return token.span()
    return len(src), len(src)


def read_audio(src: str, args: int) -> tuple[str, str | None, int]:
    """Read the braced URL and optional options, in either supported order."""
    pos = next_argument(src, args)
    if src[pos:pos + 1] == "[":
        options, pos = read_optional(src, pos)
        url, end = read_braced(src, next_argument(src, pos))
    else:
        url, end = read_braced(src, pos)
        try:
            options, opt_end = read_optional(src, next_argument(src, end))
        except ValueError:
            options = None  # The already-read URL is still usable.
        else:
            if options is not None:
                end = opt_end
    return url, options, end
