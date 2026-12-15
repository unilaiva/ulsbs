# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Exercise Lua sidecar writers and Python readers at their string boundaries."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_tex_integration import TEX_ASSETS
from ulsbs.lilypond_scores import _read_requests
from ulsbs.multikey_ranges import _manifest


LUA_SETUP = """
kpse.set_program_name("luatex")
local scores = dofile(assert(kpse.find_file("ulsbs-score-layers.lua", "tex")))
-- Stub only the engine interfaces needed to register and mark a song as shipped.
luatexbase = {new_attribute = function() return 0 end}
node = {id = function() return 0 end, subtype = function() return 0 end}
tex = {jobname = "probe"}
status = {total_pages = 0}
local multikey = dofile(assert(kpse.find_file("ulsbs-multikey.lua", "tex")))
local tonic = {tonic_fifths = 0, declared_mode = "major", signature_fifths = 0}
"""


def lua_bytes(value: bytes) -> str:
    """Pass exact bytes through Lua source, including NUL and malformed UTF-8."""
    return '"' + ''.join(f'\\{byte:03d}' for byte in value) + '"'


@unittest.skipUnless(shutil.which("texlua"), "texlua is required")
class SidecarEncodingTests(unittest.TestCase):
    def run_lua(self, work: Path, body: str) -> None:
        script = work / "probe.lua"
        script.write_text(LUA_SETUP + body, encoding="ascii")
        result = subprocess.run(
            ["texlua", script.name], cwd=work,
            env={**os.environ, "TEXINPUTS": f"{TEX_ASSETS}//{os.pathsep}"},
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_string_encoding_and_reader_round_trip(self) -> None:
        controls = bytes(range(32))
        non_ascii = "M\u00fasica C\u266f \U0001d11e".encode()
        xml_noncharacters = "\ufffe\uffff".encode()
        # Input bytes, score JSON contents, and multikey JSON contents if different.
        cases = (
            ("empty", b"", b"", None),
            ("controls", controls, b"".join(b"\\u%04x" % n for n in controls), None),
            ("quote", b'a"b', rb'a\"b', None),
            ("backslash", b"a\\ufffe\\", rb"a\\ufffe\\", None),
            ("UTF-8", non_ascii, non_ascii, None),
            ("XML exclusions", xml_noncharacters, xml_noncharacters, rb"\ufffe\uffff"),
        )
        values = ",".join(lua_bytes(value) for _, value, _, _ in cases)
        with tempfile.TemporaryDirectory(prefix="ulsbs-sidecar-encoding-") as temporary:
            work = Path(temporary)
            self.run_lua(work, f"""
multikey.start_page()
for i, value in ipairs({{{values}}}) do
  local id = "song-" .. i
  local prefix = "ulsbs:transpose:v1:id:" .. id
  scores.request("aaaaaa", prefix, id, value, nil, nil)
  scores.request_selection("test.ly", "graphic-" .. i, id, value, tonic, tonic)
  multikey.begin_song(id, id, 1, prefix, value)
  multikey.mark_used(id)
end
multikey.stop_page()
status.total_pages = 1
scores.finish()
scores.finish_selection()
multikey.finish()
""")
            draft = work / "probe.ulsbs-scores.json"
            selection = work / "probe.ulsbs-selection-scores.json"
            metadata = (work / "probe.ulsbs-multikey.json").read_bytes()
            envelope = json.loads(metadata)
            _manifest(envelope, 1, [])  # No header anchors to check in this probe.
            songs = envelope["multikey_info"]["songs"]
            for path in (draft, selection):
                requests = _read_requests(path)
                encoded = path.read_bytes()
                self.assertEqual(len(requests), len(cases))
                self.assertEqual(len(songs), len(cases))
                for i, (name, value, score, multikey) in enumerate(cases):
                    with self.subTest(sidecar=path.name, case=name):
                        self.assertEqual(requests[i]["title"], value.decode())
                        self.assertEqual(songs[i]["original_key"], value.decode())
                        self.assertIn(b'"title":"' + score + b'"', encoded)
                        expected = score if multikey is None else multikey
                        self.assertIn(b'"original_key":"' + expected + b'"', metadata)

    def test_invalid_strings_are_rejected_by_the_owning_writer(self) -> None:
        malformed = (b"\x80", b"\xc0\xaf", b"\xe2\x82", b"\xf4\x90\x80\x80")
        values = ",".join(map(lua_bytes, malformed))
        surrogate = lua_bytes(b"\xed\xa0\x80")
        with tempfile.TemporaryDirectory(prefix="ulsbs-sidecar-reject-") as temporary:
            self.run_lua(Path(temporary), f"""
local function rejects(message, call, ...)
  local ok, err = pcall(call, ...)
  assert(not ok and err:find(message, 1, true), tostring(err))
end
for _, value in ipairs({{{values}}}) do
  rejects("ULSBS scores: expected a UTF-8 string",
    scores.request, "aaaaaa", "prefix", "id", value, nil, nil)
  rejects("ULSBS multikey: manifest strings must be valid UTF-8",
    multikey.begin_song, "id", "id", 1, "prefix", value)
end
rejects("ULSBS scores: expected a UTF-8 string",
  scores.request_selection, "file", "graphic", "id", 42, tonic, tonic)
rejects("ULSBS multikey: expected a string",
  multikey.begin_song, "id", "id", 1, "prefix", 42)
-- Some Lua UTF-8 libraries reject surrogate bytes at utf8.len already.
local surrogate = {surrogate}
local reason = utf8.len(surrogate) and "must not contain Unicode surrogates"
  or "must be valid UTF-8"
rejects("ULSBS multikey: manifest strings " .. reason,
  multikey.begin_song, "id", "id", 1, "prefix", surrogate)
""")
