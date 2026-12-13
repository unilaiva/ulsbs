# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Compiler diagnostic records, tool-log parsing, and worker warning attribution."""

from __future__ import annotations

import re
import sys
import warnings
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable, Literal

from .util import read_text


@dataclass(frozen=True)
class Diagnostic:
    """One unformatted diagnostic; source is the existing reporting group."""

    source: str
    category: str
    message: str
    log_path: Path | None = None
    occurrences: int = 1
    affected_count: int | None = None
    severity: Literal["warning", "advisory"] = "warning"
    phase: str | None = None
    tool: str | None = None
    file: Path | None = None
    line: int | None = None
    column: int | None = None


def warning_count(records: Iterable[Diagnostic]) -> int:
    """Count warning occurrences, not groups or affected artifacts."""
    return sum(item.occurrences for item in records if item.severity == "warning")


def advisory_count(records: Iterable[Diagnostic]) -> int:
    """Count advisory occurrences separately from warnings."""
    return sum(item.occurrences for item in records if item.severity == "advisory")


def host_text(text: str, cfg) -> str:
    """Translate project paths embedded in diagnostic text for host consumers."""
    paths = cfg.runtime.project_paths
    return text.replace(str(paths.project_root) + "/", str(paths.host_project_root) + "/")


@dataclass(frozen=True)
class ToolLog:
    """One invocation's diagnostic input, with its own relative-path base."""

    path: Path
    source: str
    phase: str
    tool: str
    cwd: Path

    def collect(self) -> tuple[Diagnostic, ...]:
        """Parse this invocation, retaining the path even after retirement."""
        try:
            text = read_text(self.path)
        except OSError as error:
            return (Diagnostic("Reporting", "unreadable-log", f"Cannot inspect {self.source} log: {error}",
                               self.path, phase=self.phase, tool=self.tool),)
        return parse_tool_warnings(text, self.source, self.path, phase=self.phase, tool=self.tool, cwd=self.cwd)


@dataclass
class JobDiagnostics:
    """Worker-owned records and selected logs, transferred with the parent lease."""

    records: list[Diagnostic] = field(default_factory=list)
    logs: dict[Path, ToolLog] = field(default_factory=dict, init=False)
    latest_tex: ToolLog | None = field(default=None, init=False)

    def track(self, log: ToolLog) -> None:
        """Keep one entry per path; only the latest typesetting pass is authoritative."""
        if log.tool == "lualatex":
            self.latest_tex = log
        else:
            self.logs[log.path] = log

    def collect_logs(self) -> None:
        """Consume selected logs once, in stage order then final TeX."""
        for log in self.logs.values():
            self.records.extend(log.collect())
        self.logs.clear()
        if self.latest_tex is not None:
            self.records.extend(self.latest_tex.collect())
            self.latest_tex = None


_worker_warnings: ContextVar[tuple[Callable[[Diagnostic], None], str] | None] = ContextVar(
    "ulsbs_worker_warnings", default=None)


@contextmanager
def capture_library_warnings(emit: Callable[[Diagnostic], None], phase: str):
    """Bind only Python library warnings to this admitted worker phase."""
    token = _worker_warnings.set((emit, phase))
    try:
        if getattr(sys.flags, "context_aware_warnings", False):
            with warnings.catch_warnings():
                warnings.simplefilter("always")
                yield
        else:
            yield
    finally:
        _worker_warnings.reset(token)


@contextmanager
def dispatch_library_warnings():
    """Bridge Python's process hook once per run, never in competing pool threads."""
    previous = warnings.showwarning

    def showwarning(message, category, filename, lineno, file=None, line=None):
        worker = _worker_warnings.get()
        if worker is None:
            previous(message, category, filename, lineno, file, line)
        else:
            emit, phase = worker
            # Keep the existing message, while exposing the origin independently.
            emit(Diagnostic("Python", category.__name__, f"{message} ({filename}:{lineno})",
                            phase=phase, tool="Python", file=Path(filename), line=lineno))

    with warnings.catch_warnings():
        # A library warning at the same code site still belongs to each job. On
        # interpreters with context-local filters, bind this at the worker instead.
        if not getattr(sys.flags, "context_aware_warnings", False):
            warnings.simplefilter("always")
        warnings.showwarning = showwarning
        try:
            yield
        finally:
            warnings.showwarning = previous


_TEX_HEADER = re.compile(
    r"^(?:LaTeX(?: Font)? Warning\b|(?:Package|Class) \S+ Warning\b|"
    r"(?:pdfTeX|LuaTeX|LuaHBTeX|XeTeX|TeX|dvipdfmx|Fontconfig) warning\b|"
    r"warning\s+\([^\n)]+\)\s*:|"
    r"Missing character:|(?:Overfull|Underfull) \\[hv]box\b)", re.IGNORECASE,
)
_UNDERFULL = re.compile(r"^Underfull \\[hv]box\b", re.IGNORECASE)
_CONTINUATION = re.compile(r"^\((?:[^()\s]+)\)\s+")
_REF_RECAP = re.compile(r"\bThere were undefined (?:references|citations)\b", re.IGNORECASE)
_FONT_RECAP = re.compile(
    r"\bSome font shapes were not available,? defaults substituted\b", re.IGNORECASE,
)
_LOCATED_WARNING = re.compile(r"^(?P<file>.+?):(?P<line>\d+)(?::(?P<column>\d+))?:\s*warning\s*:", re.I)
_TEX_INPUT_LINE = re.compile(r"\bon input line (\d+)\.?$", re.I)
_TEX_BOX_LINE = re.compile(r"\b(?:detected at line|in paragraph at lines?) (\d+)\b", re.I)


def _located_tex_warning(line: str) -> bool:
    """Recognize file-line TeX warnings without treating LilyPond text as TeX."""
    match = _LOCATED_WARNING.match(line)
    return match is not None and Path(match["file"]).suffix.lower() in {".tex", ".sty", ".cls"}


def _category(message: str) -> str:
    if _UNDERFULL.match(message):
        return "spacing"
    if message.startswith("Package ulsbs-selection Warning:"):
        return "song-selection"
    if re.search(r"\bbarcheck\b", message, re.I):
        return "barcheck"
    if re.search(r"missing character:|missing[- ]glyph|no glyph|glyph .+ (?:missing|not found)", message, re.I):
        return "missing-glyph"
    if re.search(r"\bfont\b|\bfonts\b|font shapes?", message, re.I):
        return "fonts"
    if re.search(r"\b(?:references?|citations?|labels?|hyperreferences?)\b", message, re.I):
        return "references"
    if re.search(r"Overfull \\[hv]box|\b(?:layout|page break|line break)\b", message, re.I):
        return "layout"
    if re.match(r"(?:Package|Class) \S+ Warning\b", message, re.I):
        return "package"
    return "other"


def _continues(raw: str, previous: str, source: str) -> bool:
    line = raw.strip()
    return bool(line and (
        _CONTINUATION.match(line)
        or (raw[:1].isspace() and not line.startswith(("[", "[]", "!")))
        or (source == "TeX" and len(previous) >= 70
            and not previous.rstrip().endswith((".", "!", "?")))
    ) and not re.match(r"!|l\.\d+\b|[^\r\n]+:\d+:|"
                       r"(?:Underfull|Overfull) \\[hv]box|(?:warning|error|info):", line, re.I))


def strip_tex_warnings(text: str) -> str:
    """Remove TeX diagnostic records from error excerpts, preserving actual errors.

    Warning reporting uses only the last engine invocation; an arbitrary step's
    error log may instead contain a preflight or otherwise superseded run.
    """
    output, skipping, previous = [], False, ""
    for raw in text.splitlines(keepends=True):
        line = raw.strip()
        if _TEX_HEADER.match(line) or _located_tex_warning(line):
            skipping = True
        elif not (skipping and _continues(raw, previous, "TeX")):
            skipping = False
            output.append(raw)
        previous = raw.rstrip("\r\n")
    return "".join(output)


def parse_tool_warnings(
    text: str, source: str, log_path: Path | None = None, *, phase: str | None = None,
    tool: str | None = None, cwd: Path | None = None,
) -> tuple[Diagnostic, ...]:
    """Parse diagnostics in encounter order, grouping identical normalized records.

    Underfull boxes are spacing advisories, not warnings. Closing recaps are
    omitted only when their specific warning records are present in this text.
    ``affected_count`` is reserved for callers with artifact-level knowledge.
    """
    name = source.casefold()
    if name in {"tex", "latex", "pdflatex", "lualatex", "xelatex", "pdftex", "luatex", "luahbtex", "xetex"}:
        source = "TeX"
    elif name == "lilypond":
        source = "LilyPond"

    # A location must contain a line number, so a filename containing "warning"
    # is not mistaken for a diagnostic header.
    aliases = {
        "Audio": ("ulsbs-midi2audio", "fluidsynth", "ffmpeg"),
        "Images": ("pdftoppm", "magick", "convert"),
        "ConTeXt": ("context", "contextjit"),
    }
    prefix = "|".join(re.escape(name) for name in (source, *aliases.get(source, ())))
    generic_header = re.compile(
        rf"^(?:(?:{prefix})(?:\s+\([^\n]*\))?\s*:\s*|"
        rf"(?:{prefix})\s+|[^\n]+:\d+(?::\d+)?:\s*)?warning\s*:",
        re.IGNORECASE,
    )
    records: list[tuple[str, str]] = []
    parts: list[str] = []
    previous = ""
    for raw in text.splitlines():
        line = raw.strip()
        header = generic_header.match(line) or (source == "TeX" and _TEX_HEADER.match(line))
        if header:
            if parts:
                records.append((parts[0], " ".join(parts)))
            parts = [line]
        elif parts and _continues(raw, previous, source):
            parts.append(_CONTINUATION.sub("", line))
        else:
            if parts:
                records.append((parts[0], " ".join(parts)))
            parts = []
        previous = raw
    if parts:
        records.append((parts[0], " ".join(parts)))

    records = [(header, re.sub(r"\s+", " ", record).strip()) for header, record in records]
    specific_refs = any(
        re.search(r"\b(?:Reference|Citation|Hyper reference)\b.+\bundefined\b", record, re.I)
        and not _REF_RECAP.search(record) for _, record in records
    )
    specific_fonts = any(
        re.search(r"\bFont shape\b.+\bundefined\b", record, re.I)
        and not _FONT_RECAP.search(record) for _, record in records
    )
    grouped: dict[tuple[str, Path | None, int | None, int | None], Diagnostic] = {}
    for header, record in records:
        if source == "LilyPond":
            body = re.split(r"\bwarning\s*:\s*", record, maxsplit=1, flags=re.I)[-1]
            if body == "Unable to auto-detect default settings":
                continue
        if source == "TeX" and (
            (specific_refs and _REF_RECAP.search(record))
            or (specific_fonts and _FONT_RECAP.search(record))
        ):
            continue
        file = line_no = column = None
        if match := _LOCATED_WARNING.match(header):
            file = Path(match["file"])
            if cwd is not None:
                file = cwd / file
            line_no = int(match["line"])
            column = int(match["column"]) if match["column"] else None
        elif source == "TeX" and (match := _TEX_INPUT_LINE.search(record)):
            # TeX's wrapped warning supplies a line but does not name its file.
            line_no = int(match[1])
        elif source == "TeX" and re.match(r"^(?:Underfull|Overfull) \\[hv]box\b", header, re.I):
            if match := _TEX_BOX_LINE.search(record):
                line_no = int(match[1])
        key = (record, file, line_no, column)
        if key in grouped:
            old = grouped[key]
            grouped[key] = replace(old, occurrences=old.occurrences + 1)
        else:
            severity = "advisory" if source == "TeX" and _UNDERFULL.match(record) else "warning"
            grouped[key] = Diagnostic(source, _category(record), record, log_path, severity=severity,
                                      phase=phase, tool=tool, file=file, line=line_no, column=column)
    return tuple(grouped.values())


@dataclass(frozen=True)
class ErrorEvidence:
    """A failure log snapshot shared by the retained report and terminal renderer."""

    location: tuple[Path, int, str] | None = None
    lines: tuple[str, ...] = ()
    read_error: str | None = None


def read_error_evidence(log_path: Path, cwd: Path, *, max_lines: int | None = None) -> ErrorEvidence:
    """Find concrete TeX locations and remove superseded TeX warnings from the excerpt."""
    try:
        text = strip_tex_warnings(read_text(log_path))
    except OSError as error:
        return ErrorEvidence(read_error=str(error))
    match = re.search(r"^([^\r\n]+?\.(?:tex|sty|cls)):(\d+):[ \t]*(.+)$", text, re.M)
    location = ((cwd / match[1]).resolve(), int(match[2]), match[3]) if match is not None else None
    lines = text.splitlines() if max_lines is None or max_lines > 0 else []
    if max_lines is not None and max_lines > 0:
        lines = lines[-max_lines:]
    return ErrorEvidence(location, tuple(lines))
