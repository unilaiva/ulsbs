# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Command Line Interface.
This file is part of the 'ulsbs' package.
"""

from __future__ import annotations

import argparse
import os
import re
import time
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import List
from uuid import uuid4

import ulsbs.resultlist as resultlist

from .build_plan import book_selections, deployment_warnings, print_build_plan, run_doctor
from .config import CLI_BOOLEAN_OPTIONS, CLI_SWITCHES, CLI_VALUE_OPTIONS, build_config, Config
from .constants import CONFIG_FILENAME, RESULTLIST_BASENAME
from .deploy import deploy_results
from .container import run_self_in_container
from .engine_assets import EngineAssets
from .jobs import Job, build_job_queue
from .lock import ProjectLockError, project_run_lock
from .oom import OOMBaseline, report_oom
from .paths import ProjectPaths
from .pipeline import run_jobs_parallel
from .tempdir import setup_temp_dir
from .ui import UI
from .timing import Timings, collect, measure, format_minutes
from .toolchain import compiler_tools, require_tools
from .util import ensure_dir, run_cmd, which, create_unique_id

class ArgFormatter(argparse.ArgumentDefaultsHelpFormatter, argparse.RawDescriptionHelpFormatter):
    pass

def build_arg_parser(ui: UI) -> argparse.ArgumentParser:
    """Build and return the CLI argument parser."""
    p = argparse.ArgumentParser(
        prog="ulsbs-compile",
        description="Compile songbooks from sources using Unilaiva Songbook System (ULSBS)",
        epilog=(
            f"{ui.colorize('examples:', ui.C_LBLUE)}\n"
            "  ./ulsbs-compile *.tex\n"
            "  ./ulsbs-compile --no-deploy --variants default mybook.tex\n"
            "  ./ulsbs-compile --profile myprofile --no-audio --no-midi\n"
        ),
        formatter_class=ArgFormatter,
    )
    # Python 3.14+ argparse has its own color policy; keep it aligned with the UI.
    if hasattr(p, "color"):
        p.color = ui.use_colors

    p.add_argument(
        "files",
        nargs="*",
        help=(
            f"Main songbook files to compile (overrides songbooks defined in {CONFIG_FILENAME}). "
            f"Alternatively, give a single project directory or a single existing {CONFIG_FILENAME} "
            "file to select the project root without specifying explicit documents. If none of these "
            "are given, the current working directory is assumed to be the project directory."
        ),
    )

    p.add_argument("-q", "--quick", action="store_true", help="Quick dev build: default variant only, no extras, no deploy, keep temp")
    sync = p.add_mutually_exclusive_group()
    sync.add_argument("--synctex", action="store_true", default=argparse.SUPPRESS,
                      help="Enable SyncTeX sidecars for ordinary PDFs (enabled unless disabled in config)")
    sync.add_argument("--no-synctex", dest="synctex", action="store_false", default=argparse.SUPPRESS,
                      help="Disable SyncTeX sidecars for ordinary PDFs")
    layout = p.add_mutually_exclusive_group()
    layout.add_argument("--music-layout-diagnostics", action="store_true", default=argparse.SUPPRESS,
                        help="Explain annotation lifts and lyric spacing, overriding source and profile settings")
    layout.add_argument("--no-music-layout-diagnostics", dest="music_layout_diagnostics", action="store_false",
                        default=argparse.SUPPRESS, help="Suppress music layout reports despite source or profile settings")
    p.add_argument("-v", "--verbose", action="store_true", help="Verbose output")
    p.add_argument("--plain-output", action="store_true",
                   help="Disable colors and the status spinner")

    p.add_argument("-p", "--profile", default="default", help=f"Choose profile defined in {CONFIG_FILENAME} to use")
    p.add_argument("--variants", default=None, metavar="all|NAME,...",
                   help="Select all declared variants or a comma-separated list (overrides profile; default: all)")

    p.add_argument(
        "--container-engine",
        choices=["auto", "docker", "podman"],
        help=(
            "Container engine to use: 'auto' (default, prefer Docker then Podman), "
            "'docker' (require Docker), or 'podman' (require Podman)"
        ),
    )
    p.add_argument("--container-rebuild", action="store_true", help="Force rebuilding of container image")
    p.add_argument("--no-container", dest="no_container", action="store_true", help="Compile on host instead of using a container (not recommended)")
    p.add_argument("--pull", action="store_true", help="Run 'git pull --rebase' and update ulsbs submodule before compiling")
    p.add_argument("--sequential", action="store_true", help="Do not compile in parallel (to conserve memory)")
    p.add_argument("--max-parallel", type=int, metavar="N", default=0, help="Maximum number of parallel jobs (0 = auto)")
    p.add_argument("--keep-temp", action="store_true", help="Keep intermediate files and logs even for successful jobs")
    p.add_argument("--clear-score-cache", action="store_true",
                   help="Clear persistent LilyPond score-cache entries before compiling (in the compiler container when used)")
    p.add_argument("--max-log-lines", type=int, metavar="N", default=None, help="Maximum error log lines to display (0..1000, default 20)")
    p.add_argument("--deploy-dir", metavar="DIR", help="Override deploy directory (must exist when set; default is <project root>/deploy)")

    prestr = p.add_argument_group("restricting options")
    prestr.add_argument("--no-deploy", action="store_true", help="Do not copy result files into deploy directory")
    prestr.add_argument("--no-printouts", action="store_true", help="Do not produce extra printouts for home printing")
    prestr.add_argument("--no-multikey", action="store_true", help="Do not produce multikey companion PDFs")
    prestr.add_argument("--require-song-ids", action="store_true", help="Require explicit song IDs for multikey publishing validation (multikey PDFs only; otherwise skip songs without IDs with a warning)")
    prestr.add_argument("--no-coverimage", action="store_true", help="Do not produce cover images as .png")
    prestr.add_argument("--no-json", action="store_true", help="Do not produce JSON metadata files")
    prestr.add_argument("--no-midi", action="store_true", help="Do not export MIDI files (audio may still need intermediate MIDI)")
    prestr.add_argument("--no-audio", action="store_true", help="Do not produce MP3 audio files")
    prestr.add_argument("--fast-audio-encode", dest="fast_audio_encode", action="store_true", help="Use faster audio encoding (limiter instead of loudnorm)")
    prestr.add_argument("--midifiles-allow-for-optional-variants", action="store_true", help="Allow MIDI export for optional variants")
    prestr.add_argument("--audiofiles-allow-for-optional-variants", action="store_true", help="Allow audio file generation for optional variants")

    pmodes = p.add_argument_group("special modes")
    pmodes.add_argument("--shell", action="store_true", help="Only open an interactive shell in the container; perform no other actions")
    pmodes.add_argument("--deploy-last", action="store_true", help="Only deploy last compilation results; perform no other actions")
    pmodes.add_argument("--deploy-common", action="store_true", help="Only deploy common assets (icons, metadata); perform no other actions")
    inspection = pmodes.add_mutually_exclusive_group()
    inspection.add_argument("--plan", dest="inspection", action="store_const", const="text",
                            help="Show the build plan without setting up a build or checking tools")
    inspection.add_argument("--plan-json", dest="inspection", action="store_const", const="json",
                            help="Write the read-only build plan as versioned JSON")
    inspection.add_argument("--doctor", dest="inspection", action="store_const", const="doctor",
                            help="Check tools for the selected build without starting a container or compiling")

    return p


def print_plan_summary(
    ui: UI,
    cfg: Config,
    jobs_count: int,
) -> None:
    """Print a short summary of the planned compilation run."""

    def _yn(v: bool) -> str:
        """Format a boolean as a colorized YES or NO label."""
        return ui.colorize("YES" if v else "NO", ui.C_LBLUE)

    songbooks_count = len(cfg.songbooks)
    deploy_dir = os.environ.get("ULSBS_INTERNAL_DEPLOY_DIR_ON_HOST", cfg.deploy_dir) or cfg.deploy_dir

    ui.plain("")
    ui.plain(ui.colorize(f"{'Compiling a songbook:' if songbooks_count == 1 else 'Compiling songbooks:'}", ui.C_WHITE))
    ui.plain("")
    ui.plain(f"  - Project root: {ui.colorize(cfg.runtime.project_paths.host_project_root, ui.C_LBLUE)}")
    ui.plain(f"  - Base profile: {ui.colorize(cfg.profile, ui.C_LBLUE)}")
    ui.plain(f"  - Songbooks to compile: {ui.colorize(f'{songbooks_count}', ui.C_LBLUE)} {ui.colorize(f'({jobs_count} compilation jobs)', ui.C_BLUE)}")
    ui.plain(f"  - Using container: {_yn(cfg.use_container or cfg.runtime.in_container)}"
      + (f" {ui.colorize(f'(engine: {cfg.container_engine})', ui.C_BLUE)}" if (cfg.use_container or cfg.runtime.in_container) else f" {ui.C_YELLOW}(this is not recommended!){ui.C_RESET}"))
    if cfg.runtime.in_container:
        limit_bytes = cfg.runtime.system_info.memory_limit_bytes
        memory_note = ""
        if limit_bytes is not None:
            memory_limit = f"{limit_bytes / (1024**3):g} GiB"
            memory_note = " " + ui.colorize("(visible cgroup limit)", ui.C_BLUE)
        elif cfg.container_memory_unlimited:
            memory_limit = "not requested by ULSBS; no cgroup limit detected"
        else:
            memory_limit = "no cgroup limit detected"
        ui.plain(f"      - Memory limit: {ui.colorize(memory_limit, ui.C_LBLUE)}{memory_note}")
    ui.plain(f"  - Parallel compilation: {_yn(cfg.max_parallel > 1)}" + ui.colorize(f" ({cfg.max_parallel} workers)" if cfg.max_parallel > 1 else "", ui.C_BLUE))
    ui.plain(f"  - Using system's /tmp for temp: {_yn(cfg.use_system_tmp)}")
    ui.plain(f"  - Clean up temp as jobs finish successfully: {_yn(cfg.clean_temp)}")
    if cfg.music_layout_diagnostics is not None:
        ui.plain(f"  - Override source music layout diagnostics: {_yn(cfg.music_layout_diagnostics)}")
    variants = cfg.variants if isinstance(cfg.variants, str) else ", ".join(cfg.variants)
    ui.plain(f"  - Variants: {ui.colorize(variants, ui.C_LBLUE)}")
    ui.plain(f"  - Create printouts: {_yn(cfg.create_printouts)}")
    ui.plain(f"  - Create multikey books: {_yn(cfg.multikey_books)}")
    if cfg.multikey_books:
        ui.plain(f"      - Layer UI: {ui.colorize(cfg.multikey_layer_ui, ui.C_LBLUE)}")
        ui.plain(f"      - Minimum chord-name scale: {cfg.multikey_min_chordname_scale:g}")
        ui.plain(f"      - Require song IDs (strict publishing): {_yn(cfg.multikey_require_song_ids)}")
    ui.plain(f"  - Extract covers as images: {_yn(cfg.coverimage)}")
    ui.plain(f"  - Create JSON metadata: {_yn(cfg.json)}")
    ui.plain(f"  - Export MIDI files: {_yn(cfg.midifiles)}")
    if cfg.midifiles:
        ui.plain(f"      - Also for optional variants: {_yn(cfg.midifiles_allow_for_optional_variants)}")
    ui.plain(f"  - Create audio files: {_yn(cfg.audiofiles)}")
    if cfg.audiofiles:
        ui.plain(f"      - Also for optional variants: {_yn(cfg.audiofiles_allow_for_optional_variants)}")
        ui.plain(f"      - Fast audio encode (no loudnorm): {_yn(cfg.fast_audio_encode)}")
    ui.plain(
        f"  - Deploy: {_yn(cfg.deploy)}"
        + (
            f" {ui.colorize(f'(dir: {deploy_dir})', ui.C_BLUE)}" if cfg.deploy else ""
        )
    )
    ui.plain("")


def print_variant_selections(ui: UI, cfg: Config, jobs: list[Job]) -> None:
    """Report each source intersection, including collection inputs with no jobs."""
    for doc, book_jobs, skipped in book_selections(cfg, jobs):
        selected = [job.variant for job in book_jobs if not job.multikey]
        selected_text = ", ".join(ui.fmt_variant(name) for name in selected) or "<none>"
        skipped_text = ui.colorize(", ".join(skipped), ui.C_DGRAY) if skipped else ""
        ui.info_line(f"{ui.fmt_doc_label(doc.stem)} selected: {selected_text}"
                     + (f"; skipped: {skipped_text} (unavailable)" if skipped else ""))


def print_run_summary(ui, cfg, result, jobs_count, elapsed_seconds):
    """Name affected editions without conflating warnings and job failures."""
    succeeded = [item for item in result.successes if not item.skipped]
    warned = [item for item in succeeded if item.warning_count]
    ui.plain("")
    text = (f"Finished in {format_minutes(elapsed_seconds)}: {jobs_count} jobs; {len(succeeded)} succeeded "
            f"({len(warned)} with warnings), {len(result.errors)} failed, "
            f"{len(result.blocked)} blocked, {len(result.skipped)} skipped.")
    if result.failures:
        ui.fail_line(text)
    else:
        ui.success_line(text)
    if result.total_warnings:
        ui.warning_line(f"{result.total_warnings} warning diagnostics across all job outcomes.", record=False)
    if result.total_advisories:
        ui.info_line(f"{result.total_advisories} spacing advisories across all job outcomes "
                     "(not counted as warnings).")
    if cfg.verbose:
        for item in sorted(warned, key=lambda item: item.job.edition.basename):
            ui.space_line(f"{ui.fmt_doc(item.job)}: {item.warning_count} warnings")
    for item in sorted(result.failures, key=lambda item: item.job.edition.basename):
        label = "BLOCKED" if item.blocked else "FAILED"
        ui.space_line(f"{label} {ui.fmt_doc(item.job)}: {item.reason}")
    if result.total_warnings or result.total_advisories:
        paths = cfg.runtime.project_paths
        ui.see_line(str((paths.result_dir / "diagnostics").relative_to(paths.project_root)))
        if cfg.clean_temp:
            ui.space_line("Diagnostic reports are retained; use --keep-temp for full tool logs from successful jobs.")
    if isinstance(ui, UI) and ui.run_diagnostics:
        ui.space_line(f"Run-level advisories: {len(ui.run_diagnostics)} (separate from job warnings).")


@dataclass(frozen=True)
class Invocation:
    """Parsed options and project selection, independent of original argv spelling."""

    project: ProjectPaths
    options: argparse.Namespace
    delegated_documents: tuple[Path, ...] | None = None

    def container_arguments(self, documents: tuple[Path, ...]) -> list[str]:
        """Serialize parsed choices and the exact host-selected documents for the worker."""
        opts = self.options
        switches = (*CLI_SWITCHES, "plain_output", "clear_score_cache")
        args = ["--" + name.replace("_", "-") for name in switches if getattr(opts, name, False)]
        for name in ("profile", *CLI_VALUE_OPTIONS):
            if (value := getattr(opts, name, None)) is not None:
                # The equals form also handles empty values and values beginning with '-'.
                args.append(f"--{name.replace('_', '-')}={value}")
        for name in CLI_BOOLEAN_OPTIONS:
            if (value := getattr(opts, name, None)) is not None:
                args.append(("--" if value else "--no-") + name.replace("_", "-"))
        if documents:
            args.extend(["--", *(str(doc.relative_to(self.project.project_root)) for doc in documents)])
        return args


def normalize_invocation(ns: argparse.Namespace, *, cwd: Path, delegated: bool) -> Invocation:
    """Classify positionals and keep document paths lexical (including the final symlink)."""
    if delegated:
        # A worker starts at the mounted root. Don't rediscover a nested project
        # or reinterpret the host's document selection as a project selector.
        return Invocation(ProjectPaths.from_root(cwd), argparse.Namespace(**(vars(ns) | {"files": []})),
                          tuple(Path(doc) for doc in ns.files))

    if any(not value.strip() for value in ns.files):
        raise ValueError("CLI file entries must be non-empty strings")
    paths = [cwd / Path(value.strip()) for value in ns.files]
    selectors = [path for path in paths if path.is_dir() or (path.name == CONFIG_FILENAME and path.is_file())]
    if selectors:
        if len(paths) != 1:
            raise ValueError(
                "cannot mix a project directory or config file with explicit document files. "
                "Give either a single directory/config to select the project, or one or more document files."
            )
        selector = selectors[0]
        project = ProjectPaths.from_root(selector if selector.is_dir() else selector.resolve().parent)
        documents = []
    else:
        project = ProjectPaths.from_docs(paths, cwd=cwd)
        documents = [str(path.relative_to(project.project_root)) if path.is_relative_to(project.project_root)
                     else str(path) for path in paths]
    return Invocation(project, argparse.Namespace(**(vars(ns) | {"files": documents})))


def _plan_jobs(ui: UI, cfg: Config) -> list[Job] | None:
    """Plan the exact queue for either compilation or inspection; report input errors once."""
    try:
        return build_job_queue(songbooks=cfg.songbooks, variants=cfg.variants,
                               multikey_books=cfg.multikey_books, output_options=cfg.output_options,
                               temp_dir=cfg.runtime.project_paths.temp_dir)
    except (OSError, ValueError) as error:
        ui.error_line(f"Compilation plan error: {error}")
        return None


def _run_cli(ui: UI, assets: EngineAssets, argv: List[str] | None) -> int:
    """Parse one invocation, configure it and enter project orchestration."""
    started = time.perf_counter()
    ns = build_arg_parser(ui=ui).parse_args(argv)
    env = os.environ.copy()
    in_container = bool(env.get("ULSBS_INTERNAL_RUNNING_IN_CONTAINER"))
    worker = env.get("ULSBS_INTERNAL_COMPILER_TICKET", "") if in_container else ""
    unique_id = env.get("ULSBS_INTERNAL_UNIQUE_ID") or create_unique_id()
    try:
        invocation = normalize_invocation(ns, cwd=Path.cwd(), delegated=bool(worker))
    except ValueError as error:
        ui.plain("")
        ui.error_line(f"Invalid arguments: {error}")
        ui.plain("")
        return 1
    proj = invocation.project

    try:
        cfg = build_config(
            profile=invocation.options.profile,
            args_ns=invocation.options,
            config_path=proj.config_file,
            env=env,
            runtime_project_paths=proj,
            runtime_in_container=in_container,
            runtime_unique_id=unique_id,
            ui=ui,
            delegated_documents=invocation.delegated_documents,
            inspect_only=ns.inspection is not None,
        )
    except Exception as e:
        ui.plain("")
        ui.error_line(
            "Configuration error!\n"
            + f"Config file: {proj.config_file}\n"
            + f"{ui.colorize(e, ui.C_YELLOW)}"
        )
        ui.plain("")
        return 1

    # Inspection is a separate exit, not a series of dry-run guards around
    # mutations. New build actions below this boundary cannot run in these modes.
    if ns.inspection is not None:
        if cfg.shell or cfg.deploy_only:
            ui.error_line("--plan, --plan-json and --doctor cannot be used with shell or deploy-only modes")
            return 1
        jobs = _plan_jobs(ui, cfg)
        if jobs is None:
            return 1
        if ns.inspection == "doctor":
            return run_doctor(ui, cfg, jobs)
        print_build_plan(ui, cfg, jobs, as_json=ns.inspection == "json",
                         clear_score_cache=ns.clear_score_cache)
        return 0

    try:
        with ExitStack() as lease:
            return _run_project(ui, assets, cfg, invocation, env, worker, started, lease)
    except ProjectLockError as error:
        ui.error_line(str(error))
        return 1


def _run_project(ui: UI, assets: EngineAssets, cfg: Config, invocation: Invocation,
                 env: dict[str, str], worker: str, started: float, lease: ExitStack) -> int:
    """Execute a configured invocation, acquiring ownership before its first mutation."""
    proj = cfg.runtime.project_paths
    unique_id = cfg.runtime.unique_id
    timings = Timings()
    pulling = cfg.pull and not cfg.runtime.in_container
    delegating = cfg.use_container and not cfg.runtime.in_container
    ticket = uuid4().hex if delegating and not cfg.shell and not cfg.deploy_only else ""

    def acquire() -> None:
        lease.enter_context(project_run_lock(proj.project_root, delegate=ticket, worker=worker))

    def post_compile(inventory: resultlist.InventoryFile | None = None) -> int:
        """Return the status of any host-side deployment after a successful build."""
        if cfg.runtime.in_container:
            return 0
        status = 0
        if cfg.deploy and not cfg.shell:
            if inventory is None:  # The container published the same run ID on the shared mount.
                inventory = resultlist.InventoryFile(proj.result_dir / f"{RESULTLIST_BASENAME}_{unique_id}.txt")
            ui.plain("")
            ui.start_spinner(ui.colorize("", ui.C_DGRAY))
            try:
                status = int(not deploy_results(ui=ui, cfg=cfg, inventory=inventory).successful)
            finally:
                # Restore the cursor even if deployment is interrupted or fails.
                ui.stop_spinner()
        ui.plain("")
        return status

    # Deploy-only modes use the selected project, without starting a compiler.
    if cfg.deploy_only:
        acquire()
        mode_text = "Common files only" if cfg.deploy_common else "Latest results"
        ui.plain("")
        ui.plain(ui.colorize("Deploying existing files:", ui.C_WHITE))
        ui.plain("")
        ui.plain(f"  - Project root: {ui.colorize(cfg.runtime.project_paths.project_root, ui.C_LBLUE)}")
        ui.plain(f"  - Mode: {ui.colorize(mode_text, ui.C_LBLUE)}")
        ui.plain("")
        status = 0
        if cfg.deploy_common:
            status = int(not deploy_results(ui=ui, cfg=cfg).successful)
        else:
            resultlist_files = resultlist.resultfiles_in_dir(proj.result_dir)
            if len(resultlist_files) > 0:
                # An aborted run can leave older inventories alongside its own.
                # Never deploy those against files overwritten by a newer run.
                reslist = max(resultlist_files, key=lambda path: (path.stat().st_mtime_ns, path.name))
                inventory = resultlist.InventoryFile(reslist)
                incomplete = any(
                    "Compilation ABORTED" in record.text
                    or re.search(r"Jobs (?:failed|blocked): [1-9]\d*", record.text)
                    for record in inventory.read().records if isinstance(record, resultlist.RunNote)
                )
                if incomplete:
                    ui.info_line("Explicit partial deployment: only inventoried successful jobs "
                                 "from this incomplete run will be deployed.")
                # Retire older lists before the newest can be consumed, so even
                # an interrupted attempt cannot fall back to a superseded run.
                for obsolete in resultlist_files:
                    if obsolete != reslist:
                        obsolete.unlink(missing_ok=True)
                status = int(not deploy_results(ui=ui, cfg=cfg, inventory=inventory).successful)
            else:
                ui.nodeploy_line("Nothing to deploy!")
        ui.plain("")
        return status

    # Host-only git pull
    if pulling:
        acquire()
        if which("git") is None:
            raise SystemExit("'git' binary not found in PATH, but pull requested!")
        ui.git_line("Pulling remote changes (with rebase)...")
        run_cmd(
            ["git", "pull", "--rebase"],
            cwd=cfg.runtime.project_paths.project_root,
            check=True
        )
        ui.git_line("Updating git submodules (init + recursive)...")
        run_cmd(
            ["git", "submodule", "update", "--init", "--recursive"],
            cwd=cfg.runtime.project_paths.project_root,
            check=True,
        )

    # Validate the complete plan before temp cleanup, container startup or output
    # generation. Shell mode has no compilation plan to validate.
    if not cfg.shell:
        jobs = _plan_jobs(ui, cfg)
        if jobs is None:
            return 1
        for warning in deployment_warnings(cfg, jobs):
            ui.warning_line(warning)

    if not pulling:
        acquire()

    # Host-only temp dir setup
    if not cfg.runtime.in_container:
        try:
            setup_temp_dir(ui, cfg)
        except OSError as error:
            ui.error_line(f"Cannot prepare compilation temp: {error}")
            return 1

    # An idle interactive shell is not a compiler. Commands launched from it
    # acquire their own lease, just like commands launched from a host shell.
    if cfg.shell:
        lease.close()

    # Container (default) unless --no-container
    if delegating:
        try:
            rc = run_self_in_container(
                ui=ui,
                assets=assets,
                cfg=cfg,
                passthrough_args=invocation.container_arguments(cfg.songbooks),
                compiler_ticket=ticket,
                env=env,
            )
        except Exception as ex:
            ui.error_line(f"Error: {ex}")
            return 1

        # Host-side post-actions (deploy) after container finishes
        return post_compile() if rc == 0 else rc

    # Shell-only mode
    if cfg.shell:
        ui.exec_line("Start interactive shell")
        os.execvp("bash", ["bash"])
        return 127

    if cfg.verbose:
        total_mem = f"{str(cfg.runtime.system_info.total_mem_gb or '?')} GiB"
        free_mem = f"{str(cfg.runtime.system_info.free_mem_gb or '?')} GiB"
        threads = str(cfg.runtime.system_info.cpu_threads or '?')
        ui.info_line(f"SYSTEM - cpu threads: {threads}, free memory: {free_mem}, total memory: {total_mem}")

    # Probe the toolchain where jobs actually run. An enabled profile can still
    # produce an ordinary-only queue (e.g. a lyrics-only variant selection).
    require_tools(compiler_tools(cfg, jobs))

    if invocation.options.clear_score_cache:
        # Run only in the actual compiler environment, after container delegation
        # and special-mode exits, once before any parallel jobs start.
        from .lilypond_score_cache import clear_cache
        try:
            root, removed = clear_cache()
        except (OSError, ValueError) as error:
            ui.error_line(f"Failed to clear LilyPond score cache: {error}")
            return 1
        ui.info_line(f"LilyPond score cache cleared: {removed} entries ({root})")

    ensure_dir(cfg.runtime.project_paths.temp_dir)
    ensure_dir(cfg.runtime.project_paths.result_dir)

    inventory = resultlist.RunInventory(proj.temp_dir, unique_id)
    inventory.write_header()

    print_plan_summary(ui=ui, cfg=cfg, jobs_count=len(jobs))
    print_variant_selections(ui=ui, cfg=cfg, jobs=jobs)

    try:
        ui.start_spinner(ui.colorize("", ui.C_DGRAY))
        with collect(timings), measure("run.jobs"):
            result = run_jobs_parallel(
                ui=ui,
                jobs=jobs,
                assets=assets,
                cfg=cfg,
                inventory=inventory,
            )
        ui.stop_spinner()
    except KeyboardInterrupt:
        ui.stop_spinner()
        timings.write(proj.temp_dir / (unique_id + ".ulsbs-timings.json"),
                      elapsed_seconds=time.perf_counter() - started, kind="run", status="interrupted")
        # Mark result list and copy the resultlist into result/ so host-side
        # deploy tooling can see it, and exit quietly
        try:
            inventory.abort(proj.result_dir)
        except Exception:
            pass

        ui.plain("")
        ui.abort_line(ui.colorize("All unfinished jobs aborted by user intervention.", ui.C_YELLOW))
        ui.plain("")

        return 130

    published_inventory = inventory.finalize(proj.result_dir, result)

    if cfg.clean_temp and not result.failures:
        # The scheduler already retired its successful job trees. Remove only
        # this run's temp inventory, never another run's jobs or diagnostics.
        try:
            inventory.path.unlink(missing_ok=True)
        except OSError as error:
            ui.warning_line(f"Could not remove temporary result list: {error}")
    elif cfg.clean_temp:
        ui.info_line("Temp files for failed or blocked jobs are kept.")
    else:
        ui.info_line("Temp files are kept for all jobs.")

    elapsed = time.perf_counter() - started
    if (not cfg.clean_temp or result.failures) and proj.temp_dir.is_dir():
        timings.write(proj.temp_dir / (unique_id + ".ulsbs-timings.json"), elapsed_seconds=elapsed,
                      kind="run", status="failed" if result.failures else "success", jobs=len(jobs))
    print_run_summary(ui, cfg, result, len(jobs), elapsed)

    if result.failures:
        if cfg.deploy:
            ui.plain("")
            ui.nodeploy_line("Automatic deployment skipped because the run was incomplete.")
        ui.space_line("Successful results remain in result/. To deploy them explicitly, "
                      "run ulsbs-compile --deploy-last")
        ui.plain("")
        return 1

    return post_compile(published_inventory)


def main(argv: List[str] | None = None) -> int:
    """CLI entrypoint. Returns process exit code."""

    # Read output policy before constructing the UI/parser so help and errors
    # are plain too. The full parser still validates all arguments in _run_cli.
    output_parser = argparse.ArgumentParser(prog="ulsbs-compile", add_help=False)
    if hasattr(output_parser, "color"):
        output_parser.color = False
    output_parser.add_argument("--plain-output", action="store_true")
    output_args, _ = output_parser.parse_known_args(argv)
    ui = UI(use_colors=not output_args.plain_output, use_spinner=not output_args.plain_output)
    assets = EngineAssets()
    in_container = bool(os.environ.get("ULSBS_INTERNAL_RUNNING_IN_CONTAINER"))
    # On the host the cgroup may be shared with unrelated work. Only sample the
    # compiler container's cgroup, before any compiler subprocesses start.
    oom = OOMBaseline.capture() if in_container else None

    def diagnose_oom(error: Exception | None = None) -> None:
        evidence = oom.evidence() if oom is not None else None
        if evidence is None and isinstance(error, MemoryError):
            evidence = "The compiler raised MemoryError."
        if evidence is not None:
            report_oom(ui, evidence, in_container=in_container)

    try:
        # Delegate to the inner implementation so we can centralize
        # KeyboardInterrupt handling here and avoid tracebacks when the
        # user aborts with Ctrl-C (for example while waiting for the
        # container process).
        rc = _run_cli(ui=ui, assets=assets, argv=argv)
    except KeyboardInterrupt:
        # Best-effort cleanup of any active spinner and a quiet exit code
        # that mirrors the common convention for SIGINT.
        try:
            ui.stop_spinner()
        except Exception:
            pass
        return 130
    except Exception as error:
        diagnose_oom(error)
        raise
    # Ordinary tool/job failures are returned, not raised by the scheduler.
    if rc not in (0, 130):
        diagnose_oom()
    return rc
