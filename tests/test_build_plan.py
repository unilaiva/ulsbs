# SPDX-FileCopyrightText: 2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Exercise inspection modes at the CLI boundary without a real toolchain."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from ulsbs import cli, config, container, toolchain
from ulsbs.ui import ANSI_ESCAPE_RE


class BuildPlanTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = self.root / "ulsbs-config.toml"
        self.config.write_text('songbooks = ["*.tex"]\nmultikey-books = true\n'
                               '[profiles.dev]\nvariants = ["default", "lyric"]\n', encoding="utf-8")
        (self.root / "songs_A5.tex").write_text(
            r"\documentclass[variants={default,lyric}]{ulsbs-songbook}", encoding="utf-8")
        (self.root / "notes.tex").write_text(r"\documentclass{article}", encoding="utf-8")
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        # Assert the early exit directly as well as checking the fixture tree.
        for action in ("project_run_lock", "setup_temp_dir", "run_self_in_container", "run_cmd",
                       "ensure_dir", "deploy_results", "run_jobs_parallel", "require_tools"):
            self.enterContext(patch.object(cli, action, side_effect=AssertionError(action)))
        self.enterContext(patch.object(config, "system_info", side_effect=AssertionError("resource probe")))
        self.enterContext(patch("ulsbs.lilypond_score_cache.clear_cache",
                                side_effect=AssertionError("cache clear")))

    def invoke(self, *args, plain=True):
        output_flags = ["--plain-output"] if plain else []
        with redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()) as stderr:
            status = cli.main([*output_flags, *args, str(self.root)])
        return status, stdout.getvalue(), stderr.getvalue()

    def test_json_is_unprobed_and_uses_actual_editions_and_outputs(self):
        before = {path.name: path.read_bytes() for path in self.root.iterdir()}
        with patch.object(toolchain.ToolRequirement, "probe", side_effect=AssertionError("tool probe")):
            status, stdout, stderr = self.invoke("--plan-json", "--profile", "dev", "--pull",
                                                 "--container-rebuild", "--clear-score-cache", "--no-midi")
        self.assertEqual((status, stderr), (0, ""))
        self.assertEqual({path.name: path.read_bytes() for path in self.root.iterdir()}, before)
        plan = json.loads(stdout)
        self.assertEqual(plan["schema_version"], 1)
        self.assertEqual(plan["compiler_environment"], "compiler-container")
        self.assertEqual(plan["actions_not_performed"], ["--pull", "--container-rebuild", "--clear-score-cache"])
        self.assertEqual(plan["setting_sources"]["variants"], ["profile 'dev'"])
        self.assertEqual(plan["setting_sources"]["midifiles"], ["CLI"])
        notes, songs = plan["books"]
        self.assertEqual(notes["unavailable_variants"], ["lyric"])
        self.assertEqual(notes["variants"], [{"name": "default", "multikey": "ineligible"}])
        self.assertEqual(songs["variants"], [{"name": "default", "multikey": "planned"},
                                            {"name": "lyric", "multikey": "ineligible"}])
        ordinary, lyric, multikey = songs["jobs"]
        self.assertEqual(ordinary["primary_output"], "songs_A5.pdf")
        self.assertIn("songs_A5.synctex.gz", ordinary["output_paths"])
        self.assertIn("audio/songs_A5", ordinary["output_paths"])
        self.assertNotIn("midi/songs_A5", ordinary["output_paths"])
        self.assertFalse(any(path.startswith("audio/") for path in lyric["output_paths"]))
        self.assertEqual(multikey["output_paths"], ["multikey/songs_A5_MULTIKEY_RANGES.json"])
        self.assertEqual(multikey["range_path_prefix"], "multikey/songs_A5_MULTIKEY_RANGE_")
        self.assertEqual({tool["name"] for tool in plan["tools"]["launcher"]}, {"git", "container engine"})
        tools = {tool["name"]: tool for tool in plan["tools"]["compiler"]}
        self.assertEqual(tools["qpdf"]["level"], "required")
        self.assertEqual(tools["context"]["alternatives"], ["contextjit"])
        self.assertEqual(tools["ffmpeg"]["level"], "conditional")

    def test_text_shows_empty_collection_intersections_and_disabled_companion(self):
        status, stdout, stderr = self.invoke("--plan", "--variants", "lyric")
        self.assertEqual((status, stderr), (0, ""))
        self.assertIn("notes.tex: <none selected>", stdout)
        self.assertIn("Unavailable: lyric", stdout)
        self.assertNotIn("qpdf", stdout)
        status, stdout, stderr = self.invoke("--plan", "--quick", "--no-synctex")
        self.assertEqual((status, stderr), (0, ""))
        self.assertIn("default (multikey: disabled)", stdout)
        self.assertIn("variants: quick", stdout)
        self.assertNotIn("songs_A5.synctex.gz", stdout)
        self.assertNotIn("pdftoppm", stdout)

    def test_text_reports_use_the_compiler_color_policy_without_changing_content(self):
        for mode, highlighted in (
            ("--plan", ("songs_A5.pdf", "compiler:", "lualatex", "[required]", "multikey-books")),
            ("--doctor", ("OK",)),
        ):
            with self.subTest(mode=mode), patch.object(container, "which", return_value="/bin/docker"):
                # StringIO behaves like a redirected stream. Simulate the compiler's
                # forwarded terminal mode to test color without depending on the runner.
                plain = self.invoke(mode, plain=False)
                self.assertEqual(plain[0], 0)
                self.assertNotRegex(plain[1], ANSI_ESCAPE_RE)
                with patch.dict(os.environ, {"ULSBS_INTERNAL_TERMINAL_OUTPUT": "1", "TERM": "xterm-256color"}):
                    status, colored, stderr = self.invoke(mode, plain=False)
                    for label in highlighted:
                        self.assertRegex(colored, rf"\x1b\[\d+;\d+m{re.escape(label)}\x1b\[0m")
                    self.assertEqual((status, ANSI_ESCAPE_RE.sub("", colored), stderr), plain)
                    self.assertEqual(self.invoke(mode), plain)
                    with patch.dict(os.environ, {"NO_COLOR": "1"}):
                        self.assertEqual(self.invoke(mode, plain=False), plain)
                    with patch.dict(os.environ, {"TERM": "dumb"}):
                        self.assertEqual(self.invoke(mode, plain=False), plain)

    def test_json_is_never_colored_even_when_terminal_supports_it(self):
        with patch.dict(os.environ, {"ULSBS_INTERNAL_TERMINAL_OUTPUT": "1", "TERM": "xterm-256color"}):
            self.assertEqual(self.invoke("--plan-json", plain=False), self.invoke("--plan-json"))

    def test_invalid_plans_fail_without_json_or_probes(self):
        (self.root / "songs_A5_MODIFIED.tex").write_text(r"\documentclass{article}", encoding="utf-8")
        status, stdout, stderr = self.invoke("--plan-json")
        self.assertEqual((status, stdout), (1, ""))
        self.assertIn("Output filename collision", stderr)
        status, stdout, stderr = self.invoke("--plan-json", "--deploy-last")
        self.assertEqual((status, stdout), (1, ""))
        self.assertIn("cannot be used with shell or deploy-only", stderr)
        self.config.write_text("shell = true\n", encoding="utf-8")
        status, stdout, stderr = self.invoke("--doctor")
        self.assertEqual((status, stdout), (1, ""))
        self.assertIn("cannot be used with shell or deploy-only", stderr)

    def test_doctor_checks_launcher_not_host_compiler_for_container_target(self):
        with patch.object(container, "which", side_effect=lambda command: "/bin/podman" if command == "podman" else None), \
                patch.object(toolchain, "which", side_effect=AssertionError("wrong environment")):
            status, stdout, stderr = self.invoke("--doctor")
            self.assertEqual((status, stderr), (0, ""))
            self.assertIn("container engine [required]: OK (podman)", stdout)
            self.assertIn("qpdf [required]: not checked (inside image)", stdout)
            self.assertIn("daemon and image readiness were not checked", stdout)
            status, stdout, stderr = self.invoke("--doctor", "--container-engine", "docker")
            self.assertEqual((status, stderr), (1, ""))
            self.assertIn("Docker executable not found", stdout)

    def test_doctor_reports_all_missing_requirements_and_nonfatal_extras(self):
        def find(command):
            return f"/bin/{command}" if command in {"lualatex", "lilypond", "lilypond-book", "contextjit"} else None

        with patch.object(toolchain, "which", side_effect=find), \
                patch.object(toolchain.importlib.metadata, "version", return_value="10.0.0"), \
                patch.object(toolchain, "qpdf_version", side_effect=FileNotFoundError("qpdf missing")) as version:
            status, stdout, stderr = self.invoke("--doctor", "--no-container", "--no-multikey")
            self.assertEqual((status, stderr), (0, ""))
            self.assertIn("context [optional]: OK (/bin/contextjit)", stdout)
            self.assertIn("pdftoppm [optional]: unavailable", stdout)
            self.assertIn("ffmpeg [conditional]: unavailable", stdout)
            version.assert_not_called()
            with patch.dict(os.environ, {"ULSBS_INTERNAL_RUNNING_IN_CONTAINER": "1"}), \
                    patch.object(toolchain.importlib.metadata, "version", side_effect=toolchain.importlib.metadata.PackageNotFoundError):
                status, stdout, stderr = self.invoke("--doctor")
            self.assertEqual((status, stderr), (1, ""))
            self.assertIn("current-container", stdout)
            self.assertIn("pikepdf [required]: unavailable", stdout)
            self.assertIn("qpdf [required]: unavailable", stdout)
            version.assert_called_once_with()
