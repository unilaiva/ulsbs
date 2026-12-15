# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Original-footprint LilyPond alternatives for multikey and selection PDFs.

The first TeX pass supplies semantic song keys; generated lilypond-book
fragments supply score identities. Musical boundaries captured during original
engraving are replayed and verified before accepting multi-system alternatives.
Cached or newly engraved alternatives must fit the original score footprint;
failed alternatives fall back to the original notation through TeX dispatch.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shlex
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from fractions import Fraction
from functools import partial
from importlib import resources
from itertools import groupby
from pathlib import Path

import pikepdf

from . import lilypond_score_cache as cache
from .constants import LILYPOND_SCORE_MIN_SCALE
from .diagnostics import Diagnostic
from .pitch_metadata import MODE_BY_SUFFIX, NATURAL_FIFTHS, SIGNATURE_ADJUSTMENT_BY_MODE
from .util import read_text, run_cmd, write_text
from .timing import measure


_NATURAL = (0, 2, 4, 5, 7, 9, 11)
_LETTERS = ("c", "d", "e", "f", "g", "a", "b")
_TAILS = {
    "ulsbs-include-tail" + suffix + clef + ".ly"
    for suffix in ("", "-notab", "-notab-nolyrics", "-lyricsbetween",
                   "-multivoice-notab", "-multivoice-twotabs")
    for clef in ("", "_bassclef")
}
_HEADS = {"ulsbs-include-head.ly", "ulsbs-include-head-spacious.ly"}
_INCLUDE = re.compile(r'\\include\s+"([^"\n]+)"')
_GRAPHIC = re.compile(r"\\includegraphics\{([^{}]+)\}")
_WRAPPED = re.compile(r"\\ulScoreSystem\{[a-f0-9]+\}\{\d+\}\{([^{}]+)\}")
_BAD_CONTENT = re.compile(r"No (?:open )?string for pitch|cannot find[^\n]*string|programming error|fatal error", re.I)
_BOUNDARY_INCLUDE = '\n\\include "ulsbs-score-boundaries.ily"\n'
_RESPELLING = resources.files(__package__) / "assets" / "ly" / "ulsbs-score-respell.ily"
_BAD_SIGNATURE = "ULSBS-SIGNATURE-DOUBLE-ACCIDENTAL"
_SIGNATURE_REASON = "key signature requires double accidentals; use an engraveable key spelling"
_MODE_SUFFIX = {mode: suffix for suffix, (mode, _) in MODE_BY_SUFFIX.items()}
_Boundaries = tuple[tuple[Fraction, Fraction, Fraction, Fraction], ...]
_Dimensions = tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class Score:
    """Describe an original score, its system graphics, and transposition limits."""

    identity: str
    source: Path
    graphics: tuple[str, ...]
    tail_position: int | None
    unsupported: str | None
    boundaries: _Boundaries = ()
    capture_boundaries: bool = False


def _minimum_scale_tex() -> str:
    """Carry the current Python fitting policy into the generated TeX bindings.

    Write this header even before alternatives exist, so the draft and final
    passes use one threshold. Compute it at call time rather than retaining a
    separate policy value in a template or another module.
    """
    return rf"\def\ulScoreMinimumScale{{{LILYPOND_SCORE_MIN_SCALE}}}" + "\n"


@measure("scores.prepare")
def prepare_scores(directory: Path, basename: str) -> dict[str, Score]:
    """Reset dispatch/status, write draft fitting policy, and wrap score inclusions.

    Preserve generated break tokens and original graphics. Only the fresh policy
    header remains in the bindings until generation supplies accepted variants.
    """
    for suffix in (".ulsbs-score-variants.tex", ".ulsbs-scores.json", ".ulsbs-score-results.json"):
        (directory / (basename + suffix)).unlink(missing_ok=True)
    write_text(directory / (basename + ".ulsbs-score-variants.tex"), _minimum_scale_tex())
    scores = {}
    inventory = directory / (basename + ".ulsbs-lilypond-systems.json")
    fragments = ([directory / name for name in json.loads(read_text(inventory))]
                 if inventory.is_file() else sorted(directory.rglob("*-systems.tex")))
    for fragment in fragments:
        if "ulsbs-score-variants" in fragment.relative_to(directory).parts:
            continue
        text = _WRAPPED.sub(lambda match: r"\includegraphics{" + match[1] + "}", read_text(fragment))
        # lilypond-book can repeat the same system inclusion. Preserve every
        # placement, but do not mistake repeated references for distinct music.
        graphics = tuple(dict.fromkeys(_GRAPHIC.findall(text)))
        if not graphics:
            continue
        source = fragment.with_name(fragment.name.removesuffix("-systems.tex") + ".ly")
        identity = hashlib.sha256(fragment.relative_to(directory).as_posix().encode()).hexdigest()[:20]
        reason, position = _support(source)
        boundaries = ()
        try:
            boundaries = _boundaries(source.with_suffix(".ulsbs-boundaries"))
        except (OSError, ValueError):
            pass
        if len(graphics) > 1 and len(boundaries) != len(graphics):
            reason = reason or "original musical boundaries are unavailable"
        if any(start_grace > 0 or end_grace > 0 for _, start_grace, _, end_grace in boundaries):
            reason = reason or "positive grace-time system boundaries are unsupported"
        if boundaries and boundaries[-1][3]:
            reason = reason or "final system boundary within grace music is unsupported"
        scores[identity] = Score(identity, source, graphics, position, reason, boundaries)
        indexes = {graphic: index for index, graphic in enumerate(graphics, 1)}

        def wrap(match, identity=identity, indexes=indexes):
            """Tag a graphic inclusion with its score identity and system index."""
            return rf"\ulScoreSystem{{{identity}}}{{{indexes[match[1]]}}}{{{match[1]}}}"

        write_text(fragment, _GRAPHIC.sub(wrap, text))
    return scores


def _support(source: Path) -> tuple[str | None, int | None]:
    """Return an unsupported reason or the insertion point before score assembly."""
    if not source.is_file():
        return "generated LilyPond source is unavailable", None
    text = read_text(source)
    # Mask comments but retain character positions for the include insertion.
    clean = re.sub(r"%\{[\s\S]*?%\}|%[^\n]*", lambda match: " " * len(match[0]), text)
    includes = list(_INCLUDE.finditer(clean))
    tails = [match for match in includes if match[1] in _TAILS]
    heads = [match for match in includes if match[1] in _HEADS]
    # Repeated identical headers before the definitions need no source repair.
    # Never permit a header reset interleaved with music or other settings.
    if (not heads or len({match[1] for match in heads}) != 1
            or any(clean[left.end():right.start()].strip()
                   for left, right in zip(heads, heads[1:], strict=False))):
        return "custom or unrecognized score structure", None
    blocks = list(re.finditer(r"\\score\b", clean))
    allowed = _HEADS | _TAILS | {"lilypond-book-preamble.ly"}
    if not blocks and len(tails) == 1:
        position = tails[0].start()
    elif len(blocks) == 1 and not tails and _named_score(clean[blocks[0].start():]):
        position = blocks[0].start()
        allowed |= {"ulsbs-internal-scorepart-tabstaff.ly", "ulsbs-internal-score-midi.ly"}
    else:
        return "custom or unrecognized score structure", None
    if heads[-1].end() > position:
        return "custom or unrecognized score structure", None
    if any(match[1] not in allowed for match in includes):
        return "additional LilyPond includes are not yet supported", None
    return None, position


def _named_score(text: str) -> bool:
    """Recognize two declarative assemblies, not arbitrary LilyPond or Scheme.

    Every pitched staff must consume the transformed named melody/chords. Fixed
    octave shifts and numeric engraving settings remain in their original place.
    """
    chords = r'\\new\s+ChordNames\s*\{\s*\\theChords\s*\}'
    staff = (r'\\new\s+Staff\s*\{\s*\\clef\s+"treble"\s*'
             r"(?:\\transpose\s+c'\s+c\s+)?"
             r'\\new\s+Voice\s*=\s*"theVoice"\s*\{\s*\\theMelody\s*\}\s*\}')
    tab = r'\\include\s+"ulsbs-internal-scorepart-tabstaff\.ly"'
    lyrics = (r'\\new\s+Lyrics\s+\\lyricsto\s+"theVoice"\s*'
              r'\{\s*\\theLyrics(?:One|Two|Three|Four|Five|Six)\s*\}')
    between = rf'{chords}\s*{staff}\s*(?:{lyrics}\s*)+{tab}\s*(?:{lyrics}\s*)*'
    grouped = (
        rf'{chords}\s*\\new\s+StaffGroup\s+\\with\s*\{{\s*'
        r'\\override\s+StaffGrouper\.staffgroup-staff-spacing\.padding\s*=\s*#\d+(?:\.\d+)?\s*\}'
        rf'\s*<<\s*{staff}\s*{tab}\s*'
        r'\\new\s+TabStaff\s*\{\s*\\tabFullNotation\s+\\stemDown\s*'
        r'\\clef\s+"moderntab"\s+\\set\s+minimumFret\s*=\s*#\d+\s*'
        r"\\transpose\s+c'\s+c\s+\\theMelody\s*\}\s*>>"
    )
    return re.fullmatch(
        rf'\\score\s*\{{\s*<<\s*(?:{between}|{grouped})\s*>>\s*'
        r'\\layout\s*\{\s*\}\s*\}\s*'
        r'\\include\s+"ulsbs-internal-score-midi\.ly"\s*', text) is not None


def _boundaries(path: Path) -> _Boundaries:
    """Read and validate contiguous main/grace-time system boundary pairs."""
    try:
        rows = tuple(sorted(tuple(Fraction(value) for value in line.split())
                            for line in read_text(path).splitlines() if line.strip()))
    except ZeroDivisionError as error:
        raise ValueError("invalid musical system boundaries") from error
    if not rows or any(len(row) != 4 or row[:2] >= row[2:] for row in rows):
        raise ValueError("invalid musical system boundaries")
    if any(left[2:] != right[:2] for left, right in zip(rows, rows[1:], strict=False)):
        raise ValueError("noncontiguous musical system boundaries")
    return rows


def _replay(boundaries) -> str:
    """Build a parallel timing voice that forces the original system breaks."""
    # A parallel timing voice preserves repeats, pickups, lyrics, and polyphony.
    def skip(duration):
        """Construct a Scheme skip event for the given musical duration."""
        return f"(make-music 'SkipEvent 'duration (ly:make-duration 0 0 {duration}))"

    force = "(make-music 'LineBreakEvent 'break-permission 'force)"
    events, previous = [], Fraction(0)
    for main, group in groupby((row[2:] for row in boundaries[:-1]), key=lambda point: point[0]):
        points = [grace for _, grace in group]
        if main != previous:
            events.append(skip(main - previous))
        # One grace block per main moment: its total length starts the first
        # break at the exact negative grace time, then advances towards zero.
        negative = [grace for grace in points if grace < 0]
        if negative:
            grace_events = []
            for grace, following in zip(negative, [*negative[1:], Fraction(0)], strict=True):
                grace_events.extend((force, skip(following - grace)))
            events.append("(make-music 'GraceMusic 'element "
                          "(make-music 'SequentialMusic 'elements (list "
                          + " ".join(grace_events) + ")))")
        if 0 in points:
            events.append(force)
        previous = main
    return r'''
theMelody = #(make-music 'SimultaneousMusic 'elements
  (list theMelody #{ \autoLineBreaksOff #}
    (make-music 'SequentialMusic 'elements (list EVENTS))))
'''.replace("EVENTS", " ".join(events))


def interval(source: dict, target: dict, semitones: int) -> tuple[str, str]:
    """Spell a signed interval using TeX's authoritative tonic letters."""
    def note(key):
        """Return a tonic's LilyPond spelling and unwrapped semitone pitch."""
        letter, accidental = _tonic(key)
        return _LETTERS[letter] + "es" * max(-accidental, 0) + "is" * max(accidental, 0), (
            _NATURAL[letter] + accidental)

    original, original_pitch = note(source)
    destination, destination_pitch = note(target)
    octaves, remainder = divmod(semitones - destination_pitch + original_pitch, 12)
    if remainder:
        raise ValueError("target tonic disagrees with requested offset")
    destination += "'" * max(0, octaves) + "," * max(0, -octaves)
    return original, destination


@measure("scores.dimensions")
def _dimensions(path: Path) -> tuple[float, float]:
    """Return the validated crop-box or media-box size of a single-page PDF."""
    with pikepdf.open(path) as pdf:
        if len(pdf.pages) != 1:
            raise ValueError("system graphic must have exactly one page")
        box = pdf.pages[0].get("/CropBox", pdf.pages[0].MediaBox)
        try:
            coordinates = tuple(float(value) for value in box)
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError("invalid system graphic box") from error
        if len(coordinates) != 4 or not all(math.isfinite(value) for value in coordinates):
            raise ValueError("invalid system graphic box")
        width, height = coordinates[2] - coordinates[0], coordinates[3] - coordinates[1]
        if not all(math.isfinite(n) and n > 0 for n in (width, height)):
            raise ValueError("invalid system graphic dimensions")
        return width, height


def _tonic(key: dict) -> tuple[int, int]:
    """Decode the exact tonic, accepting old letter/pitch sidecars too."""
    if not isinstance(key, dict):
        raise ValueError("invalid tonic metadata")
    if "tonic_fifths" in key:
        fifths = key["tonic_fifths"]
        if type(fifths) is int:
            letter = (4 * fifths) % 7
            accidental = (fifths - NATURAL_FIFTHS[letter]) // 7
            if abs(accidental) <= 1:
                return letter, accidental
    elif (type(key.get("letter")) is int and 0 <= key["letter"] <= 6
          and type(key.get("pitch")) is int and 0 <= key["pitch"] <= 11):
        letter = key["letter"]
        accidental = (key["pitch"] - _NATURAL[letter] + 6) % 12 - 6
        if abs(accidental) <= 1:
            return letter, accidental
    raise ValueError("unsupported tonic accidental or spelling metadata")


def _key_pc(key: dict) -> int:
    letter, accidental = _tonic(key)
    return (_NATURAL[letter] + accidental) % 12


def _key_mode(key: dict) -> str | None:
    if "tonic_fifths" in key:
        mode = key.get("declared_mode")
        signature = key.get("signature_fifths")
        if (isinstance(mode, str) and mode in SIGNATURE_ADJUSTMENT_BY_MODE
                and type(signature) is int
                and signature == key["tonic_fifths"] + SIGNATURE_ADJUSTMENT_BY_MODE[mode]):
            return mode
    elif type(key.get("minor")) is int and key["minor"] in (0, 1):
        return ("major", "minor")[key["minor"]]
    return None


def _valid_key(key: object, *, mode: bool = False) -> bool:
    """Check exact spelling and mode/signature consistency for structured requests."""
    try:
        _tonic(key)
    except ValueError:
        return False
    return not (mode or "tonic_fifths" in key) or _key_mode(key) is not None


def _key_signature(key: dict, source: dict) -> int:
    letter, accidental = _tonic(key)
    mode = _key_mode(key) or _key_mode(source)
    return NATURAL_FIFTHS[letter] + 7 * accidental + SIGNATURE_ADJUSTMENT_BY_MODE[mode]


def _key_binding(key: dict) -> str:
    if "tonic_fifths" in key:
        return f'{key["tonic_fifths"]}-{key["declared_mode"]}'
    return f'{key["letter"]}-{key["pitch"]}-{key["minor"]}'


def _key_label(key: object, source: object = None) -> str:
    if not _valid_key(key):
        return "unknown"
    letter, accidental = _tonic(key)
    mode = _key_mode(key) or (_key_mode(source) if _valid_key(source, mode=True) else None)
    suffix = _MODE_SUFFIX.get(mode, "")
    if "tonic_fifths" not in key:
        return _LETTERS[letter] + {-1: "es", 0: "", 1: "is"}[accidental] + suffix
    return _LETTERS[letter].upper() + {-1: "\N{MUSIC FLAT SIGN}", 0: "", 1: "\N{MUSIC SHARP SIGN}"}[accidental] + suffix


def _read_requests(path: Path) -> list:
    """Read the common draft envelope, leaving request validation to each mode."""
    envelope = json.loads(read_text(path))
    if (not isinstance(envelope, dict) or envelope.get("schema_version") != 1
            or not isinstance(envelope.get("requests"), list)):
        raise ValueError("unsupported request schema")
    return envelope["requests"]


def _write_bindings(path: Path, bindings: Iterable[tuple[str, str]]) -> None:
    """Write the fitting policy and the supplied bindings in caller-owned order."""
    write_text(path, _minimum_scale_tex() + "".join(
        rf"\expandafter\def\csname {name}\endcsname{{{graphic}}}" + "\n" for name, graphic in bindings))


@dataclass
class _EngravingCounts:
    """Count actual tool calls and validated cache hits within one chain."""

    engravings: int = 0
    cache_hits: int = 0


@dataclass(frozen=True)
class _EngravingAttempt:
    """Record the signed interval, private tool log, and any rejection reason."""

    interval: int
    log: str
    reason: str | None


@dataclass(frozen=True)
class _EngravingResult:
    """One offset's outcome, or a fallback that never reached an engraving attempt."""

    attempts: tuple[_EngravingAttempt, ...] = ()
    graphic: str | None = None
    fallback_reason: str | None = None
    boundaries: _Boundaries = ()
    capture_log: str | None = None
    cache_eligible: bool | None = None  # None when preparation did not reach fingerprinting.
    engravings: int = 0
    cache_hits: int = 0

    def boundary_rows(self) -> list[list[str]]:
        """Encode exact rational boundaries for the private result sidecars."""
        return [[str(value) for value in row] for row in self.boundaries]

    def outcome(self, offset: int | None, target: object) -> dict:
        """Project this result into the offset entry shared by both report formats."""
        outcome = {"offset": offset, "target": target,
                   "attempts": [{"interval": a.interval, "log": a.log, "reason": a.reason} for a in self.attempts],
                   "status": "transposed" if self.graphic else "fallback", "reason": self.fallback_reason}
        if self.graphic:
            outcome["graphic"] = self.graphic
        return outcome

    def accepted_log(self, directory: Path) -> Path:
        """Resolve the successful chain's final attempt log for build diagnostics."""
        assert self.graphic
        return (directory / self.attempts[-1].log).absolute()


@dataclass
class _EngravingChain:
    """Validated transposition operands and a result slot written by one child."""

    key: dict
    target: dict
    offset: int
    result: _EngravingResult | None = None

    def completed(self) -> _EngravingResult:
        """Read a result only after the scheduler has drained the batch."""
        assert self.result is not None
        return self.result


@dataclass(frozen=True)
class ScoreBatch:
    """Independent quiet chains and their ordered assembly, which runs only after they drain."""

    chains: tuple[Callable[[], None], ...]
    assemble: Callable[[], tuple[Path, ...]]  # Accepted attempt logs in result order.
    results_path: Path


def _score_warning(source: str, category: str, message: str, *, log_path: Path | None = None,
                   affected_count: int | None = None, file: Path | None = None,
                   error: Exception | None = None) -> Diagnostic:
    """Build a supplemental score warning, including a JSON parse location when available."""
    return Diagnostic(source, category, message, log_path=log_path, affected_count=affected_count,
                      phase="supplemental-scores", tool="lilypond", file=file,
                      line=error.lineno if isinstance(error, json.JSONDecodeError) else None,
                      column=error.colno if isinstance(error, json.JSONDecodeError) else None)


@measure("scores.generate")
def generate_scores(ui, job, basename: str, scores: dict[str, Score],
                    env: dict[str, str], include_args: list[str], *, emit: Callable[[Diagnostic], None],
                    verbose: bool = False) -> None:
    """Run staged score generation synchronously, including its timing scope."""
    batch = prepare_score_batch(ui, job, basename, scores, env, include_args, emit=emit, verbose=verbose)
    for chain in batch.chains:
        chain()
    batch.assemble()


def _engrave_chain(chain: _EngravingChain, score: Score, dimensions: _Dimensions,
                   directory: Path, env: dict[str, str], include_args: list[str],
                   fingerprint: str | None, *, capture_log: str | None = None) -> None:
    """Try octave equivalents in order and publish the completed private result."""
    if abs(_key_signature(chain.target, chain.key)) > 7:
        chain.result = _EngravingResult(fallback_reason=_SIGNATURE_REASON, boundaries=score.boundaries,
                                        capture_log=capture_log, cache_eligible=fingerprint is not None)
        return
    offset = chain.offset
    signed = offset if offset <= 6 else offset - 12
    # Keep preferred choices first; the third, higher register covers instrument
    # pitch floors missed by both earlier choices.
    candidates = ((signed, signed - 12, signed + 12) if signed > 0
                  else (signed, signed + 12))
    attempts = []
    counts = _EngravingCounts()
    graphic = failure = None
    for candidate in candidates:
        graphic, failure, log = _engrave(
            score, chain.key, chain.target, candidate, offset, dimensions, directory, env, include_args,
            fingerprint=fingerprint, statistics=counts,
        )
        attempts.append(_EngravingAttempt(candidate, log, failure))
        if graphic or failure == _SIGNATURE_REASON:
            break
    chain.result = _EngravingResult(
        attempts=tuple(attempts), graphic=graphic, fallback_reason=None if graphic else failure,
        boundaries=score.boundaries, capture_log=capture_log, cache_eligible=fingerprint is not None,
        engravings=counts.engravings, cache_hits=counts.cache_hits,
    )


def prepare_score_batch(ui, job, basename: str, scores: dict[str, Score],
                        env: dict[str, str], include_args: list[str], *, emit: Callable[[Diagnostic], None],
                        verbose: bool = False) -> ScoreBatch:
    """Resolve draft requests into quiet score/offset chains and a separate assembly step.

    The generated bindings carry ``LILYPOND_SCORE_MIN_SCALE`` alongside accepted graphics,
    keeping TeX's physical-box checks consistent with engraving and cache checks.
    Private result diagnostics include wall time for this between-pass phase,
    separate from the LuaLaTeX timings recorded by the pipeline.
    """
    started = time.perf_counter()
    directory = job.compile_dir
    request_file = directory / (basename + ".ulsbs-scores.json")
    result_file = directory / (basename + ".ulsbs-score-results.json")
    requests = []
    if request_file.is_file():
        try:
            requests = _read_requests(request_file)
        except (OSError, ValueError) as error:
            emit(_score_warning("Scores", "requests", f"Multikey LilyPond: invalid requests ({error}); using originals",
                                log_path=result_file, file=request_file, error=error))
    elif scores:
        emit(_score_warning("Scores", "requests", "Multikey LilyPond: no active score requests; using originals",
                            log_path=result_file, file=request_file))

    chains, tasks, prepared = {}, [], []
    fingerprints = {}
    asset_directory = directory / "ulsbs-assets/ly"
    if requests and asset_directory.is_dir():
        try:
            audited = cache.audit_assets([asset_directory])
        except (OSError, ValueError) as error:
            file = Path(error.filename) if isinstance(error, OSError) and isinstance(error.filename, str) else None
            emit(_score_warning("Cache", "assets", f"Cannot audit LilyPond cache assets: {error}; "
                                "normal cache eligibility checks still apply", file=file))
        else:
            for path, digest, trusted in audited:
                if not trusted:
                    detail = (
                        f" (SHA-256 {digest}). Run python3 -m ulsbs.lilypond_score_cache "
                        f"{shlex.quote(str(asset_directory))} "
                        "and review changed files and dependencies before rewriting the trusted-asset "
                        "manifest with --rewrite."
                    ) if verbose else ""
                    emit(_score_warning(
                        "Cache", "assets", f"Multikey LilyPond cache asset {path.name} is not audited "
                        f"and may disable affected score caching, not engraving.{detail}", file=path))
    toolchain = cache.toolchain_fingerprint(env=env, cwd=directory) if requests else None
    for request in requests:
        if not isinstance(request, dict):
            continue
        snippet_id = request.get("snippet_id")
        score = scores.get(snippet_id) if isinstance(snippet_id, str) else None
        prefix = request.get("layer_prefix", "")
        if score is None or not isinstance(prefix, str) or not re.fullmatch(
                r"ulsbs:transpose:v1:id:[a-z0-9-]+(?::o\d+)?", prefix):
            prepared.append(None)
            continue
        key, targets = request.get("key"), request.get("targets")
        reason = score.unsupported
        if not _valid_key(key, mode=True) or not isinstance(targets, list) or len(targets) != 12:
            reason = reason or "effective key metadata is unavailable or unsupported"
        elif (any(not _valid_key(target) or (_key_pc(target) - _key_pc(key)) % 12 != offset
                  or ("tonic_fifths" in target) != ("tonic_fifths" in key)
                  or ("tonic_fifths" in key and _key_mode(target) != _key_mode(key))
                  for offset, target in enumerate(targets))
              or _tonic(targets[0]) != _tonic(key)):
            reason = "invalid target key metadata"
        # A broken original is not a recoverable additional-variant failure.
        dimensions = tuple(_dimensions(directory / (graphic + ".pdf")) for graphic in score.graphics)
        signature = _key_binding(key) if _valid_key(key, mode=True) else "unknown"
        request_chains = []
        prepared.append((request, score, prefix, signature, reason, request_chains))
        if reason:
            continue
        if score.identity not in fingerprints:
            fingerprints[score.identity] = cache.source_fingerprint(
                score.source, include_args, cwd=directory, env=env, toolchain=toolchain)
        for offset in range(1, 12):
            # Each candidate's signed interval determines its offset modulo 12.
            # This groups precisely the old rendered keys, including spelling,
            # and retains the first request's operands for repeated requests.
            chain_key = (score.identity, signature, _tonic(targets[offset]), _key_mode(targets[offset]), offset)
            chain = chains.get(chain_key)
            if chain is None:
                chain = chains[chain_key] = _EngravingChain(key, targets[offset], offset)
                tasks.append(partial(
                    _engrave_chain, chain, score, dimensions,
                    directory, env, include_args, fingerprints[score.identity],
                ))
            request_chains.append(chain)

    return ScoreBatch(tuple(tasks), partial(_assemble_scores, ui, job, basename, request_file, result_file,
                                            prepared, chains, started, verbose, emit=emit), result_file)


def _assemble_scores(ui, job, basename, request_file, result_file, prepared, chains, started, verbose, *,
                     emit: Callable[[Diagnostic], None]) -> tuple[Path, ...]:
    """Write multikey artifacts and return accepted logs in request/offset order."""
    dispatch, results, accepted_logs = [], [], []
    warnings = {}
    directory = job.compile_dir
    completed = [chain.completed() for chain in chains.values()]
    engravings = sum(result.engravings for result in completed)
    cache_hits = sum(result.cache_hits for result in completed)
    attempts = sum(len(result.attempts) for result in completed)
    successes = fallbacks = 0
    for entry in prepared:
        if entry is None:
            emit(_score_warning("Scores", "requests", "Multikey LilyPond: unmatched score request; using original",
                                log_path=result_file, file=request_file))
            continue
        request, score, prefix, signature, reason, request_chains = entry
        key, targets = request.get("key"), request.get("targets")
        # All offsets for this score share its original geometry and fingerprint.
        skipped = _EngravingResult(fallback_reason=reason, boundaries=score.boundaries)
        metadata = request_chains[0].completed() if request_chains else skipped
        record = {"snippet_id": score.identity, "source": str(score.source.relative_to(directory)),
                  "systems": list(score.graphics), "layer_prefix": prefix,
                  "song_id": request.get("song_id"), "title": request.get("title"),
                  "key": key, "cache_eligible": bool(metadata.cache_eligible),
                  "boundaries": metadata.boundary_rows(), "offsets": []}
        for offset in range(1, 12):
            target = targets[offset] if isinstance(targets, list) and len(targets) == 12 else None
            target_label = _key_label(target, key)
            result = request_chains[offset - 1].completed() if request_chains else skipped
            if result.graphic:
                accepted_logs.append(result.accepted_log(directory))
                dispatch.append((f"ULScoreVariant:{prefix}:{score.identity}:{signature}:t{offset:02d}", result.graphic))
                successes += 1
            if verbose:
                rejected = result.attempts[:-1] if result.graphic else result.attempts
                for attempt in rejected:
                    ui.debug_line(
                        f"{ui.fmt_doc(job)} Multikey LilyPond {prefix} score={score.identity} "
                        f"t{offset:02d} target={target_label} interval={attempt.interval}: "
                        f"{attempt.reason}; log={attempt.log}"
                    )
                if result.graphic and rejected:
                    ui.debug_line(
                        f"{ui.fmt_doc(job)} Multikey LilyPond {prefix} score={score.identity} "
                        f"t{offset:02d} target={target_label}: "
                        f"octave-equivalent interval {result.attempts[-1].interval} accepted"
                    )
            if not result.graphic:
                fallbacks += 1
                warning = warnings.setdefault((prefix, result.fallback_reason), {
                    "title": request.get("title"), "scores": {}, "offsets": {}, "alternatives": set(),
                })
                warning["scores"][score.identity] = score.source
                warning["offsets"][(offset, target_label)] = None
                warning["alternatives"].add((score.identity, signature, offset))
            record["offsets"].append(result.outcome(offset, target))
        results.append(record)
    for (prefix, reason), warning in warnings.items():
        affected_count = len(warning["alternatives"])
        detail = ""
        if verbose:
            affected = ", ".join(f"t{offset:02d} ({label})" for offset, label in sorted(warning["offsets"]))
            detail = (f"; {prefix} score={','.join(warning['scores'])}; "
                      f"affected transpositions: {affected}")
        sources = set(warning["scores"].values())
        emit(_score_warning(
            "Scores", "fallback", f"Multikey LilyPond title={warning['title']!r}: {reason}; "
            f"original notation substituted for {affected_count} affected score/transpositions{detail}",
            log_path=result_file, affected_count=affected_count,
            file=next(iter(sources)) if len(sources) == 1 else None,
        ))
    _write_bindings(directory / (basename + ".ulsbs-score-variants.tex"), dispatch)
    write_text(result_file, json.dumps({
        "schema_version": 1, "scores": results, "attempts": attempts,
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "engravings": engravings, "cache_hits": cache_hits,
        "successful_offsets": successes, "fallback_offsets": fallbacks,
    }, ensure_ascii=True, indent=2) + "\n")
    if verbose:
        ui.debug_line(f"{ui.fmt_doc(job)} Multikey LilyPond: {len(results)} scores, "
                      f"{engravings} engravings, {cache_hits} cache hits, "
                      f"{successes} successful offsets, {fallbacks} fallbacks")
    return tuple(accepted_logs)


def _selection_inventory(directory, basename):
    """Index only current generated graphics without rewriting their fragments."""
    names = json.loads(read_text(directory / (basename + ".ulsbs-lilypond-systems.json")))
    if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
        raise ValueError("invalid LilyPond systems inventory")
    by_graphic = {}
    for name in dict.fromkeys(names):
        path = Path(name)
        if path.is_absolute() or ".." in path.parts or not name.endswith("-systems.tex"):
            raise ValueError("invalid fragment path in LilyPond systems inventory")
        fragment = directory / path
        if not fragment.is_file():
            continue
        text = _WRAPPED.sub(lambda match: r"\includegraphics{" + match[1] + "}", read_text(fragment))
        graphics = tuple(dict.fromkeys(_GRAPHIC.findall(text)))
        identity = hashlib.sha256(path.as_posix().encode()).hexdigest()[:20]
        source = fragment.with_name(fragment.name.removesuffix("-systems.tex") + ".ly")
        score = Score(identity, source, graphics, None, None)
        for graphic in graphics:
            by_graphic.setdefault(graphic, {})[path] = score
    return by_graphic


def _selection_match(inventory, graphic, file):
    """Use the raw stem first, and the current TeX file to disambiguate it."""
    if not isinstance(graphic, str) or not re.fullmatch(r"[A-Za-z0-9._/-]+", graphic):
        raise ValueError("invalid generated score graphic stem")
    matches = inventory.get(graphic, {})
    if len(matches) == 1:
        return next(iter(matches.values()))
    if not matches:
        raise ValueError("graphic is not in the current LilyPond systems inventory")
    if isinstance(file, str) and file:
        path = Path(file)
        for candidates in ((score for name, score in matches.items()
                            if path == name or path.parts[-len(name.parts):] == name.parts),
                           (score for name, score in matches.items() if path.name == name.name)):
            found = list(candidates)
            if found:
                if len(found) == 1:
                    return found[0]
                break
    raise ValueError("graphic matches multiple current LilyPond fragments")


def _run_engraving(stem, directory, env, include_args):
    """Run the same EPS/PDF backend for diagnostic originals and candidates."""
    with measure("scores.engrave"):
        return run_cmd([
            "lilypond", *include_args, "-dno-point-and-click", "-dbackend=eps",
            "-dseparate-page-formats=pdf", "-dinclude-eps-fonts", "-dgs-load-fonts",
            "-o", str(stem), str(stem.with_suffix(".ly")),
        ], cwd=directory, env={**env, "LC_ALL": "C", "LANGUAGE": "C"},
            stdout_path=stem.with_suffix(".log"), check=False)


def _capture_selection_boundaries(score, stem, directory, env, include_args):
    """Re-engrave an untransposed copy with boundary capture enabled."""
    stem.parent.mkdir(parents=True, exist_ok=True)
    for stale in stem.parent.glob(f"{stem.name}-*.pdf"):
        stale.unlink()
    boundary_file = stem.with_suffix(".ulsbs-boundaries")
    boundary_file.unlink(missing_ok=True)
    source = read_text(score.source)
    pos = score.tail_position
    write_text(stem.with_suffix(".ly"), source[:pos] + _BOUNDARY_INCLUDE + source[pos:])
    if _run_engraving(stem, directory, env, include_args).returncode:
        raise ValueError("original boundary capture engraving failed")
    if ({path.name for path in stem.parent.glob(f"{stem.name}-*.pdf")}
            != {f"{stem.name}-{i}.pdf" for i in range(1, len(score.graphics) + 1)}):
        raise ValueError("original boundary capture system count does not match original")
    try:
        boundaries = _boundaries(boundary_file)
    except OSError as error:
        raise ValueError("original musical boundaries are unavailable") from error
    if len(boundaries) != len(score.graphics):
        raise ValueError("original musical boundary count does not match original system count")
    if any(start_grace > 0 or end_grace > 0 for _, start_grace, _, end_grace in boundaries):
        raise ValueError("positive grace-time system boundaries are unsupported")
    if boundaries[-1][3]:
        raise ValueError("final system boundary within grace music is unsupported")
    return boundaries


def _selection_chains(score: Score, chains: tuple[_EngravingChain, ...], directory: Path,
                      env: dict[str, str], include_args: list[str],
                      toolchain: cache.ToolchainFingerprint | None) -> None:
    """Capture once per snippet, then run its independent target chains."""
    capture = len(score.graphics) > 1
    capture_log = None
    try:
        reason, position = _support(score.source)
        if reason:
            raise ValueError(reason)
        score = replace(score, tail_position=position)
        dimensions = tuple(_dimensions(directory / (graphic + ".pdf")) for graphic in score.graphics)
        fingerprint_source = score.source
        if capture:
            stem = directory / "ulsbs-score-variants" / ("selection-" + score.identity) / "original"
            capture_log = stem.with_suffix(".log").relative_to(directory).as_posix()
            score = replace(score, capture_boundaries=True, boundaries=_capture_selection_boundaries(
                score, stem, directory, env, include_args))
            # Include the recorder itself in the dependencies for cache eligibility.
            fingerprint_source = stem.with_suffix(".ly")
        fingerprint = cache.source_fingerprint(
            fingerprint_source, include_args, cwd=directory, env=env, toolchain=toolchain)
    except (OSError, ValueError, pikepdf.PdfError) as error:
        result = _EngravingResult(fallback_reason=str(error), capture_log=capture_log)
        for chain in chains:
            chain.result = result
        return
    for chain in chains:
        _engrave_chain(chain, score, dimensions, directory, env, include_args, fingerprint, capture_log=capture_log)


def prepare_selection_score_batch(ui, job, basename, env, include_args, *,
                                  emit: Callable[[Diagnostic], None]) -> ScoreBatch:
    """Resolve selection requests and group work that shares original boundary capture."""
    directory = job.compile_dir
    request_file = directory / (basename + ".ulsbs-selection-scores.json")
    result_file = directory / (basename + ".ulsbs-selection-score-results.json")
    requests, groups, work = [], {}, {}
    try:
        requests = _read_requests(request_file)
    except (OSError, ValueError) as error:
        emit(_score_warning("Scores", "requests", f"Selection LilyPond: invalid requests ({error}); using originals",
                            log_path=result_file, file=request_file, error=error))

    inventory, inventory_error = {}, None
    if requests:
        try:
            inventory = _selection_inventory(directory, basename)
        except (OSError, ValueError) as error:
            inventory_error = f"current LilyPond systems inventory is unavailable ({error})"
    owners = {}
    for request in requests:
        request = request if isinstance(request, dict) else {}
        key, target = request.get("key"), request.get("target")
        title, song_id = request.get("title"), request.get("song_id")
        file, graphic = request.get("file"), request.get("graphic")
        score = signature = offset = reason = None
        target_label = _key_label(target)
        try:
            if not _valid_key(key, mode=True) or not _valid_key(target, mode=True):
                raise ValueError("invalid source or target key metadata")
            if SIGNATURE_ADJUSTMENT_BY_MODE[_key_mode(key)] != SIGNATURE_ADJUSTMENT_BY_MODE[_key_mode(target)]:
                raise ValueError("changing arithmetic mode is unsupported")
            offset = (_key_pc(target) - _key_pc(key)) % 12
            interval(key, target, offset)
            if "tonic_fifths" in target:
                signature = f'{_key_binding(key)}-{target["tonic_fifths"]}'
            else:
                signature = f'{_key_binding(key)}-{target["letter"]}-{target["pitch"]}'
            if inventory_error:
                raise ValueError(inventory_error)
            score = _selection_match(inventory, graphic, file)
            if abs(_key_signature(target, key)) > 7:
                raise ValueError(_SIGNATURE_REASON)
        except ValueError as error:
            reason = str(error)
        group_key = (score, signature, repr(song_id), repr(title), reason, target_label)
        if group_key not in groups:
            groups[group_key] = ({"song_id": song_id, "title": title, "file": file, "key": key,
                                  "systems": [], "offsets": []}, offset, target)
        requested = groups[group_key][0]["systems"]
        if graphic not in requested:
            requested.append(graphic)
        if signature is not None and isinstance(graphic, str):
            owners.setdefault((signature, graphic), set()).add(score)

    prepared = []
    for (score, signature, _, _, reason, target_label), (record, offset, target) in groups.items():
        chain = None
        if not reason:
            if any(len(owners[signature, graphic]) != 1 for graphic in record["systems"]):
                reason = "binding would select graphics from multiple LilyPond fragments"
            else:
                record.update(snippet_id=score.identity, source=score.source.relative_to(directory).as_posix())
                chains = work.setdefault(score, {})
                if signature not in chains:
                    chains[signature] = _EngravingChain(record["key"], target, offset)
                chain = chains[signature]
        prepared.append((score, signature, record, offset, target, target_label, reason, chain))

    toolchain = cache.toolchain_fingerprint(env=env, cwd=directory) if work else None
    tasks = tuple(partial(_selection_chains, score, tuple(chains.values()), directory, env, include_args, toolchain)
                  for score, chains in work.items())
    return ScoreBatch(tasks, partial(_assemble_selection_scores, directory, basename, request_file, result_file,
                                      prepared, emit=emit), result_file)


def _assemble_selection_scores(directory, basename, request_file, result_file, prepared, *,
                               emit: Callable[[Diagnostic], None]) -> tuple[Path, ...]:
    """Write selection artifacts and return accepted logs in request order."""
    results, dispatch, accepted_logs = [], {}, []
    for score, signature, record, offset, target, target_label, reason, chain in prepared:
        result = chain.completed() if chain is not None else _EngravingResult(fallback_reason=reason)
        if chain is not None:
            record["capture_log"] = result.capture_log
            if result.cache_eligible is not None:
                record.update(cache_eligible=result.cache_eligible, boundaries=result.boundary_rows())
        if result.graphic:
            accepted_logs.append(result.accepted_log(directory))
            for graphic in record["systems"]:
                index = score.graphics.index(graphic) + 1
                dispatch[f"ULSelectionScore:{signature}:{graphic}"] = f"{result.graphic}-{index}"
        else:
            emit(_score_warning(
                "Scores", "fallback", f"Selection LilyPond song={record['title'] or record['song_id']!r} "
                f"target={target_label}: {result.fallback_reason}; using original notation",
                log_path=result_file, file=score.source if score is not None else request_file))
        record["offsets"].append(result.outcome(offset, target))
        results.append(record)

    _write_bindings(directory / (basename + ".ulsbs-selection-score-variants.tex"), dispatch.items())
    write_text(result_file, json.dumps({"schema_version": 1, "scores": results}, ensure_ascii=True, indent=2) + "\n")
    return tuple(accepted_logs)


@measure("scores.candidate")
def _engrave(score: Score, key: dict, target: dict, signed: int, offset: int,
             original: _Dimensions, directory: Path, env: dict[str, str],
             include_args: list[str], *, fingerprint: str | None = None,
             statistics: _EngravingCounts | None = None) -> tuple[str | None, str | None, str]:
    """Return a restored/engraved graphic stem, failure reason, and log path."""
    name = f"{score.identity}:{key}:{target}:{signed}"
    if score.capture_boundaries:
        name += ":capture"
    identity = hashlib.sha256(name.encode()).hexdigest()[:20]
    destination = directory / "ulsbs-score-variants" / identity
    destination.mkdir(parents=True, exist_ok=True)
    stem = destination / f"t{offset:02d}"
    log = stem.with_suffix(".log")
    relative_log = log.relative_to(directory).as_posix()
    try:
        signature = _key_signature(target, key)
        if abs(signature) > 7:
            return None, _SIGNATURE_REASON, relative_log
        start, end = interval(key, target, signed)
        def pitch(key, octave):
            """Build a language-independent Scheme pitch operand for transposition."""
            letter, accidental = _tonic(key)
            return f'#(ly:make-pitch {octave} {letter} {accidental}/2)'
        # Scheme pitch operands must not be parsed in the source's language:
        # e.g. German `b` means B-flat, unlike the engine's Dutch spelling.
        source_pitch = pitch(key, 0)
        target_pitch = pitch(target, end.count("'") - end.count(","))
        source = read_text(score.source)
        # Inline the shipped pass so its exact bytes participate in the cache key
        # and a project-local include cannot substitute different behavior.
        additions = "\n" + _RESPELLING.read_text(encoding="utf-8") + "\n" + "\n".join(
            rf"{name} = \{transform} #{signature} \transpose {source_pitch} {target_pitch} \{name}"
            for name, transform in (("theMelody", "ulsbsScoreRespell"),
                                    ("theMelodyTwo", "ulsbsScoreRespell"),
                                    ("theChords", "ulsbsScoreChordNames"))
        ) + "\n"
        # Single-system originals must not acquire automatic breaks either.
        additions += _replay(score.boundaries)
        if score.capture_boundaries:
            additions += _BOUNDARY_INCLUDE
        source = source[:score.tail_position] + additions + source[score.tail_position:]
        write_text(stem.with_suffix(".ly"), source)
        cache_key = cache.candidate_key(
            fingerprint, signed=signed, spelled=(start, end), original_dimensions=original,
            original_boundaries=score.boundaries,
            extra={"key": key, "target": target, "source": source, "minimum_scale": LILYPOND_SCORE_MIN_SCALE},
            implementation_version="ulsbs-score-transpose-respell-7")
        if cache.restore(cache_key, stem, env=env) is not None:
            try:
                failure = _validate_variant(stem, score, original)
            except (OSError, ValueError, pikepdf.PdfError):
                failure = "invalid cached score"
            if not failure:
                if statistics is not None:
                    statistics.cache_hits += 1
                return stem.relative_to(directory).as_posix(), None, relative_log
        # Never accept leftover graphics after a failed retry or interrupted build.
        for stale in destination.glob(f"{stem.name}-*.pdf"):
            stale.unlink()
        stem.with_suffix(".ulsbs-boundaries").unlink(missing_ok=True)
        if statistics is not None:
            statistics.engravings += 1
        # Omitted-tab warnings are a validity check, including with exit zero.
        # Keep their language stable even on a localized host.
        result = _run_engraving(stem, directory, env, include_args)
        if result.returncode:
            if _BAD_SIGNATURE in read_text(log):
                return None, _SIGNATURE_REASON, relative_log
            return None, "LilyPond engraving failed", relative_log
        failure = _validate_variant(stem, score, original)
        if failure:
            return None, failure, relative_log
        cache.publish(cache_key, stem, success=True, original_dimensions=original,
                      minimum_scale=LILYPOND_SCORE_MIN_SCALE, env=env)
        return stem.relative_to(directory).as_posix(), None, relative_log
    except (OSError, ValueError, pikepdf.PdfError) as error:
        return None, str(error), relative_log


@measure("scores.validate")
def _validate_variant(stem: Path, score: Score, original) -> str | None:
    """Return a diagnostic for invalid notation, boundaries, or fit, else None."""
    log = read_text(stem.with_suffix(".log"))
    if _BAD_SIGNATURE in log:
        return _SIGNATURE_REASON
    diagnostic = _BAD_CONTENT.search(log)
    if diagnostic:
        return diagnostic[0]
    graphics = set(stem.parent.glob(f"{stem.name}-*.pdf"))
    expected = [stem.with_name(f"{stem.name}-{index}.pdf") for index in range(1, len(original) + 1)]
    if graphics != set(expected):
        return "alternative system count does not match original"
    if score.boundaries and _boundaries(stem.with_suffix(".ulsbs-boundaries")) != score.boundaries:
        return "alternative musical system boundaries do not match original"
    for index, (graphic, dimensions) in enumerate(zip(expected, original, strict=True), 1):
        width, height = _dimensions(graphic)
        scale = min(1, dimensions[0] / width, dimensions[1] / height)
        if scale < LILYPOND_SCORE_MIN_SCALE:
            return f"system {index} required scale {scale:.3f} is below {LILYPOND_SCORE_MIN_SCALE:.2f}"
    return None
