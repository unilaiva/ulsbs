# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Describe build dependencies without probing, and check them on request."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import partial
import importlib.metadata
import re
import subprocess

from .config import Config
from .constants import MULTIKEY_MIN_QPDF_VERSION
from .container import _pick_container_engine
from .jobs import Job
from .util import which


@dataclass(frozen=True)
class ToolRequirement:
    """One dependency and the effect of not having it in the target environment."""

    name: str
    purpose: str
    # required: compiler preflight; optional: skipped product; conditional:
    # can fail later if source content actually exercises the feature.
    level: str = "required"
    check: Callable[[], str] | None = None
    alternatives: tuple[str, ...] = ()

    def probe(self) -> str:
        """Return a path/version or raise with an actionable diagnostic."""
        if self.check is not None:
            return self.check()
        for command in (self.name, *self.alternatives):
            if path := which(command):
                return path
        names = " or ".join(repr(command) for command in (self.name, *self.alternatives))
        raise ValueError(f"{names} binary not found in PATH")


def _pikepdf_version() -> str:
    """Check distribution metadata without importing the PDF backend."""
    try:
        installed = importlib.metadata.version("pikepdf")
    except importlib.metadata.PackageNotFoundError:
        installed = "not installed"
    major = re.match(r"\d+", installed)
    if major is None or int(major[0]) < 10:
        raise ValueError(
            f"Python dependency 'pikepdf>=10' is required for PDF font deduplication "
            f"(found: {installed}). "
            "Install it with pip install --upgrade 'pikepdf>=10' "
            "(or apt install python3-pikepdf if version 10+ is available), "
            "or rebuild the compiler container."
        )
    return installed


def qpdf_version() -> str:
    """Check the version gate shared by compiler preflight and range packaging."""
    try:
        result = subprocess.run(["qpdf", "--version"], capture_output=True, text=True,
                                errors="replace", timeout=10, check=False)
    except subprocess.TimeoutExpired as error:
        raise ValueError("qpdf --version timed out") from error
    if result.returncode != 0:
        raise ValueError(f"qpdf failed ({result.returncode}): {result.stderr.strip()}")
    match = re.search(r"qpdf version (\d+)\.(\d+)\.(\d+)", result.stdout)
    if match is None or tuple(map(int, match.groups())) < MULTIKEY_MIN_QPDF_VERSION:
        minimum = ".".join(map(str, MULTIKEY_MIN_QPDF_VERSION))
        raise ValueError(f"qpdf >= {minimum} required")
    return ".".join(match.groups())


def _check_packaging_tool() -> str:
    """Explain why qpdf is required without importing the packaging pipeline."""
    try:
        return qpdf_version()
    except (OSError, ValueError) as error:
        raise ValueError(f"qpdf is required for MULTIKEY range packaging: {error}") from error


def compiler_tools(cfg: Config, jobs: Sequence[Job]) -> tuple[ToolRequirement, ...]:
    """Derive tool requirements from the same outputs the build stages receive."""
    if not jobs:
        return ()
    tools = [
        ToolRequirement("lualatex", "typeset the selected editions"),
        ToolRequirement("lilypond-book", "process score includes"),
        ToolRequirement("lilypond", "engrave scores"),
        ToolRequirement("pikepdf", "deduplicate PDF fonts (version >= 10)", check=_pikepdf_version),
    ]
    outputs = [job.outputs(cfg.output_options) for job in jobs]
    if any(output.family is not None for output in outputs):
        minimum = ".".join(map(str, MULTIKEY_MIN_QPDF_VERSION))
        tools.append(ToolRequirement("qpdf", f"package MULTIKEY ranges (version >= {minimum})",
                                     check=_check_packaging_tool))
    if any(output.printouts for output in outputs):
        tools.append(ToolRequirement("context", "produce A5 printouts", "optional",
                                     alternatives=("contextjit",)))
    if any(output.cover is not None for output in outputs):
        tools.append(ToolRequirement("pdftoppm", "extract cover images", "optional"))
    if any(output.modified_cover is not None for output in outputs):
        tools.append(ToolRequirement("magick", "modify covers extracted by pdftoppm", "optional"))
    if any(output.audio is not None for output in outputs):
        for name in ("python3", "fluidsynth", "ffmpeg"):
            tools.append(ToolRequirement(name, "encode audio if songs produce MIDI", "conditional"))
    return tuple(tools)


def launcher_tools(cfg: Config) -> tuple[ToolRequirement, ...]:
    """Describe tools used before the compiler starts, not tools in the image."""
    if cfg.runtime.in_container:
        return ()
    tools = []
    if cfg.pull:
        tools.append(ToolRequirement("git", "update the checkout (--pull)"))
    if cfg.use_container:
        tools.append(ToolRequirement("container engine", f"launch the compiler ({cfg.container_engine})",
                                     check=partial(_pick_container_engine, cfg)))
    return tuple(tools)


def require_tools(tools: Iterable[ToolRequirement]) -> None:
    """Fail fast on required compiler tools; leave other checks to their stages."""
    for tool in tools:
        if tool.level == "required":
            try:
                tool.probe()
            except (OSError, ValueError) as error:
                raise SystemExit(str(error)) from error
