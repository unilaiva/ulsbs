# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Build compilation jobs and detect variant feasibility.
This file is part of the 'ulsbs' package.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path
import re
from typing import List

from .editions import Edition, EditionOutputs, OrdinaryPaths, OutputOptions
from .util import read_text
from .variants import VARIANTS, available_variants, read_documentclass, validate_variant_names


@dataclass(frozen=True)
class Job:
    """One compilation job (document + variant + edition + paths)."""

    doc_tex_abs: Path
    doc_stem: str
    variant: str
    compile_dir: Path
    multikey: bool = False
    is_songbook: bool = False
    output_options: OutputOptions | None = field(default=None, kw_only=True)

    @cached_property
    def edition(self) -> Edition:
        """Resolve the build identity from the registry once per job."""
        stem = build_variant_basename(self.doc_stem, VARIANTS[self.variant].filename_marker)
        return Edition(self.doc_stem, self.variant, OrdinaryPaths(stem), self.multikey)

    @cached_property
    def planned_outputs(self) -> EditionOutputs | None:
        """The planner's ownership snapshot, absent on directly constructed jobs."""
        return self.edition.outputs(self.output_options) if self.output_options is not None else None

    def outputs(self, options: OutputOptions) -> EditionOutputs:
        """Use planned ownership, or explicit settings for direct worker callers."""
        return self.planned_outputs or self.edition.outputs(options)

    @property
    def supports_multikey(self) -> bool:
        """Whether the source and variant support a companion, regardless of build settings."""
        return self.is_songbook and "multikey" in VARIANTS[self.variant].editions


def build_variant_basename(original_base: str, insert: str) -> str:
    """Insert variant token before paper suffix like _A5, if present."""
    m = re.search(r"(_A\d)", original_base)
    if not m:
        return original_base + insert
    idx = m.start()
    return original_base[:idx] + insert + original_base[idx:]


def build_job_basename(job: Job) -> str:
    """Return the compile basename from the job's edition identity."""
    return job.edition.basename


def build_job_queue(
    *, songbooks: tuple[Path, ...], variants: str | tuple[str, ...], multikey_books: bool,
    output_options: OutputOptions, temp_dir: Path,
) -> List[Job]:
    """Plan selected editions and reject colliding publication paths before work.

    Reserve even dynamically skippable products. Equal basenames in distinct
    result directories are valid.
    """
    jobs: List[Job] = []
    requested = None if variants == "all" else validate_variant_names(",".join(variants))
    matched: set[str] = set()
    for doc in songbooks:
        base = doc.stem
        first_job = len(jobs)
        try:
            text = read_text(doc)
            available = available_variants(text)
            declaration = read_documentclass(text)
        except ValueError as error:
            raise ValueError(f"{doc}: {error}") from error
        selected = [name for name in available if requested is None or name in requested]
        if requested is not None and len(songbooks) == 1:
            unavailable = set(requested) - set(available)
            if unavailable:
                raise ValueError(f"{doc}: unavailable variants: {', '.join(sorted(unavailable))}")
        # Declaration order is authoritative except that selected default is first.
        selected.sort(key=lambda name: name != "default")
        matched.update(selected)
        songbook = declaration is not None and declaration.name.startswith("ulsbs-songbook")
        jobs.extend(Job(doc, base, name, temp_dir / base / name,
                         is_songbook=songbook, output_options=output_options) for name in selected)
        if multikey_books:
            standard_jobs = jobs[first_job:]
            jobs.extend(
                replace(
                    job,
                    multikey=True,
                    compile_dir=job.compile_dir.with_name(f"{job.variant}-multikey"),
                )
                for job in standard_jobs
                if job.supports_multikey
            )
    if requested is not None and (unmatched := set(requested) - matched):
        raise ValueError(f"Requested variants available in none of the selected books: {', '.join(sorted(unmatched))}")
    # Distinct job locks do not protect a shared publication destination.
    outputs: dict[Path, Job] = {}
    for job in jobs:
        for destination in job.outputs(output_options).reservations():
            if destination in outputs:
                previous = outputs[destination]
                raise ValueError(
                    f"Output filename collision for {str(destination)!r}: "
                    f"{previous.doc_tex_abs} ({':'.join(previous.edition.label_parts)}) and "
                    f"{job.doc_tex_abs} ({':'.join(job.edition.label_parts)}). "
                    "Rename a source document or change the selected variants/editions."
                )
            outputs[destination] = job
    return jobs
