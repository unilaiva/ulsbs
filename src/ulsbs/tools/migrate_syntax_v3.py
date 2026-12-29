#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Migrate selection keys, verse modifiers, alternate chord headings, and authoring names (v3)."""

from __future__ import annotations

import argparse
import difflib
import re
import sys
from bisect import bisect_left
from collections import defaultdict
from typing import Sequence

from ..pitch_metadata import MODE_BY_SUFFIX
from .migrate_syntax_v2 import (
    Result, Token, _EditPlan, _apply_edit_plans, _group, _paths, _scan, _space,
    _without_joining_comments,
)
from .source_edit import read_source


_OLD = "ulSelectionSongKey"
_LIST = "ulIncludeOnlySongIds"
_LAYOUT = {"brk", "hardbrk", "forcebrk", "nextcol", "sclearpage", "scleardpage", "sclearoddpage"}
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]*")
_KEY = (
    r"[A-G](?:[#&]|\\(?:shrp|flt)(?:\{\}|[ \t]+|(?![A-Za-z])))?(?:"
    + "|".join(MODE_BY_SUFFIX) + ")"
)
_TARGET = r"(?:\\?~)?" + _KEY
_OVERRIDE = re.compile(
    r"\\" + _OLD + r"[ \t]*\{(" + _ID.pattern + r")\}[ \t]*\{(" + _TARGET + r")\}"
)
_LIST_NAMES = {_LIST, "ulIncludeOnlySongs"}
_NAMED = re.compile("|".join(r"\s*".join(name) for name in sorted(_LIST_NAMES | {_OLD})))
_END_CSNAME = re.compile(r"\s*\\endcsname(?![A-Za-z])")
# A comment consumes its own line ending; a blank line ends option lookahead.
_VERSE_GAP = r"[ \t]*(?:\r?\n[ \t]*)?(?:%[^\r\n]*\r?\n[ \t]*)*"
_VERSE_PLUS = re.compile(r"\\beginverse" + _VERSE_GAP + r"(?P<star>\*" + _VERSE_GAP + r")?(?P<plus>\+)")
_VERSE_NEXT = re.compile(_VERSE_GAP + r"([*+])")
_ALT_KEY = re.compile(_KEY + r"(?:[ \t]*/[ \t]*" + _KEY + ")*")
_LABEL_DELIMITERS = re.compile(r"\\(?:[A-Za-z]+|[\s\S])|[{}()]")
_OLD_GRID = "ulChordDiagramGrid"
_GRID = "ulChordBoxGrid"
_AUTHORING_RENAMES = {
    "ulSpace": "lyrspace",
    "gtab": "gchordbox",
    "gtabtrans": "ulRenderTransposedChordBox",
    _OLD_GRID: _GRID,
    "end" + _OLD_GRID: "end" + _GRID,
}
_AUTHORING_NAMED = re.compile("|".join(
    r"\s*".join(name) for name in sorted(_AUTHORING_RENAMES, key=len, reverse=True)
))
_AUTHORING_CANDIDATE = re.compile(r"\b(?:" + "|".join(_AUTHORING_RENAMES) + r")\b")
_ENVIRONMENT_ARGUMENT = {
    "begin", "end", "newenvironment", "renewenvironment", "provideenvironment",
    "NewDocumentEnvironment", "RenewDocumentEnvironment", "ProvideDocumentEnvironment",
    "DeclareDocumentEnvironment", "NewEnviron", "RenewEnviron",
    "AtBeginEnvironment", "AtEndEnvironment", "AfterEndEnvironment", "BeforeBeginEnvironment",
}
_ENVIRONMENT_HOOK = {"AddToHook", "AddToHookNext", "RemoveFromHook"}
_GRID_ARGUMENT = re.compile(r"\s*(" + _OLD_GRID + r")\s*")
_GRID_HOOK_ARGUMENT = re.compile(r"\s*env/(" + _OLD_GRID + r")/(?:before|begin|end|after)\s*")


def _literal_reference(token: Token, visible: str, names: re.Pattern[str]) -> re.Match[str] | None:
    """Recognize explicit csname spellings, not computed control sequences."""
    if token.name in {"csname", "ifcsname"}:
        match = names.match(visible, _space(visible, token.end))
        if match and _END_CSNAME.match(visible, match.end()):
            return match
    elif token.name in {"@nameuse", "@namedef", "@ifundefined"}:
        group = _group(visible, token.end)
        if group:
            start = _space(visible, group[0])
            end = group[1]
            while end > start and visible[end - 1].isspace():
                end -= 1
            return names.fullmatch(visible, start, end)
    return None


def _plan_authoring_renames(text: str, visible: str, tokens: list[Token],
                            scan_issues: list[tuple[int, str]]) -> _EditPlan:
    """Rename literal control words, environment names, and their supported references."""
    plan = _EditPlan(text)
    for token in tokens:
        if replacement := _AUTHORING_RENAMES.get(token.name):
            plan.edit(token.start + 1, token.end, replacement, token.name)
        elif match := _literal_reference(token, visible, _AUTHORING_NAMED):
            name = "".join(match[0].split())
            if match[0] == name:
                plan.edit(*match.span(), _AUTHORING_RENAMES[name], name)
            else:
                plan.issue(match.start(), f"fragmented control-sequence name {name} requires manual renaming")
        elif token.name in _ENVIRONMENT_ARGUMENT | _ENVIRONMENT_HOOK:
            start = _space(visible, token.end)
            if visible[start:start + 1] == "*":
                start += 1
            if group := _group(visible, start):
                start, end = group
                pattern = _GRID_HOOK_ARGUMENT if token.name in _ENVIRONMENT_HOOK else _GRID_ARGUMENT
                if match := pattern.fullmatch(visible, start, end):
                    plan.edit(*match.span(1), _GRID, _OLD_GRID)
                elif pattern.fullmatch(_without_joining_comments(text[start:end])):
                    plan.issue(start, f"fragmented environment name {_OLD_GRID} requires manual renaming")
    if scan_issues and (plan.edits or _AUTHORING_CANDIDATE.search(text, scan_issues[0][0])):
        for pos, reason in scan_issues:
            plan.issue(pos, f"authoring name migration requires manual review: {reason}")
    return plan


def _direct_prefix(text: str, tokens: dict[int, Token], stop: int) -> bool:
    """Accept only known initial declarations, not arguments or delayed/conditional code."""
    pos = _space(text, 0)
    for name in ("documentclass", "ulSelectionNumbering", "begin"):
        if pos == stop:
            return True
        token = tokens.get(pos)
        if token is None or token.name != name:
            continue
        end = token.end
        if name == "documentclass":
            option = _group(text, end, "[", "]")
            if option:
                # Class options containing executable tokens are not a proved boundary.
                if re.search(r"[\\#]", text[option[0]:option[1]]):
                    return False
                end = option[1] + 1
        group = _group(text, end)
        if group is None:
            return False
        value = text[group[0]:group[1]]
        if name == "documentclass":
            if not _ID.fullmatch(value):
                return False
            release = _group(text, group[1] + 1, "[", "]")
            if release:
                if not re.fullmatch(r"[0-9/=.-]+", text[release[0]:release[1]]):
                    return False
                group = release
        elif value not in ({"source", "sequential"} if name == "ulSelectionNumbering" else {"document"}):
            return False
        pos = _space(text, group[1] + 1)
    return pos == stop


def _alt_label_keys(label: str, visible: str) -> list[tuple[int, int]]:
    """Find complete parenthesized keys in prose, not inside TeX arguments."""
    groups = []
    braces = parentheses = start = 0
    for token in _LABEL_DELIMITERS.finditer(visible):
        if token[0] == "{":
            braces += 1
        elif token[0] == "}":
            braces -= 1
        elif not braces:
            if token[0] == "(":
                if not parentheses:
                    start = token.start()
                parentheses += 1
            elif token[0] == ")" and parentheses:
                parentheses -= 1
                if not parentheses and _ALT_KEY.fullmatch(label[start + 1:token.start()].strip()):
                    groups.append((start, token.end()))
    return groups


def _migrate_alt_headings(text: str, visible: str, tokens: list[Token], plan: _EditPlan) -> None:
    """Lift one literal heading per alternate set without rewriting the chord body."""
    ids = [token for token in tokens if token.name == "id"]
    positions = [token.start for token in ids]
    previous_tokens = {token.end: token for token in tokens}
    for token in tokens:
        if token.name != "altchords":
            continue
        pos = _space(text, token.end)
        option = _group(visible, pos, "[", "]")
        body = _group(visible, option[1] + 1 if option else pos)
        first = bisect_left(positions, body[0] if body else pos)
        if not body:
            if first < len(ids) and text[pos:pos + 1] in ("{", "["):
                plan.issue(token.start, r"\altchords requires a balanced argument; review its legacy heading")
            continue
        last = bisect_left(positions, body[1], lo=first)
        if first == last:
            continue
        if last - first != 1 or option:
            plan.issue(token.start, r"\altchords accepts one heading; review multiple \id commands or existing options")
            continue
        heading = ids[first]
        pos = _space(text, heading.end)
        palette = _group(visible, pos, "[", "]")
        label_pos = _space(text, palette[1] + 1) if palette else pos
        argument = _group(visible, label_pos)
        if not argument or argument[1] >= body[1]:
            plan.issue(heading.start, r"\id requires a balanced heading argument")
            continue
        color = text[palette[0]:palette[1]].strip() if palette else None
        if color is not None and not re.fullmatch(r"[1-6]", color):
            plan.issue(heading.start, r"\id requires a literal palette number from 1 to 6")
            continue
        label = text[argument[0]:argument[1]]
        keys = _alt_label_keys(label, visible[argument[0]:argument[1]])
        if len(keys) > 1:
            plan.issue(heading.start, r"\id has multiple parenthesized keys; combine them explicitly in key={...}")
            continue
        key = None
        if keys:
            start, end = keys[0]
            key = label[start + 1:end - 1].strip()
            left, right = label[:start], label[end:]
            space = " " if left.endswith((" ", "\t")) or right.startswith((" ", "\t")) else ""
            label = (left.rstrip(" \t") + space + right.lstrip(" \t")).strip(" \t")
            # Trimming an explicit control-space can leave a backslash that escapes the closing brace.
            if (len(label) - len(label.rstrip("\\"))) % 2:
                plan.issue(heading.start, r"Extracting the key from \id would break a TeX control-space (\ ); migrate this heading manually")
                continue
        fields = []
        if color is not None or not (label.strip() or key):
            fields.append(f"color={color or '1'}")
        if label:
            fields.append(f"label={{{label}}}")
        if key:
            fields.append(f"key={{{key}}}")
        plan.edit(token.end, token.end, "[" + ", ".join(fields) + "]", "altchords")

        # Retain comments between arguments and don't turn an ID-only line into
        # a paragraph break. Leave all source outside the ID span untouched.
        gaps = [text[heading.end:pos]]
        if palette:
            gaps.append(text[palette[1] + 1:label_pos])
        replacement = "".join(gap for gap in gaps if "%" in gap)
        end = argument[1] + 1
        line_prefix = (text[text.rfind("\n", 0, heading.start) + 1:heading.start] + replacement)
        if not line_prefix.rsplit("\n", 1)[-1].strip() and re.match(r"[ \t]*(?:\r?\n|\Z)", text[end:]):
            replacement += "%"
        elif not replacement and (previous := previous_tokens.get(heading.start)) and (
            previous.name[0:1] in previous.letters and text[end:end + 1] in previous.letters
        ):
            replacement = " "  # Delimit the previous control word without adding visible space.
        plan.edit(heading.start, end, replacement, "id")


def migrate_text(text: str, *, at_letter: bool = False) -> Result:
    """Plan an all-or-nothing edit of one file; never follow inputs or expand TeX."""
    scan_issues: list[tuple[int, str]] = []
    tokens, visible, _ = _scan(text, at_letter, lambda p, m: scan_issues.append((p, m)))
    structural = _migrate_structural(text, visible, tokens, scan_issues)
    if not structural.safe:
        return structural

    renames = _plan_authoring_renames(text, visible, tokens, scan_issues)
    if not renames.diagnostics and structural.text != text:
        # A legacy heading can move a command into its new label. Rename in the
        # resulting text so moved tokens are neither missed nor edited twice.
        scan_issues = []
        tokens, visible, _ = _scan(structural.text, at_letter, lambda p, m: scan_issues.append((p, m)))
        renames = _plan_authoring_renames(structural.text, visible, tokens, scan_issues)
    result = _apply_edit_plans(renames.source, renames)
    if not result.safe:
        result.text = text
    result.converted.update(structural.converted)
    return result


def _migrate_structural(text: str, visible: str, tokens: list[Token],
                        scan_issues: list[tuple[int, str]]) -> Result:
    """Plan the v3 changes that remove or move syntax instead of renaming it."""
    plan = _EditPlan(text)
    overrides = [token for token in tokens if token.name == _OLD]

    def review(pos: int, reason: str) -> None:
        plan.issue(pos, f"\\{_OLD} requires manual migration: {reason}; "
                   f"move the intended targets into \\{_LIST}{{id=target,...}}")

    for token in tokens:
        named = _literal_reference(token, visible, _NAMED)
        reference = "".join(named[0].split()) if named else None
        if reference == _OLD or (overrides and reference in _LIST_NAMES):
            review(token.start, f"named control-sequence reference to {reference}")
        if token.name == "beginverse" and (match := _VERSE_PLUS.match(text, token.start)):
            start, end = match.span("plus")
            replacement = ""
            # Keep literal lyric punctuation from becoming an option (or a new
            # migration candidate), and don't join a control word to lyric text.
            following = _VERSE_NEXT.match(text, end)
            if following and (following[1] == "+" or not match["star"]):
                replacement = r"\relax"
            elif start == token.end and end < len(text) and (
                text[end].isalpha() or text[end] in token.letters
            ):
                replacement = " "
            elif (not text[text.rfind("\n", 0, start) + 1:start].strip(" \t")
                  and re.match(r"[ \t]*(?:\r?\n|\Z)", text[end:])):
                # Deleting a modifier on its own line must not introduce \par.
                replacement = "%"
            plan.edit(start, end, replacement, "beginverse+")
    _migrate_alt_headings(text, visible, tokens, plan)
    for pos, reason in scan_issues:
        if overrides or _OLD in text[pos:]:
            review(pos, reason)
        elif plan.converted["beginverse+"] or _VERSE_PLUS.search(text, pos):
            plan.issue(pos, f"verse modifier migration requires manual review: {reason}")
        if plan.converted["id"] or (r"\altchords" in text and r"\id" in text):
            plan.issue(pos, f"alternate chord heading migration requires manual review: {reason}")
    if not overrides or plan.diagnostics:
        return _apply_edit_plans(text, plan)

    lists = [token for token in tokens if token.name in _LIST_NAMES]
    if len(lists) != 1 or lists[0].name != _LIST:
        for token in overrides:
            review(token.start, "expected exactly one ID selection list and no other selection lists in this file")
        return _apply_edit_plans(text, plan)

    selection = lists[0]
    group = _group(text, selection.end)
    if not group or re.search(r"\n[ \t\r]*\n", text[selection.end:group[1]]):
        review(selection.start, "expected one balanced literal ID list without blank lines")
        return _apply_edit_plans(text, plan)
    start, end = group
    offsets: dict[str, list[int]] = defaultdict(list)
    pos = _space(text, start)
    while pos < end:
        match = _ID.match(text, pos, end)
        if match:
            offsets[match[0]].append(match.end())
            pos = _space(text, match.end())
            if pos == end:
                break
            if text[pos] == ",":
                pos = _space(text, pos + 1)
                continue
        review(pos, "expected literal comma-separated IDs without existing inline targets")
        return _apply_edit_plans(text, plan)

    targets: dict[str, str] = {}
    cursor: int | None = None
    for token in sorted([selection, *overrides], key=lambda token: token.start):
        line_start = text.rfind("\n", 0, token.start) + 1
        if text[line_start:token.start].strip(" \t"):
            review(token.start, "expected a standalone command starting on its own line")
            break
        if cursor is None:
            if not _direct_prefix(text, {t.start: t for t in tokens}, token.start):
                review(token.start, "selection block is not in a direct initial document position")
                break
        elif _space(text, cursor) != token.start:
            review(token.start, "overrides must be adjacent to the list, separated only by whitespace or comments")
            break

        match = None if token == selection else _OVERRIDE.match(text, token.start)
        if token != selection and not match:
            review(token.start, "expected a one-line override with a literal ID and target key")
            break
        cursor = match.end() if match else end + 1
        line_end = text.find("\n", cursor)
        line_end = len(text) if line_end < 0 else line_end + 1
        tail = text[cursor:line_end].lstrip(" \t")
        if tail.strip("\r\n") and not tail.startswith("%"):
            review(token.start, "only a trailing comment may follow a standalone command")
            break
        if match:
            song_id, target = match.groups()
            if song_id in _LAYOUT:
                review(token.start, f"{song_id!r} is a layout directive, not a song ID")
            elif song_id not in offsets:
                review(token.start, f"{song_id!r} does not appear in the selection list")
            elif song_id in targets:
                review(token.start, f"{song_id!r} has more than one override")
            else:
                targets[song_id] = target
                # Remove the line rather than creating a new blank (paragraph) line.
                span = (token.start, cursor) if tail.startswith("%") else (line_start, line_end)
                plan.edit(*span, "", _OLD)

    if not plan.diagnostics:
        for song_id, target in targets.items():
            for offset in offsets[song_id]:
                plan.edit(offset, offset, "=" + target, _LIST)
    return _apply_edit_plans(text, plan)


def main(argv: Sequence[str] | None = None) -> int:
    """Check, diff, or atomically rewrite validated project source files."""
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--check", action="store_true", help="exit 1 for changes or diagnostics")
    modes.add_argument("--diff", action="store_true", help="show validated unified diffs")
    modes.add_argument("--write", action="store_true", help="atomically write validated files")
    parser.add_argument("paths", nargs="+", metavar="PATH")
    args = parser.parse_intermixed_args(argv)
    path_errors: list[OSError] = []
    try:
        paths = _paths(args.paths, errors=path_errors)
    except ValueError as exc:
        parser.error(str(exc))

    changed = 0
    review = len(path_errors)
    for error in path_errors:
        print(f"source traversal requires review: {error}", file=sys.stderr)
    for path in paths:
        try:
            source = read_source(path)
            result = migrate_text(source.text, at_letter=path.suffix in {".cls", ".sty"})
            for diagnostic in result.diagnostics:
                print(f"{path}:{diagnostic.line}:{diagnostic.column}: {diagnostic.message}",
                      file=sys.stderr)
            if not result.safe:
                review += 1
            elif result.text != source.text:
                changed += 1
                if args.diff:
                    for line in difflib.unified_diff(
                        source.text.splitlines(True), result.text.splitlines(True),
                        fromfile=str(path), tofile=str(path),
                    ):
                        sys.stdout.write(line if line.endswith("\n") else
                                         line + "\n\\ No newline at end of file\n")
                elif args.write:
                    source.replace(result.text)
        except (OSError, ValueError) as exc:
            print(f"{path}: {exc}", file=sys.stderr)
            review += 1
    print(f"Scanned {len(paths) + len(path_errors)} files; {changed} would change; {review} need review.",
          file=sys.stderr)
    return int(bool(review or (args.check and changed)))


if __name__ == "__main__":
    raise SystemExit(main())
