# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Report a validated compile queue without entering build orchestration."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
import json
from pathlib import Path
from typing import Any

from .config import Config
from .jobs import Job
from .toolchain import ToolRequirement, compiler_tools, launcher_tools
from .ui import UI


def book_selections(cfg: Config, jobs: Sequence[Job]) -> Iterator[tuple[Path, list[Job], list[str]]]:
    """Yield each source with its jobs and unavailable requested variants, in order."""
    by_source = {doc: [] for doc in cfg.songbooks}
    for job in jobs:
        by_source[job.doc_tex_abs].append(job)
    for doc, book_jobs in by_source.items():
        selected = {job.variant for job in book_jobs}
        unavailable = [] if cfg.variants == "all" else [name for name in cfg.variants if name not in selected]
        yield doc, book_jobs, unavailable


def deployment_warnings(cfg: Config, jobs: Sequence[Job]) -> Iterator[str]:
    """Report known deployment gates without promising publication after a build."""
    if not cfg.deploy or cfg.runtime.in_container:
        return
    if (cfg.require_multikey_for_pdf_deploy and not cfg.multikey_books
            and any(job.supports_multikey for job in jobs)):
        yield ("Multikey generation is disabled, but require-multikey-for-pdf-deploy "
               "is enabled. Eligible variants will not be deployed.")
    if cfg.require_json_for_pdf_deploy and not cfg.json and any(job.is_songbook for job in jobs):
        yield ("JSON export is disabled, but require-json-for-pdf-deploy is enabled. "
               "Songbook editions will not be deployed.")


def _compiler_environment(cfg: Config) -> str:
    """Identify the target without trying to discover or contact a container engine."""
    if cfg.runtime.in_container:
        return "current-container"
    return "compiler-container" if cfg.use_container else "host"


def _describe_tool(tool: ToolRequirement) -> dict[str, Any]:
    """Expose the requirement, never its check callback or machine-specific state."""
    return {"name": tool.name, "alternatives": tool.alternatives,
            "level": tool.level, "purpose": tool.purpose}


def _describe_job(cfg: Config, job: Job) -> dict[str, Any]:
    """Use the edition's ownership snapshot, including names resolved only in part."""
    outputs = job.outputs(cfg.output_options)
    result = {
        "variant": job.variant,
        "edition": job.edition.kind,
        "primary_output": outputs.primary.as_posix(),
        "output_paths": [path.as_posix() for path in outputs.reservations()],
    }
    if outputs.family is not None:
        family = outputs.family
        result["range_path_prefix"] = family.index.with_name(family.range_prefix).as_posix()
    return result


def _describe_plan(cfg: Config, jobs: Sequence[Job], *, clear_score_cache: bool) -> dict[str, Any]:
    """Project a deliberately small versioned contract, not the internal Config or Job schema."""
    paths = cfg.runtime.project_paths
    books = []
    for doc, book_jobs, unavailable in book_selections(cfg, jobs):
        companions = {job.variant for job in book_jobs if job.multikey}
        variants = []
        for job in book_jobs:
            if job.multikey:
                continue
            if job.variant in companions:
                companion = "planned"
            elif job.supports_multikey:
                companion = "disabled"
            else:
                companion = "ineligible"
            variants.append({"name": job.variant, "multikey": companion})
        books.append({
            "source": doc.relative_to(paths.project_root).as_posix(),
            "unavailable_variants": unavailable,
            "variants": variants,
            "jobs": [_describe_job(cfg, job) for job in book_jobs],
        })

    return {
        "schema_version": 1,
        "project_root": str(paths.project_root),
        "config_path": str(cfg.config_path),
        "result_dir": str(paths.result_dir),
        "profile": cfg.profile,
        "requested_variants": cfg.variants,
        # Non-default origins explain overrides without copying each new setting
        # into the reporting schema or exposing raw environment variables.
        "setting_sources": {key.replace("_", "-"): layers
                            for key, layers in sorted(cfg.setting_sources.items()) if layers != ("default",)},
        "books": books,
        "compiler_environment": _compiler_environment(cfg),
        "tools": {
            "launcher": [_describe_tool(tool) for tool in launcher_tools(cfg)],
            "compiler": [_describe_tool(tool) for tool in compiler_tools(cfg, jobs)],
        },
        "deployment": {
            "enabled": cfg.deploy and not cfg.runtime.in_container,
            "directory": str(cfg.deploy_dir),
            "warnings": list(deployment_warnings(cfg, jobs)),
        },
        "actions_not_performed": [flag for flag, requested in (
            ("--pull", cfg.pull and not cfg.runtime.in_container),
            ("--container-rebuild", cfg.container_rebuild and _compiler_environment(cfg) == "compiler-container"),
            ("--clear-score-cache", clear_score_cache),
        ) if requested],
    }


def print_build_plan(ui: UI, cfg: Config, jobs: Sequence[Job], *, as_json: bool,
                     clear_score_cache: bool) -> None:
    """Print the same plan as text or as one unwrapped JSON object on stdout."""
    plan = _describe_plan(cfg, jobs, clear_score_cache=clear_score_cache)
    if as_json:
        print(json.dumps(plan, indent=2))  # UI.plain wraps long lines on a terminal.
        return

    ui.plain(f"{ui.colorize('Build plan:', ui.C_WHITE)} {plan['project_root']} "
             f"(profile: {ui.colorize(plan['profile'], ui.C_LBLUE)})")
    ui.plain(f"  Config: {plan['config_path']}")
    requested = plan["requested_variants"]
    ui.plain(f"  Requested variants: {requested if requested == 'all' else ', '.join(requested)}")
    ui.plain(f"  Compiler environment: {plan['compiler_environment']}")
    ui.plain(f"  Result directory: {plan['result_dir']}")
    deployment = plan["deployment"]
    destination = deployment["directory"] if deployment["enabled"] else "disabled here"
    ui.plain(f"  Deployment: {destination}")
    for warning in deployment["warnings"]:
        ui.plain(f"  {ui.colorize('Note:', ui.C_YELLOW)} {warning}")
    if actions := plan["actions_not_performed"]:
        ui.plain(f"  Requested but not performed: {', '.join(actions)}")

    job_count = f"{len(jobs)} {'job' if len(jobs) == 1 else 'jobs'}"
    ui.plain(f"\n{ui.colorize('Editions', ui.C_WHITE)} ({job_count}; paths below are planned, not guaranteed):")
    for book in plan["books"]:
        selected = ", ".join(f"{ui.fmt_variant(v['name'])} (multikey: {v['multikey']})" for v in book["variants"])
        ui.plain(f"  {ui.colorize(book['source'], ui.C_WHITE)}: {selected or '<none selected>'}")
        if skipped := book["unavailable_variants"]:
            ui.plain(f"    {ui.colorize('Unavailable:', ui.C_YELLOW)} {', '.join(skipped)}")
        for job in book["jobs"]:
            edition = ui.colorize(job["edition"], ui.C_CYAN) if job["edition"] == "multikey" else job["edition"]
            ui.plain(f"    {ui.fmt_variant(job['variant'])} / {edition}:")
            for path in job["output_paths"]:
                path_label = ui.colorize(path, ui.C_LBLUE) if path == job["primary_output"] else path
                ui.plain(f"      {path_label}")
            if prefix := job.get("range_path_prefix"):
                ui.plain(f"      Range PDFs: {prefix}<first>-<last>.pdf")

    ui.plain(f"\n{ui.colorize('Tool requirements', ui.C_WHITE)} (not probed; use --doctor):")
    for scope, tools in plan["tools"].items():
        scope_label = ui.colorize(f"{scope}:", ui.C_GRAY)
        for tool in tools:
            names = " or ".join((tool["name"], *tool["alternatives"]))
            name_label = ui.colorize(names, ui.C_CYAN)
            level_label = ui.colorize(f"[{tool['level']}]", ui.C_GRAY)
            ui.plain(f"  {scope_label} {name_label} {level_label} - {tool['purpose']}")
    if not any(plan["tools"].values()):
        ui.plain("  None for this selection.")
    if plan["setting_sources"]:
        ui.plain(f"\n{ui.colorize('Non-default setting sources:', ui.C_WHITE)}")
        for key, sources in plan["setting_sources"].items():
            ui.plain(f"  {ui.colorize(key, ui.C_CYAN)}: {', '.join(sources)}")


def run_doctor(ui: UI, cfg: Config, jobs: Sequence[Job]) -> int:
    """Check only tools reachable from the selected build's current environment."""
    target = _compiler_environment(cfg)
    ui.plain(f"{ui.colorize('Toolchain doctor', ui.C_WHITE)} "
             f"(profile: {ui.colorize(cfg.profile, ui.C_LBLUE)}; "
             f"compiler environment: {ui.colorize(target, ui.C_LBLUE)})")
    launcher = launcher_tools(cfg)
    compiler = compiler_tools(cfg, jobs)
    failed = False
    for scope, tools in (("launcher", launcher), ("compiler", compiler)):
        for tool in tools:
            label = f"  {scope}: {tool.name} [{tool.level}]"
            if scope == "compiler" and target == "compiler-container":
                ui.plain(f"{label}: {ui.colorize('not checked', ui.C_DGRAY)} (inside image)")
                continue
            try:
                detail = tool.probe()
            except (OSError, ValueError, RuntimeError) as error:
                required = tool.level == "required"
                status = ui.colorize("unavailable", ui.C_LRED if required else ui.C_YELLOW)
                ui.plain(f"{label}: {status} - {error}")
                failed |= required
            else:
                ui.plain(f"{label}: {ui.colorize('OK', ui.C_LGREEN)} ({detail})")
    if not launcher and not compiler:
        ui.plain("  No tools required for this selection.")
    if target == "compiler-container":
        ui.plain("Container checks are limited to PATH on the host; daemon and image readiness were not checked.")
        if compiler:
            ui.plain("To check the compiler tools, open --shell and run python3 -m ulsbs --doctor "
                     "inside it with the same profile and build selection.")
    return int(failed)
