# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Parse and merge compiler settings, then resolve paths for the selected mode.
This file is part of the 'ulsbs' package.
"""

from __future__ import annotations

import os
import re
import glob
import tomllib
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Tuple, Set

from .constants import CONFIG_FILENAME, COVERIMAGE_HEIGHT, DEPLOY_DIRNAME
from .editions import OutputOptions
from .paths import ProjectPaths
from .runtime import Runtime, derive_runtime_policy
from .ui import UI
from .util import system_info
from .variants import validate_variant_names


@dataclass(frozen=True)
class ModifiedCoverPaintRect:
    """A rectangle to be painted on the original cover image.

    Coordinates are given as fractions of width/height in the range [0.0, 1.0],
    using a bottom-left origin (0,0). For example, (0, 0, 0.5, 0.5) covers the
    lower-left quarter of the image.
    """

    x1: float
    y1: float
    x2: float
    y2: float


@dataclass(frozen=True)
class ModifiedCoverPngRule:
    """Configuration for creating a modified/widened cover PNG for a songbook."""

    width_multiplier: float
    songbook_filenames: str = "*"
    color: str = "white"
    paint_area_rects: Tuple[ModifiedCoverPaintRect, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class Config:
    """Validated, merged configuration."""

    # General
    profile: str = "default"
    config_path: Path = Path(CONFIG_FILENAME)
    config_dir: Path = field(default_factory=Path.cwd)

    # Execution
    use_container: bool = True
    container_rebuild: bool = False
    shell: bool = False
    pull: bool = False
    # Container engine: "auto", "docker" or "podman" (default: "auto"; prefers Docker, falls back to Podman)
    container_engine: str = "auto"

    max_parallel: int = 6
    use_system_tmp: bool = False
    clean_temp: bool = True

    # Quick mode (CLI-only; derivations are applied to other fields)
    quick: bool = False
    synctex: bool = True  # Ordinary PDFs only

    # Deploy modes
    deploy: bool = True
    deploy_last: bool = False
    deploy_common: bool = False
    require_multikey_for_pdf_deploy: bool = False
    require_json_for_pdf_deploy: bool = False
    # Resolved deploy directory (absolute); may be overridden via config/CLI.
    deploy_dir: Path = Path("deploy")

    # Features
    variants: str | tuple[str, ...] = "all"
    create_printouts: bool = True
    coverimage: bool = True
    json: bool = True
    midifiles: bool = True
    audiofiles: bool = True
    midifiles_allow_for_optional_variants: bool = False
    audiofiles_allow_for_optional_variants: bool = False
    fast_audio_encode: bool = False
    multikey_books: bool = False
    # Page cap and soft byte target for published ranges; neither enables multikey.
    multikey_max_pages_per_range: int = 50
    multikey_target_max_range_bytes: int = 33554432
    multikey_layer_ui: str = "native"
    multikey_require_song_ids: bool = False
    multikey_min_chordname_scale: float = 0.85
    # Opt-in; used only when producing supported multikey PDFs.
    multikey_lilypond_scores: bool = False

    # Container resources (GiB)
    # Unlimited omits the engine's memory flags, not any enclosing cgroup limit.
    container_memory_unlimited: bool = False
    container_memory_gb: int = 6
    container_memory_plus_swap_gb: int = 6

    # Files (absolute paths, validated to exist)
    songbooks: Tuple[Path, ...] = field(
        default_factory=tuple
    )  # From config, possibly overwritten by CLI
    common_deploy_icons: Tuple[Path, ...] = field(default_factory=tuple)
    common_deploy_social_images: Tuple[Path, ...] = field(default_factory=tuple)
    common_deploy_metadata: Tuple[Path, ...] = field(default_factory=tuple)
    common_deploy_other: Tuple[Path, ...] = field(default_factory=tuple)

    # Single-file settings (relative to config dir, must exist)
    mididir_readme_file: Path | None = None
    audiodir_readme_file: Path | None = None

    # Cover image
    # Height in pixels for pdftoppm -scale-to-y when extracting the cover.
    # Defaults to constants.COVERIMAGE_HEIGHT.
    cover_image_height: int = int(COVERIMAGE_HEIGHT)
    # Rules for creating modified/widened cover PNGs; only configurable via file.
    modified_cover_png: Tuple[ModifiedCoverPngRule, ...] = field(default_factory=tuple)

    # Miscellaneous
    verbose: bool = False
    max_log_lines: int = 20
    music_layout_diagnostics: bool | None = None  # Unset leaves the choice to the TeX source.

    # Runtime-only section
    runtime: Runtime | None = None
    setting_sources: Mapping[str, tuple[str, ...]] = field(default_factory=dict, kw_only=True,
                                                          repr=False, compare=False)

    @cached_property
    def output_options(self) -> OutputOptions:
        """Expose the static export settings shared by planning and compilation."""
        return OutputOptions(
            metadata=self.json, printouts=self.create_printouts, covers=self.coverimage,
            midi=self.midifiles, audio=self.audiofiles,
            optional_midi=self.midifiles_allow_for_optional_variants,
            optional_audio=self.audiofiles_allow_for_optional_variants,
            synctex=self.synctex,
        )

    @property
    def deploy_only(self) -> bool:
        """Whether the invocation publishes without running the compiler."""
        return self.deploy_last or self.deploy_common


# Utilities and merging
# =====================

_BOOL_TRUE = {"1", "true", "yes", "on"}
_WILDCARD_RE = re.compile(r"[*?\[]")  # simple check for any glob meta


def _to_bool_env(v: str | None) -> bool | None:
    """Convert env var string to bool, or None if unset."""
    if v is None:
        return None
    return v.strip().lower() in _BOOL_TRUE


def _to_int_env(v: str | None) -> int | None:
    """Convert env var string to positive int, or None on failure."""
    if v is None:
        return None
    try:
        i = int(v)
    except ValueError:
        return None
    return i if i > 0 else None


def _clamp(v: Any, lo: int, hi: int, name: str | None = None) -> int:
    """
    Ensure v is an int and clamp it to [lo, hi].
    Raises ValueError if v cannot be interpreted as an int.
    """
    try:
        i = int(v)
    except Exception:
        nm = name or "value"
        raise ValueError(f"{nm} must be an integer, got {type(v).__name__}") from None
    if i < lo:
        return lo
    if i > hi:
        return hi
    return i


def _normalize_keys(d: Dict[str, Any]) -> Dict[str, Any]:
    """Make keys snake_case by replacing '-' with '_', recursively."""
    out: Dict[str, Any] = {}
    for k, v in d.items():
        nk = k.replace("-", "_") if isinstance(k, str) else k
        if isinstance(v, dict):
            v = _normalize_keys(v)
        if nk in out:
            raise ValueError(f"Duplicate key after normalization: {nk!r}")
        out[nk] = v
    return out


def _ensure_known_keys(scope: str, data: Dict[str, Any], allowed: Set[str]) -> None:
    """Raise if data contains keys not in allowed."""
    unknown = sorted(k for k in data.keys() if k not in allowed)
    if unknown:
        raise ValueError(f"Unknown keys in {scope}: {unknown}")


def _expand_patterns(patterns: Iterable[str], base_dir: Path) -> Tuple[Path, ...]:
    """
    Expand ?, * and normal paths relative to base_dir (unless absolute).
    Return absolute, deduplicated, sorted paths. Raise if a pattern
    resolves to nothing.

    This helper is used for generic file lists. It intentionally allows
    files to live outside the project directory (for example the
    common_deploy_* lists that are only used on the host).
    """
    results: Set[Path] = set()
    for raw in patterns:
        if not isinstance(raw, str):
            raise ValueError(f"File pattern must be a string, got {type(raw).__name__}")
        raw = raw.strip()
        if not raw:
            raise ValueError("Empty file pattern in configuration")

        is_abs = os.path.isabs(raw)
        pattern_path = Path(raw) if is_abs else (base_dir / raw)
        pattern_str = str(pattern_path)

        if _WILDCARD_RE.search(raw):
            matches = glob.glob(pattern_str, recursive=True)
            if not matches:
                raise FileNotFoundError(
                    f"Pattern matched no files: {raw!r} (resolved from {pattern_str})"
                )
            for m in matches:
                p = Path(m).resolve()
                if not p.is_file():
                    raise FileNotFoundError(f"Pattern includes non-file: {m!r}")
                results.add(p)
        else:
            p = pattern_path.resolve()
            if not p.is_file():
                raise FileNotFoundError(f"File not found: {raw!r} (resolved to {p})")
            results.add(p)

    return tuple(sorted(results))


def _normalize_songbook_path(path: Path, *, project_root: Path) -> Path:
    """Validate a songbook path against the project root.

    Rules:
      - The *path itself* must live inside project_root.
      - The resolved target must also live inside project_root, *unless*
        the path is a symlink inside project_root that points elsewhere.

    In the allowed symlink case we keep the symlink path so that its
    location can later be inspected (for container bind-mounts).
    """
    if not path.is_absolute():
        path = path.absolute()

    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"Songbook file not found: {path}")

    # 1) The configured path itself must be inside the project directory.
    try:
        path.relative_to(project_root)
    except ValueError as exc:  # pragma: no cover - simple guard
        raise ValueError(
            f"Songbook path {path} is outside the project directory {project_root}. "
            "Main document files must reside inside the project directory. "
            "If the actual file lives elsewhere, create a symlink to it inside "
            "the project directory and reference that symlink instead."
        ) from exc

    # 2) The resolved target may be outside the project directory only when
    #    the configured path is a symlink in the project tree.
    target = path.resolve()
    try:
        target.relative_to(project_root)
    except ValueError:
        if not path.is_symlink():
            raise ValueError(
                f"Songbook file {target} is outside the project directory {project_root}. "
                "Direct references to files outside the project directory are not allowed. "
                "Use a symlink inside the project directory instead."
            ) from None

    return path


def _expand_songbook_patterns(
    patterns: Iterable[str], *, config_dir: Path, project_root: Path
) -> Tuple[Path, ...]:
    """Expand and validate songbook patterns.

    This behaves like _expand_patterns() but enforces that main document files stay within the
    project directory, with a single exception: a songbook may be a symlink *inside* the project
    directory that points to a file elsewhere.
    """
    results: Set[Path] = set()

    for raw in patterns:
        if not isinstance(raw, str):
            raise ValueError(f"File pattern must be a string, got {type(raw).__name__}")
        raw_stripped = raw.strip()
        if not raw_stripped:
            raise ValueError("Empty file pattern in configuration")

        is_abs = os.path.isabs(raw_stripped)
        pattern_path = Path(raw_stripped) if is_abs else (config_dir / raw_stripped)
        pattern_str = str(pattern_path)

        if _WILDCARD_RE.search(raw_stripped):
            matches = glob.glob(pattern_str, recursive=True)
            if not matches:
                raise FileNotFoundError(
                    f"Pattern matched no files: {raw!r} (resolved from {pattern_str})"
                )
        else:
            matches = [pattern_str]

        for m in matches:
            p = Path(m)
            # Do *not* resolve here: we want to keep possible symlinks so that
            # we can later detect them when setting up container mounts.
            p = p if p.is_absolute() else (config_dir / p).absolute()
            validated = _normalize_songbook_path(p, project_root=project_root)
            results.add(validated)

    return tuple(sorted(results))


def _readme_path(raw: str) -> Path:
    """Parse the relative, literal path of a media README without touching disk."""
    s = raw.strip()
    if not s:
        raise ValueError("Single-file setting cannot be empty")
    if os.path.isabs(s):
        raise ValueError("Absolute paths are not allowed for this setting")
    if _WILDCARD_RE.search(s):
        raise ValueError("Wildcards are not allowed for this setting")
    return Path(s)


def _resolve_single_file_setting(raw: str, *, base_dir: Path) -> Path:
    """Resolve a configured README and require it to exist in this environment."""
    p = (base_dir / _readme_path(raw)).resolve()
    if not p.is_file():
        raise FileNotFoundError(f"File not found: {raw!r} (resolved to {p})")
    return p


def _deploy_path(raw: Any) -> Path:
    """Parse a literal deploy directory path without requiring it to exist."""
    if not isinstance(raw, str):
        raise ValueError("Expected a string for deploy_dir path")
    s = raw.strip()
    if not s:
        raise ValueError("deploy_dir path cannot be empty")
    if _WILDCARD_RE.search(s):
        raise ValueError("Wildcards are not allowed for deploy_dir")
    return Path(s)


def _resolve_deploy_dir(raw: str, *, project_root: Path, in_container: bool) -> Path:
    """Require explicit destinations on the publishing host, not in the worker."""
    p = project_root / _deploy_path(raw)
    if not in_container:
        p = p.resolve()
        if not p.exists():
            raise FileNotFoundError(f"deploy_dir directory not found: {p}")
        if not p.is_dir():
            raise NotADirectoryError(f"deploy_dir path is not a directory: {p}")
    return p


def _parse_modified_cover_png_rules(raw: Any) -> Tuple[ModifiedCoverPngRule, ...]:
    """Validate and normalize modified_cover_png entries from TOML.

    Expects an array of tables. Each entry must provide:
      - width_multiplier (float, >= 0; 0 means "square", width = height)
      - songbook_filenames (optional glob for filenames only, default "*")
      - color (optional ImageMagick color name, default "white")
      - paint_area_rects / paint_area_rect (optional): each rect is
        [x1, y1, x2, y2] with 0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0,
        expressed using a bottom-left origin.

    Both dashed and snake_case keys are accepted via _normalize_keys().
    """
    if raw is None:
        return tuple()
    if not isinstance(raw, (list, tuple)):
        raise ValueError("modified-cover-png must be an array of tables/objects")

    rules: list[ModifiedCoverPngRule] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Each modified-cover-png entry must be a table/object")
        data = _normalize_keys(item)
        _ensure_known_keys("modified-cover-png entry", data, {
            "width_multiplier", "songbook_filenames", "color", "paint_area_rect", "paint_area_rects",
        })

        if "width_multiplier" not in data:
            raise ValueError("modified-cover-png entry is missing required 'width-multiplier'")
        width = data["width_multiplier"]
        if type(width) not in (int, float):
            raise ValueError("width-multiplier must be a number")
        width_multiplier = float(width)
        if width_multiplier < 0:
            raise ValueError("width-multiplier must be >= 0")

        pattern = data.get("songbook_filenames", "*")
        if not isinstance(pattern, str) or not pattern.strip():
            raise ValueError("songbook-filenames must be a non-empty string")
        if "/" in pattern or "\\" in pattern:
            raise ValueError(
                "songbook-filenames must not contain path separators; only filenames are allowed"
            )

        color = data.get("color", "white")
        if not isinstance(color, str) or not color.strip():
            raise ValueError("color must be a non-empty string")

        rects_raw = []
        if "paint_area_rect" in data and "paint_area_rects" in data:
            raise ValueError("Use either 'paint-area-rect' or 'paint-area-rects', not both")
        if "paint_area_rects" in data:
            rects_raw = data["paint_area_rects"]
            if not isinstance(rects_raw, list):
                raise ValueError("paint-area-rects must be an array of rectangles")
        elif "paint_area_rect" in data:
            rects_raw = [data["paint_area_rect"]]

        rects: list[ModifiedCoverPaintRect] = []
        for r in rects_raw:
            if not isinstance(r, list) or len(r) != 4:
                raise ValueError(
                    "paint-area-rect(s) must be arrays of four numbers: [x1, y1, x2, y2]"
                )
            if any(type(value) not in (int, float) for value in r):
                raise ValueError("paint-area-rect coordinates must be numbers")
            fx1, fy1, fx2, fy2 = map(float, r)
            for val in (fx1, fy1, fx2, fy2):
                if not (0.0 <= val <= 1.0):
                    raise ValueError("paint-area-rect coordinates must be between 0.0 and 1.0")
            if not (fx1 < fx2 and fy1 < fy2):
                raise ValueError("paint-area-rect must have x1 < x2 and y1 < y2")
            rects.append(ModifiedCoverPaintRect(x1=fx1, y1=fy1, x2=fx2, y2=fy2))

        rules.append(
            ModifiedCoverPngRule(
                width_multiplier=width_multiplier,
                songbook_filenames=pattern.strip(),
                color=color.strip(),
                paint_area_rects=tuple(rects),
            )
        )

    return tuple(rules)


# TOML loading and profiles
# =========================

_FILE_BOOLEAN_KEYS = {
    "sequential",
    "clean_temp",
    "keep_temp",
    "shell",
    "pull",
    "deploy",
    "deploy_last",
    "deploy_common",
    "require_multikey_for_pdf_deploy",
    "require_json_for_pdf_deploy",
    "create_printouts",
    "synctex",
    "coverimage",
    "json",
    "midifiles",
    "audiofiles",
    "fast_audio_encode",
    "midifiles_allow_for_optional_variants",
    "audiofiles_allow_for_optional_variants",
    "multikey_books",
    "multikey_require_song_ids",
    "multikey_lilypond_scores",
    "verbose",
    "music_layout_diagnostics",
}
_COMMON_DEPLOY_KEYS = (
    "common_deploy_icons",
    "common_deploy_social_images",
    "common_deploy_metadata",
    "common_deploy_other",
)
_README_KEYS = ("mididir_readme_file", "audiodir_readme_file")
_FILE_PATH_ARRAY_KEYS = {"songbooks", *_COMMON_DEPLOY_KEYS}
_FILE_VALUE_TYPES = {
    **dict.fromkeys(_FILE_BOOLEAN_KEYS | {f"no_{key}" for key in _FILE_BOOLEAN_KEYS}, ((bool,), "a boolean")),
    **dict.fromkeys(_FILE_PATH_ARRAY_KEYS, ((list,), "an array of strings")),
    **dict.fromkeys(("deploy_dir", *_README_KEYS), ((str,), "a string path")),
    **dict.fromkeys(("max_log_lines", "cover_image_height"), ((int,), "an integer")),
    **dict.fromkeys(
        ("multikey_max_pages_per_range", "multikey_target_max_range_bytes"), ((int,), "a positive integer")
    ),
    "multikey_layer_ui": ((str,), "'native' or 'hidden'"),
    "multikey_min_chordname_scale": ((int, float), "a number between 0.5 and 1 (inclusive)"),
    "variants": ((str, list), "'all' or a nonempty array of literal variant names"),
    "modified_cover_png": ((list,), "an array of tables"),
}
_PROFILE_VALUE_TYPES = {
    "inherit_from": ((str,), "a string"),
    "merge_keys": ((list,), "an array of strings"),
}


def _validate_file_table(scope: str, data: Dict[str, Any], *, is_profile: bool = False) -> Dict[str, Any]:
    """Validate one TOML table, then return a copy with negations resolved."""
    types = _FILE_VALUE_TYPES | _PROFILE_VALUE_TYPES if is_profile else _FILE_VALUE_TYPES
    _ensure_known_keys(scope, data, set(types))
    for key, value in data.items():
        allowed_types, expected = types[key]
        # Exact types matter here: TOML booleans are not integers.
        valid = type(value) in allowed_types
        if not valid:
            raise ValueError(f"{key.replace('_', '-')} must be {expected} in {scope}")
        if key in _FILE_PATH_ARRAY_KEYS or key == "merge_keys":
            valid = all(isinstance(item, str) for item in value)
        elif key in ("multikey_max_pages_per_range", "multikey_target_max_range_bytes"):
            valid = value > 0
        elif key == "multikey_layer_ui":
            valid = value in ("native", "hidden")
        elif key == "multikey_min_chordname_scale":
            valid = 0.5 <= value <= 1
        elif key == "variants":
            if value == "all":
                continue
            valid = isinstance(value, list) and bool(value) and all(
                isinstance(name, str) and name and name.strip() == name and "," not in name
                for name in value
            )
            if valid:
                validate_variant_names(",".join(value))
        elif key == "modified_cover_png":
            # Validate now, but keep raw rules for array merging.
            try:
                _parse_modified_cover_png_rules(value)
            except ValueError as exc:
                raise ValueError(f"In {scope}: {exc}") from exc
        if not valid:
            raise ValueError(f"{key.replace('_', '-')} must be {expected} in {scope}")
        try:
            if key in _FILE_PATH_ARRAY_KEYS and any(not item.strip() for item in value):
                raise ValueError("Empty file pattern in configuration")
            if key in _README_KEYS:
                _readme_path(value)
            elif key == "deploy_dir":
                _deploy_path(value)
        except ValueError as exc:
            raise ValueError(f"In {scope}, {key.replace('_', '-')}: {exc}") from exc

    out = dict(data)
    for alias in (key for key in data if key.startswith("no_")):
        if not out.pop(alias):
            continue  # A false negation says nothing about the inherited value.
        base = alias[3:]
        if out.get(base) is True:
            raise ValueError(
                f"Conflicting settings {base.replace('_', '-')} and {alias.replace('_', '-')} in {scope}"
            )
        out[base] = False

    if "keep_temp" in out and "clean_temp" in out and out["keep_temp"] == out["clean_temp"]:
        raise ValueError(f"Conflicting settings for clean-temp and keep-temp in {scope}")
    return out


def _load_toml(path: Path) -> Dict[str, Any]:
    """Load a TOML file and return a dict; raise if missing or not a file."""
    if not path.exists():
        raise FileNotFoundError(f"Configuration file not found: {path}")
    if not path.is_file():
        raise FileNotFoundError(f"Configuration path is not a file: {path}")
    with path.open("rb") as f:
        raw = tomllib.load(f)
    return raw or {}


def _split_flat_and_profiles(
    raw: Dict[str, Any],
) -> Tuple[Dict[str, Any], Dict[str, Dict[str, Any]]]:
    """Split root config and 'profiles' table; normalize keys in both."""
    norm = _normalize_keys(raw)
    profiles = norm.get("profiles")
    flat = {k: v for k, v in norm.items() if k != "profiles"}
    if profiles is None:
        return flat, {}
    if not isinstance(profiles, dict):
        raise ValueError("'profiles' must be a table/object")
    # normalize each profile dict
    profs: Dict[str, Dict[str, Any]] = {}
    for name, content in profiles.items():
        if not isinstance(name, str) or not isinstance(content, dict):
            raise ValueError("Each profile must be a table with a string name")
        profs[name] = _normalize_keys(content)
    return flat, profs


def parse_toml_layer(path: Path) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Read TOML and validate declarations in every table before any override."""
    flat, profiles = _split_flat_and_profiles(_load_toml(path))
    return _validate_file_table("flat config", flat), {
        name: _validate_file_table(f"profile '{name}'", data, is_profile=True)
        for name, data in profiles.items()
    }


def _profile_layers(
    *,
    profile: str,
    profiles: Dict[str, Dict[str, Any]],
) -> Iterable[tuple[str, dict[str, Any], set[str]]]:
    """Yield the selected profile's ancestors first, followed by the profile."""
    profiles = {"default": {}, **profiles}
    seen: set[str] = set()
    layers = []
    while True:
        if not isinstance(profile, str):
            raise ValueError("inherit-from must be a string")
        name = profile.replace("-", "_")
        if name in seen:
            raise ValueError(f"Inheritance cycle detected at profile '{profile}'")
        if name not in profiles:
            raise ValueError(f"Profile '{profile}' not found in configuration")
        seen.add(name)
        data = dict(profiles[name])
        merge_keys = {key.replace("-", "_") for key in data.pop("merge_keys", [])}
        parent = data.pop("inherit_from", None)
        layers.append((f"profile '{name}'", data, merge_keys))
        if not parent:
            break
        profile = parent
    return reversed(layers)


# CLI and environment layers
# ==========================

# argparse destinations mapped to their configuration meaning when present.
# The forwarding boundary also uses these names; help and grammar stay in cli.py.
CLI_SWITCHES = {
    **{key: (key, True) for key in (
        "container_rebuild", "shell", "pull", "sequential", "quick", "verbose",
        "midifiles_allow_for_optional_variants", "audiofiles_allow_for_optional_variants",
        "fast_audio_encode", "deploy_last", "deploy_common",
    )},
    "require_song_ids": ("multikey_require_song_ids", True),
    "keep_temp": ("clean_temp", False),
    "no_container": ("use_container", False),
    "no_deploy": ("deploy", False),
    "no_printouts": ("create_printouts", False),
    "no_coverimage": ("coverimage", False),
    "no_json": ("json", False),
    "no_midi": ("midifiles", False),
    "no_audio": ("audiofiles", False),
    "no_multikey": ("multikey_books", False),
}
CLI_VALUE_OPTIONS = ("container_engine", "max_parallel", "max_log_lines", "variants", "deploy_dir")
CLI_BOOLEAN_OPTIONS = ("synctex", "music_layout_diagnostics")  # Each has both positive and negative flags.


def parse_env_layer(env: Mapping[str, str]) -> dict[str, Any]:
    """Parse optional overrides; unusable numeric requests retain automatic sizing."""
    try:
        cap = int(env.get("ULSBS_MAX_CONTAINER_MEM_GB", ""))
    except ValueError:
        cap = None
    values = {
        "use_system_tmp": _to_bool_env(env.get("ULSBS_USE_SYSTEM_TMP_FOR_TEMP")),
        "container_engine": env.get("ULSBS_CONTAINER_ENGINE"),
        "verbose": _to_bool_env(env.get("ULSBS_VERBOSE")),
        "max_parallel": _to_int_env(env.get("ULSBS_MAX_PARALLEL")),
        "container_memory_gb": cap if cap is not None and cap > 0 else None,
        "container_memory_unlimited": True if cap is not None and cap <= 0 else None,
    }
    return {key: value for key, value in values.items() if value is not None}


def parse_cli_layer(args_ns: Any | None) -> dict[str, Any]:
    """Translate parsed CLI choices to overrides, preserving unspecified settings."""
    values = {key: value for dest, (key, value) in CLI_SWITCHES.items()
              if getattr(args_ns, dest, False)}
    for key in (*CLI_VALUE_OPTIONS, *CLI_BOOLEAN_OPTIONS):
        if (value := getattr(args_ns, key, None)) is not None:
            values[key] = value
    if not values.get("container_engine"):
        values.pop("container_engine", None)
    if int(values.get("max_parallel") or 0) <= 0:
        values.pop("max_parallel", None)
    else:
        values["max_parallel"] = int(values["max_parallel"])
    if "max_log_lines" in values:
        values["max_log_lines"] = _clamp(values["max_log_lines"], 0, 1000, "--max-log-lines")
    if "deploy_dir" in values:
        _deploy_path(values["deploy_dir"])
    if (variants := values.get("variants")) is not None and variants != "all":
        if not isinstance(variants, str):
            raise ValueError("--variants must be 'all' or a comma-separated list")
        values["variants"] = validate_variant_names(variants)
    if files := getattr(args_ns, "files", ()):
        if any(not isinstance(path, str) or not path.strip() for path in files):
            raise ValueError("CLI file entries must be non-empty strings")
        values["songbooks"] = tuple(path.strip() for path in files)
    return values


@dataclass(frozen=True)
class MergedConfig:
    """Effective settings before path/runtime resolution, with per-key layer origins."""

    values: Mapping[str, Any]
    sources: Mapping[str, tuple[str, ...]]


def _merge_profile_table(
    values: dict[str, Any], sources: dict[str, tuple[str, ...]], *,
    layer: dict[str, Any], source: str, merge_keys: set[str],
) -> None:
    """Overlay one profile, recording contribution only when an array gains items."""
    for key, child in layer.items():
        inherited = values.get(key)
        if isinstance(inherited, dict) and isinstance(child, dict):
            # The migration reviewer also uses this function on legacy tables.
            nested = dict(inherited)
            _merge_profile_table(nested, {}, layer=child, source=source, merge_keys=merge_keys)
            values[key], sources[key] = nested, (*sources.get(key, ()), source)
        elif key not in merge_keys:
            values[key], sources[key] = child, (source,)
        elif not isinstance(child, list):
            raise ValueError(f"merge-keys includes {key!r} but its value is not an array")
        elif key not in values:
            values[key], sources[key] = child, (source,)
        elif not isinstance(inherited, list):
            raise ValueError(f"merge-keys includes {key!r} but the inherited value is not an array")
        else:
            merged = list(inherited)
            for item in child:
                if item not in merged:
                    merged.append(item)
            if merged != inherited:
                values[key], sources[key] = merged, (*sources.get(key, ()), source)


def merge_profile_layers(
    flat: dict[str, Any], profiles: dict[str, dict[str, Any]], *, profile: str,
) -> MergedConfig:
    """Compose normalized TOML layers, independent of compiler schema and paths."""
    values = dict(flat)
    sources = dict.fromkeys(flat, ("flat config",))
    for source, layer, merge_keys in _profile_layers(profile=profile, profiles=profiles):
        _merge_profile_table(values, sources, layer=layer, source=source, merge_keys=merge_keys)
    return MergedConfig(values, sources)


def merge_config(
    flat: dict[str, Any], profiles: dict[str, dict[str, Any]], *, profile: str,
    environment: Mapping[str, Any], command_line: Mapping[str, Any],
) -> MergedConfig:
    """Apply precedence. Replacements reset provenance; array additions extend it."""
    file = merge_profile_layers(flat, profiles, profile=profile)
    file_values, file_sources = dict(file.values), dict(file.sources)

    # Explicit clean-temp in any inherited table wins over the keep-temp fallback.
    if "keep_temp" in file_values:
        file_values.setdefault("clean_temp", not file_values.pop("keep_temp"))
        file_sources.setdefault("clean_temp", file_sources.pop("keep_temp"))
    if "variants" in file_values and file_values["variants"] != "all":
        file_values["variants"] = validate_variant_names(",".join(file_values["variants"]))
    if "modified_cover_png" in file_values:
        file_values["modified_cover_png"] = _parse_modified_cover_png_rules(file_values["modified_cover_png"])

    values = vars(Config(config_dir=Path("."))).copy()
    for key in ("profile", "config_path", "config_dir", "runtime", "setting_sources"):
        del values[key]
    values = {"sequential": False, **values, **file_values, **environment, **command_line}
    sources = (dict.fromkeys(values, ("default",)) | file_sources
               | dict.fromkeys(environment, ("environment",)) | dict.fromkeys(command_line, ("CLI",)))
    if values["quick"]:
        if values["variants"] not in ("all", ("default",)) or command_line.get("variants") == "all":
            raise ValueError("--quick conflicts with explicit variants; select only default")
        quick = dict(deploy=False, create_printouts=False, coverimage=False, clean_temp=False,
                     variants=("default",), multikey_books=False, midifiles=False, audiofiles=False)
        values.update(quick)
        sources.update(dict.fromkeys(quick, ("quick",)))
    return MergedConfig(values, sources)


def resolve_config_paths(
    merged: MergedConfig, *, config_path: Path, profile: str, project_root: Path,
    in_container: bool, delegated_documents: tuple[Path, ...] | None = None,
) -> Config:
    """Resolve only paths used by the selected mode and execution environment."""
    config_dir = config_path.parent
    values = dict(merged.values)
    del values["sequential"]  # An intent used for runtime sizing, not a feature setting.
    deploy_only = values["deploy_last"] or values["deploy_common"]
    if merged.sources["deploy_dir"] != ("default",):
        values["deploy_dir"] = _resolve_deploy_dir(values["deploy_dir"], project_root=project_root,
                                                   in_container=in_container)
    else:
        values["deploy_dir"] = project_root / DEPLOY_DIRNAME

    selection = values.pop("songbooks")
    if deploy_only:
        docs = ()
    elif delegated_documents is not None or merged.sources["songbooks"] == ("CLI",):
        # A delegated invocation pins the host's selection, even when it is empty.
        paths = delegated_documents if delegated_documents is not None else map(Path, selection)
        docs = tuple(sorted({_normalize_songbook_path(project_root / path, project_root=project_root)
                             for path in paths}))
    else:
        docs = _expand_songbook_patterns(selection, config_dir=config_dir, project_root=project_root)

    # Common assets are host-owned; they can be outside the project bind mount.
    for key in _COMMON_DEPLOY_KEYS:
        values[key] = () if in_container else _expand_patterns(values[key], config_dir)
    for key in _README_KEYS:
        raw = values[key]
        values[key] = None if deploy_only or raw is None else _resolve_single_file_setting(raw, base_dir=config_dir)

    values["max_log_lines"] = _clamp(values["max_log_lines"], 0, 1000, "max_log_lines")
    values["cover_image_height"] = _clamp(values["cover_image_height"], 1, 10000, "cover_image_height")
    return Config(profile=profile, config_path=config_path, config_dir=config_dir, songbooks=docs, **values)


def build_config(
    *, args_ns: Any | None, config_path: str | Path, profile: str = "default",
    env: Mapping[str, str] = os.environ, runtime_project_paths: ProjectPaths,
    runtime_in_container: bool, runtime_unique_id: str, ui: UI | None = None,
    delegated_documents: tuple[Path, ...] | None = None, inspect_only: bool = False,
) -> Config:
    """Assemble a compiler config; skip execution sizing for plan/doctor and deploy-only."""
    cfg_path = Path(config_path).resolve()
    flat, profiles = parse_toml_layer(cfg_path)
    merged = merge_config(flat, profiles, profile=profile, environment=parse_env_layer(env),
                          command_line=parse_cli_layer(args_ns))
    cfg = resolve_config_paths(merged, config_path=cfg_path, profile=profile,
                               project_root=runtime_project_paths.project_root,
                               in_container=runtime_in_container, delegated_documents=delegated_documents)
    info = None if inspect_only or cfg.deploy_only else system_info()
    if info is not None:
        policy = derive_runtime_policy(
            info, sequential=merged.values["sequential"],
            explicit_parallel=cfg.max_parallel if merged.sources["max_parallel"] != ("default",) else None,
            memory_cap_gb=cfg.container_memory_gb if merged.sources["container_memory_gb"] != ("default",) else None,
            memory_unlimited=cfg.container_memory_unlimited, use_container=cfg.use_container,
            in_container=runtime_in_container,
        )
        cfg = replace(cfg, max_parallel=policy.workers, container_memory_gb=policy.memory_gb,
                      container_memory_plus_swap_gb=policy.memory_gb)
        if ui is not None:
            for warning in policy.warnings:
                ui.warning_line(warning)

    return replace(cfg, runtime=Runtime(runtime_project_paths, runtime_in_container, runtime_unique_id, info),
                   setting_sources=merged.sources)
