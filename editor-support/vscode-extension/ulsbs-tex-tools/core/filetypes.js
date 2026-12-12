// SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
// SPDX-License-Identifier: GPL-3.0-or-later

/**
 * File-type helpers and document filtering for ULSBS TeX tools.
 * Centralizes "should we process this document/URI" checks.
 * @module
 */

const { Minimatch } = require("minimatch");
const { getSettings } = require("./config");

/** @returns {string[]} */
function getSupportedExtensions() {
  return [".tex", ".lytex", ".latex", ".lylatex"];
}

/**
 * @param {string} path
 * @returns {boolean}
 */
function hasSupportedExtension(path) {
  const lower = String(path).toLowerCase();
  return getSupportedExtensions().some((ext) => lower.endsWith(ext));
}

/**
 * Document selector used by providers.
 * @returns {import('vscode').DocumentSelector}
 */
function getDocumentSelector() {
  return [
    { language: "latex" },
    ...getSupportedExtensions().map((ext) => ({
      scheme: "file",
      language: "latex",
      pattern: `**/*${ext}`
    }))
  ];
}

/**
 * @param {import('vscode').TextDocument|import('vscode').Uri|{uri?: import('vscode').Uri}|null|undefined} documentOrUri
 * @returns {boolean}
 */
function isSupportedDocument(documentOrUri) {
  if (!documentOrUri) {
    return false;
  }

  const path =
    documentOrUri.uri?.path ??
    documentOrUri.path ??
    documentOrUri.fsPath ??
    "";

  return hasSupportedExtension(path);
}

/**
 * Match configured exclusions against slash-separated, case-sensitive paths
 * relative to the owning workspace folder. Standalone files have no such path.
 * Compile once for callers that filter an entire discovery result.
 * @param {import('vscode')} vscode
 * @param {string[]} excludeGlobs Normalized patterns from extension settings.
 * @returns {(uri: import('vscode').Uri) => boolean}
 */
function createUriExclusionFilter(vscode, excludeGlobs) {
  const globs = excludeGlobs.map((pattern) => new Minimatch(pattern, {
    platform: "linux", // Use URI-path semantics on all hosts.
    nocase: false,
    dot: true,
    nocomment: true,
    nonegate: true,
    noext: true
  }));

  return (uri) => {
    const folder = vscode.workspace.getWorkspaceFolder(uri);
    if (!folder) {
      return false;
    }
    // VS Code resolves containment, including for remote and nested roots.
    const prefix = `${folder.uri.path.replace(/\/+$/, "")}/`;
    const relativePath = uri.path.slice(prefix.length);
    return globs.some((glob) => glob.match(relativePath));
  };
}

/**
 * Unified filter used by most providers/decoration updaters.
 * @param {import('vscode')} vscode
 * @param {import('vscode').TextDocument} document
 * @param {import('./config').UlsbsTexToolsSettings} [settings]
 */
function shouldProcessDocument(vscode, document, settings) {
  if (!isSupportedDocument(document)) {
    return false;
  }

  const isExcluded = createUriExclusionFilter(vscode, (settings ?? getSettings(vscode)).excludeGlob);
  return !isExcluded(document.uri);
}

module.exports = {
  getSupportedExtensions,
  getDocumentSelector,
  isSupportedDocument,
  hasSupportedExtension,
  createUriExclusionFilter,
  shouldProcessDocument
};
