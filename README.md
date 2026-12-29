# ULSBS

ULSBS (**Unilaiva Songbook System**) turns LaTeX song sources, with optional
LilyPond scores, into printable PDF songbooks. Write your songs once, organize
them into books or smaller selections, and generate different variants from the
same sources.

- Place **chords above lyrics**, with **measure bars** and repeat markings.
- Add compact melody-note hints and beat marks, or full LilyPond music notation.
- Transpose chords and melody hints with key-aware accidental spelling.
- Organize books with chapters, tables of contents, and title, author and tag indices.
- Generate lyrics-only and supported instrument variants, plus A5 home-printing layouts.
- Optionally create multikey editions with independently selectable keys for each
  song in compatible PDF viewers or websites.
- Export song metadata as JSON and generate MIDI and MP3 files from LilyPond scores.
- Edit plain-text sources in any editor. VS Code with ULSBS TeX Tools is
  recommended; TeXstudio support is experimental.

ULSBS is a text-based toolchain, not a visual score editor. Basic LaTeX familiarity
is useful; LilyPond knowledge is only needed when writing full scores. Docker or
Podman supplies the recommended build environment, including the music and
typesetting tools. Lyrics-and-chords books do not need full scores.

See a real example: the [published Unilaiva Songbook](https://unilaiva.aavalla.net)
and its [source repository](https://github.com/unilaiva/unilaiva-songbook).
ULSBS can also be used with your own independent repository or local directory.

**Start here:** follow [Quick start](#quick-start) to build your first book, then
use [Writing Songbooks](WRITING_SONGBOOKS.md) for song syntax and customization.

Use `ulsbs-compile` for normal authoring and final builds. It manages the tools,
typesetting passes and configured outputs; invoking LuaLaTeX directly is an
advanced diagnostic workflow, not the normal way to build a book.

- This README covers installation, the first working project, compiler
  configuration and generated outputs.
- [Writing Songbooks](WRITING_SONGBOOKS.md) covers song notation, book assembly
  and LaTeX appearance/visibility settings. Most books can use the standard defaults.
- [Architecture](ARCHITECTURE.md) covers implementation contracts and development,
  not everyday authoring.

## Contents

- [Contents](#contents)
- [Status and compatibility](#status-and-compatibility)
- [Quick start](#quick-start)
  - [Recommended setup: use ULSBS as a git submodule](#recommended-setup-use-ulsbs-as-a-git-submodule)
  - [Use ULSBS with an arbitrary local songbook directory](#use-ulsbs-with-an-arbitrary-local-songbook-directory)
  - [Use a pip-installed engine](#use-a-pip-installed-engine)
- [Minimal songbook project](#minimal-songbook-project)
  - [Minimal main document](#minimal-main-document)
  - [Minimal `ulsbs-config.toml`](#minimal-ulsbs-configtoml)
- [Compiling songbooks](#compiling-songbooks)
  - [Main document filename conventions](#main-document-filename-conventions)
  - [Output locations](#output-locations)
  - [Warnings and partial builds](#warnings-and-partial-builds)
- [Variants and editions](#variants-and-editions)
  - [Default variant](#default-variant)
  - [Lyrics-only variant](#lyrics-only-variant)
  - [Instrument variants](#instrument-variants)
  - [Media exports](#media-exports)
  - [Multikey PDF editions](#multikey-pdf-editions)
- [Requirements](#requirements)
  - [Recommended: container build](#recommended-container-build)
  - [Host build (`--no-container`)](#host-build---no-container)
  - [Platform-specific setup examples](#platform-specific-setup-examples)
- [Configuration](#configuration)
- [Writing songbooks](#writing-songbooks)
- [Utilities](#utilities)
  - [`ulsbs-bookmeta`](#ulsbs-bookmeta)
  - [`ulsbs-midi2audio`](#ulsbs-midi2audio)
  - [`ulsbs-ly2tex`](#ulsbs-ly2tex)
  - [`ulsbs-migrate-syntax-v1`](#ulsbs-migrate-syntax-v1)
  - [`ulsbs-migrate-syntax-v2`](#ulsbs-migrate-syntax-v2)
  - [`ulsbs-migrate-syntax-v3`](#ulsbs-migrate-syntax-v3)
- [Editor support](#editor-support)
- [Troubleshooting](#troubleshooting)
- [Contact](#contact)
- [Developer documentation](#developer-documentation)
- [Acknowledgements](#acknowledgements)
- [License](#license)

## Status and compatibility

ULSBS is under active development. When upgrading, review the
[changelog](CHANGELOG.md) for release notes and changes that may require updates
to your song sources or configuration. A stable 1.0 release is planned, after
which backward-compatibility guarantees will follow semantic versioning.

## Quick start

### Recommended setup: use ULSBS as a git submodule

First install Git, Python 3.11+, and Docker or Podman; see
[platform-specific setup](#platform-specific-setup-examples) if needed. Start
Docker Desktop first if using it.

1. Create a project and add ULSBS. For an existing Git repository, run only the
   `git submodule` commands from its root.

```sh
mkdir my-songbook
cd my-songbook
git init
git submodule add https://github.com/unilaiva/ulsbs.git ulsbs
git submodule update --init --recursive
```

2. Copy the self-contained example book:

```sh
cp ulsbs/editor-support/vscode-extension/ulsbs-tex-tools/assets/songbook-template_A5.tex my-songbook_A5.tex
```

3. Create `ulsbs-config.toml` in the project root:

```toml
songbooks = ["my-songbook_A5.tex"]
```

4. Compile from the project root:

```sh
./ulsbs/ulsbs-compile --quick my-songbook_A5.tex
```

The first run builds the compiler image and can take considerably longer than
later runs. Open `result/my-songbook_A5.pdf`. The `--quick` option builds only
the default variant's ordinary PDF, disables extra outputs and deployment, and
keeps temporary files. Run `./ulsbs/ulsbs-compile` without it for the normal
configured outputs.

The [minimal project below](#minimal-songbook-project) shows how to separate
songs from the main document. Continue with [Writing Songbooks](WRITING_SONGBOOKS.md)
to add songs, notation, chapters, and indices.

All compiler examples here use `./ulsbs/ulsbs-compile` from your project root.
Optionally create a root-level shortcut:

```sh
ln -s ulsbs/ulsbs-compile ulsbs-compile
```

You can then use `./ulsbs-compile` instead. The wrapper detects the engine in
`./ulsbs`; copying the wrapper into the project root also works.

### Use ULSBS with an arbitrary local songbook directory

If the engine is checked out elsewhere, point it at your project directory:

```sh
/path/to/ulsbs/ulsbs-compile /path/to/my-songbook
```

If your project has a copy of the wrapper, you can explicitly select the engine:

```sh
export ULSBS_ENGINE=/path/to/ulsbs
./ulsbs-compile
```

### Use a pip-installed engine

ULSBS can also be installed from a checkout into a Python virtual environment:

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install /path/to/ulsbs
ulsbs-compile /path/to/my-songbook
```

For this setup, replace `./ulsbs/ulsbs-compile` in the examples with
`ulsbs-compile`. Installation supplies the Python package and engine assets;
you still need Docker/Podman or the [host toolchain](#host-build---no-container).

## Minimal songbook project

For a book that keeps its songs in a separate file, use this layout:

```text
my-songbook/
  my-songbook_A5.tex
  ulsbs-config.toml
  content/
    songs_main.tex
  ulsbs/                 # engine, if using the submodule setup
```

Main documents normally live in the project root, song collections in `content/`,
shared includes or child classes in `include/`, and images in `content/img/` or
`include/img/`. These are conventions, not mandatory directory names.

### Minimal main document

Put this in `my-songbook_A5.tex`:

```tex
\documentclass[
  paper={a5paper},
  maintitle={My Songbook},
  author={Songbook Author},
  subject={Songbook}
]{ulsbs-songbook}

\begin{document}

\ulCoverPage{}
\ulImprintPage
\ulToc

\ulMainChapter{Main Chapter}{blue}

\begin{ulSongs}{titleidx,authidx,tagidx}
  \input{content/songs_main.tex}
\end{ulSongs}

\end{document}
```

Put the song in `content/songs_main.tex`:

```tex
\beginsong{Example Song}[id={example-song},by={Example Author},key={C}]
  \beginverse
    |\[C]This is an example |song line.
    Another |\[G7]line of |\[C]lyrics.
  \endverse
\endsong
```

Here `\[C]` places a chord above the following lyrics, and `|` marks the
beginning of a measure. Songs must be inside a `ulSongs` environment. The cover,
imprint, and table of contents are optional.

The index identifiers select title, author and tag collection. Use
`\ulShowIndex{Heading}{identifier}` to display an index; the compiler handles
generation automatically. See
[Tags and indices](WRITING_SONGBOOKS.md#tags-and-indices) for examples and settings.

### Minimal `ulsbs-config.toml`

The only setting needed to select this book is:

```toml
songbooks = ["my-songbook_A5.tex"]
```

Other settings retain their defaults. Normal builds select all variants declared
by each book; omission of `variants={...}` means default only, not an implicit
lyrics-only companion. Printouts, JSON, cover images, MIDI/audio where available,
and deployment to `deploy/` are enabled. Multikey editions are off by default.

For a normal build with only the main PDF, use:

```toml
songbooks = ["my-songbook_A5.tex"]
variants = ["default"]
create-printouts = false
coverimage = false
json = false
midifiles = false
audiofiles = false
deploy = false
```

Use [`ulsbs-config-example.toml`](ulsbs-config-example.toml) as the full annotated
reference. You may copy it instead, but must set its `songbooks` list and review
which outputs you want.

## Compiling songbooks

**Use the `ulsbs-compile` script for normal builds**, both in a container and on
the host. It processes scores, runs the required typesetting/index passes,
optimizes PDFs and produces the configured variants, editions and extra outputs.
Use `--quick` for a faster editing cycle. To use host tools without a container,
use `--no-container` rather than switching to raw LuaLaTeX commands.

Run these commands from your songbook project root:

| Task | Command |
|---|---|
| Build the configured books | `./ulsbs/ulsbs-compile` |
| Build one document | `./ulsbs/ulsbs-compile my-songbook_A5.tex` |
| Use a configured profile | `./ulsbs/ulsbs-compile --profile dev` |
| Quick main-PDF build | `./ulsbs/ulsbs-compile --quick my-songbook_A5.tex` |
| Select declared variants | `./ulsbs/ulsbs-compile --variants default,lyric` |
| Omit multikey companions | `./ulsbs/ulsbs-compile --no-multikey my-songbook_A5.tex` |
| Compile on the host | `./ulsbs/ulsbs-compile --no-container` |
| Open a compiler-container shell | `./ulsbs/ulsbs-compile --shell` |
| Limit memory pressure | `./ulsbs/ulsbs-compile --sequential` |

You can also supply a single project directory or a single existing
`ulsbs-config.toml` path instead of individual `.tex` files. Explicit `.tex`
arguments override the configured book selection. Run
`./ulsbs/ulsbs-compile --help` for all flags.

Run only one build or deployment at a time per project, including builds with
`--no-deploy`. If another invocation is active, wait for it to finish and retry.
You can still compile multiple books and variants in parallel in one invocation.

### Preview a build or check its tools

```sh
./ulsbs/ulsbs-compile --plan --profile dev
./ulsbs/ulsbs-compile --plan-json --variants default,lyric
./ulsbs/ulsbs-compile --doctor --no-container --variants default
```

`--plan` resolves the same project, profile, and edition selection as a build.
It shows unavailable variants, multikey eligibility, possible output paths, and
the required, optional, and content-dependent tools. The plan reads configuration
and main documents but does not check tools, set up directories, start a
container, pull updates, clear caches, or deploy. It is not a prediction of which
outputs a successful build will produce: for example, an audio directory still
depends on the songs producing MIDI. `--plan-json` writes the same information as
one [versioned JSON object](ARCHITECTURE.md#read-only-build-inspection) for scripts.
It never uses terminal colors. The text plan and doctor follow the compiler's
terminal color policy, including `--plain-output` and `NO_COLOR`.

`--doctor` checks tools for the selected build without compiling. For a container
build run from the host, it checks that the launcher executable is on `PATH`;
it does not check daemon access, image readiness, or the tools inside the image.
To check those compiler tools, open `--shell` explicitly, then run
`python3 -m ulsbs --doctor` in that shell with the same profile and build selection.
For `--no-container`, the doctor checks the host compiler tools directly. It exits
nonzero if a required check fails; missing optional or content-dependent tools
are reported but do not change the exit status. These checks cover executable
discovery and the existing minimum-version gates, not TeX packages, fonts,
soundfonts, or a full build.

### Main document filename conventions

- `_NODEPLOY`: outputs from a main document containing this marker are never deployed.
- `_A5`: enables the usual A5-on-A4 printouts when printouts and their tools are available.

The filename does not set the paper size. For A5, use
`\documentclass[paper={a5paper},maintitle={My Songbook}]{ulsbs-songbook}`.
For another size, change `paper={...}` and remove `_A5` from the filename.

The `EASY` printout puts an A5 spread side by side on A4. The `BOOKLET` printout
is arranged for double-sided A4 printing and cutting. Use the generated printout
at its intended paper size without an additional fit-to-page transformation.

### Output locations

Compiled files go into `result/`. Ordinary PDFs are at its root; extra outputs
use subdirectories such as `printouts/`, `json/`, and `multikey/`.
MIDI/MP3 output requires music notation that generates MIDI; chord-and-lyric text
alone does not generate accompaniment or recordings.

Quick and regular builds write a matching `.synctex.gz` next to each ordinary
PDF by default for source navigation in compatible editors and viewers. Printouts
and split multikey PDFs do not get sidecars, and sidecars are not deployed. Set
`synctex = false` in the project config or a profile to opt out. For a single
run, use `--synctex` or `--no-synctex` to override the config; the flags cannot
be combined. Rebuilding an ordinary PDF with SyncTeX disabled removes its stale
sidecar.

Deployment is a local copy of selected build outputs and configured extra files
to `deploy/` by default, not an upload to a web server. Disable it with
`deploy = false` or `--no-deploy`. An explicitly configured `deploy-dir` or
`--deploy-dir` must already exist on the host.

ULSBS automatically optimizes PDF size, including in quick builds.

### Warnings and partial builds

Each job is one book, variant, and ordinary or multikey edition. Successful jobs
remain `SUCCESS` even with warnings. Their completion block prints a compact
warning breakdown, `SEE` paths and the output path. Use `--verbose` for individual
diagnostics and score-fallback details; the summary groups repeated warnings.
Missing glyphs and overfull boxes are warnings. Underfull horizontal and vertical
boxes are spacing advisories, not warnings, and do not affect exit status or
deployment. Their counts are still shown. Follow `SEE` links or use `--verbose`
when a summary needs explanation.

The final summary identifies warned jobs, failures, blocked companions, and
intentionally skipped outputs. Per-job `<book-basename>_DIAGNOSTICS.json` reports
remain under `result/diagnostics/`, even when temporary files are cleaned. They
keep warnings, spacing advisories, and [opt-in music layout explanations](WRITING_SONGBOOKS.md#explain-why-an-annotation-row-moved)
in separate lists. Paths use host locations, including in container
builds. TeX error links can refer to staged/generated files rather than the
original source. By default each successful job's temp directory is removed as
soon as its outputs are complete, even if another job fails. Failed, blocked,
and interrupted jobs keep any temp files they produced for diagnosis and manual
reruns. Use `--keep-temp` to also retain successful jobs' full logs and build
files. A later compiler invocation normally starts with a clean temp directory.
See [diagnostic details](ARCHITECTURE.md#build-diagnostics) for classification
and reporting contracts.

Use `--music-layout-diagnostics` to explain annotation lifts and extra lyric line spacing for a build
without editing source, or `--no-music-layout-diagnostics` to suppress the reports.
For recurring builds, set `music-layout-diagnostics = true` in a `dev` profile or
`false` in a `prod` profile. A CLI flag overrides the profile; if neither the
CLI nor the resolved TOML configuration sets it, source settings decide.
The `music_layout` array is retained even with `--no-json` (which disables
songbook metadata, not build reports).

Warnings with a known song include `song_id`. Where the compiler can verify an
original TeX location using an existing SyncTeX map, `source_file` and
`source_line` give the editable location; `file` and `line` keep the tool's
location. Unknown fields are omitted rather than inferred from the log.

A failed job does not abort independent jobs. A multikey companion whose ordinary
edition failed is blocked from publication. Any failure or dependency block
prevents automatic deployment and gives the command a nonzero exit status;
warnings alone do not block deployment. Partial files may remain in `result/`
for inspection, but only finally successful jobs enter the deployable result list.

To explicitly deploy successful jobs from an incomplete run, use:

```sh
./ulsbs/ulsbs-compile --deploy-last
```

This selects the newest retained run inventory, reports partial deployment, and
does not deploy artifacts from failed or blocked jobs. Obsolete inventories are
retired rather than replayed against newer files. The result directory itself is
not an all-or-nothing snapshot and can still contain older or partial files.

For sites that need matching outputs, set `require-json-for-pdf-deploy = true`
to require ordinary book JSON for every songbook variant, or
`require-multikey-for-pdf-deploy = true` to require a complete multikey package
for default and instrument variants (not lyrics-only). Both default to `false`
and can be enabled together. They do not turn on output generation.

These requirements also apply to `--deploy-last`. Deployment checks the files
against the selected run's inventory, not older files still in `result/`.
An incomplete edition prints `NODEPLOY` and leaves its previously deployed
PDF, JSON, and multikey files untouched. Other editions and independent outputs
such as printouts, covers, MIDI, and audio remain eligible. Both automatic
deployment and `--deploy-last` exit with status `1` if any edition is rejected,
even if compilation succeeded or other editions were deployed. Editions that
are already identical or intentionally excluded with `_NODEPLOY` are not errors.

A rejection keeps the newest run inventory. If you can restore the exact
files from that build or fix access to them, rerun `--deploy-last` with the
same deployment requirements (and profile, if applicable). Already-published
editions are checked again and identical files are not recopied. If required
records were never written, or the original files cannot be recovered, rebuild
with the required outputs enabled. A newer build supersedes the retained run.

## Variants and editions

A **variant** is a named preset of a source book: `default`, `lyric`, `charango`,
or `bassclef`. They are peers, generated from the same source.
An **edition** determines how that variant is published: an ordinary PDF or an
optional multikey package with reader-selectable keys.

The main document declares which variants are available:

```tex
\documentclass[
  variants={default,lyric,charango,bassclef},
  maintitle={My Songbook}
]{ulsbs-songbook}
```

Omitting the option makes only `default` available. See the writing guide for
[source declaration rules and preset visibility settings](WRITING_SONGBOOKS.md#variants-and-visibility).
Compiler selection and output eligibility are described here.

Normal selection is `all` declared variants. Set `variants = "all"` or
`variants = ["default", "lyric"]` in TOML; `--variants all`,
`--variants default,lyric` or `--variants bassclef` overrides configuration and
the selected profile. Explicit lists intersect each book's availability and never
add default. Selected default comes first, then the other variants in declaration
order, not selector order. For one book, an unavailable request is an error.
For a collection, selections/skips are reported per book; a requested name
available in none of the selected books is an error. Unknown names always fail.

| Variant | Ordinary edition | Multikey edition |
|---|---|---|
| `default` | When selected | Available when enabled |
| `lyric` | When declared and selected | Not supported |
| `charango`, `bassclef` | When declared and selected | Available when enabled |

Non-songbook documents can still be compiled as ordinary default jobs; they do
not gain songbook variants or multikey companions.

### Default variant

`default` uses the source class's baseline presentation. `--quick` builds only
its ordinary edition. It rejects conflicting explicit selectors, including CLI
`--variants all`; use `--variants default` or omit the CLI selector. A configured
`"all"` permits quick mode, but a configured non-default subset conflicts.

### Lyrics-only variant

Declare and select `lyric` for a lyrics-only presentation of the same songs.
Its output filename uses `_LYRICS-ONLY`, for example
`my-songbook_LYRICS-ONLY_A5.pdf`. For the exact features shown or hidden and how
to customize them, see the [preset table](WRITING_SONGBOOKS.md#variants-and-visibility).

### Instrument variants

Declare and select `charango` or `bassclef` to apply the bundled presets and
score recipes. Charango uses its tuning/tab setup; bass clef produces bass-clef
scores without tablature. The writing guide describes their
[inline notation defaults](WRITING_SONGBOOKS.md#variants-and-visibility).
These recipes do not automatically arrange arbitrary music for another instrument.

Each selected instrument variant also gets a multikey edition when
`multikey-books` is enabled.

### Media exports

MIDI and audio exports normally come only from the default variant's ordinary
edition. Other variants' ordinary editions support
`--midifiles-allow-for-optional-variants` and
`--audiofiles-allow-for-optional-variants` (or the corresponding TOML keys).
These opt-ins use each variant's own generated MIDI. MIDI export must still be
enabled for the MIDI opt-in, and audio export for the audio opt-in:
`--no-midi` and `--no-audio` independently disable their respective exports.
Audio can be generated with MIDI or JSON export disabled. Multikey editions
never generate MIDI or audio, regardless of opt-ins.

### Multikey PDF editions

Optional `_MULTIKEY` editions include all twelve keys as PDF layers, so readers
can choose a key independently for each song in a compatible viewer. Chords,
melody hints, and key labels switch together; supported LilyPond notation can
switch too. Ordinary PDFs remain unchanged.

Enable these editions in `ulsbs-config.toml`. Both settings default to `false`:

```toml
multikey-books = true
multikey-lilypond-scores = true  # optional: also transpose supported full scores
```

Each selected default or instrument variant gets a JSON index and one or more
layered page-range PDFs in `result/multikey/` and, when deployment is enabled,
`deploy/multikey/`. For example:

```text
Book_A5.pdf
multikey/Book_A5_MULTIKEY_RANGES.json
multikey/Book_A5_MULTIKEY_RANGE_1-50.pdf
multikey/Book_A5_MULTIKEY_RANGE_51-100.pdf
multikey/Book_A5_MULTIKEY_RANGE_101-137.pdf
Book_CHARANGO_A5.pdf
multikey/Book_CHARANGO_A5_MULTIKEY_RANGES.json
multikey/Book_CHARANGO_A5_MULTIKEY_RANGE_1-50.pdf
```

Share the index and all its range PDFs together, keeping their filenames and
relative locations unchanged. There is no single full-book multikey PDF; even
a small book has an index and one range. The index is created even with
`json = false` or `--no-json`. Multikey jobs create no extra MIDI, audio,
printouts, or covers.

Use a viewer with PDF-layer support to open individual ranges, or a website
that understands the index and provides multikey controls. Viewer support varies;
use the ordinary PDF for conventional printing and maximum compatibility. Hidden
alternatives may still appear in search, copied text, or accessibility output.
When updating a live website, publish the matching ordinary PDF, index, and
ranges together. Consistent live updates require an atomic edition-directory
deployment; see the [deployment contract](ARCHITECTURE.md#build-jobs-and-publication).

Give songs stable `id=` values (lowercase letters, digits, and dashes) and
accurate `key=` metadata. Missing or invalid IDs skip that song's interactive
layers with a warning. Major and minor keys are supported; modal suffixes such
as `lyd.`, `dor.`, or `mix.` leave scores original-only, without guessing a key.
Unsupported scores or alternatives that cannot be engraved safely retain the
original notation with a warning. Score transposition supports standard ULSBS
snippets and selected named-variable score layouts, not arbitrary LilyPond code.
For each alternate key, a score's systems on the same page shrink together to
fit their original space. Switching keys does not move system or page breaks.
Recommended singing keys (`gk=`), standalone `\altchords`, prose, and chord
diagrams do not transpose when switching keys. Standalone alternate sets can
optionally be shown [only in the starting key](WRITING_SONGBOOKS.md#alternate-chord-sets)
without changing layout. See the [writing guide](WRITING_SONGBOOKS.md#keys-and-accidentals)
for key metadata and source transposition.

Multikey builds take longer, especially with score transposition. Successful
score alternatives are cached for later builds. `--clear-score-cache` clears
that cache in the actual build environment (container or host). Use
`--no-multikey` or `--quick` to skip multikey editions for one build.

Optional viewer controls, chord-name scaling, strict song-ID checks and range
sizing are documented beside their defaults in the
[annotated configuration](ulsbs-config-example.toml). Range numbers refer to
physical PDF pages, including covers, not printed page labels. Ranges may be
smaller to meet the byte target; a single page over that target is kept with a
warning. Use the index rather than assuming fixed 50-page ranges.

If packaging fails validation, the build reports an error rather than publishing
an incomplete multikey edition. [Architecture](ARCHITECTURE.md#multikey-books)
documents viewer integration, package contracts, and cache maintenance.

## Requirements

ULSBS uses LuaLaTeX for typesetting. The recommended compiler container includes
it; no separate TeX installation is needed on the host. pdfLaTeX and XeLaTeX are
not supported.

### Recommended: container build

By default ULSBS compiles inside Docker or Podman. You need:

- `bash` 3.0+ and Python 3.11+ on the host.
- Git for the recommended submodule setup.
- Docker or Podman, installed and runnable by your user.
- Enough disk space for the image (roughly 2.5 GiB), generated books, and caches.

The container supplies the typesetting tools, fonts, and compiler dependencies;
you do not need to install LaTeX or LilyPond separately on the host. The first
image build is slower. Builds may run in parallel; use `--sequential` on
low-memory systems. Select Podman explicitly with `--container-engine podman`
if both engines are installed.

After an engine update that changes container dependencies, rebuild with
`./ulsbs/ulsbs-compile --container-rebuild`. Rebuilding also attempts to clear the
container's persistent home-cache volume, including cached score alternatives.

### Host build (`--no-container`)

Host builds still use `ulsbs-compile --no-container`: this changes where the tools
run, not the build workflow.

Host mode requires a compatible toolchain, including:

- A recent LaTeX distribution with `lualatex` (LuaLaTeX).
- LilyPond with both `lilypond` and `lilypond-book` on `PATH`.
- `bash` and Python 3.11+.
- Python package `pikepdf` 10+ (mandatory for PDF optimization).
- `qpdf` 12.2.0+ when the selected jobs include a multikey companion. An
  ordinary-only selection (such as `--variants lyric` for a songbook with that
  variant) does not need `qpdf`, even in a profile that enables multikey editions.
- Noto fonts (`Noto Sans`, `Noto Serif`, with needed weights).

Additional tools depend on the outputs you want:

| Output | Tools | Disable with |
|---|---|---|
| A5-on-A4 printouts | `context` or `contextjit` | `--no-printouts` / `create-printouts = false` |
| MP3 audio from MIDI | `ffmpeg`, `fluidsynth`, and a General MIDI soundfont | `--no-audio` / `audiofiles = false` |
| Cover PNGs | `pdftoppm`; ImageMagick `magick` for modified covers | `--no-coverimage` / `coverimage = false` |

These outputs are enabled by default, but depend on suitable input and available
tools. Disabling them does not remove the core LaTeX/LilyPond requirements.
Your TeX installation must also provide the LaTeX packages used by ULSBS.

Direct LuaLaTeX invocation bypasses the compiler's orchestration and is not
intended for normal use. The [manual-build notes](WRITING_SONGBOOKS.md#manual-lualatex-builds)
are an advanced troubleshooting reference, not an alternative everyday setup.

### Platform-specific setup examples

After installing your platform's prerequisites, follow the
[quick start](#quick-start) to create and compile a project.

#### Ubuntu or Debian with Docker

```sh
sudo apt update
sudo apt install docker.io git python3
sudo usermod -aG docker "$USER"
newgrp docker
```

If you prefer Podman, install `podman` instead of `docker.io` and omit the
Docker group commands.

#### macOS with Docker Desktop

1. Install [Docker Desktop](https://docs.docker.com/desktop/setup/install/mac-install/).
2. Install [Python 3.11+](https://www.python.org/downloads/macos/).
3. If Git is missing, install Xcode Command Line Tools with `xcode-select --install`.
4. Start Docker Desktop before compiling.

#### Windows with WSL2 and Docker Desktop

1. In PowerShell, run `wsl --install -d Ubuntu`.
2. Install Docker Desktop and enable
   [WSL integration for Ubuntu](https://docs.docker.com/desktop/setup/install/windows-install/).
3. In the Ubuntu shell, run `sudo apt update` and `sudo apt install git python3`.
4. Follow the quick start inside Ubuntu. Keep the project in the Linux home
   directory rather than `/mnt/c` for better filesystem performance.

If `docker` is unavailable inside WSL, start Docker Desktop and verify its WSL
integration settings.

#### Ubuntu 26.04 host build (`--no-container`)

Ubuntu 26.04 is a reference host setup. Install the toolchain:

```sh
sudo apt update
sudo apt install bash git python3 python3-pikepdf qpdf context context-modules ffmpeg fluidsynth fluid-soundfont-gm fonts-noto-core fonts-noto-extra fonts-noto-mono imagemagick lilypond poppler-utils texlive texlive-font-utils texlive-lang-arabic texlive-lang-english texlive-lang-european texlive-lang-portuguese texlive-lang-spanish texlive-latex-base texlive-latex-extra texlive-luatex texlive-music texlive-plain-generic
sudo mtxrun --generate
```

Then follow the quick start, adding `--no-container` to compilation commands.
Check qpdf's version against the multikey requirement above if enabling multikey
editions; the distribution's default package may be older. Modified cover images
require the `magick` executable, which older ImageMagick packages may not supply.

## Configuration

This is **compiler configuration**: which books and outputs to build and how to
run the toolchain. Fonts, spacing and other LaTeX book settings belong in the
[writing guide's layout and style reference](WRITING_SONGBOOKS.md#layout-and-style-reference).

ULSBS reads `ulsbs-config.toml` in your songbook project root. Start with the
minimal configuration, then add settings as needed. The
[annotated example](ulsbs-config-example.toml) lists all public settings, profile
inheritance, array merging, and deployment options.

Dashed and snake_case setting names are equivalent. File patterns in the config
are resolved relative to its directory. Precedence, from lowest to highest, is:
built-ins, flat configuration, selected profile, environment variables, CLI flags.
Unknown settings and wrong TOML types are errors in any profile, even if it is
not selected. Write `deploy = false` without quotes. `no-deploy = true` means the
same thing; `no-deploy = false` leaves the setting unchanged. Conflicting forms
in one table are errors; a child profile may still override an inherited value.

For example, keep normal outputs for releases and use a smaller development profile:

```toml
songbooks = ["my-songbook_A5.tex"]

[profiles.dev]
deploy = false
variants = ["default"]
create-printouts = false
coverimage = false
audiofiles = false
multikey-books = false
```

Select it with `./ulsbs/ulsbs-compile --profile dev`. Profiles inherit root
settings unless they override them; `inherit-from` selects another parent
profile. Arrays replace their parent's value unless listed in `merge-keys`.

Common settings include `deploy`, `deploy-dir`, `create-printouts`, `coverimage`,
`synctex`, `json`, `midifiles`, `audiofiles`, `variants`, and `multikey-books`.
The `common-deploy-icons`, `common-deploy-social-images`, `common-deploy-metadata`,
and `common-deploy-other` lists add project files to deployment.

Useful environment variables:

| Variable | Purpose |
|---|---|
| `ULSBS_ENGINE` | Explicit path to an engine checkout for the wrapper |
| `ULSBS_CONTAINER_ENGINE` | `auto`, `docker`, or `podman` |
| `ULSBS_MAX_PARALLEL` | Upper bound for parallel jobs; unset or `0` means automatic |
| `ULSBS_MAX_CONTAINER_MEM_GB` | Compiler container memory limit in GiB; `0` means ULSBS does not request a limit |
| `ULSBS_USE_SYSTEM_TMP_FOR_TEMP` | `true` uses a private, per-project directory under system `/tmp` for intermediate files; unset or `false` uses project-local `temp/` |
| `NO_COLOR` | Any non-empty value disables colored output, without disabling the spinner |
| `ULSBS_NOSPINNER` | Any non-empty value disables the animated status spinner |

The spinner is automatically disabled when stdout is redirected or `TERM=dumb`,
including when compiling inside a container.

Automatic parallelism uses available memory and CPUs, accounting for the
configured container cap and Linux limits visible to the compiler. Explicit
worker counts are not reduced to fit resources; the compiler warns if they may
exceed them. If raising parallelism, also provide enough container memory.
Roughly 1-2 GiB per job is a starting point, not a guarantee. A memory-backed
`/tmp` can improve I/O performance but can increase memory pressure. With system temp enabled,
continue to use your project's `temp/` to find intermediate files.

## Writing songbooks

The [Writing Songbooks guide](WRITING_SONGBOOKS.md) covers basic songs and verses,
chords, measure bars, repeats, keys and transposition, melody hints, full LilyPond
scores, metadata, chapters, indices, selections, and layout customization.

The main document must use `ulsbs-songbook` or a derived class. You do not need
to develop a custom class to make your own book; start with the standard class
and the guide's documented settings.

## Utilities

The source checkout provides wrappers under `ulsbs/`; a pip installation makes
the same tools available by name. Each tool accepts `--help`.

### `ulsbs-bookmeta`

Extract songbook metadata as JSON, plain text, or Markdown, or check stable song
IDs. From the songbook project root:

```sh
./ulsbs/ulsbs-bookmeta --json my-songbook_A5.tex > songbook.json
./ulsbs/ulsbs-bookmeta --check-song-ids my-songbook_A5.tex
```

`--create-song-ids` interactively creates or fixes IDs in source files; review
the source diff afterwards. Normal compilation does not assign IDs for you.

### `ulsbs-midi2audio`

Convert MIDI files to audio using `ffmpeg` and `fluidsynth`. This is also used
by the compiler's audio export.

### `ulsbs-ly2tex`

Convert ULSBS-style LilyPond lyric output into songbook text. See the
[lyric-conversion notes](WRITING_SONGBOOKS.md#converting-lilypond-lyrics).

### `ulsbs-migrate-syntax-v1`

For existing projects with legacy melody/beat syntax, convert annotations to
melody blocks and brace-based chord alternatives. This command retains its v1
destination syntax; it does not upgrade everything to the current API. For
pre-v1 sources, review and apply v1 first, then [v2](#ulsbs-migrate-syntax-v2).
New projects do not need the migration tools.

```sh
./ulsbs/ulsbs-migrate-syntax-v1 --check content/
./ulsbs/ulsbs-migrate-syntax-v1 --diff content/songs_main.tex
./ulsbs/ulsbs-migrate-syntax-v1 --write content/
```

Review diagnostics and the diff before `--write`; some legacy forms need manual
decisions. In particular, use `--normalize-low` only after reviewing affected
melody placements. See the [v1 conversion boundaries](ARCHITECTURE.md#v1-melody-syntax)
for supported forms and preservation rules.

### `ulsbs-migrate-syntax-v2`

Upgrade configuration, book-assembly, font and metadata-accessor names to the
current `ulCamelCase` API, along with supported variant/visibility conversions.
Short lowercase song-content commands remain short. Old runtime aliases are not
provided, and removed settings or ambiguous uses may require manual changes.
See the [v2 conversion boundaries](ARCHITECTURE.md#v2-naming-and-semantics) for the
detailed conversion and removal inventory; the [writing guide](WRITING_SONGBOOKS.md)
documents the resulting API, including [current verse spacing](WRITING_SONGBOOKS.md#optional-spacing-and-bar-styling).

```sh
./ulsbs/ulsbs-migrate-syntax-v2 --check content/ include/ my-songbook_A5.tex
./ulsbs/ulsbs-migrate-syntax-v2 --diff content/ include/ my-songbook_A5.tex
./ulsbs/ulsbs-migrate-syntax-v2 --write content/ include/ my-songbook_A5.tex
```

For both tools, `--check` never writes; `--diff` previews safe conversions and
`--write` applies them. Pending changes make `--check` exit nonzero; review
diagnostics and I/O errors also produce nonzero exits. Files with diagnostics are
not rewritten, but safe files in the same batch may still be updated: migration
is not an all-or-nothing project transaction. V2 also omits partial diffs for
files with diagnostics.

Include custom classes and shared sources in the review, not only songs. Review
diagnostics and diffs before writing, then inspect the changes and build the book
with `ulsbs-compile`. V2 does not replace v1's melody conversion; older projects
need the v1-then-v2 sequence. Removed scripture references are not automatically
converted into tags, and removed/custom behavior needs manual review rather than
blind search-and-replace.

Select compiler configs explicitly for diagnostics:

```sh
./ulsbs/ulsbs-migrate-syntax-v2 --check --config-file ulsbs-config.toml
```

`--config-file FILE` is repeatable and **diagnostic-only, including with
`--write`**: selected configs are never rewritten. Review legacy variant settings
and build scripts manually against [compiler configuration](#configuration) and
each book's [declared availability](WRITING_SONGBOOKS.md#variants-and-visibility).
Config files are not discovered automatically, nor are sources selected from them.

Convert a legacy tag-definition file explicitly, either alone or alongside
source migration. `--tags-file FILE` requires one of `--check`, `--diff`, or
`--write`:

```sh
./ulsbs/ulsbs-migrate-syntax-v2 --check --tags-file include/tags.can
./ulsbs/ulsbs-migrate-syntax-v2 --diff --tags-file include/tags.can
./ulsbs/ulsbs-migrate-syntax-v2 --write --tags-file include/tags.can content/ include/ my-songbook_A5.tex
```

The conversion removes legacy count lines and renames `tags.can` to `tags.txt`
(preserving the basename). It refuses destination collisions and symlinks.
Ordinary source migration does not discover or convert `.can` files; select them
explicitly and review the diff before writing. See the writing guide for the
[current tag format and file lookup rules](WRITING_SONGBOOKS.md#defining-your-own-tags).
Review explicit tag-index entries containing numbered references manually: the
runtime matches raw tag names, and migration does not strip numeric suffixes that
could be part of a legitimate tag name.

### `ulsbs-migrate-syntax-v3`

Remove the obsolete `+` verse modifier (for example, `\beginverse*+[2]`
becomes `\beginverse*[2]`) and move legacy selection keys into the song ID list.
For example, replace
`\ulIncludeOnlySongIds{morning-song,evening-song}` followed by
`\ulSelectionSongKey{morning-song}{D}` with
`\ulIncludeOnlySongIds{morning-song=D,evening-song}`. There is no runtime alias
for the old command.

The tool also moves `\id` headings into `\altchords[...]`, regardless of where
they appeared in the chord body. For example, `\id[2]{simplified (Am)}` becomes
`[color=2, label={simplified}, key={Am}]`. Only recognizable parenthesized
keys become `key=`; bare keys and other text stay in `label=` and are not
transposed. See [alternate chord sets](WRITING_SONGBOOKS.md#alternate-chord-sets)
for the new syntax and styling hook.

V3 also renames `\ulSpace` (including `\ulSpace*`) to `\lyrspace`, `\gtab` to
`\gchordbox`, `\gtabtrans` to `\ulRenderTransposedChordBox`, and the
`ulChordDiagramGrid` environment to `ulChordBoxGrid`. Arguments and behavior
are unchanged. Run the migrator on song files and on any classes or styles
that redefine the old rendering hook. The old names have no runtime aliases.

```sh
./ulsbs/ulsbs-migrate-syntax-v3 --check my-selection_A5.tex include/ content/
./ulsbs/ulsbs-migrate-syntax-v3 --diff my-selection_A5.tex include/ content/
./ulsbs/ulsbs-migrate-syntax-v3 --write my-selection_A5.tex include/ content/
```

For selection keys, the tool converts a single literal ID list near the start of a file and adjacent
standalone key commands. Review the diff before writing. If a key was shared
across lists or declared in a different file, move it manually into each list
where it used to apply. The tool does not expand TeX or follow imports and
leaves files that need manual review untouched. The v1 and v2 tools still
handle their original upgrades; v3 does not replace them.

## Editor support

**VS Code with the [ULSBS TeX Tools extension](editor-support/vscode-extension/ulsbs-tex-tools/README.md)
is the recommended editor.** It adds snippets, folding, navigation, structural
outlines, syntax help, and build commands.

The [experimental TeXstudio integration](editor-support/texstudio/README.md)
provides completion and Build & View with the embedded PDF viewer in a dedicated
profile. The [compiler's SyncTeX sidecars](#output-locations) also work with
other compatible editors and viewers.

## Troubleshooting

- **No books selected:** set `songbooks` in the project config or supply a main
  `.tex` file on the command line. Compile from the project root.
- **Container engine unavailable:** start Docker Desktop or verify that your
  user can run Docker/Podman. Use `--container-engine podman` to select Podman.
- **Too much memory use:** try `--max-parallel N` with a smaller worker count or
  use `--sequential` for one worker. If the container reached its limit and the
  host has spare RAM, raise `ULSBS_MAX_CONTAINER_MEM_GB`. Prefer the
  [container build](#recommended-container-build) for better out-of-memory
  diagnostics; native builds may report only the failed tool. If you opted into
  RAM-backed system temp, set `ULSBS_USE_SYSTEM_TMP_FOR_TEMP=false` to use the
  project's temp directory instead.
- **Need more error detail:** use `--verbose`, `--max-log-lines 100`, and
  `--keep-temp` to retain intermediate files and the numbered logs.
- **Missing optional outputs:** check their feature flags, required tools, and
  source content. Lyrics and chords alone do not produce MIDI or MP3 audio.
- **Multikey song does not switch:** check its stable ID and key, viewer layer
  support, and whether full-score transposition was separately enabled.

## Contact

For help getting started, questions about writing or compiling songbooks, or
feedback on ULSBS, you are welcome to contact **Lari Natri** by email. You can
find the address in the copyright header at the top of e.g.
[`ulsbs.sty`](src/ulsbs/assets/tex/ulsbs.sty).
You do not need to open a GitHub issue to ask for help; email is welcome too.

## Developer documentation

[Architecture](ARCHITECTURE.md) covers engine development and PDF/viewer
integration. [MAINTAINERS.md](MAINTAINERS.md) documents release procedures.
Neither is required to write or compile a songbook; public syntax and supported
customization are in [Writing Songbooks](WRITING_SONGBOOKS.md).

## Acknowledgements

ULSBS owes a substantial debt to the
[`songs` LaTeX package](https://songs.sourceforge.net/) and its author,
**Kevin W. Hamlen**. We used it for years, first building compiler and publication
infrastructure around its song-layout and indexing facilities, then incrementally
patching and extending it for our songbooks and new features. That work eventually
led to a ULSBS renderer and in-process index generator that replaced the upstream
runtime. For supported authoring syntax, see [Writing Songbooks](WRITING_SONGBOOKS.md).

The original `songs` package is copyright (C) 2018 Kevin W. Hamlen and is licensed
under **GNU GPL version 2 or later**, as stated in its
[upstream README](https://mirrors.ctan.org/macros/latex/contrib/songs/README),
`songs.dtx` implementation source and `songidx.lua`. We consider ULSBS a derivative
work of `songs` and distribute it under **GNU GPL version 3 or later**, using the
upstream grant's later-version option. See [LICENSE](LICENSE) for the full terms.
Removing the upstream runtime does not erase its authorship or our debt to it;
retain applicable copyright and license notices when redistributing derived code.

## License

GNU General Public License version 3 or later (GPL 3.0+).

Documents generated using ULSBS are not considered derivative works of the
ULSBS code. You remain responsible for the rights to the songs, images, and
other content you publish.
