// SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
// SPDX-License-Identifier: GPL-3.0-or-later

// In-memory workspace fixtures for editor exclusion parity and Songbooks indexing.
const assert = require("node:assert/strict");
const { test } = require("node:test");

const { getSettings } = require("../core/config");
const { shouldProcessDocument } = require("../core/filetypes");
const { createSongbookService } = require("../core/songbooks");
const path = require("node:path").posix;

class Uri {
  constructor(value) { this.path = this.fsPath = value; }
  toString() { return `file://${this.path}`; }
  with({ path }) { return new Uri(path); }
  static joinPath(base, ...parts) { return new Uri(path.join(base.path, ...parts)); }
}

test("discovery honors workspace-relative exclusions", async () => {
  const folder = { uri: new Uri("/workspace/second project") };
  // This root's name also matches a shared glob; only paths inside it count.
  const otherFolder = { uri: new Uri("/workspace/generated-project") };
  const source = "\\beginsong{Shared song}[by={Author},key={C}]\n\\beginverse\n\\[<C>Am]Words\n\\endverse\n\\endsong";
  const files = new Map([
    ["book_A5.tex", "\\documentclass[\n variants={default,lyric,charango,bassclef}\n]{ulsbs-songbook}\n\\begin{document}\n\\begin{ulSongs}{titleidx,authidx,tagidx}\n\\input{content/songs}\n\\end{ulSongs}\n\\end{document}"],
    ["draft_A5.tex", "\\documentclass[\n variants={default}\n]{ulsbs-songbook}\n\\input{content/songs}"],
    ["content/songs.tex", source],
    ["ulsbs-config.toml", '[profiles.print]\nvariants = ["default", "lyric"]\n[profiles.proof]\nvariants = "all"']
  ]);
  // [workspace-relative path, editor enabled, discovered]
  const cases = [
    ["generated-2026/book.tex", false, false],
    ["content/generated-proof/book.tex", false, false],
    ["content/pregenerated-2026/book.tex", true, true],
    ["generated/book.tex", true, true],
    ["Generated-2026/book.tex", true, true],
    ["preview-a.tex", false, false],
    ["content/preview-b.tex", false, false],
    ["content/preview-ab.tex", true, true],
    ["content/preview-a.TEX", true, true],
    ["content/scratch/book.tex", false, false],
    ["content/archive/book.tex", false, false],
    ["content/archives/book.tex", true, true],
    ["at-root/book.tex", false, false],
    ["nested/at-root/book.tex", true, true],
    ["drafts/draft-a.tex", true, false],
    ["drafts/final.tex", true, true],
    [".cache/generated.tex", true, false],
    [".book.tex", true, true],
    ["project/.venv-release/book.tex", true, false],
    ["ulsbs/build/lib/book.tex", true, false],
    ["content/build-notes/book.tex", true, true],
    ["vendor/ulsbs/tests/book.tex", true, false],
    ["vendor/tests/fixtures/book.tex", true, false],
    ["ulsbs/editor-support/vscode-extension/ulsbs-tex-tools/assets/songbook-template_A5.tex", false, false]
  ];
  for (const [name] of cases) {
    files.set(name, "\\documentclass{ulsbs-songbook}");
  }
  const settings = {
    askProfileOnCompile: false,
    defaultProfile: "print",
    excludeGlob: ["**/generated-*/**", "**/preview-?.tex", "**/{scratch,archive}/**", "at-root/**"],
    songbookExcludeGlob: ["**/drafts/draft-*.tex"]
  };
  const workspaceFolders = [folder, otherFolder];
  const getWorkspaceFolder = (uri) => workspaceFolders.find(({ uri: root }) =>
    uri.path === root.path || uri.path.startsWith(`${root.path}/`));
  const api = {
    Uri,
    RelativePattern: class {
      constructor(folder, pattern) { this.folder = folder; this.pattern = pattern; }
    },
    workspace: {
      workspaceFolders,
      getConfiguration: () => ({ get: (key) => settings[key] }),
      getWorkspaceFolder,
      asRelativePath: (uri) => path.relative(getWorkspaceFolder(uri).uri.path, uri.path),
      // Return all candidates so discovery itself must apply the configured policy.
      findFiles: async (include, exclude) => {
        assert.equal(exclude, null);
        return [...files.keys()].filter((name) => /\.tex$/i.test(name))
          .map((name) => Uri.joinPath(include.folder.uri, name));
      },
      fs: {
        async readFile(uri) {
          const text = files.get(path.relative(getWorkspaceFolder(uri).uri.path, uri.path));
          if (text === undefined) throw new Error("Not found");
          return new TextEncoder().encode(text);
        }
      }
    }
  };
  const service = createSongbookService(api);
  const resolvedSettings = getSettings(api);
  for (const workspace of workspaceFolders) {
    const index = await service.getIndexForUri(workspace.uri);
    for (const [name, editorEnabled, discovered] of cases) {
      const uri = Uri.joinPath(workspace.uri, name);
      assert.equal(shouldProcessDocument(api, { uri }), editorEnabled, `editing: ${uri.path}`);
      assert.equal(shouldProcessDocument(api, { uri }, resolvedSettings), editorEnabled, `editing with settings: ${uri.path}`);
      assert.equal(index.docs.has(uri.toString()), discovered, `discovery: ${uri.path}`);
    }
  }
  assert.deepEqual(settings.songbookExcludeGlob, ["**/drafts/draft-*.tex"]);
  assert.equal(shouldProcessDocument(api, { uri: new Uri("/outside/generated-2026/book.tex") }), true);
  const index = await service.getIndexForUri(folder.uri);
  const roots = index.roots.filter((root) => root.basename.endsWith("_A5.tex"));
  assert.deepEqual(roots.map((root) => root.basename), ["book_A5.tex", "draft_A5.tex"]);
  assert.deepEqual(index.profiles, ["default", "print", "proof"]);
  for (const root of roots) {
    assert.deepEqual(root.allSongs.map((song) => [song.name, song.meta.by, song.meta.key]),
      [["Shared song", "Author", "C"]]);
    assert.equal(root.allSongs[0].sourceUri.path, Uri.joinPath(folder.uri, "content/songs.tex").path);
  }
  assert.equal((await service.getAffectedSongbooks(Uri.joinPath(folder.uri, "content/songs.tex"))).length, 2);
  service.dispose();
});

function controlledDiscovery() {
  const folders = ["first", "second"].map((name) => ({ uri: new Uri(`/workspace/${name}`) }));
  const scans = [];
  const api = {
    Uri,
    RelativePattern: class {
      constructor(folder, pattern) { this.folder = folder; this.pattern = pattern; }
    },
    workspace: {
      workspaceFolders: folders,
      getConfiguration: () => ({ get: () => undefined }),
      getWorkspaceFolder: (uri) => folders.find(({ uri: root }) =>
        uri.path === root.path || uri.path.startsWith(`${root.path}/`)),
      asRelativePath: (uri) => path.basename(uri.path),
      findFiles: ({ folder }) => new Promise((resolve, reject) => {
        scans.push({ folder, finish: (name) => resolve([Uri.joinPath(folder.uri, name)]), reject });
      }),
      fs: {
        async readFile(uri) {
          if (!uri.path.endsWith(".tex")) throw new Error("Not found");
          return new TextEncoder().encode("\\documentclass{ulsbs-songbook}");
        }
      }
    }
  };
  return { service: createSongbookService(api), folders, scans };
}

test("refresh shares folder scans and ignores superseded results", async () => {
  const { service, folders: [first, second], scans } = controlledDiscovery();
  const oldLookup = service.getAllSongbooks(first.uri);
  let olderRefreshFinished = false;
  const olderRefresh = service.refresh().then(() => { olderRefreshFinished = true; });
  const refresh = service.refresh();
  const lookupDuringRefresh = service.getAllSongbooks(first.uri);
  const lookupInNextFolder = service.getAllSongbooks(second.uri);
  assert.deepEqual(scans.map(({ folder }) => folder), [first, first, first, second]);

  scans[1].finish("superseded-refresh.tex");
  await new Promise(setImmediate);
  assert.equal(olderRefreshFinished, false, "Wait for the latest refresh to finish");
  assert.equal(scans.length, 4, "Do not scan more folders for a superseded refresh");

  scans[2].finish("current.tex");
  assert.deepEqual((await lookupDuringRefresh).map((book) => book.basename), ["current.tex"]);
  assert.equal(olderRefreshFinished, false, "The second folder is still scanning");
  scans[3].finish("other.tex");
  assert.deepEqual((await lookupInNextFolder).map((book) => book.basename), ["other.tex"]);
  await Promise.all([olderRefresh, refresh]);
  scans[0].finish("superseded-lookup.tex");
  assert.strictEqual(await oldLookup, await lookupDuringRefresh);
  assert.strictEqual(await service.getAllSongbooks(first.uri), await lookupDuringRefresh);
  assert.equal(scans.length, 4, "Reuse both in-flight and completed folder scans");
  service.dispose();
});

test("a failed shared scan can be retried", async () => {
  const { service, folders: [first], scans } = controlledDiscovery();
  const firstLookup = service.getAllSongbooks(first.uri);
  const secondLookup = service.getAllSongbooks(first.uri);
  assert.equal(scans.length, 1);
  const error = new Error("Search unavailable");
  scans[0].reject(error);
  await Promise.all([firstLookup, secondLookup].map((lookup) => assert.rejects(lookup, error)));

  const retry = service.getAllSongbooks(first.uri);
  assert.equal(scans.length, 2);
  scans[1].finish("retried.tex");
  assert.deepEqual((await retry).map((book) => book.basename), ["retried.tex"]);
  service.dispose();
});
