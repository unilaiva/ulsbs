// SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
// SPDX-License-Identifier: GPL-3.0-or-later

/** Exercise the registered New Songbook command without a VS Code host or real file writes. */
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { createRequire } = require("node:module");
const { posix } = require("node:path");
const { test } = require("node:test");
const { runInThisContext } = require("node:vm");

const extensionPath = require.resolve("../extension");
const loadExtension = runInThisContext(
  `(function (require, module) { ${readFileSync(extensionPath, "utf8")}\n})`,
  { filename: extensionPath }
);
const extensionRequire = createRequire(extensionPath);

/** Activate and run the real command against a fresh in-memory remote workspace. */
async function createSongbook(input, { folderPath = "/mock/workspace", existing, redirect } = {}) {
  const folder = { scheme: "vscode-remote", authority: "mock-host", path: folderPath };
  const extensionUri = { scheme: "file", authority: "", path: "/mock/extension" };
  const template = Uint8Array.of(1, 2, 3);
  const calls = { stats: [], reads: [], writes: [], opened: [], errors: [], refreshes: [] };
  const commands = new Map();
  const vscode = {
    Uri: {
      joinPath(uri, ...parts) {
        const joined = { ...uri, path: posix.join(uri.path, ...parts) };
        return redirect && uri === folder && parts[0].endsWith("_A5.tex")
          ? { ...joined, ...redirect }
          : joined;
      }
    },
    workspace: {
      workspaceFolders: [{ uri: folder }],
      asRelativePath: (uri) => posix.relative(folder.path, uri.path),
      fs: {
        async stat(uri) {
          calls.stats.push(uri.path);
          if (!uri.path.endsWith("/ulsbs-songbook.cls") && uri.path !== existing) {
            throw new Error("File not found");
          }
        },
        async readFile(uri) { calls.reads.push(uri.path); return template; },
        async writeFile(uri, bytes) { calls.writes.push({ uri, bytes }); }
      },
      onDidChangeConfiguration() {},
      onDidChangeWorkspaceFolders() {}
    },
    window: {
      async showInputBox() { return input; },
      async showErrorMessage(message) { calls.errors.push(message); },
      async showTextDocument(uri) { calls.opened.push(uri); }
    },
    commands: {
      registerCommand(id, handler) { commands.set(id, handler); },
      async executeCommand() {}
    }
  };
  const controller = { setEnabled() {}, clear() {} };
  const stubs = {
    vscode,
    "./core/workspace": { isUlsbsWorkspace: async () => false },
    "./core/songbooks": { createSongbookService: () => ({ refresh: async () => calls.refreshes.push("songbooks") }) },
    "./core/symbols": { registerSymbolProvider() {} },
    "./core/measures": { registerMeasureBarDecorations() {} },
    "./core/chords": { registerChordDecorations() {} },
    "./core/completions": { registerCompletionProvider() {} },
    "./core/diagnostics": { registerDiagnostics: () => controller },
    "./core/compile": { registerCompileCommands: () => controller },
    "./core/pdf-preview": { registerPdfPreview: () => controller },
    "./core/tree": {
      registerTreeView: () => ({ ...controller, refresh: () => calls.refreshes.push("tree") })
    }
  };
  const module = { exports: {} };
  loadExtension((id) => stubs[id] ?? extensionRequire(id), module);
  await module.exports.activate({ extensionUri, subscriptions: [] });
  calls.refreshes.length = 0;
  await commands.get("ulsbsTexTools.createSongbook")();
  return { calls, folder, template };
}

/** Rejected inputs must stop before even probing a destination. */
function assertNoCreation(calls) {
  assert.equal(calls.stats.length, 1, "only the workspace class should be checked");
  assert.deepEqual(calls.reads, []);
  assert.deepEqual(calls.writes, []);
  assert.deepEqual(calls.opened, []);
  assert.deepEqual(calls.refreshes, []);
}

test("rejects path separators and reserved or empty base names", async () => {
  for (const input of ["folder/book", "folder\\book", ".", "..", "..TeX", "...tex", ".tex", " ", "C:book"]) {
    const { calls } = await createSongbook(input);
    assert.match(calls.errors[0] ?? "", /enter a songbook name.*not a path/i, JSON.stringify(input));
    assertNoCreation(calls);
  }
});

test("rejects an unexpected destination outside the workspace URI", async () => {
  for (const redirect of [
    { path: "/mock/workspace-other/book_A5.tex" },
    { path: "/mock/workspace/nested/book_A5.tex" },
    { authority: "another-host" },
    { scheme: "file" }
  ]) {
    const { calls } = await createSongbook("book", { redirect });
    assert.match(calls.errors[0] ?? "", /directly in the workspace folder/i);
    assertNoCreation(calls);
  }
});

test("creates and opens a direct child, preserving spaces and existing suffixes", async () => {
  for (const [input, filename, folderPath] of [
    ["  Evening Songs  ", "Evening Songs_A5.tex", "/mock/workspace"],
    ["Evening Songs.TeX", "Evening Songs_A5.tex", "/mock/workspace/"],
    ["Evening Songs_a5.TEX", "Evening Songs_a5.tex", "/"]
  ]) {
    const { calls, folder, template } = await createSongbook(input, { folderPath });
    const uri = { ...folder, path: posix.join(folderPath, filename) };
    assert.deepEqual(calls.errors, []);
    assert.deepEqual(calls.reads, ["/mock/extension/assets/songbook-template_A5.tex"]);
    assert.deepEqual(calls.writes, [{ uri, bytes: template }]);
    assert.deepEqual(calls.opened, [uri]);
    assert.deepEqual(calls.refreshes, ["songbooks", "tree"]);
  }
});

test("cancellation is silent", async () => {
  const { calls } = await createSongbook(undefined);
  assert.deepEqual(calls.errors, []);
  assertNoCreation(calls);
});

test("does not overwrite an existing songbook", async () => {
  const { calls } = await createSongbook("Evening Songs", { existing: "/mock/workspace/Evening Songs_A5.tex" });
  assert.deepEqual(calls.errors, ["File already exists: Evening Songs_A5.tex"]);
  assert.deepEqual(calls.reads, []);
  assert.deepEqual(calls.writes, []);
  assert.deepEqual(calls.opened, []);
  assert.deepEqual(calls.refreshes, []);
});
