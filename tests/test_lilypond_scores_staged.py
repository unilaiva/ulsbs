# SPDX-FileCopyrightText: 2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Mocked supplemental score scheduling, ownership, and synchronous parity tests."""

import copy
import io
import json
import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ulsbs import lilypond_scores as scores
from ulsbs.engine_assets import EngineAssets
from ulsbs.timing import Timings, collect, measure


class StagedScoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ulsbs staged scores ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.job = SimpleNamespace(compile_dir=self.root)
        self.ui = Mock()
        self.ui.fmt_doc.return_value = "[book]"
        self.emit = Mock()
        self.addCleanup(self.ui.warning_line.assert_not_called)
        source = self.root / "original.ly"
        source.write_text("theMelody = { c'1 }\n")
        self.score = scores.Score("score", source, ("original-1",), 0, None)
        self.prepared = {"score": self.score}
        self.request = {
            "snippet_id": "score", "layer_prefix": "ulsbs:transpose:v1:id:song:o01",
            "song_id": "song", "title": "Song", "key": {"letter": 0, "pitch": 0, "minor": 0},
            "targets": [{"letter": letter, "pitch": pitch} for pitch, letter in enumerate(
                (0, 1, 1, 2, 2, 3, 3, 4, 5, 5, 6, 6))],
        }

    def write_requests(self, requests):
        """Write the private draft-pass request envelope."""
        (self.root / "book.ulsbs-scores.json").write_text(json.dumps({
            "schema_version": 1, "requests": requests,
        }))

    def output(self):
        """Read final artifacts, excluding the intentionally variable wall time."""
        report = json.loads((self.root / "book.ulsbs-score-results.json").read_text())
        self.assertGreaterEqual(report.pop("elapsed_seconds"), 0)
        return report, (self.root / "book.ulsbs-score-variants.tex").read_text()

    def selection_request(self, graphic, **changes):
        return {"file": "book.tex", "graphic": graphic, "title": "Selected",
                "key": self.request["key"], "target": {"letter": 1, "pitch": 1, "minor": 0}} | changes

    def write_selection(self, requests, fragments=()):
        (self.root / "book.ulsbs-lilypond-systems.json").write_text(json.dumps(list(fragments)))
        (self.root / "book.ulsbs-selection-scores.json").write_text(json.dumps({
            "schema_version": 1, "requests": requests,
        }))

    def test_serial_and_out_of_order_staged_outputs_match_with_exact_dedup(self):
        sidecar = self.score.source.with_suffix(".ulsbs-boundaries")
        sidecar.write_text("0 0 3/4 0\n")
        self.prepared["score"] = replace(self.score, boundaries=scores._boundaries(sidecar))
        duplicate = copy.deepcopy(self.request)
        duplicate["layer_prefix"] = "ulsbs:transpose:v1:id:song:o02"
        # Extra metadata is deliberately absent from the historical rendered key.
        duplicate["targets"][1]["extra"] = "must not cause another engraving"
        respelled = copy.deepcopy(self.request)
        respelled["layer_prefix"] = "ulsbs:transpose:v1:id:song:o03"
        respelled["targets"][1]["letter"] = 0
        self.write_requests([self.request, None, {"snippet_id": "missing"}, duplicate, respelled])

        for verbose in (False, True):
            outputs, messages, diagnostics, executions = [], [], [], []
            for staged in (False, True):
                self.ui.reset_mock()
                self.emit.reset_mock()
                calls = []
                private_stats = {}

                def engrave(score, key, target, signed, offset, dimensions, directory,
                            env, include_args, *, fingerprint, statistics,
                            calls=calls, private_stats=private_stats):
                    with measure("scores.candidate"):
                        self.assertEqual(fingerprint, "fingerprint")
                        self.assertEqual(dimensions, ((100, 50),))
                        self.assertNotIn("extra", target)
                        chain = (offset, target["letter"])
                        private_stats.setdefault(chain, statistics)
                        self.assertIs(private_stats[chain], statistics)
                        calls.append((offset, target["letter"], signed))
                        if offset == 3:
                            statistics.cache_hits += 1
                        else:
                            statistics.engravings += 1
                        failure = (offset == 2 or (offset == 1 and signed != 13)
                                   or (offset == 7 and signed == -5))
                        stem = f"variant-{offset}-{target['letter']}-{signed}"
                        return (None if failure else stem, "unplayable" if failure else None,
                                stem + ".log")

                with patch.object(scores, "time", SimpleNamespace(perf_counter=lambda: 0)), \
                        patch.object(scores, "_dimensions", return_value=(100, 50)), \
                        patch.object(scores.cache, "toolchain_fingerprint", return_value="tools") as tools, \
                        patch.object(scores.cache, "source_fingerprint", return_value="fingerprint") as source, \
                        patch.object(scores, "_engrave", side_effect=engrave):
                    parent = Timings()
                    with collect(parent):
                        if staged:
                            batch = scores.prepare_score_batch(
                                self.ui, self.job, "book", self.prepared, {}, [], emit=self.emit, verbose=verbose)
                            self.assertEqual(len(batch.chains), 12)
                            self.assertEqual(calls, [])
                            self.ui.assert_not_called()
                            self.ui.debug_line.assert_not_called()
                            self.emit.assert_not_called()
                            source.assert_called_once()
                            tools.assert_called_once()
                            before = list(self.ui.mock_calls)
                            # Complete in reverse submission order on worker threads.
                            with ThreadPoolExecutor(max_workers=1) as pool:
                                for task in reversed(batch.chains):
                                    child = Timings()

                                    def run(task=task, child=child):
                                        with collect(child):
                                            task()

                                    pool.submit(run).result()
                                    self.assertGreater(child.stages["scores.candidate"]["calls"], 0)
                            self.assertEqual(parent.stages, {})
                            self.assertEqual(self.ui.mock_calls, before)
                            self.emit.assert_not_called()
                            logs = batch.assemble()
                            self.assertIsInstance(logs, tuple)
                        else:
                            scores.generate_scores(self.ui, self.job, "book", self.prepared,
                                                    {}, [], emit=self.emit, verbose=verbose)
                            self.assertEqual(parent.stages["scores.generate"]["calls"], 1)
                    self.assertEqual(len({id(value) for value in private_stats.values()}), 12)
                outputs.append(tuple((self.root / f"book.ulsbs-score-{name}").read_bytes()
                                     for name in ("results.json", "variants.tex")))
                messages.append(self.ui.mock_calls)
                diagnostics.append(self.emit.call_args_list)
                executions.append(calls)
            self.assertEqual(outputs[0], outputs[1])
            self.assertEqual(messages[0], messages[1])
            self.assertEqual(diagnostics[0], diagnostics[1])
            self.assertNotEqual(executions[0], executions[1])
            report, dispatch = self.output()
            self.assertEqual(report["attempts"], 19)
            self.assertEqual((report["engravings"], report["cache_hits"]), (18, 1))
            self.assertEqual((report["successful_offsets"], report["fallback_offsets"]), (30, 3))
            # Include shared/cache-hit logs in result order; omit failed attempts, even before a success.
            accepted = tuple(self.root / f"variant-{offset}-{letter}-{signed}.log"
                             for first_letter in (1, 1, 0)
                             for offset, letter, signed in (
                                 (1, first_letter, 13), (3, 2, 3), (4, 2, 4), (5, 3, 5), (6, 3, 6),
                                 (7, 4, 7), (8, 5, -4), (9, 5, -3), (10, 6, -2), (11, 6, -1)))
            self.assertEqual(logs, accepted)
            self.assertEqual(dispatch.count(r"\endcsname"), 30)
            self.assertTrue(all(record["cache_eligible"] for record in report["scores"]))
            for record in report["scores"]:
                self.assertEqual(record["boundaries"], [["0", "0", "3/4", "0"]])
                for offset, expected in ((1, [1, -11, 13]), (2, [2, -10, 14]), (7, [-5, 7])):
                    self.assertEqual([attempt["interval"] for attempt in record["offsets"][offset - 1]["attempts"]],
                                     expected)
            for letter in (0, 1):
                self.assertEqual([signed for offset, spelling, signed in executions[1]
                                  if offset == 1 and spelling == letter], [1, -11, 13])

    def test_selection_order_and_recorder_audit(self):
        # Two child jobs, one of which captures once for two targets. List the
        # systems out of order: binding order follows requests, indices do not.
        fragments = {"two": ("two-1", "two-2"), "one": ("one-1",)}
        for stem, graphics in fragments.items():
            (self.root / f"{stem}-systems.tex").write_text("\n".join(
                rf"\includegraphics{{{graphic}}}" for graphic in graphics))
            (self.root / f"{stem}.ly").write_text(
                '\\include "ulsbs-include-head.ly"\n'
                "theMelody = { c'1 }\n"
                '\\include "ulsbs-include-tail-notab-nolyrics.ly"\n')
        first = self.selection_request("two-2")
        self.write_selection([
            first, self.selection_request("one-1"), self.selection_request("two-1"), first,
            self.selection_request("two-1", target={"letter": 4, "pitch": 7, "minor": 0}),
        ], (f"{stem}-systems.tex" for stem in fragments))

        with EngineAssets().ly_dir() as bundled:
            assets = shutil.copytree(bundled, self.root / "ulsbs-assets/ly")
        toolchain = scores.cache.ToolchainFingerprint("a" * 64, self.root / "installed")
        boundaries = (("0", "0", "1/2", "0"), ("1/2", "0", "1", "0"))
        (self.root / "fixture.boundaries").write_text("\n".join(" ".join(row) for row in boundaries))
        captured = scores._boundaries(self.root / "fixture.boundaries")
        recorder = assets / "ulsbs-score-boundaries.ily"
        original = recorder.read_bytes()

        for audited in (True, False):
            with self.subTest(audited=audited):
                recorder.write_bytes(original if audited else original + b"\n#(define unaudited #t)\n")
                observed = []
                for reverse in (False, True):
                    self.emit.reset_mock()
                    calls = []

                    def capture(score, stem, directory, env, include_args):
                        self.assertEqual(score.source.stem, "two")
                        calls.append("capture")
                        # Exercise the actual dependency audit on the capture source.
                        stem.parent.mkdir(parents=True, exist_ok=True)
                        stem.with_suffix(".ly").write_text(score.source.read_text() + scores._BOUNDARY_INCLUDE)
                        return captured

                    def engrave(score, key, target, signed, offset, dimensions, directory,
                                env, include_args, *, fingerprint, statistics):
                        stem = score.source.stem
                        calls.append((stem, signed))
                        self.assertEqual(fingerprint is not None, audited or stem == "one")
                        self.assertEqual(score.boundaries, captured if stem == "two" else ())
                        self.assertEqual(score.capture_boundaries, stem == "two")
                        self.assertEqual(dimensions, ((100, 50),) * len(score.graphics))
                        self.assertEqual(target, {"letter": 1 if offset == 1 else 4, "pitch": offset, "minor": 0})
                        graphic = f"{stem}-alt-{signed}"
                        reason = f"rejected {signed}" if offset == 7 or (stem == "two" and signed != 13) else None
                        return None if reason else graphic, reason, graphic + ".log"

                    with patch.object(scores, "_dimensions", return_value=(100, 50)), \
                            patch.object(scores.cache, "toolchain_fingerprint", return_value=toolchain), \
                            patch.object(scores, "_capture_selection_boundaries", side_effect=capture), \
                            patch.object(scores, "_engrave", side_effect=engrave):
                        batch = scores.prepare_selection_score_batch(
                            self.ui, self.job, "book", {}, ["-I", str(assets)], emit=self.emit)
                        self.assertEqual(len(batch.chains), 2)
                        self.assertEqual(calls, [])
                        batch.results_path.unlink(missing_ok=True)
                        with ThreadPoolExecutor(max_workers=1) as pool:
                            for task in reversed(batch.chains) if reverse else batch.chains:
                                pool.submit(task).result()
                        self.emit.assert_not_called()
                        self.assertFalse(batch.results_path.exists())
                        logs = batch.assemble()
                    two_calls = ["capture", ("two", 1), ("two", -11), ("two", 13), ("two", -5), ("two", 7)]
                    one_calls = [("one", 1)]
                    self.assertEqual(calls, one_calls + two_calls if reverse else two_calls + one_calls)
                    dispatch = (self.root / "book.ulsbs-selection-score-variants.tex").read_bytes()
                    observed.append((batch.results_path.read_bytes(), dispatch, logs, self.emit.call_args_list))
                self.assertEqual(observed[0], observed[1])
                report, dispatch, logs, warnings = observed[1]
                self.assertEqual(logs, (self.root / "two-alt-13.log", self.root / "one-alt-1.log"))
                self.assertEqual(dispatch.decode(), scores._minimum_scale_tex() + "\n".join((
                    r"\expandafter\def\csname ULSelectionScore:0-0-0-1-1:two-2\endcsname{two-alt-13-2}",
                    r"\expandafter\def\csname ULSelectionScore:0-0-0-1-1:two-1\endcsname{two-alt-13-1}",
                    r"\expandafter\def\csname ULSelectionScore:0-0-0-1-1:one-1\endcsname{one-alt-1-1}", "",
                )))
                multi, single, fallback = json.loads(report)["scores"]
                for record in (multi, fallback):
                    self.assertEqual(record["boundaries"], [list(row) for row in boundaries])
                    self.assertEqual(record["cache_eligible"], audited)
                    self.assertTrue(record["capture_log"].endswith("/original.log"))
                self.assertIsNone(single["capture_log"])
                self.assertEqual(single["boundaries"], [])
                self.assertTrue(single["cache_eligible"])
                success, = multi["offsets"]
                self.assertEqual((success["status"], success["reason"]), ("transposed", None))
                self.assertEqual([attempt["reason"] for attempt in success["attempts"]],
                                 ["rejected 1", "rejected -11", None])
                failure, = fallback["offsets"]
                self.assertEqual((failure["offset"], failure["status"], failure["reason"]),
                                 (7, "fallback", "rejected 7"))
                self.assertEqual([attempt["interval"] for attempt in failure["attempts"]], [-5, 7])
                self.assertNotIn("graphic", failure)
                self.assertEqual(len(warnings), 1)

    def test_malformed_envelopes_use_policy_header_without_work(self):
        for payload in ("{\ninvalid", "[]", '{"schema_version": 42, "requests": []}',
                        '{"schema_version": 1, "requests": {}}'):
            for mode in ("score", "selection-score"):
                with self.subTest(payload=payload, mode=mode):
                    self.emit.reset_mock()
                    path = self.root / f"book.ulsbs-{mode}s.json"
                    path.write_text(payload)
                    with patch.object(scores.cache, "toolchain_fingerprint") as tools:
                        if mode == "score":
                            batch = scores.prepare_score_batch(self.ui, self.job, "book", self.prepared,
                                                               {}, [], emit=self.emit)
                        else:
                            batch = scores.prepare_selection_score_batch(self.ui, self.job, "book", {}, [],
                                                                         emit=self.emit)
                        tools.assert_not_called()
                    self.assertEqual(batch.chains, ())
                    self.assertEqual(batch.assemble(), ())
                    self.assertEqual(json.loads(batch.results_path.read_bytes())["scores"], [])
                    self.assertEqual((self.root / f"book.ulsbs-{mode}-variants.tex").read_bytes(),
                                     scores._minimum_scale_tex().encode())
                    self.emit.assert_called_once()
                    warning = self.emit.call_args.args[0]
                    self.assertEqual((warning.category, warning.file), ("requests", path))
                    self.assertEqual((warning.line, warning.column), (2, 1) if payload.startswith("{\n") else (None, None))

    def test_unsupported_selection_is_not_a_multikey_request(self):
        custom = "custom or unrecognized score structure"
        invalid_targets = [*self.request["targets"]]
        invalid_targets[0] = {"letter": 0, "pitch": 1}
        self.write_requests([None, {"snippet_id": []}, {**self.request, "targets": invalid_targets}, self.request])
        self.prepared["score"] = replace(self.score, unsupported=custom)
        selection = self.selection_request("original-1")
        self.write_selection([None, {**selection, "target": {"letter": 1, "pitch": 1, "minor": 1}}, selection],
                             ["original-systems.tex"])
        (self.root / "original-systems.tex").write_text(r"\includegraphics{original-1}")
        with patch.object(scores, "_dimensions", return_value=(100, 50)) as dimensions, \
                patch.object(scores.cache, "toolchain_fingerprint", return_value=None), \
                patch.object(scores.cache, "source_fingerprint") as fingerprint, \
                patch.object(scores, "_engrave") as engrave:
            multikey = scores.prepare_score_batch(
                self.ui, self.job, "book", self.prepared, {}, [], emit=self.emit)
            self.assertEqual(multikey.chains, ())
            self.assertEqual(multikey.assemble(), ())
            self.assertEqual(dimensions.call_count, 2)  # Multikey validates even original-only graphics.
            fingerprint.assert_not_called()
            dimensions.reset_mock()
            batch = scores.prepare_selection_score_batch(self.ui, self.job, "book", {}, [], emit=self.emit)
            task, = batch.chains
            task()  # A matched but custom score falls back during ordinary child preparation.
            self.assertEqual(batch.assemble(), ())
            dimensions.assert_not_called()
            fingerprint.assert_not_called()
            engrave.assert_not_called()
        multilayer, dispatch = self.output()
        self.assertEqual(dispatch, scores._minimum_scale_tex())
        self.assertEqual(multilayer["fallback_offsets"], 22)
        for record, reason in zip(multilayer["scores"], ("invalid target key metadata", custom), strict=True):
            self.assertFalse(record["cache_eligible"])
            self.assertEqual([outcome["offset"] for outcome in record["offsets"]], list(range(1, 12)))
            self.assertTrue(all(outcome["reason"] == reason and outcome["attempts"] == []
                                for outcome in record["offsets"]))
        invalid, mode_change, unsupported = json.loads(batch.results_path.read_bytes())["scores"]
        for record, reason in ((invalid, "invalid source or target key metadata"),
                               (mode_change, "changing arithmetic mode is unsupported"),
                               (unsupported, custom)):
            outcome, = record["offsets"]
            self.assertEqual((outcome["attempts"], outcome["status"], outcome["reason"]), ([], "fallback", reason))
            self.assertNotIn("cache_eligible", record)
            self.assertNotIn("boundaries", record)
        self.assertNotIn("capture_log", mode_change)
        self.assertIsNone(unsupported["capture_log"])

    def test_real_candidate_path_keeps_tool_output_and_verbose_diagnostics_private(self):
        self.write_requests([self.request])

        def command(args, *, stdout_path, **kwargs):
            self.assertEqual(args[0], "lilypond")
            self.assertFalse(kwargs["check"])
            self.assertEqual(kwargs["env"]["LC_ALL"], "C")
            stdout_path.write_text("private compiler diagnostic\n")
            return SimpleNamespace(returncode=1)

        with patch.object(scores, "_dimensions", return_value=(100, 50)), \
                patch.object(scores.cache, "toolchain_fingerprint", return_value=None), \
                patch.object(scores.cache, "source_fingerprint", return_value=None), \
                patch.object(scores, "run_cmd", side_effect=command) as tool:
            batch = scores.prepare_score_batch(
                self.ui, self.job, "book", self.prepared, {}, [], emit=self.emit, verbose=True)
            self.ui.reset_mock()
            stdout = io.StringIO()
            with redirect_stdout(stdout), ThreadPoolExecutor(max_workers=4) as pool:
                for future in [pool.submit(task) for task in batch.chains]:
                    future.result()
            self.assertEqual(stdout.getvalue(), "")
            self.assertEqual(self.ui.mock_calls, [])
            self.emit.assert_not_called()
            self.assertEqual(tool.call_count, 28)
            self.assertFalse((self.root / "book.ulsbs-score-results.json").exists())
            self.assertEqual(batch.assemble(), ())
        report, dispatch = self.output()
        self.assertFalse(report["scores"][0]["cache_eligible"])
        self.assertEqual(report["attempts"], 28)
        self.assertEqual(report["fallback_offsets"], 11)
        self.assertEqual(dispatch, scores._minimum_scale_tex())
        self.assertEqual(self.ui.debug_line.call_count, 29)
        self.emit.assert_called_once()

    def test_empty_batch_still_requires_assembly_to_write_results(self):
        self.write_requests([])
        with patch.object(scores.cache, "toolchain_fingerprint") as tools:
            batch = scores.prepare_score_batch(self.ui, self.job, "book", {}, {}, [], emit=self.emit)
            self.assertEqual(batch.chains, ())
            tools.assert_not_called()
            self.assertEqual(batch.results_path, self.root / "book.ulsbs-score-results.json")
            self.assertFalse(batch.results_path.exists())
            self.assertEqual(batch.assemble(), ())
        report, dispatch = self.output()
        self.assertEqual(report["scores"], [])
        self.assertEqual(report["attempts"], 0)
        self.assertEqual(dispatch, scores._minimum_scale_tex())

    def test_child_exceptions_escape_without_parent_finalization(self):
        self.write_requests([self.request])
        with patch.object(scores, "_dimensions", return_value=(100, 50)), \
                patch.object(scores.cache, "toolchain_fingerprint", return_value=None), \
                patch.object(scores.cache, "source_fingerprint", return_value=None), \
                patch.object(scores, "_engrave", side_effect=RuntimeError("child failed")):
            batch = scores.prepare_score_batch(
                self.ui, self.job, "book", self.prepared, {}, [], emit=self.emit)
            task = batch.chains[0]
            with self.assertRaisesRegex(RuntimeError, "child failed"):
                task()
            self.assertFalse((self.root / "book.ulsbs-score-results.json").exists())
            with self.assertRaisesRegex(RuntimeError, "child failed"):
                scores.generate_scores(self.ui, self.job, "book", self.prepared, {}, [], emit=self.emit)
