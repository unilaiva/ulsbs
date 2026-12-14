// SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
// SPDX-License-Identifier: GPL-3.0-or-later

/**
 * Workspace indexer for ULSBS songbooks.
 * Scans TeX-like files, resolves \input/\include dependencies and identifies main songbook roots.
 * @module
 */

/**
 * @typedef {Object} SongbookIndex
 * @property {import('vscode').WorkspaceFolder} folder
 * @property {Map<string, any>} docs All indexed documents (keyed by URI string).
 * @property {any[]} roots Detected main songbooks.
 * @property {string[]} profiles Compile profiles parsed from `ulsbs-config.toml`.
 */

const { analyzeText } = require("./parser");
const { getSettings } = require("./config");
const { getAllWorkspaceFolders, getWorkspaceFolderForUri, ULSBS_CONFIG_BASENAME } = require("./workspace");
const {
  hasSupportedExtension,
  createUriExclusionFilter,
  getSupportedExtensions
} = require("./filetypes");

function uriKey(uri) {
  return uri.toString();
}

function relativePath(vscode, uri) {
  return vscode.workspace.asRelativePath(uri, false);
}

function baseName(uri) {
  const path = uri.path;
  return path.substring(path.lastIndexOf("/") + 1);
}

function dirnameUri(uri) {
  const idx = uri.path.lastIndexOf("/");
  const dirPath = idx >= 0 ? uri.path.slice(0, idx + 1) : "/";
  return uri.with({ path: dirPath });
}

function uniqueUris(uris) {
  const seen = new Set();
  const out = [];

  for (const uri of uris) {
    const key = uri.toString();
    if (!seen.has(key)) {
      seen.add(key);
      out.push(uri);
    }
  }

  return out;
}

function splitFirstPathSegment(path) {
  const normalized = String(path || "").replace(/\\/g, "/").replace(/^\/+/, "");
  const slash = normalized.indexOf("/");
  if (slash === -1) {
    return null;
  }
  return normalized.slice(slash + 1);
}

function candidateBasePaths(vscode, workspaceFolderUri, includingUri, rawTarget) {
  const raw = String(rawTarget || "").replace(/\\/g, "/");
  const cleaned = raw.replace(/^\/+/, "");
  const bases = [];

  const includingDir = dirnameUri(includingUri);
  const rootContent = vscode.Uri.joinPath(workspaceFolderUri, "content");
  const rootInclude = vscode.Uri.joinPath(workspaceFolderUri, "include");

  if (raw.startsWith("/")) {
    bases.push(vscode.Uri.joinPath(workspaceFolderUri, cleaned));
    bases.push(vscode.Uri.joinPath(rootContent, cleaned));
    bases.push(vscode.Uri.joinPath(rootInclude, cleaned));
  } else {
    bases.push(vscode.Uri.joinPath(includingDir, cleaned));
    bases.push(vscode.Uri.joinPath(workspaceFolderUri, cleaned));
    bases.push(vscode.Uri.joinPath(rootContent, cleaned));
    bases.push(vscode.Uri.joinPath(rootInclude, cleaned));
  }

  const stripped = splitFirstPathSegment(cleaned);
  if (stripped) {
    bases.push(vscode.Uri.joinPath(workspaceFolderUri, stripped));
    bases.push(vscode.Uri.joinPath(rootContent, stripped));
    bases.push(vscode.Uri.joinPath(rootInclude, stripped));
  }

  return uniqueUris(bases);
}

function includeCandidates(vscode, workspaceFolderUri, includingUri, rawTarget) {
  const baseCandidates = candidateBasePaths(
    vscode,
    workspaceFolderUri,
    includingUri,
    rawTarget
  );

  const candidates = [];

  for (const base of baseCandidates) {
    candidates.push(base);

    if (!hasSupportedExtension(rawTarget)) {
      for (const ext of getSupportedExtensions()) {
        candidates.push(base.with({ path: `${base.path}${ext}` }));
      }
    }
  }

  return uniqueUris(candidates);
}

async function readText(vscode, uri) {
  const bytes = await vscode.workspace.fs.readFile(uri);
  return new TextDecoder("utf-8").decode(bytes);
}

/**
 * Service that caches per-folder songbook indexes.
 * @implements {import('vscode').Disposable}
 */
class SongbookService {
  constructor(vscode) {
    this.vscode = vscode;
    /** @type {Map<string, Promise<SongbookIndex>>} */
    this.indexes = new Map();
    this.refreshing = Promise.resolve();
    this._disposables = [];
  }

  /** Dispose resources (the VS Code extension host also disposes this via subscriptions). */
  dispose() {
    for (const item of this._disposables) {
      item.dispose?.();
    }
  }

  /** Rebuild all workspace-folder indexes. */
  refresh() {
    // Replacing the map isolates unfinished scans from the new generation.
    this.indexes = new Map();
    this.refreshing = this.rebuildIndexes(this.indexes);
    return this.refreshing;
  }

  /** @param {Map<string, Promise<SongbookIndex>>} indexes The generation being refreshed. */
  async rebuildIndexes(indexes) {
    try {
      for (const folder of getAllWorkspaceFolders(this.vscode)) {
        await this.getOrBuildIndex(folder, indexes);
        if (indexes !== this.indexes) return this.refreshing;
      }
    } catch (error) {
      if (indexes !== this.indexes) return this.refreshing;
      throw error;
    }
  }

  /**
   * Get (and lazily build) the index for the workspace folder containing `uri`.
   * @param {import('vscode').Uri|null|undefined} uri
   * @returns {Promise<SongbookIndex|null>}
   */
  async getIndexForUri(uri) {
    while (true) {
      const folder = getWorkspaceFolderForUri(this.vscode, uri);
      if (!folder) return null;

      const indexes = this.indexes;
      try {
        const index = await this.getOrBuildIndex(folder, indexes);
        if (indexes === this.indexes) return index;
      } catch (error) {
        if (indexes === this.indexes) throw error;
      }
      // Re-resolve the folder: it may have changed during the refresh.
    }
  }

  /**
   * Share pending and completed scans within the same refresh generation.
   * @param {import('vscode').WorkspaceFolder} folder
   * @param {Map<string, Promise<SongbookIndex>>} indexes
   */
  getOrBuildIndex(folder, indexes) {
    const key = uriKey(folder.uri);
    if (!indexes.has(key)) {
      const index = this.buildIndexForFolder(folder).catch((error) => {
        indexes.delete(key); // A later lookup can retry a failed scan.
        throw error;
      });
      indexes.set(key, index);
    }
    return indexes.get(key);
  }

  async buildIndexForFolder(folder) {
    const settings = getSettings(this.vscode);
    const includePattern = new this.vscode.RelativePattern(folder, settings.fileGlob);
    const isExcluded = createUriExclusionFilter(this.vscode, [
      ...settings.excludeGlob, ...settings.songbookExcludeGlob
    ]);

    // Ask VS Code only for candidates; a second exclusion engine could discard
    // files that the shared matcher (and editor features) would keep.
    const uris = await this.vscode.workspace.findFiles(includePattern, null);

    const docs = new Map();

    for (const uri of uris) {
      try {
        if (isExcluded(uri)) {
          continue;
        }

        const text = await readText(this.vscode, uri);
        const analysis = analyzeText(text);
        docs.set(uriKey(uri), {
          uri,
          label: relativePath(this.vscode, uri),
          basename: baseName(uri),
          analysis,
          includesResolved: [],
          allDependencies: null,
          dependencyDocs: [],
          allSongs: []
        });
      } catch {
        // ignore unreadable files
      }
    }

    for (const doc of docs.values()) {
      for (const include of doc.analysis.includes) {
        const candidates = includeCandidates(
          this.vscode,
          folder.uri,
          doc.uri,
          include.rawTarget
        );
        const resolved = candidates.find((candidate) => docs.has(uriKey(candidate)));
        if (resolved) {
          doc.includesResolved.push(resolved);
        }
      }
    }

    let roots = Array.from(docs.values()).filter((doc) => doc.analysis.isMainCandidate);

    function dependencyClosure(doc, seen = new Set()) {
      const key = uriKey(doc.uri);
      if (seen.has(key)) {
        return seen;
      }
      seen.add(key);

      for (const depUri of doc.includesResolved) {
        const dep = docs.get(uriKey(depUri));
        if (dep) {
          dependencyClosure(dep, seen);
        }
      }
      return seen;
    }

    function orderedDependencyDocs(doc) {
      const ordered = [];
      const seen = new Set();

      function visit(current) {
        const key = uriKey(current.uri);
        if (seen.has(key)) {
          return;
        }
        seen.add(key);
        ordered.push(current);

        for (const depUri of current.includesResolved) {
          const dep = docs.get(uriKey(depUri));
          if (dep) {
            visit(dep);
          }
        }
      }

      visit(doc);
      return ordered;
    }

    for (const root of roots) {
      root.allDependencies = dependencyClosure(root);
      root.dependencyDocs = orderedDependencyDocs(root);
      root.allSongs = root.dependencyDocs.flatMap((doc) =>
        (doc.analysis.songs ?? []).map((song) => ({
          ...song,
          sourceUri: doc.uri,
          sourceLabel: doc.label
        }))
      );
    }

    roots = roots.sort((a, b) =>
      a.label.localeCompare(b.label, undefined, { sensitivity: "base" })
    );

    let profiles = ["default"];
    const configUri = this.vscode.Uri.joinPath(folder.uri, ULSBS_CONFIG_BASENAME);
    try {
      const configText = await readText(this.vscode, configUri);
      const found = new Set(["default"]);
      const regex = /^\s*\[profiles\.([A-Za-z0-9_-]+)\]\s*$/gm;
      let match;
      while ((match = regex.exec(configText)) !== null) {
        found.add(match[1]);
      }
      profiles = Array.from(found);
    } catch {
      // implicit default only
    }

    return {
      folder,
      docs,
      roots,
      profiles
    };
  }

  /** @param {import('vscode').Uri|null|undefined} uri */
  async getAllSongbooks(uri) {
    const index = await this.getIndexForUri(uri);
    return index?.roots ?? [];
  }

  /**
   * Find songbooks that directly are, or depend on, the given document.
   * @param {import('vscode').Uri|null|undefined} uri
   */
  async getAffectedSongbooks(uri) {
    const index = await this.getIndexForUri(uri);
    if (!index || !uri) {
      return [];
    }
    const targetKey = uriKey(uri);
    return index.roots.filter((root) => {
      if (uriKey(root.uri) === targetKey) {
        return true;
      }
      return root.allDependencies?.has(targetKey);
    });
  }

  /** @param {import('vscode').Uri|null|undefined} uri */
  async getProfiles(uri) {
    const index = await this.getIndexForUri(uri);
    return index?.profiles ?? ["default"];
  }
}

/**
 * Create the SongbookService instance used across the extension.
 * @param {import('vscode')} vscode
 * @returns {SongbookService}
 */
function createSongbookService(vscode) {
  return new SongbookService(vscode);
}

module.exports = {
  createSongbookService
};
