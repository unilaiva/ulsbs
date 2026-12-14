# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""ulsbs-bookmeta

CLI helper to:

- dump song/chapter metadata as JSON
- dump a simplified plain-text or Markdown summary of the book contents
- check song id coverage/validity
- interactively create/fix song ids in source files
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
import re
import secrets
import string
import sys
from pathlib import Path
from typing import Iterable, List

# Test for python version before importing any package modules.
REQUIRED = (3, 11)
if sys.version_info < REQUIRED:
    sys.stderr.write(
        "This script requires Python {}.{}+, but you are running {}.{}.{}\n".format(
            REQUIRED[0], REQUIRED[1], *sys.version_info[:3]
        )
    )
    raise SystemExit(1)


from ..constants import CONFIG_FILENAME, CONTENT_DIRNAME, INCLUDE_DIRNAME  # noqa: E402
from ..songdb import SongInfo, SongbookData, build_song_database  # noqa: E402 (must test Python version first)
from ..tex_source import SongHeader, comment_spans, literal_text, next_argument  # noqa: E402
from ..ui import UI  # noqa: E402 (must test Python version first)
from ..util import slugify  # noqa: E402 (must test Python version first)
from .source_edit import SourceSnapshot, SymlinkSourceError, read_source  # noqa: E402


_ID_RE = re.compile(r"^[a-z0-9-]+$")


def _is_valid_song_id(value: str) -> bool:
    return _ID_RE.fullmatch(value) is not None


def _random_id_suffix(length: int = 6) -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _flatten_songs_in_order(db) -> list[SongInfo]:
    songs = list(db.songs_without_chapter)
    for chap in db.chapters:
        songs.extend(chap.songs)
    return songs


def _song_location_key(song: SongInfo) -> tuple[str, int, int] | None:
    """Return a key identifying a specific \beginsong definition in a file."""

    if (
        song.source_file_absolute is None
        or song.beginsong_start is None
        or song.beginsong_header_end is None
    ):
        return None

    # The scanner has already given each source a stable absolute path.
    return (
        str(song.source_file_absolute),
        int(song.beginsong_start),
        int(song.beginsong_header_end),
    )


def _deduplicate_songs_by_location(songs: list[SongInfo]) -> list[SongInfo]:
    """Remove duplicate SongInfo entries that point to the same source location."""

    out: list[SongInfo] = []
    seen: set[tuple[str, int, int]] = set()
    for s in songs:
        k = _song_location_key(s)
        if k is None:
            out.append(s)
            continue
        if k in seen:
            continue
        seen.add(k)
        out.append(s)
    return out


def _parse_texinputs_env() -> List[Path]:
    """Return directories from the TEXINPUTS environment variable."""

    raw = os.environ.get("TEXINPUTS")
    if not raw:
        return []

    dirs: List[Path] = []
    for part in raw.split(":"):
        part = part.strip()
        if not part:
            continue
        if part.endswith("//"):
            part = part[:-2] or "."
        dirs.append(Path(part).expanduser())
    return dirs


def _normalise_include_dirs(
    main_tex: Path, include_dirs: Iterable[str] | None, *, editing: bool = False,
) -> List[Path]:
    """Build the include search path list."""

    main_dir = main_tex.parent
    cwd = Path.cwd()
    dirs: List[Path] = [main_dir]

    cli_dirs: List[Path] = []
    if include_dirs:
        for d in include_dirs:
            if d:
                cli_dirs.append(Path(d).expanduser())

    auto_dirs: List[Path] = [
        main_dir / CONTENT_DIRNAME,
        main_dir / INCLUDE_DIRNAME,
        cwd / CONTENT_DIRNAME,
        cwd / INCLUDE_DIRNAME,
    ]

    env_dirs = _parse_texinputs_env()

    seen = {main_dir}
    for group in (cli_dirs, auto_dirs, env_dirs):
        for p in group:
            p = p.absolute() if editing else p.resolve()
            if p not in seen:
                dirs.append(p)
                seen.add(p)

    return dirs


def _edit_project_root(main_tex: Path) -> Path:
    """Use the enclosing project of the selected path, not of a symlink target."""
    fallback = None
    for parent in main_tex.parents:
        resolved = parent.resolve()
        if resolved != Path(os.path.normpath(parent)):
            continue  # Do not adopt a linked directory's project as the owner.
        if fallback is None:
            fallback = resolved
        if (resolved / CONFIG_FILENAME).is_file():
            return resolved
    assert fallback is not None  # An absolute file path has at least the root ancestor.
    return fallback


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ulsbs-bookmeta",
        description=(
            "Parse a songbook main TeX file and either output JSON, plain text or Markdown metadata, "
            "check song ids, or interactively create/fix song ids. "
            "Follows \\input / \\include using MAIN_TEX's directory, any -I paths, "
            f"'{CONTENT_DIRNAME}' / '{INCLUDE_DIRNAME}' subdirectories under MAIN_TEX and the current working "
            "directory, and TEXINPUTS."
        ),
    )

    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--json", action="store_true", help="Output SongbookData as JSON")
    mode.add_argument(
        "--plain",
        action="store_true",
        help=(
            "Output a simplified plain-text listing of the book structure and songs "
            "(titles/ids/audio/lyrics/translations only)"
        ),
    )
    mode.add_argument(
        "--markdown",
        action="store_true",
        help=(
            "Output a simplified Markdown listing of the book structure and songs "
            "(titles/ids/audio/lyrics/translations only)"
        ),
    )
    mode.add_argument(
        "--check-song-ids",
        action="store_true",
        help="List songs with missing ids and malformed ids, and print a summary",
    )
    mode.add_argument(
        "--create-song-ids",
        action="store_true",
        help="Interactively create/fix song ids in TeX source files",
    )

    p.add_argument(
        "main_tex",
        metavar="MAIN_TEX",
        help="Main songbook TeX file (typically the same one you'd pass to ulsbs-compile)",
    )
    p.add_argument(
        "-I",
        "--include-dir",
        action="append",
        dest="include_dirs",
        default=None,
        help=(
            "Additional directory to search for \\input / \\include files. "
            "Can be given multiple times. Searched after MAIN_TEX's directory but before "
            f"automatic '{CONTENT_DIRNAME}' / '{INCLUDE_DIRNAME}' subdirectories and TEXINPUTS."
        ),
    )

    p.add_argument(
        "-o",
        "--output",
        type=Path,
        help=(
            "(json/plain/markdown modes only) Write output to this file instead of stdout. "
            "In --json mode this writes JSON; in --plain/--markdown modes this writes the text output."
        ),
    )

    p.add_argument(
        "-i",
        "--only-song-ids",
        nargs="+",
        default=None,
        metavar="ID",
        help=(
            "Only include songs whose beginsong option 'id' matches one of these values. "
            "This filter is applied in all modes (json/plain/markdown/check/create)."
        ),
    )

    p.add_argument(
        "--include-plain-lowercase-lyrics",
        action="store_true",
        default=False,
        help=(
            "(json mode only) Include lowercased plain-text lyrics and translations in the JSON output "
            "(lyrics_plain_lowercase fields). Increases JSON size."
        ),
    )

    p.add_argument(
        "--psv",
        type=Path,
        default=None,
        help=(
            "(json mode only) Path to a .ulsbs.psv file containing ID/number/page overrides. "
            "If omitted, uses '<MAIN_TEX_STEM>.ulsbs.psv' from MAIN_TEX's directory if it exists."
        ),
    )

    return p


def _rewrite_beginsong_header(header: SongHeader, *, new_id: str) -> str:
    """Change ID fields using the same ordered source spans used by metadata."""
    raw = header.raw
    new_option = f"id={{{new_id}}}"
    if header.options_start is None:
        return raw + f"[{new_option}]"

    ids = [field for field in header.fields if field.key == "id"]
    if not ids:
        offset = header.options_start - header.start
        comma = "," if literal_text(raw[offset:-1]).strip() else ""
        return raw[:offset] + new_option + comma + raw[offset:]

    for index in range(len(ids) - 1, -1, -1):
        field = ids[index]
        start, end = field.start - header.start, field.end - header.start
        if index:
            comma = next_argument(raw, end)
            if raw[comma:comma + 1] == ",":
                raw = raw[:comma] + raw[comma + 1:]
        # A comment can occur even inside an assignment. Keep it and its
        # original line ending when replacing the surrounding ID tokens.
        old_field = raw[start:end]
        comments = "".join(old_field[a:b] for a, b in comment_spans(old_field))
        raw = raw[:start] + ("" if index else new_option) + comments + raw[end:]
    return raw


@dataclass(frozen=True)
class _PlannedChange:
    path: Path
    line: int | None
    start: int
    end: int
    old_header: str
    new_header: str


def _plan_id_fixes(songs: list[SongInfo], sources: dict[Path, SourceSnapshot]) -> list[_PlannedChange]:
    """Plan edits for the selected, writable songs that need an ID."""
    changes: list[_PlannedChange] = []
    for song in songs:
        loc_key = _song_location_key(song)
        header = song._source_header
        if loc_key is None or header is None:
            raise RuntimeError(
                f"Song '{song.title}' is missing internal source location info; rebuild db with updated ulsbs"
            )
        # Create new id
        title_for_slug = song.title if song.title else ""
        base = slugify(title_for_slug, default="unknown")
        new_id = f"{base}-{_random_id_suffix(6)}"

        path = Path(loc_key[0])
        if sources[path].text[header.start:header.end] != header.raw:
            raise RuntimeError(f"Refusing to plan change: source header did not match snapshot: {path}")
        new_header = _rewrite_beginsong_header(header, new_id=new_id)

        changes.append(
            _PlannedChange(
                path=path,
                line=song.beginsong_line,
                start=header.start,
                end=header.end,
                old_header=header.raw,
                new_header=new_header,
            )
        )

    return changes


def _prepare_changes(
    changes: list[_PlannedChange], sources: dict[Path, SourceSnapshot], aliases: dict[Path, set[Path]],
) -> list[tuple[SourceSnapshot, str]]:
    """Validate the reviewed batch before any replacements, then compose per-file edits."""
    by_file: dict[Path, list[_PlannedChange]] = {}
    for ch in changes:
        by_file.setdefault(ch.path, []).append(ch)

    edits: list[tuple[SourceSnapshot, str]] = []
    for path in sorted(by_file):
        source = sources[path]
        for alias in sorted(aliases.get(path, ())):
            if alias.resolve(strict=True) != path:
                raise ValueError(f"{alias}: symlink target changed; review the edit again")
        source.check_current()
        txt = source.text

        # Apply from bottom to top so indices remain valid
        items_sorted = sorted(by_file[path], key=lambda c: c.start, reverse=True)
        for ch in items_sorted:
            if txt[ch.start : ch.end] != ch.old_header:
                raise RuntimeError(
                    f"Refusing to apply change: file content changed unexpectedly: {path}"
                )
            txt = txt[: ch.start] + ch.new_header + txt[ch.end :]

        edits.append((source, txt))
    return edits


def _run_json_mode(ns, db: SongbookData) -> int:
    if ns.output:
        db.to_json_file(ns.output)
    else:
        sys.stdout.write(db.to_json())
    return 0


def _run_plain_mode(ns, db: SongbookData) -> int:
    # Plain/Markdown output must remain uncolored.
    txt = db.to_text(markdown=False)
    if ns.output:
        ns.output.write_text(txt, encoding="utf-8")
    else:
        sys.stdout.write(txt)
    return 0


def _run_markdown_mode(ns, db: SongbookData) -> int:
    # Plain/Markdown output must remain uncolored.
    txt = db.to_text(markdown=True)
    if ns.output:
        ns.output.write_text(txt, encoding="utf-8")
    else:
        sys.stdout.write(txt)
    return 0


def _run_check_mode(ui: UI, db) -> int:
    songs = _deduplicate_songs_by_location(_flatten_songs_in_order(db))

    missing: list[SongInfo] = []
    bad: list[SongInfo] = []

    for s in songs:
        if s.id is None:
            missing.append(s)
        elif not _is_valid_song_id(s.id):
            bad.append(s)

    for s in missing:
        loc = f"{s.source_file_relative}:{s.beginsong_line or '?'}"
        title = ui.colorize(repr(s.title), ui.C_WHITE)
        ui.line(ui.colorize("NO ID:   ", ui.C_YELLOW), f"{title} ({loc})")

    for s in bad:
        loc = f"{s.source_file_relative}:{s.beginsong_line or '?'}"
        title = ui.colorize(repr(s.title), ui.C_WHITE)
        ui.line(ui.colorize("BAD ID:  ", ui.C_RED), f"{s.id!r} for {title} ({loc})")

    ui.plain("")
    if missing:
      ui.warning_line(f"{len(missing)} missing ids")
    if bad:
      ui.error_line(f"{len(bad)} malformed ids")

    return 1 if (missing or bad) else 0


def _run_create_mode(
    ui: UI, db: SongbookData, sources: dict[Path, SourceSnapshot],
    external_links: dict[Path, Path], aliases: dict[Path, set[Path]],
) -> int:
    songs = _deduplicate_songs_by_location(_flatten_songs_in_order(db))
    editable = []
    skipped = 0
    for song in songs:
        if song.id is not None and _is_valid_song_id(song.id):
            continue
        path = song.source_file_absolute
        if path is not None and path in external_links:
            problem = "missing ID" if song.id is None else f"malformed ID {song.id!r}"
            ui.warning_line(f"{path}:{song.beginsong_line or '?'}: {problem} for {song.title!r}; "
                            "read-only because it was reached through an external symlink.", stderr=True)
            ui.see_line(f"Symlink path: {external_links[path]}", stderr=True)
            skipped += 1
        else:
            editable.append(song)

    if skipped:
        ui.info_line("Fix IDs in shared sources from the project that owns them.", stderr=True)
    changes = _plan_id_fixes(editable, sources)

    if not changes:
        if skipped:
            ui.info_line("No writable ID changes to apply.")
            return 1
        ui.info_line("No missing/malformed ids found; nothing to do.")
        return 0

    for ch in changes:
        loc = f"{ch.path}:{ch.line or '?'}"
        ui.line(ui.colorize('FILE: ', ui.C_WHITE), loc)
        ui.line(ui.colorize('OLD:  ', ui.C_BROWN), ch.old_header.strip())

        new_header_display = ch.new_header.strip()
        m = re.search(r"id=\{([^}]*)\}", new_header_display)
        if m:
            token = f"id={{{m.group(1)}}}"
            new_header_display = new_header_display.replace(
                token,
                ui.colorize(token, ui.C_YELLOW),
                1,
            )

        ui.line(ui.colorize('NEW:  ', ui.C_LBLUE), new_header_display)
        ui.plain("")

    print(f"Apply these {len(changes)} changes? [y/N]: ", end="", flush=True)
    try:
        resp = input("").strip().lower()
    except KeyboardInterrupt:
        ui.plain("")
        ui.abort_line("Aborted; no files were modified.")
        return 130
    if resp not in ("y", "Y", "yes"):
        ui.plain("")
        ui.abort_line("Aborted; no files were modified.")
        return int(bool(skipped))

    edits = _prepare_changes(changes, sources, aliases)
    updated = 0
    try:
        for source, text in edits:
            source.replace(text)
            updated += 1
    except KeyboardInterrupt:
        ui.plain("")
        ui.abort_line("Aborted during apply; completed replacements were kept. Review the source diff.")
        return 130
    except (OSError, ValueError) as exc:
        ui.error_line(f"Could not update {source.path}: {exc}")
        ui.error_line(f"Stopped after updating {updated} of {len(edits)} files; completed edits were kept.")
        return 1
    ui.plain("")
    ui.success_line(f"Applied {len(changes)} change(s).")
    return int(bool(skipped))


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    ns = parser.parse_args(argv)

    ui = UI(use_colors=True)

    try:
        main_tex = Path(ns.main_tex).expanduser()
        main_tex = main_tex.absolute() if ns.create_song_ids else main_tex.resolve()
        if not main_tex.exists():
            raise FileNotFoundError(f"File not found: {ns.main_tex}")
        if not main_tex.is_file():
            raise RuntimeError(f"Not a regular file: {ns.main_tex}")

        if ns.output and (ns.check_song_ids or ns.create_song_ids):
            raise RuntimeError("--output is only valid in --json/--plain/--markdown modes")

        include_dirs = _normalise_include_dirs(main_tex, ns.include_dirs, editing=ns.create_song_ids)

        project_root = _edit_project_root(main_tex) if ns.create_song_ids else None
        sources: dict[Path, SourceSnapshot] = {}
        external_links: dict[Path, Path] = {}
        aliases: dict[Path, set[Path]] = {}

        def source_reader(selected: Path, path: Path, via_link: Path | None) -> tuple[str, Path | None]:
            assert project_root is not None  # This reader is only installed for editing.
            try:
                source = None
                if via_link is None and path == Path(os.path.normpath(selected)):
                    # Check actual components as well: 'link/../file' can resolve
                    # to the same spelling as lexical normalization.
                    try:
                        source = read_source(selected)
                    except SymlinkSourceError:
                        pass
                if source is None:
                    if via_link is not None or not path.is_relative_to(project_root):
                        via_link = via_link or selected
                        external_links.setdefault(path, via_link)
                    else:
                        aliases.setdefault(path, set()).add(selected)
                    if path not in sources:
                        sources[path] = read_source(path)
                else:
                    sources.setdefault(path, source)
            except OSError as exc:
                raise OSError(f"{selected}: {exc}") from exc
            # Keep repeated includes on the same snapshot used for review and offsets.
            return sources[path].text, via_link

        # Decide which (optional) .ulsbs.psv file to use.
        # PSV is only applied in --json mode.
        psv_file: Path | None = None
        if ns.json:
            if ns.psv is not None:
                psv_file = ns.psv.expanduser().resolve()
            else:
                default_psv = (main_tex.parent / f"{main_tex.stem}.ulsbs.psv").resolve()
                if default_psv.is_file():
                    psv_file = default_psv
        else:
            if ns.psv is not None:
                msg = "Note: --psv is ignored unless --json is used"
                ui.warning_line(msg, True)

        try:
            db = build_song_database(
                processed_tex=main_tex,
                include_search_paths=include_dirs,
                plain_lowercase_lyrics=(ns.include_plain_lowercase_lyrics if ns.json else False),
                ulsbs_psv_file=psv_file,
                source_reader=source_reader if ns.create_song_ids else None,
            )
        except Exception as e:
            extra = f" (psv: {psv_file})" if psv_file is not None else ""
            ui.error_line(f"Failed to build song database{extra}: {e}")
            return 1

        # Apply optional song-id filtering in all modes.
        if ns.only_song_ids:
            existing_ids = {s.id for s in _flatten_songs_in_order(db) if s.id is not None}
            missing = [sid for sid in ns.only_song_ids if sid not in existing_ids]
            db = db.filter_by_song_ids(ns.only_song_ids)
            if missing:
                msg = "--only-song-ids: not found: " + ", ".join(missing)
                ui.warning_line(msg, True)

        if ns.json:
            # JSON output must remain uncolored.
            return _run_json_mode(ns, db)
        if ns.plain:
            return _run_plain_mode(ns, db)
        if ns.markdown:
            return _run_markdown_mode(ns, db)
        if ns.check_song_ids:
            return _run_check_mode(ui, db)
        if ns.create_song_ids:
            return _run_create_mode(ui, db, sources, external_links, aliases)

        raise RuntimeError("No mode selected")

    except KeyboardInterrupt:
        ui.plain("")
        ui.abort_line("Aborted; no files were modified.")
        return 130
    except Exception as e:
        ui.error_line(str(e))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
