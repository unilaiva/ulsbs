# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Exercise the converter's process and output contracts without media tools."""

from __future__ import annotations

import io
import signal
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from ulsbs.tools import midi2audio


COPY_AUDIO = (
    "from pathlib import Path; import sys; audio = sys.stdin.buffer.read(); "
    "[Path(p).write_bytes(audio) for p in sys.argv[1:]]"
)


class Midi2AudioTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.midi = self.root / "test song.mid"
        self.sf2 = self.root / "test font.sf2"
        self.midi.touch()
        self.sf2.touch()
        self.wav = self.midi.with_suffix(".wav")
        self.raw = self.midi.with_suffix(".RAWRENDER.wav")
        self.wav.write_bytes(b"old complete audio")
        self.opts = midi2audio.Options(want_wav=True, want_raw=True, force=True)

    def convert_with_doubles(self, producer: str, consumer: str) -> None:
        def encode_command(kinds, paths, loudnorm_filter, opts):
            return [sys.executable, "-c", consumer, *(str(paths[k]) for k in kinds)]

        with (
            patch.object(midi2audio, "_fluidsynth_cmd", return_value=[sys.executable, "-c", producer]),
            patch.object(midi2audio, "_build_multi_output_ffmpeg", side_effect=encode_command),
        ):
            midi2audio._process_one_midi(self.midi, self.opts, self.sf2)

    def assert_original_outputs(self) -> None:
        self.assertEqual(self.wav.read_bytes(), b"old complete audio")
        self.assertEqual(set(self.root.iterdir()), {self.midi, self.sf2, self.wav})

    def test_failed_producer_is_not_masked_by_successful_consumer(self) -> None:
        # More stderr than a pipe buffer also tests that diagnostics cannot block audio.
        producer = (
            "import signal, sys; getattr(signal, 'alarm', lambda _: None)(5); "
            "sys.stderr.write('x' * 131072 + '\\nsynth diagnostic\\n'); "
            "sys.stdout.buffer.write(b'partial audio'); sys.exit(7)"
        )
        consumer = (
            "from pathlib import Path; import sys; audio = sys.stdin.buffer.read(); "
            "assert audio == b'partial audio'; "
            "[Path(p).write_bytes(audio) for p in sys.argv[1:]]"
        )
        with self.assertRaises(midi2audio.Midi2AudioError) as failure:
            self.convert_with_doubles(producer, consumer)
        message = str(failure.exception)
        self.assertIn("fluidsynth failed with status 7", message)
        self.assertIn("synth diagnostic", message)
        self.assertNotIn("ffmpeg failed", message)
        self.assert_original_outputs()

    def test_failed_consumer_preserves_outputs_even_if_producer_succeeds(self) -> None:
        consumer = (
            "from pathlib import Path; import sys; sys.stdin.buffer.read(); "
            "Path(sys.argv[1]).write_bytes(b'incomplete'); "
            "sys.stderr.write('encoder diagnostic\\n'); sys.exit(8)"
        )
        with self.assertRaisesRegex(midi2audio.Midi2AudioError, r"ffmpeg failed with status 8") as failure:
            self.convert_with_doubles("print('audio')", consumer)
        self.assertIn("encoder diagnostic", str(failure.exception))
        self.assertNotIn("fluidsynth failed", str(failure.exception))
        self.assert_original_outputs()

    @unittest.skipUnless(hasattr(signal, "SIGPIPE"), "requires POSIX SIGPIPE")
    def test_early_consumer_failure_reports_secondary_broken_pipe(self) -> None:
        producer = (
            "import os, signal; signal.alarm(5); signal.signal(signal.SIGPIPE, signal.SIG_DFL)\n"
            "while True: os.write(1, b'x' * 65536)"
        )
        consumer = "import sys; sys.stderr.write('cannot encode\\n'); sys.exit(9)"
        with self.assertRaises(midi2audio.Midi2AudioError) as failure:
            self.convert_with_doubles(producer, consumer)
        message = str(failure.exception)
        self.assertTrue(message.startswith("ffmpeg failed with status 9"))
        self.assertIn("fluidsynth lost its output pipe", message)
        self.assertIn("cannot encode", message)
        self.assert_original_outputs()

    def test_success_installs_all_formats_and_cleans_staging(self) -> None:
        self.convert_with_doubles("print('new complete audio')", COPY_AUDIO)
        self.assertEqual(self.wav.read_bytes(), b"new complete audio\n")
        self.assertEqual(self.raw.read_bytes(), self.wav.read_bytes())
        self.assertEqual(set(self.root.iterdir()), {self.midi, self.sf2, self.wav, self.raw})

    def test_failed_cover_process_cannot_replace_previous_audio(self) -> None:
        self.opts.want_mp3 = True
        self.opts.tag_image = self.root / "cover.png"

        def fail_cover(cmd, opts, *, capture_stderr):
            mp3 = Path(cmd[cmd.index("-i") + 1])
            self.assertEqual(mp3.read_bytes(), b"new audio\n")
            self.assertEqual(self.wav.read_bytes(), b"old complete audio")
            Path(cmd[-1]).write_bytes(b"partial cover remux")
            raise subprocess.CalledProcessError(1, cmd)

        with patch.object(midi2audio, "_run_verbose", side_effect=fail_cover):
            with self.assertRaises(subprocess.CalledProcessError):
                self.convert_with_doubles("print('new audio')", COPY_AUDIO)
        self.assert_original_outputs()

    def test_analysis_failure_keeps_stderr_and_stops_before_encode(self) -> None:
        self.opts.two_pass = True
        producer = [sys.executable, "-c", "print('input audio')"]
        analyzer = [sys.executable, "-c", (
            "import sys; sys.stdin.buffer.read(); "
            "sys.stderr.write('analysis diagnostic\\n'); sys.exit(6)"
        )]

        with (
            patch.object(midi2audio, "_fluidsynth_cmd", return_value=producer),
            patch.object(midi2audio, "_ffmpeg_base_args", return_value=analyzer),
            patch.object(midi2audio, "_build_multi_output_ffmpeg") as encode,
        ):
            with self.assertRaisesRegex(midi2audio.Midi2AudioError, r"ffmpeg failed with status 6") as failure:
                midi2audio._process_one_midi(self.midi, self.opts, self.sf2)
        self.assertIn("analysis diagnostic", str(failure.exception))
        encode.assert_not_called()
        self.assert_original_outputs()

    def test_two_pass_dry_run_shows_both_commands_without_processes_or_media(self) -> None:
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            redirect_stdout(stdout), redirect_stderr(stderr),
            patch.object(midi2audio, "_check_deps", side_effect=AssertionError("dependency check")),
            patch.object(midi2audio.subprocess, "Popen", side_effect=AssertionError("media process")),
            patch.object(midi2audio.json, "loads", side_effect=AssertionError("analysis parsing")),
            patch.object(midi2audio.tempfile, "TemporaryDirectory", side_effect=AssertionError("staging")),
        ):
            status = midi2audio.main([
                "-2", "-n", "-w", "-m", "--tag-image", "cover.png", "-s", str(self.sf2), str(self.midi),
            ])
        self.assertEqual(status, 0, stderr.getvalue())
        analysis, encode = stdout.getvalue().splitlines()
        for line in (analysis, encode):
            self.assertTrue(line.startswith("+ fluidsynth "))
            self.assertIn(" | ffmpeg ", line)
        self.assertIn("print_format=json", analysis)
        self.assertIn("-f null -", analysis)
        for operand in ("measured_I", "measured_LRA", "measured_TP", "measured_thresh", "offset"):
            self.assertIn(f"{operand}=<from analysis>", encode)
        self.assertIn(str(self.wav), encode)
        self.assertIn(str(self.midi.with_suffix(".mp3")), encode)
        self.assert_original_outputs()
