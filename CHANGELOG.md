# Changelog

## Unreleased

- Use one continuation hyphen for paired `\lyrspace*` markers around a measure
  bar or a lyric-free annotation, while retaining the requested spacing.
- Let unstarred `\lyrspace` supply the width under a lyric-free annotation
  instead of adding the annotation's width on top of the requested space.

## v0.5.0 - 2026-12-29

> [!IMPORTANT]
> **Migrate affected TeX sources before rebuilding.** Follow the
> [v3 migration guide](README.md#ulsbs-migrate-syntax-v3) to preview changes with
> `--diff`, resolve any reported issues, and apply supported changes with `--write`.
> Include shared TeX files and custom classes or styles in the input paths; the
> migrator does not follow TeX imports. If you skipped earlier upgrades, apply
> any needed [v1](README.md#ulsbs-migrate-syntax-v1) and
> [v2](README.md#ulsbs-migrate-syntax-v2) migrations in order before v3.

### Source migration (v3)

- Rename `\ulSpace` (and its starred form) to `\lyrspace`, `\gtab` to
  `\gchordbox`, `\gtabtrans` to `\ulRenderTransposedChordBox`, and
  `ulChordDiagramGrid` to `ulChordBoxGrid`. The arguments and rendering are
  unchanged. There are no runtime aliases for the old names.
- Replace `\id` in standalone alternate chord sets with `label=`, `key=`, and
  `color=` options on `\altchords`. Use a palette number (1 to 6) or any defined
  `xcolor` name. Only explicit keys transpose with the set. Labels stay literal
  and print in regular weight. Keys are bold without parentheses by default;
  redefine `\ulFormatAltChordKey` to restyle them.
- Replace `\ulSelectionSongKey{song-id}{D}` with an inline target key in the ID
  list, as in `\ulIncludeOnlySongIds{song-id=D}`. The ordinary PDF and MULTIKEY
  starting layer use the same target.
- Remove the `+` modifier from verse openers. Melody hints already get automatic
  spacing; numbering and indentation are unchanged.

### Other changes

- Use `\altchords[...]{}` to set up a heading or color without printing anything.
  The first visible alternate chord line in the same song uses the setup.
- Use `\ulMultikeyAltChordsOriginalOnly{true}` to hide standalone alternate
  chord sets in MULTIKEY transposed layers without changing layout or ordinary PDFs.
- Size measure bars in `\altchords` to the alternate chord font, keeping a
  visible stroke below meter labels without changing ordinary verse bars.
- Keep chords and melody hints in `\[...]` independent of surrounding lyric
  formatting, including `\emph` and `\echo`.
- Support modal song keys and optional uncertainty markers such as `~Am`.
  Whitespace after the key starts a PDF badge annotation, as in `Em (2 oct)`.
  Ordinary transposition, selection overrides, and MULTIKEY editions preserve
  spelled intervals and authored key designations. Generated score alternatives
  respell double accidentals at the same pitch without changing authored scores.
- Export optional structured `key_info` in ordinary and MULTIKEY JSON, and
  exact tonic spellings for each published MULTIKEY offset. Existing key
  options, labels, and layer identifiers are retained.
- Keep MULTIKEY chord names at full size by default. To restore the previous
  shrinking behavior, set `multikey-min-chordname-scale = 0.85`.
- Use `\ulMusicLayoutDiagnostics{true}` to explain annotation lifts and increased
  spacing between lyric lines without changing layout.
  Explanations appear in the TeX log and in the compiler's retained diagnostics JSON.
  Force them on or off for a build with `--music-layout-diagnostics` or
  `--no-music-layout-diagnostics`, or set `music-layout-diagnostics` in a TOML profile.
- Retained compiler warnings identify the song where ULSBS knows it and report
  original TeX file and line numbers when an existing SyncTeX map verifies them.
  Unknown fields in warnings and advisories are omitted rather than written as `null`.
- Preview selected editions, possible outputs, and tool requirements with
  `ulsbs-compile --plan` or `--plan-json`. Use `--doctor` to check the selected
  toolchain without starting a compile or launching a container.
- Hide beat marks by default in the `lyric` variant without hiding measure bars.
  Use `\ulShowBeats{true}` in the preamble to opt back in.
- In VS Code, keep New Songbook creation inside the selected workspace folder
  and apply exclusion globs consistently to discovery and editing features.
  See the [extension changelog](editor-support/vscode-extension/ulsbs-tex-tools/CHANGELOG.md#v050---2026-12-29).
- Preserve sharps, flats, and modal key declarations from Dutch and English
  LilyPond input in `ulsbs-ly2tex`.
  Warn and omit unsupported keys, and escape literal song titles and composers
  so characters such as `&` and `%` survive TeX rendering.
- Keep later verses, translations and audio links in metadata exports when a
  song contains a commented `\endsong` or a longer command with that prefix.
- Replace sources atomically in syntax-v1 migration and interactive song-ID
  creation, preserving line endings and permissions. Refuse invalid UTF-8 and
  stale edits. V1 refuses symlinks; ID creation allows in-project links and
  reports ID issues in externally linked sources without editing them.
- Refuse to overwrite source files that change while syntax-v2 migration is running.
- Report FluidSynth and FFmpeg failures during MIDI rendering without replacing
  completed audio. Two-pass dry runs show both pipelines without rendering or
  parsing loudness measurements.
- Keep distinct common deployment assets whose names share a prefix, including
  when retrying a deployment.
- Reject unknown TOML options (including misspelled negations), wrong types such
  as `deploy = "false"`, and conflicting aliases in the same table before running
  any compiler or deploy actions. Use unquoted booleans such as `deploy = false`.
- Size automatic compiler parallelism against container memory and visible Linux
  cgroup limits, including CPU quotas. Keep explicit worker counts and warn when
  they may exceed resources.
- Require `qpdf` only when the build plan includes a MULTIKEY companion, and
  report a missing `lilypond` executable before starting jobs.
- Isolate opt-in system temp by project so other builds cannot clear its
  working files. The old shared temp directory is left untouched.
- Reject overlapping builds and deployments in the same project so ordinary
  PDFs, MULTIKEY packages, and metadata cannot be mixed across invocations.
- Report rejected editions as a failed deployment even when independent outputs
  publish, and keep the latest run inventory so `--deploy-last` can retry it.
- Run `--deploy-common` and `--deploy-last` even when the original build inputs
  are unavailable. Keep the host's document selection and CLI option values
  intact when delegating a build to the compiler container.
- Release temp space as each job succeeds, including in partial builds. Failed,
  blocked, and interrupted jobs keep their build files; `--keep-temp` keeps all
  jobs' files.
- Retained compiler diagnostic reports include the phase, tool, and source
  location where known, without changing warning or advisory counts.
- Release MULTIKEY range-packaging memory when each package finishes, and avoid
  scanning the master PDF's layer dependencies twice.
- Report confirmed compiler container out-of-memory events with guidance on
  raising the memory limit or reducing parallelism.
- Release PDF font-deduplication memory after each optimization instead of
  retaining it in the compiler until all books finish.
- Improve the fit of circled B-flat, B-sharp, G-flat and G-sharp without resizing
  them. Turn the default adjustment off with `\ulMelodyAccidentalFit{false}`.
- Lift annotation rows only when visible ink needs clearance from overlapping lyrics,
  and keep all annotations aligned on each lyric line. Raised melody hints that
  already clear tall lyrics no longer need `\ilsl`.

## v0.4.0 - 2026-11-26

- Remove the `ulsbs-migrate-melody-syntax` alias; `ulsbs-migrate-syntax-v1`
  still works unchanged.
- Add `\ulTranslationBaselineMultiplier` (default `1`) to adjust translation
  leading without changing font size, like the passage and explanation settings.
- Add `\ulVerseBaselineToTopGap` (default `3.5pt`) so descenders only push the
  following lyric line down when the edge-to-edge minimum requires it.
  `\ulVerseMinimumGap` now defaults to `1pt`; nominal lyric leading is unchanged.
- Increase `\ulRepeatBarMinimumGap` to `4pt` between separate, completed repeat bars.
- Add experimental TeXstudio completion and embedded Build & View support in a
  dedicated profile.
- Publish SyncTeX editor navigation data by default for ordinary PDFs in quick
  and regular builds, mapping preprocessed TeX lines back to the source where
  possible. Set `synctex = false` to opt out, or override config for one build
  with `--synctex` or `--no-synctex`.
- Organize the bundled VS Code extension and TeXstudio resources under `editor-support/`.
- Add optional `require-multikey-for-pdf-deploy` and `require-json-for-pdf-deploy`
  settings to skip incomplete songbook editions during deployment, including
  `--deploy-last`. Both default to off.
- Annotations on separate rows now share space within words by default. Opt
  out with `\ulLaneAwareAnnotationSpacing{false}`. Both modes use a configurable
  `\ulChordHyphenAllowance` (default `0.4em`, at least the hyphen width).
- Add breakable `\ulSpace` for selected word boundaries or explicit gaps
  between measure bars (`|\ulSpace[5]|`). An optional multiplier scales the
  space; use `\ulSpace*` for a centered continuation hyphen within a word.
  The default gap between consecutive measure bars is now `1.2em`; renew
  `\ulMeasureBarGap` to change it.
- Scale a MULTIKEY score's transposed systems uniformly on each page, so one
  system's tighter fit does not make it look smaller than its neighbors. The
  original score still determines where all keys split across pages.
- Fix seams in chapter corner marks and keep dashes evenly spaced when resized.
- Keep repeat bars solid across lyric wraps; continuation dashes still mark
  column and page breaks. Inline repeat strokes follow the measure-bar height
  on all lyric lines and extend above the upper dots where present.
- Add `\ulIncludeOnlySongIds` for selections that stay valid across renumbering.
  Both ID and number selectors keep the first source match for each entry and
  report a compiler warning if there are duplicates. Use `\ulSelectionNumbering`
  to opt into numbering in print order, and `\ulSelectionSongKey` to change the
  printed key of an ID-selected song. Ordinary compiler builds also re-engrave
  supported LilyPond scores for those songs, with a warning if the original
  score has to be retained.
- Keep song preludes with the first body content across automatic page/column
  breaks, including introductory notes and prose, without changing later breaks
  or blocking explicit forced breaks.
- Make `\brk`, `\hardbrk` and `\forcebrk` one-shot weak/optional, strong and forced
  requests: inside open song paragraphs they control line breaks; at song
  boundaries and outside songs they control column/page breaks. Stronger requests
  no longer change later `\brk` strength; persistent tuning uses explicit register
  assignments.
- Support all three break strengths in song-selection lists, retaining in-song
  breaks while ignoring between-song source requests during selection collection.
  Ordinary prose outside collection still honors the configured break strengths.
- Add `\sclearoddpage` for odd-page starts, including starred source-time use and
  selection directives. Both parity clears drain pending song/intersong output
  first, then finish a physical page only on a parity mismatch in two-sided
  books, consistently in one- and two-column layouts, including ordinary prose.

## v0.3.0 - 2026-11-18

> [!IMPORTANT]
> **Existing books require source and configuration migration.** Review the
> [v2 migration instructions](README.md#ulsbs-migrate-syntax-v2) before rebuilding,
> including custom classes, shared includes, tag definitions and compiler profiles.
> The migrator previews safe source changes; configuration changes require manual
> review. For sources predating the melody-block syntax, run v1 before v2.

### Variants and rendering

- Declare available variants in the main document with
  `variants={default,lyric,charango,bassclef}`. Omission now builds default only,
  without an implicit lyrics-only companion. Select declared variants with TOML
  `variants` or CLI `--variants`; explicit subsets do not add default. Quick mode
  builds only the ordinary default PDF and rejects conflicting selections.
- Variant presets apply before author preamble overrides. Visibility settings now
  distinguish preamble book permissions from grouped local requests:
  `\ulLocalShow` and short on/off commands cannot bypass a book-wide denial.
  `\ifulShow...` tests effective visibility, `\ulIfVariant` tests the selected
  variant, and `\ulIfMusical` tests whether chords, pitches or scores are enabled.
- Chords, melody pitches, beats, measures, scores and musical prose have separate
  visibility controls. Replay works without visible chords. Line spacing and bar
  heights follow visible notation; beat-only lines stay compact and hidden
  annotations leave no extra space. Ordinary verses handle melody hints without
  a spacing modifier. Existing books may paginate differently.
- Added scalar verse baseline/separation settings, minimum-gap and bar-height
  controls, and consistent melody-note sizing through `\ulMelodySize`.
  Translations, passages and explanations use their fonts' normal line spacing
  rather than lyric verse spacing.
- Default and instrument variants support optional multikey editions; lyrics-only
  does not. Bass-clef scores retain engraved chord names despite hidden inline
  chords. MIDI/audio exports remain ordinary-default-only unless explicitly
  enabled for other variants; score display does not control media generation.
- PDF titles now reflect the selected variant and final preamble metadata;
  explicit `\hypersetup` metadata takes precedence. Covers and badges keep
  variant-specific presentation even when visibility settings are customized.
- Improved narrow-layout typesetting: song titles wrap with configurable badge
  overlap (`\ulTitleBadgeOverlap`, default `false`), and `ulChordDiagramGrid`
  provides width-aware, nut-aligned diagrams. Fixed TOC, song-number and repeat-bar
  overfull warnings; oversized LilyPond systems shrink consistently across
  ordinary and multikey editions. Underfull boxes now have separate advisory
  counts, verbose details and retained JSON reports.

### Source and toolchain upgrade

- ULSBS no longer depends on the `songs` package or a separate indexer; song
  typesetting and title, author and tag indexing are built in.
- LuaLaTeX is now the only supported TeX engine. Configuration, book assembly,
  fonts and metadata accessors use `\ulCamelCase` names; song blocks use `ulSongs`.
  Boolean setters take explicit values, such as `\ulShowTags{false}`. Short
  song-content notation remains supported.
- Title, author and tag indices are generated automatically, with consistent
  Finnish-compatible sorting. Tag definitions use ordered UTF-8 `tags.txt` files;
  `\ulTagFile` selects a custom file. The compiler handles the required reruns.
- The v2 migrator now covers supported naming, variant declarations, local display
  settings and simple instrument-specific pagination. It also converts explicitly
  selected tag files. Ambiguous changes require review, and selected TOML configs
  are diagnostic-only, never rewritten. See the migration guide for removed
  metadata and chorus forms and their supported replacements.

### Other highlights

- MULTIKEY supplemental score engraving now uses spare parallel build capacity
  without increasing configured worker or memory limits. Retry order and parent-owned
  diagnostics are preserved; cancellation also stops active tool descendants.
- Compiler success messages now show per-edition compilation/packaging time and
  total compiler-run duration.
- Container builds now honor host spinner suppression, keeping redirected output
  free of spinner frames and forwarding `ULSBS_NOSPINNER` independently of color settings.
- Added `--plain-output` argument: disables colors and the status spinner on the host
  and in the container, overriding environment settings.
- Fixed duplicate transparency groups in imported PDF graphics. PDF optimization
  now requires `pikepdf` 10+ for host builds; rebuild older compiler images.
- Updated editor syntax help and snippets for the current public API, and
  reorganized the installation and author guides.
- Clarified GPL-3.0-or-later licensing and retained acknowledgement of Kevin W.
  Hamlen's `songs` package.

## v0.2.2 - 2026-10-24

- Compiler warnings now use structured, source-aware diagnostic counts, compact
  per-job summaries, clickable log paths, and retained `_DIAGNOSTICS.json` reports
  under `result/diagnostics/` with host paths. Successful jobs remain `SUCCESS`
  with a warning count; related output lines print atomically. Only the final
  LuaLaTeX invocation contributes warnings. Native TeX error file/line locations
  are retained in failed-job reports and linked in failure output without
  guessing original lines for generated TeX.
- Independent jobs continue after failures, while dependency-blocked multikey
  companions are distinguished from compilation failures. Automatic deployment
  requires a complete successful run; explicit `--deploy-last` deploys only
  finally successful jobs from the newest inventory, excluding partial artifacts.
- Added `\symdim` and `\symhalfdim` macros for diminished and half-diminished chords.
- Added optional MULTIKEY editions with independent per-song key selection, native or
  programmatic layer controls, configurable chord-name shrinking, optional strict
  song-ID validation, and page-aware JSON metadata. Enable with
  `multikey-books = true`; ordinary PDFs remain layer-free. Each edition provides
  a `_MULTIKEY_RANGES.json` entry point and layered page-range PDFs in `multikey/`,
  with `_MULTIKEY` appended after the ordinary filename stem, for example
  `Book_A5_MULTIKEY_RANGE_1-50.pdf`. Range sizing is configurable with
  `multikey-max-pages-per-range` (50) and `multikey-target-max-range-bytes`
  (33554432, 32 MiB). Book metadata uses `multikey_json_file`; PDFs contain no
  embedded JSON. See [Multikey PDF editions](README.md#multikey-pdf-editions).
- Added opt-in LilyPond score transposition for MULTIKEY editions, with validated persistent
  caching, original-score fallback, `--clear-score-cache`, and asset audit/rewrite tools.
- Added a `+` modifier for `\beginverse`, enabling the larger melody-note line spacing
  previously selected by a separate verse command. It composes with the
  existing unnumbered `*` modifier and `[n]` indentation as
  `\beginverse*+[n]`.
- Songbook PDFs, including multikey editions, now use automatic, lossless font
  sharing to reduce file size while preserving appearance and all embedded glyphs.
  Host builds require `pikepdf` 8+; rebuild existing compiler images after upgrading. See
  [requirements](README.md#requirements).
- Source and multikey transposition follow `key=`, preserving scale degrees and
  chromatic alterations; non-original key badges use a red transpose indicator.
- Builds normally use three LuaLaTeX passes, with bounded extra passes only when
  references or MULTIKEY resources need to settle. MULTIKEY draft compilation
  avoids unused alternate visuals while preserving full twelve-key PDF output.
  Detailed job settings require `--verbose`; optional editions avoid unnecessary
  MIDI generation while preserving audio dependencies and explicit export settings.
- `ulsbs-migrate-syntax-v1` now converts legacy melody-spaced verse delimiters
  to `\beginverse+...\endverse` while preserving numbering and indentation.
- Song metadata extraction and the VS Code extension now recognize every
  supported `\beginverse` modifier combination through the single canonical
  verse construct.
- Removed the separate melody-spaced verse commands. Use `\beginverse+` and
  `\endverse` instead, and run `ulsbs-migrate-syntax-v1` on existing sources.

## v0.2.1 - 2026-09-26

- Added `#` and `&` accidental shorthand in alternate chords and musical key
  metadata, while retaining `\shrp` and `\flt`.
- Added a default-off `\iftransposealtchords` control for transposing `\altchords`,
  including nested `\id` and `\ac` content and `\notrans` exclusions.
  Transposable alternate chords must use `#` and `&` for accidentals rather
  than `\shrp` and `\flt`.
- Renamed the expanded migration tool and its module to
  `ulsbs-migrate-syntax-v1`; `ulsbs-migrate-melody-syntax` remains available as
  a compatibility alias.
- `ulsbs-migrate-syntax-v1` now also migrates explicit accidental macros to the
  shorthand within the newly supported contexts.

## v0.2.0 - 2026-09-23

> [!IMPORTANT]
> This release completely replaces the melody-note and beat-mark authoring
> system. Existing song sources must be migrated; the removed `\mn*`, `\ma*`,
> `\bm*`, and `\ac<n>{Chord}` syntaxes are not backward compatible. Review
> changes in version control and run:
>
> ```sh
> ulsbs-migrate-melody-syntax --diff PATH
> ulsbs-migrate-melody-syntax --write PATH
> ```

- Added melody-block syntax and renderer with sequences, two voices, beats, gaps,
  offsets, zero-advance blocks, scoped positioning/styles, replay, and
  visibility controls.
- Added `ulsbs-migrate-melody-syntax` for checked, file-atomic source migration.
- Removed legacy `\mn*`, `\ma*`, `\bm*`, and `\usealtmnstyle...` authoring macros.
- Replaced legacy `\ac<n>{Chord}` syntax with `\ac{n}{Chord}`.
