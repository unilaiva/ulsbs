// SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
// SPDX-License-Identifier: GPL-3.0-or-later

/**
 * Completion/suggestion provider for ULSBS environments.
 * @module
 */

const { getDocumentSelector, shouldProcessDocument } = require("./filetypes");
const { stripComment } = require("./parser");
const { tokenizeSongLine } = require("./songsyntax");
const staticSnippets = require("../snippets/latex.json");

/**
 * Compute a lightweight context for completion filtering.
 *
 * Notes:
 * - This is intentionally line-based and local to the current document.
 * - It cannot reliably know whether this file is included from another file
 *   (so e.g. songs-environment nesting across file boundaries is best-effort).
 *
 * @param {import('vscode').TextDocument} document
 * @param {import('vscode').Position} position
 */
/**
 * Check whether a line prefix is currently inside a chord bracket ("\\[ ... ]").
 * @param {string} codePrefix Comment-stripped text from start of line to cursor.
 */
function isInsideChordBracket(codePrefix) {
  let open = false;

  for (let i = 0; i < codePrefix.length; i++) {
    // chord open token: \[
    if (codePrefix[i] === "\\" && codePrefix[i + 1] === "[") {
      open = true;
      i += 1;
      continue;
    }

    if (codePrefix[i] === "]") {
      // best-effort: ignore escaped \]
      const prev = codePrefix[i - 1];
      if (prev === "\\") {
        continue;
      }
      open = false;
    }
  }

  return open;
}

function computeCompletionContext(document, position) {
  let songDepth = 0;
  let songsEnvDepth = 0;
  let lilypondDepth = 0;
  let lilywrapDepth = 0;
  let verseDepth = 0;
  let repDepth = 0;

  let translationDepth = 0;
  let explanationDepth = 0;
  let passageDepth = 0;
  let feelerDepth = 0;
  let intersongDepth = 0;
  let documentStarted = false;

  for (let line = 0; line <= position.line; line++) {
    let text = document.lineAt(line).text;
    if (line === position.line) {
      text = text.slice(0, position.character);
    }

    // Only begin/end commands can change the document context tracked below.
    if (!/\\(?:begin|end)/.test(text)) continue;

    const code = stripComment(text);
    if (/\\begin\{document\}/.test(code)) documentStarted = true;
    const tokens = tokenizeSongLine(code, line);

    for (const token of tokens) {
      if (token.type === "beginsong") {
        songDepth += 1;
      } else if (token.type === "endsong") {
        songDepth = Math.max(0, songDepth - 1);
      }

      if (token.type === "beginsongsenv") {
        songsEnvDepth += 1;
      } else if (token.type === "endsongsenv") {
        songsEnvDepth = Math.max(0, songsEnvDepth - 1);
      }

      if (token.type === "beginlilypond") {
        lilypondDepth += 1;
      } else if (token.type === "endlilypond") {
        lilypondDepth = Math.max(0, lilypondDepth - 1);
      }

      if (token.type === "beginlilywrap") {
        lilywrapDepth += 1;
      } else if (token.type === "endlilywrap") {
        lilywrapDepth = Math.max(0, lilywrapDepth - 1);
      }

      if (token.type === "beginverse") {
        verseDepth += 1;
      } else if (token.type === "endverse") {
        verseDepth = Math.max(0, verseDepth - 1);
      }

      if (token.type === "beginrep") {
        repDepth += 1;
      } else if (token.type === "endrep") {
        repDepth = Math.max(0, repDepth - 1);
      }

      if (token.type === "begintranslation") {
        translationDepth += 1;
      } else if (token.type === "endtranslation") {
        translationDepth = Math.max(0, translationDepth - 1);
      }

      if (token.type === "beginexplanation") {
        explanationDepth += 1;
      } else if (token.type === "endexplanation") {
        explanationDepth = Math.max(0, explanationDepth - 1);
      }

      if (token.type === "beginpassage") {
        passageDepth += 1;
      } else if (token.type === "endpassage") {
        passageDepth = Math.max(0, passageDepth - 1);
      }

      if (token.type === "beginfeeler") {
        feelerDepth += 1;
      } else if (token.type === "endfeeler") {
        feelerDepth = Math.max(0, feelerDepth - 1);
      }

      if (token.type === "beginintersong") {
        intersongDepth += 1;
      } else if (token.type === "endintersong") {
        intersongDepth = Math.max(0, intersongDepth - 1);
      }
    }
  }

  // Chord context is line-local (\[ ... ] does not normally span lines).
  const linePrefix = document
    .lineAt(position.line)
    .text.slice(0, position.character);
  // A verbatim example can contain both a literal chord opener and a percent delimiter.
  const chordCodePrefix = stripComment(linePrefix.replace(/\\\\|\\verb\*?([^A-Za-z\s]).*?\1/g,
    (token) => token.startsWith("\\verb") ? " " : token));
  const inChordLine = isInsideChordBracket(chordCodePrefix);

  return {
    inSong: songDepth > 0,
    inSongsEnv: songsEnvDepth > 0,
    inLilypond: lilypondDepth > 0,
    inLilywrap: lilywrapDepth > 0,

    inVerse: verseDepth > 0,
    inRep: repDepth > 0,
    inTranslation: translationDepth > 0,
    inExplanation: explanationDepth > 0,
    inPassage: passageDepth > 0,
    inFeeler: feelerDepth > 0,
    inIntersong: intersongDepth > 0,
    documentStarted,

    inChordLine
  };
}

/**
 * Determine whether we are completing an environment name inside \begin{... or \end{...
 * @param {string} linePrefix text from start of line to cursor
 */
function getEnvCompletionContext(linePrefix) {
  const beginMatch = linePrefix.match(/\\begin\{([A-Za-z]*)$/);
  if (beginMatch) {
    return {
      kind: "begin",
      typed: beginMatch[1] || "",
      replaceStart: linePrefix.length - (beginMatch[1] || "").length
    };
  }

  const endMatch = linePrefix.match(/\\end\{([A-Za-z]*)$/);
  if (endMatch) {
    return {
      kind: "end",
      typed: endMatch[1] || "",
      replaceStart: linePrefix.length - (endMatch[1] || "").length
    };
  }

  return null;
}

/**
 * Determine whether we are completing a control sequence name after a backslash.
 * @param {string} linePrefix
 */
function getMacroCompletionContext(linePrefix) {
  const match = linePrefix.match(/\\([A-Za-z0-9]*)$/);
  if (!match) {
    return null;
  }

  return {
    typed: match[1] || "",
    replaceStart: linePrefix.length - (match[1] || "").length
  };
}

/**
 * Determine whether the cursor is inside an unfinished melody block in a
 * chord definition, and return the current token replacement range.
 * @param {string} linePrefix
 */
function getMelodyBlockCompletionContext(linePrefix) {
  const chordStart = linePrefix.lastIndexOf("\\[");
  if (chordStart === -1) {
    return null;
  }

  const chordContent = linePrefix.slice(chordStart + 2);
  const melodyStart = chordContent.startsWith("^<") ? 1 : chordContent.startsWith("<") ? 0 : -1;
  if (melodyStart === -1 || chordContent.indexOf(">", melodyStart) !== -1) {
    return null;
  }

  const content = chordContent.slice(melodyStart + 1);
  const tokenMatch = /[_*/]$/.test(content) ? null : content.match(/[A-G](?:[#&])?$/);
  const typed = tokenMatch ? tokenMatch[0] : "";

  return {
    typed,
    replaceStart: linePrefix.length - typed.length,
    canAddZeroAdvance: content.length === 0,
    hasSecondary: content.includes(";"),
    hasOffset: content.includes("@"),
    inOffset: /@[^@]*$/.test(content)
  };
}

/**
 * @param {import('vscode')} vscode
 * @param {string} title
 * @param {string} body
 * @param {string} code
 */
const KEY_MODE_SUFFIXES = Object.entries({
  m: "Minor", ion: "Ionian", dor: "Dorian", phr: "Phrygian", lyd: "Lydian",
  mix: "Mixolydian", ael: "Aeolian", loc: "Locrian"
});

/** Find the tonic and partial suffix in a same-line song key or selection target. */
function getKeyCompletionContext(linePrefix) {
  const command = /^\s*\\(beginsong|ulIncludeOnlySongIds)\s*\{/.exec(linePrefix);
  if (!command || stripComment(linePrefix) !== linePrefix) return null;

  const selection = command[1] === "ulIncludeOnlySongIds";
  let end = command[0].length;
  if (!selection) {
    // Skip the braced song title before looking for the metadata list.
    let depth = 1;
    for (; end < linePrefix.length && depth; end++) {
      if (linePrefix[end] === "\\") end++;
      else if (linePrefix[end] === "{") depth++;
      else if (linePrefix[end] === "}") depth--;
    }
    if (depth) return null;
  }

  let value = linePrefix.slice(end).trimStart();
  if (!selection) {
    if (!value.startsWith("[")) return null;
    value = value.slice(1);
  }
  // Locate the current entry without treating delimiters inside groups as separators.
  const closing = selection ? "}" : "]";
  let start = 0;
  let depth = 0;
  for (let i = 0; i < value.length; i++) {
    if (value[i] === "\\") i++;
    else if (!depth && value[i] === closing) return null;
    else if (value[i] === "{") depth++;
    else if (value[i] === "}") depth--;
    else if (!depth && value[i] === ",") start = i + 1;
  }
  const option = (selection ? /^\s*[a-z0-9-]+\s*=\s*(\{\s*)?/ : /^\s*key\s*=\s*(\{\s*)?/)
    .exec(value.slice(start));
  if (!option) return null;
  value = value.slice(start + option[0].length);

  const key = /^((?:\\?~)?[A-G](?:[#&]|\\(?:shrp|flt)(?:\{\}|\s+)?)?)([a-z]*)$/.exec(value);
  return key ? { tonic: key[1], typed: key[2], selection } : null;
}

function makeCompletionDoc(vscode, title, body, code) {
  const md = new vscode.MarkdownString();
  md.appendMarkdown(`**${title}**\n\n`);
  md.appendMarkdown(`${body}\n\n`);
  md.appendCodeblock(code, "tex");
  md.isTrusted = false;
  return md;
}

/**
 * Register completion provider.
 * @param {import('vscode')} vscode
 * @param {import('vscode').ExtensionContext} context
 */
function registerCompletionProvider(vscode, context) {
  const provider = vscode.languages.registerCompletionItemProvider(
    getDocumentSelector(),
    {
      provideCompletionItems(document, position) {
        try {
          if (!shouldProcessDocument(vscode, document)) {
            return undefined;
          }

          const lineText = document.lineAt(position.line).text;
          const linePrefix = lineText.slice(0, position.character);

          const completionCtx = computeCompletionContext(document, position);

          const keyCtx = getKeyCompletionContext(linePrefix);
          if (keyCtx) {
            const start = new vscode.Position(position.line, position.character - keyCtx.typed.length);
            const tail = /^[a-z]*/.exec(lineText.slice(position.character))[0];
            const end = new vscode.Position(position.line, position.character + tail.length);
            return KEY_MODE_SUFFIXES.filter(([suffix]) => suffix.startsWith(keyCtx.typed)).map(([suffix, mode]) => {
              const item = new vscode.CompletionItem(suffix, vscode.CompletionItemKind.Value);
              item.range = new vscode.Range(start, end);
              // Delimit an accidental control word before inserting a letter suffix.
              item.insertText = /\\(?:shrp|flt)$/.test(keyCtx.tonic) ? `{}${suffix}` : suffix;
              item.detail = `${mode} key (ULSBS)`;
              const key = keyCtx.tonic + item.insertText;
              item.documentation = makeCompletionDoc(vscode, item.detail,
                keyCtx.selection ? "An explicit target mode must match the song's mode. A bare target inherits it."
                  : "Declare a spelling context without changing authored chords or notes.",
                keyCtx.selection ? `\\ulIncludeOnlySongIds{song-id=${key}}` : `key={${key}}`);
              return item;
            });
          }

          // Chordline-specific completions (inside \[ ... ])
          if (completionCtx.inChordLine) {
            const melodyCtx = getMelodyBlockCompletionContext(linePrefix);
            if (!melodyCtx) {
              return undefined;
            }

            const startPos = new vscode.Position(position.line, melodyCtx.replaceStart);
            const replaceRange = new vscode.Range(startPos, position);
            const items = [];
            const addItem = (label, detail, doc, insertText = label, code = insertText) => {
              if (!label.toLowerCase().startsWith(melodyCtx.typed.toLowerCase())) return;
              const item = new vscode.CompletionItem(label, vscode.CompletionItemKind.Value);
              item.detail = detail;
              item.sortText = `ulsbs_melody_${label}`;
              item.range = replaceRange;
              item.insertText = insertText;
              item.documentation = makeCompletionDoc(vscode, detail, doc, `<${code}>`);
              items.push(item);
            };

            if (!melodyCtx.inOffset) {
              if (melodyCtx.canAddZeroAdvance) {
                addItem("!", "Zero-advance melody block (ULSBS)", "Render melody layers without width or minimum whitespace. A chord after the block keeps its natural width.");
              }
              for (const pitch of ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B", "D&", "E&", "G&", "A&", "B&"]) {
                addItem(pitch, "Melody pitch (ULSBS)", "A pitch in the current primary or secondary melody sequence.");
              }
              addItem("_", "Melody gap (ULSBS)", "An empty melody slot that advances the sequence.");
              addItem("/", "Unpitched melody marker (ULSBS)", "A circled unpitched marker that advances the melody sequence by one slot.");
              addItem("*", "Beat mark (ULSBS)", "A beat mark at the current sequence position; it does not advance a slot.");
              if (!melodyCtx.hasSecondary) {
                addItem(";", "Secondary melody separator (ULSBS)", "Begin the optional secondary melody sequence.");
              }
              if (!melodyCtx.hasOffset) {
                addItem("@", "Melody block offset (ULSBS)", "Adjust the complete melody block horizontally.", new vscode.SnippetString("@ ${1:.3em}"), "@ .3em");
              }
            }

            return items.length ? items : undefined;
          }

          // (1) \begin{...} / \end{...} environment name completion
          const envCtx = getEnvCompletionContext(linePrefix);
          if (envCtx) {
            /**
             * @type {{
             *   name: string,
             *   beginArgs?: string,
             *   allowBegin: (ctx: any) => boolean,
             *   allowEnd: (ctx: any) => boolean
             * }[]}
             */
            const envs = [
              {
                name: "explanation",
                title: "Explanation environment (ULSBS)",
                doc: "Explanation environment (optional language code).",
                beginArgs: "[$1]",
                allowBegin: () => true,
                allowEnd: (ctx) => ctx.inExplanation
              },
              {
                name: "passage",
                title: "Passage environment (ULSBS)",
                doc: "Passage environment with an optional language code and a required title argument (which may be empty).",
                beginArgs: "[$1]{${2:Title}}",
                allowBegin: () => true,
                allowEnd: (ctx) => ctx.inPassage
              },
              {
                name: "feeler",
                title: "Feeler environment (ULSBS)",
                doc: "Feeler environment.",
                allowBegin: () => true,
                allowEnd: (ctx) => ctx.inFeeler
              },
              {
                name: "intersong",
                title: "Intersong environment (ULSBS)",
                doc: "Intersong blocks must be between songs (not inside a song) within ulSongs environment.",
                // Begin only between songs, and do not nest intersong blocks.
                allowBegin: (ctx) => !ctx.inSong && !ctx.inIntersong,
                allowEnd: (ctx) => ctx.inIntersong
              },
              {
                name: "ulSongs",
                title: "Songs environment (ULSBS)",
                doc: "Song collection with a required comma-separated index list (empty to collect no indices; best-effort local-file detection).",
                beginArgs: "{${1:titleidx,authidx,tagidx}}",
                // Best-effort, local-file only.
                allowBegin: (ctx) => !ctx.inSong && !ctx.inSongsEnv,
                allowEnd: (ctx) => ctx.inSongsEnv
              },
              {
                name: "translation",
                title: "Translation environment (ULSBS)",
                doc: "Translation environment (optional language code).",
                beginArgs: "[$1]",
                allowBegin: () => true,
                allowEnd: (ctx) => ctx.inTranslation
              },
              {
                name: "ulChordBoxGrid",
                title: "Chord box grid (ULSBS)",
                doc: "Arrange chord boxes in aligned rows. An optional dimension sets the row gap and minimum column gap (default: 1.5pt).",
                // Insert a matched pair; don't infer grid nesting from arbitrary TeX source.
                allowBegin: () => true,
                allowEnd: () => envCtx.typed.toLowerCase().startsWith("ulchord")
              },
              {
                name: "lilywrap",
                title: "Lilypond wrapper environment (ULSBS)",
                doc: "Lilywrap wrapper environment. Put lilypond environment within this.",
                // Lilywrap can appear anywhere but not within lilypond.
                allowBegin: (ctx) => !ctx.inLilypond,
                // Prefer closing lilypond before lilywrap.
                allowEnd: (ctx) => ctx.inLilywrap && !ctx.inLilypond
              },
              {
                name: "lilypond",
                title: "Lilypond environment (ULSBS)",
                doc: "Lilypond environment. Put this inside lilywrap environment.",
                allowBegin: (ctx) => ctx.inLilywrap && !ctx.inLilypond,
                allowEnd: (ctx) => ctx.inLilypond
              }
            ];

            const allowed = envs.filter((e) =>
              envCtx.kind === "begin" ? e.allowBegin(completionCtx) : e.allowEnd(completionCtx)
            );

            const startPos = new vscode.Position(position.line, envCtx.replaceStart);
            const replaceRange = new vscode.Range(startPos, position);

            return allowed
              .filter((e) => e.name.toLowerCase().startsWith(envCtx.typed.toLowerCase()))
              .map((e) => {
                const item = new vscode.CompletionItem(
                  e.name,
                  vscode.CompletionItemKind.Snippet
                );

                item.detail = e.title || "ULSBS environment";
                item.sortText = `ulsbs_env_${e.name}`;
                item.range = replaceRange;

                if (envCtx.kind === "begin") {
                  const argsSnippet = e.beginArgs || "";
                  const snippetText = `${e.name}}${argsSnippet}\n$0\n\\end{${e.name}}`;
                  item.insertText = new vscode.SnippetString(snippetText);

                  const code = `\\begin{${e.name}}${argsSnippet}\n...\n\\end{${e.name}}`;
                  item.documentation = makeCompletionDoc(
                    vscode,
                    e.title || "ULSBS environment",
                    (e.doc || "") + "\n\nSuggested here because this looks like a valid location for `\\begin{...}`.",
                    code
                  );
                } else {
                  item.insertText = `${e.name}}`;

                  const code = `\\end{${e.name}}`;
                  item.documentation = makeCompletionDoc(
                    vscode,
                    e.title || "ULSBS environment",
                    (e.doc || "") + "\n\nSuggested here because you appear to be inside this environment.",
                    code
                  );
                }

                return item;
              });
          }

          // (2) Control-sequence snippets (\beginsong, \beginverse, \beginrep) with context filters
          const macroCtx = getMacroCompletionContext(linePrefix);
          if (!macroCtx) {
            return undefined;
          }

          /** @type {{name:string, snippet: string, isAllowed: (ctx:any)=>boolean, title: string, doc: string}[]} */
          const snippetMacros = [
            ...["ulLocalShow", "ulIfVariant", "ulIfMusical", "ulVerseBaseline",
              "ulVerseSeparation", "ulVerseBaselineToTopGap", "ulVerseMinimumGap", "ulVerseSpacingScale"].map((name) => {
              const snippet = Object.values(staticSnippets)
                .find((entry) => entry.prefix === name);
              return {
                name,
                title: `${name} (ULSBS)`,
                doc: snippet.description,
                snippet: snippet.body.slice(1),
                isAllowed: () => true
              };
            }),
            {
              name: "ulTagFile",
              title: "Tag-definition file (ULSBS)",
              doc: "Preamble-only filename setter. Default lookup checks include/tags.txt, then tags.txt. An explicit missing file is an error, with no default fallback.",
              snippet: "ulTagFile{${1:tags.txt}}",
              isAllowed: (ctx) => !ctx.documentStarted && !ctx.inSong && !ctx.inSongsEnv
            },
            ...["ulNewIndex", "ulNewAuthorIndex", "ulNewTagIndex"].map((name) => ({
              name,
              title: `${name === "ulNewIndex" ? "Title" : name === "ulNewAuthorIndex" ? "Author" : "Tag"} index declaration (ULSBS)`,
              doc: "Declare an index with a custom identifier and a separate filename stem in the preamble. Route ulSongs blocks to the identifier.",
              snippet: name + "{${1:customidx}}{${2:idx_custom}}",
              isAllowed: (ctx) => !ctx.documentStarted && !ctx.inSong && !ctx.inSongsEnv
            })),
            {
              name: "beginsong",
              title: "Song (ULSBS)",
              doc: "Insert a `\\beginsong{...}` ... `\\endsong` block.",
              snippet: "beginsong{${1:title}}\n\t$0\n\\endsong",
              isAllowed: (ctx) => !ctx.inSong
            },
            ...["", "*"].flatMap((suffix) =>
              [false, true].map((indented) => {
                const name = `beginverse${suffix}${indented ? "[n]" : ""}`;
                return {
                  name,
                  title: "Verse (ULSBS)",
                  doc: `Insert a \`\\${name}\` ... \`\\endverse\` block (only inside a song). * suppresses numbering; [n] indents by n verse-indent widths. Clearance is automatic.`,
                  snippet: `beginverse${suffix}${indented ? "[${1:n}]" : ""}\n\t$0\n\\endverse`,
                  isAllowed: (ctx) => ctx.inSong && !ctx.inVerse
                };
              })
            ),
            {
              name: "beginrep",
              title: "Repetition (ULSBS)",
              doc: "Insert a `\\beginrep` ... `\\endrep` block (only inside a verse or translation).",
              snippet: "beginrep\n\t$0\n\\endrep",
              isAllowed: (ctx) => ctx.inVerse || ctx.inTranslation
            },
            {
              name: "ulMelodyPrimaryPosition",
              title: "Primary melody position (ULSBS)",
              doc: "Place the primary melody on its normal or low lane in the current TeX scope. The default is `normal`.",
              snippet: "ulMelodyPrimaryPosition{${1|normal,low|}}",
              isAllowed: () => true
            },
            {
              name: "ulMelodySecondaryPosition",
              title: "Secondary melody position (ULSBS)",
              doc: "Place the semantic secondary melody above, below, or on the primary lane in the current TeX scope. Use `same` for migrated baseline alternate-only notes.",
              snippet: "ulMelodySecondaryPosition{${1|above,below,same|}}",
              isAllowed: () => true
            },
            {
              name: "ulLaneAwareAnnotationSpacing",
              title: "Lane-aware annotation spacing (ULSBS)",
              doc: "Annotations at different heights share horizontal space by default. Set `false` to opt out in the current TeX scope.",
              snippet: "ulLaneAwareAnnotationSpacing{${1|false,true|}}",
              isAllowed: () => true
            },
            {
              name: "ulMusicLayoutDiagnostics",
              title: "Music layout diagnostics (ULSBS)",
              doc: "Set `true` before a stanza or in the preamble to explain annotation lifts and extra lyric spacing. Does not change layout.",
              snippet: "ulMusicLayoutDiagnostics{${1|true,false|}}",
              isAllowed: (ctx) => !ctx.inVerse && !ctx.inTranslation
            },
            {
              name: "altchords",
              title: "Standalone alternate chords (ULSBS)",
              doc: "Set alternate chords with an optional heading: `key` describes the chords as written, `label` is free text, and `color` accepts palette numbers 1 to 6 or an xcolor name. An empty body queues the options for the next visible alternate line.",
              snippet: "altchords[key={${1:Am}}]{${2:|Am}}$0",
              isAllowed: () => true
            },
            {
              name: "ulMultikeyAltChordsOriginalOnly",
              title: "Original-only MULTIKEY alternate chords (ULSBS)",
              doc: "Set `true` to show standalone alternate chord sets only in the MULTIKEY starting key, without changing layout. The default is `false`.",
              snippet: "ulMultikeyAltChordsOriginalOnly{${1|true,false|}}",
              isAllowed: () => true
            },
            {
              name: "lyrspace",
              title: "Explicit lyric space (ULSBS)",
              doc: "Insert a breakable lyric space, including between adjacent measure bars. After a lyric-free annotation, it supplies the width under the annotation. Use `\\lyrspace*` for an in-word gap; stars around a measure bar or a lyric-free annotation share one hyphen. An optional multiplier such as `[1.5]` scales the space.",
              snippet: "lyrspace${1|,*|}$0",
              isAllowed: (ctx) => ctx.inVerse || ctx.inTranslation
            },
            {
              name: "gchordbox",
              title: "Guitar chord box (ULSBS)",
              doc: "Draw a guitar fretboard diagram from a chord name and fingering specification, from lowest to highest string.",
              snippet: "gchordbox{${1:C}}{${2:X32010:032010}}$0",
              isAllowed: () => true
            },
            {
              name: "ulMelodyAccidentalFit",
              title: "Circled melody accidental fitting (ULSBS)",
              doc: "Set `false` to turn off optical fitting for circled B-flat, B-sharp, G-flat and G-sharp in the current TeX scope. The default is `true`.",
              snippet: "ulMelodyAccidentalFit{${1|false,true|}}",
              isAllowed: () => true
            },
            {
              name: "ulMelodyStyleMapping",
              title: "Melody style mapping (ULSBS)",
              doc: "Map primary and secondary melodies to their normal or swapped visual styles in the current TeX scope.",
              snippet: "ulMelodyStyleMapping{${1|normal,swapped|}}",
              isAllowed: () => true
            }
          ];

          /** @type {{name:string, insert: string, isAllowed: (ctx:any)=>boolean, title: string, doc: string}[]} */
          const closingMacros = [
            {
              name: "endverse",
              insert: "endverse",
              title: "ULSBS macro",
              doc: "Close a `\\beginverse` block.",
              isAllowed: (ctx) => ctx.inVerse
            },
            {
              name: "endrep",
              insert: "endrep",
              title: "ULSBS macro",
              doc: "Close a `\\beginrep` block.",
              isAllowed: (ctx) => ctx.inRep
            },
            {
              name: "endsong",
              insert: "endsong",
              title: "ULSBS macro",
              doc: "Close a `\\beginsong` block.",
              isAllowed: (ctx) => ctx.inSong
            }
          ];

          const startPos = new vscode.Position(position.line, macroCtx.replaceStart);
          const replaceRange = new vscode.Range(startPos, position);

          /** @type {import('vscode').CompletionItem[]} */
          const items = [];

          for (const m of snippetMacros) {
            if (!m.isAllowed(completionCtx)) continue;
            if (!m.name.toLowerCase().startsWith(macroCtx.typed.toLowerCase())) continue;

            const item = new vscode.CompletionItem(
              {
                label: m.name,
                description: "block"
              },
              vscode.CompletionItemKind.Snippet
            );

            item.detail = m.title;
            // Make block snippets sort before plain macro completions.
            item.sortText = `!ulsbs_macro_block_${m.name}`;
            item.preselect = true;
            item.filterText = m.name;
            item.range = replaceRange;
            item.insertText = new vscode.SnippetString(m.snippet);

            const md = new vscode.MarkdownString();
            md.appendMarkdown(`**${m.title}**\n\n`);
            md.appendMarkdown(`${m.doc}\n\n`);
            md.appendCodeblock(`\\${m.name}`, "tex");
            item.documentation = md;

            items.push(item);
          }

          for (const m of closingMacros) {
            if (!m.isAllowed(completionCtx)) continue;
            if (!m.name.toLowerCase().startsWith(macroCtx.typed.toLowerCase())) continue;

            const item = new vscode.CompletionItem(
              {
                label: m.name,
                description: "macro"
              },
              vscode.CompletionItemKind.Keyword
            );

            item.detail = m.title;
            item.sortText = `~ulsbs_macro_${m.name}`;
            item.filterText = m.name;
            item.range = replaceRange;
            item.insertText = m.insert;
            item.documentation = makeCompletionDoc(
              vscode,
              m.title,
              m.doc,
              `\\${m.name}`
            );
            items.push(item);
          }

          return items.length ? items : undefined;
        } catch (error) {
          console.error("ULSBS completion provider failed:", error);
          return undefined;
        }
      }
    },
    "{",
    "\\",
    "<",
    "*",
    "_",
    "/",
    "!",
    ";",
    "#",
    "&"
  );

  context.subscriptions.push(provider);
  return provider;
}

module.exports = {
  registerCompletionProvider
};
