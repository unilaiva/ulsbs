# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Exercise the compiler argument boundary and the selected project mounts."""

import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

from ulsbs import cli, container
from ulsbs.config import build_config
from ulsbs.constants import CONFIG_FILENAME
from ulsbs.jobs import build_job_basename, build_job_queue
from ulsbs.ui import UI


class CompilerInvocationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.host = self.base / "host"
        self.worker = self.base / "worker"
        for root in (self.host, self.worker):
            root.mkdir()
        self.ui = UI(use_colors=False, use_spinner=False)
        self.parser = cli.build_arg_parser(self.ui)

    def configure(self, invocation, *, worker=False):
        project = invocation.project
        return build_config(
            args_ns=invocation.options, profile=invocation.options.profile,
            config_path=project.config_file, env={"ULSBS_VERBOSE": "true"},
            runtime_project_paths=project, runtime_in_container=worker, runtime_unique_id="test",
            delegated_documents=invocation.delegated_documents,
        )

    def round_trip(self, argv):
        host = cli.normalize_invocation(self.parser.parse_args(argv), cwd=self.base, delegated=False)
        host_config = self.configure(host)
        forwarded = host.container_arguments(host_config.songbooks)
        worker = cli.normalize_invocation(self.parser.parse_args(forwarded), cwd=self.worker, delegated=True)
        worker_config = self.configure(worker, worker=True)

        def editions(cfg):
            project = cfg.runtime.project_paths
            jobs = build_job_queue(songbooks=cfg.songbooks, variants=cfg.variants,
                                   multikey_books=cfg.multikey_books, output_options=cfg.output_options,
                                   temp_dir=project.temp_dir)
            return [(job.doc_tex_abs.relative_to(project.project_root), build_job_basename(job)) for job in jobs]

        self.assertEqual(editions(host_config), editions(worker_config))
        self.assertEqual(worker.project.project_root, self.worker)
        self.assertEqual(worker.options.profile, host.options.profile)
        self.assertEqual(worker_config.variants, host_config.variants)
        return host_config, worker_config, forwarded

    def test_explicit_option_values_are_not_rewritten_as_positionals(self):
        # A profile value identical to an absolute document used to be rebased
        # along with it. '--' also protects the rebased, option-looking filename.
        doc = "--draft book.tex"
        profile = str(self.host / doc)
        for root in (self.host, self.worker):
            (root / doc).write_text(r"\documentclass{article}")
            (root / CONFIG_FILENAME).write_text(
                f'songbooks = ["not-selected.tex"]\n[profiles."{profile}"]\nno-json = true\n'
            )
        host, worker, forwarded = self.round_trip(
            ["-p", profile, "--plain-output", "-q", "--no-synctex", "--", profile]
        )
        self.assertEqual(forwarded[-2:], ["--", doc])
        for flag in (f"--profile={profile}", "--plain-output", "--no-synctex"):
            self.assertIn(flag, forwarded)
        self.assertEqual(host.songbooks, (self.host / doc,))
        self.assertEqual(worker.songbooks, (self.worker / doc,))
        self.assertFalse(worker.synctex)
        self.assertFalse(worker.json)

    def test_project_selectors_pin_the_host_glob_even_with_nested_config(self):
        source = Path("nested/book.tex")
        for root in (self.host, self.worker):
            (root / source.parent).mkdir()
            (root / source).write_text(r"\documentclass{article}")
            (root / source.parent / CONFIG_FILENAME).write_text('variants = ["lyric"]\n')
            # Only the host can expand this absolute pattern. The worker
            # verifies the exact relative source selected at the host root.
            (root / CONFIG_FILENAME).write_text(
                f'songbooks = ["{self.host}/nested/*.tex"]\n'
                f'[profiles."{self.host}"]\nno-json = true\n'
                f'[profiles."{self.host / CONFIG_FILENAME}"]\nno-json = true\n'
            )
        for selector in (self.host, self.host / CONFIG_FILENAME):
            with self.subTest(selector=selector):
                token = str(selector)
                _, cfg, forwarded = self.round_trip(["--profile", token, token])
                self.assertIn(f"--profile={token}", forwarded)
                self.assertNotIn(token, forwarded)
                self.assertEqual(cfg.songbooks, (self.worker / source,))
                self.assertFalse(cfg.json)

    def test_music_layout_diagnostics_preserves_profile_or_explicit_choice_in_container(self):
        flags = ("--music-layout-diagnostics", "--no-music-layout-diagnostics")
        for root in (self.host, self.worker):
            (root / CONFIG_FILENAME).write_text("[profiles.dev]\nmusic-layout-diagnostics = true\n")
        for options, expected in (([], True), ([flags[0]], True), ([flags[1]], False)):
            with self.subTest(options=options):
                host, worker, forwarded = self.round_trip(["--profile", "dev", *options, str(self.host)])
                self.assertIs(host.music_layout_diagnostics, expected)
                self.assertIs(worker.music_layout_diagnostics, expected)
                self.assertEqual([arg for arg in forwarded if arg in flags], options)

    def test_delegation_pins_an_empty_selection(self):
        (self.host / CONFIG_FILENAME).touch()
        (self.worker / CONFIG_FILENAME).write_text('songbooks = ["irrelevant.tex"]\n')
        _, cfg, forwarded = self.round_trip([str(self.host)])
        self.assertEqual(cfg.songbooks, ())
        self.assertNotIn("--", forwarded)

    def test_source_links_and_resolved_temp_are_mounted_at_selected_paths(self):
        source = self.host / "local.tex"
        source.write_text(r"\documentclass{article}")
        external = self.base / "external source.tex"
        external.write_text(r"\documentclass{article}")
        internal_link = self.host / "internal link.tex"
        internal_link.symlink_to(source.name)
        outside_link = self.host / "external link.tex"
        outside_link.symlink_to(external)
        temp = self.base / "real-temp"
        temp.mkdir()
        (self.host / "temp").symlink_to(temp, target_is_directory=True)
        (self.host / CONFIG_FILENAME).write_text('songbooks = ["*link.tex"]\n')

        # Replicate what the mounted worker sees: the internal link remains
        # reachable through the root bind; the external bind exposes the file.
        (self.worker / source.name).write_text(source.read_text())
        (self.worker / internal_link.name).symlink_to(source.name)
        (self.worker / outside_link.name).write_text(external.read_text())
        (self.worker / CONFIG_FILENAME).write_text('songbooks = ["*link.tex"]\n')
        host, _, forwarded = self.round_trip([str(self.host)])
        self.assertEqual(host.songbooks, (outside_link, internal_link))
        assets = Mock()
        assets.package_mount_root.return_value = nullcontext(self.base / "python")
        with patch.object(container, "_pick_container_engine", return_value="docker"), \
                patch.object(container, "ensure_container_image"), \
                patch.object(container, "_run_named_container", return_value=0) as run:
            container.run_self_in_container(self.ui, assets, host, forwarded,
                                            env={"ULSBS_VERBOSE": "true"}, compiler_ticket="ticket")
        argv = run.call_args.args[0]
        mounts = [value for flag, value in zip(argv, argv[1:]) if flag == "--mount"]
        self.assertIn(f"type=bind,src={self.host},dst=/songbook-data", mounts)
        self.assertIn(f"type=bind,src={temp},dst=/songbook-data/temp", mounts)
        self.assertIn(f"type=bind,src={external},dst=/songbook-data/{outside_link.name}", mounts)
        self.assertFalse(any(mount.endswith(f"/songbook-data/{internal_link.name}") for mount in mounts))
        self.assertIn("ULSBS_VERBOSE=true", argv)
        self.assertIn("ULSBS_INTERNAL_COMPILER_TICKET=ticket", argv)


if __name__ == "__main__":
    unittest.main()
