# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Parse declared keys and validate resolved metadata, without choosing targets."""

from __future__ import annotations

import re
from typing import TypedDict


# Declarative definitions shared with ulsbs-pitch.code.tex (checked by tests).
NATURAL_FIFTHS = (0, 2, 4, -1, 1, 3, 5)  # C D E F G A B
MODE_BY_SUFFIX = {
    "": ("major", 0),
    "ion": ("ionian", 0),
    "dor": ("dorian", -2),
    "phr": ("phrygian", -4),
    "lyd": ("lydian", 1),
    "mix": ("mixolydian", -1),
    "m": ("minor", -3),
    "ael": ("aeolian", -3),
    "loc": ("locrian", -5),
}
SIGNATURE_ADJUSTMENT_BY_MODE = {mode: adjustment for mode, adjustment in MODE_BY_SUFFIX.values()}


class KeyInfo(TypedDict):
    """The nominal diatonic signature and exactly spelled tonic of a declaration."""

    declared_mode: str
    tonic_pc: int
    tonic_fifths: int
    signature_fifths: int


_ACCIDENTAL_BY_TOKEN = {None: 0, "#": 1, "&": -1, r"\shrp": 1, r"\flt": -1,
                        "\u266f": 1, "\u266d": -1}
_KEY = re.compile(
    r"(?:\\?~)?([A-G])([#&\u266f\u266d]|\\shrp|\\flt)?("
    + "|".join(MODE_BY_SUFFIX) + ")"
)


def parse_key_info(value: str | None, *, display: bool = False) -> KeyInfo | None:
    """Describe the pitch in a literal declaration or resolved label, or return None.

    Accept Unicode accidentals only for compiler display labels. Ignore the
    uncertainty prefix and any whitespace-separated song key annotation.
    """
    if not value:
        return None
    if not display:
        # TeX consumes whitespace immediately after an accidental control word.
        value = re.sub(r"(\\(?:shrp|flt))\s+", r"\1", value)
    words = value.split(maxsplit=1)
    if not words or (match := _KEY.fullmatch(words[0].replace("{}", ""))) is None:
        return None
    letter, accidental, suffix = match.groups()
    if not display and accidental in ("\u266d", "\u266f"):
        return None
    mode, adjustment = MODE_BY_SUFFIX[suffix]
    fifths = NATURAL_FIFTHS["CDEFGAB".index(letter)] + 7 * _ACCIDENTAL_BY_TOKEN[accidental]
    return KeyInfo(declared_mode=mode, tonic_pc=7 * fifths % 12, tonic_fifths=fifths,
                   signature_fifths=fifths + adjustment)


def valid_key_info(value: object) -> bool:
    """Check the closed object and its arithmetic, excluding JSON booleans as integers."""
    if not isinstance(value, dict) or set(value) != KeyInfo.__required_keys__:
        return False
    mode = value["declared_mode"]
    pc, fifths, signature = (value[k] for k in ("tonic_pc", "tonic_fifths", "signature_fifths"))
    return (isinstance(mode, str) and mode in SIGNATURE_ADJUSTMENT_BY_MODE
            and all(type(n) is int for n in (pc, fifths, signature))
            and pc == 7 * fifths % 12
            and signature == fifths + SIGNATURE_ADJUSTMENT_BY_MODE[mode])
