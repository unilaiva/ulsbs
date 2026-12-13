# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Exercise publication integrity separately from PDF content preservation.

Use tiny blank PDFs and an empty finalized manifest so tests focus on index-last
installation, exact ownership, stable files, and rollback. Layer/resource and
appearance qualification belongs to the range-packager and TeX integration tests.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pikepdf

from ulsbs import pipeline, resultlist
from ulsbs.config import Config
from ulsbs.deploy import deploy_results
from ulsbs.jobs import Job
from ulsbs.lock import JobLock
from ulsbs.multikey_publish import owned_ranges, publish_package, remove_legacy_outputs, remove_package
from ulsbs.resultlist import Artifact, ArtifactKind, CompanionReceipt, InventoryFile, OrdinaryReceipt, RunInventory


@unittest.skipUnless(shutil.which("qpdf"), "qpdf unavailable")
class PackagePublicationTests(unittest.TestCase):
    """Real qpdf packages with injected installation failures, never private music."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.canonical = self.root / "Book_A5.pdf"
        self.master = self.root / "Book_A5_MULTIKEY.pdf"
        with pikepdf.new() as pdf:
            for _ in range(3):
                pdf.add_blank_page(page_size=(300, 400))
            pdf.save(self.canonical, deterministic_id=True)
        shutil.copy2(self.canonical, self.master)
        self.manifest = {"has_multikey_info": True, "multikey_info": {
            "schema_version": 2, "layer_protocol": "ulsbs:transpose:v1",
            "coordinate_space": "pdf-user-space", "songs": [],
        }}

    def package(self, pages, directory="stage"):
        """Stage the same three-page book under a requested nominal page limit."""
        from ulsbs.multikey_ranges import package_ranges

        return package_ranges(self.master, self.canonical, self.manifest,
                              self.root / directory, max_pages=pages)

    def test_companion_rejects_another_runs_canonical_with_identical_geometry(self):
        result_dir = self.root / "result"
        json_dir = result_dir / "json"
        json_dir.mkdir(parents=True)
        document = self.root / "Book_A5.tex"
        ordinary = Job(document, document.stem, "default", self.root / "ordinary")
        companion = Job(document, document.stem, "default", self.root, multikey=True)
        manifest = self.root / f"{self.master.stem}.ulsbs-multikey.json"
        manifest.write_text(json.dumps(self.manifest))
        canonical = result_dir / self.canonical.name
        metadata = json_dir / f"{canonical.stem}.json"
        metadata.write_text('{"book_info": {"title": "Run A"}}')
        original_metadata = metadata.read_bytes()
        shutil.copyfile(self.canonical, canonical)
        inventory = RunInventory(result_dir, "run-a")
        inventory.write_header()
        inventory.commit_job([
            Artifact(ArtifactKind.PDF, canonical.name), Artifact(ArtifactKind.JSON, metadata.name),
            OrdinaryReceipt(canonical.name, "default", resultlist.file_sha256(canonical),
                            resultlist.file_sha256(metadata)),
        ])
        ordinary_inventory = inventory.path.read_bytes()

        # A is paused after its ordinary job committed and released its lock.
        # B can take that lock and publish its PDF before exporting its JSON.
        lock = JobLock(ordinary.compile_dir)
        lock.acquire(owner="run-b")
        try:
            with pikepdf.open(self.canonical) as pdf:
                pdf.pages[0].Contents = pdf.make_stream(b"0 0 10 10 re f\n")
                pdf.save(canonical, deterministic_id=True)
        finally:
            lock.release()
        with pikepdf.open(self.canonical) as a, pikepdf.open(canonical) as b:
            self.assertEqual([list(page.MediaBox) for page in a.pages],
                             [list(page.MediaBox) for page in b.pages])
        self.assertNotEqual(resultlist.file_sha256(self.canonical), resultlist.file_sha256(canonical))

        cfg = replace(Config(), json=True,
                      runtime=SimpleNamespace(project_paths=SimpleNamespace(result_dir=result_dir)))
        staged = []
        with self.assertRaisesRegex(pipeline.CompileError, "Ordinary PDF no longer matches"):
            pipeline.step_multikey_ranges(Mock(), cfg, companion, self.master.stem, ordinary, 1, inventory, staged,
                                          emit=Mock())
        self.assertFalse(list((result_dir / "multikey").glob("*")))
        self.assertEqual(metadata.read_bytes(), original_metadata)
        self.assertEqual(inventory.path.read_bytes(), ordinary_inventory)
        self.assertEqual(staged, [])

        # Restoring A's canonical is not enough if B also overwrote the JSON.
        shutil.copyfile(self.canonical, canonical)
        metadata.write_text('{"book_info": {"title": "Run B"}}')
        with self.assertRaisesRegex(pipeline.CompileError, "Ordinary JSON no longer matches"):
            pipeline.step_multikey_ranges(Mock(), cfg, companion, self.master.stem, ordinary, 1, inventory, staged,
                                          emit=Mock())
        self.assertFalse(list((result_dir / "multikey").glob("*")))
        self.assertEqual(inventory.path.read_bytes(), ordinary_inventory)
        self.assertEqual(staged, [])

        metadata.write_bytes(original_metadata)
        index, _, deferred = pipeline.step_multikey_ranges(
            Mock(), cfg, companion, self.master.stem, ordinary, 1, inventory, staged, emit=Mock(),
        )
        self.assertEqual(json.loads(index.read_text())["canonical"]["sha256"],
                         resultlist.file_sha256(self.canonical))
        self.assertEqual(metadata.read_bytes(), original_metadata)
        self.assertEqual(inventory.path.read_bytes(), ordinary_inventory)
        inventory.commit_job(staged, metadata=deferred)
        book = json.loads(metadata.read_text())["book_info"]
        self.assertEqual(book["title"], "Run A")
        self.assertEqual(book["multikey_json_file"], f"multikey/{index.name}")
        receipt = inventory.read().receipts(CompanionReceipt)[canonical.name]
        self.assertEqual(receipt.index_sha256, resultlist.file_sha256(index))
        self.assertEqual(receipt.json_sha256, resultlist.file_sha256(metadata))

    def test_index_last_stale_inventory_cleanup_and_unchanged_files(self):
        first = self.package(1)
        output = self.root / "output"
        published = publish_package(first, output, self.canonical)
        self.assertTrue(published.changed)
        names = published.names
        unrelated = output / "other_RANGE_1-1.pdf"
        unrelated.write_bytes(b"unrelated")
        times = {name: (output / name).stat().st_mtime_ns for name in names}
        published = publish_package(first, output, self.canonical)
        self.assertEqual(published.names, names)
        self.assertFalse(published.changed)
        self.assertEqual(times, {name: (output / name).stat().st_mtime_ns for name in names})
        final = self.package(2, "second")
        events = []
        import os
        original = os.replace

        def record(source, target):
            events.append(Path(target).name)
            return original(source, target)

        with patch("ulsbs.multikey_publish.os.replace", side_effect=record):
            final_names = publish_package(final, output, self.canonical).names
        self.assertEqual(events[-1], final.name)
        self.assertEqual({path.name for path in output.iterdir()}, set(final_names) | {unrelated.name})
        self.assertEqual(unrelated.read_bytes(), b"unrelated")

    def test_installation_failure_rolls_back_existing_family(self):
        first = self.package(1)
        output = self.root / "output"
        names = publish_package(first, output, self.canonical).names
        original_bytes = {name: (output / name).read_bytes() for name in names}
        final = self.package(2, "second")
        import os
        original = os.replace

        def fail_at_index(source, target):
            # Numeric staging names identify forward installation, not rollback.
            if Path(target).name == final.name and Path(source).name.isdigit():
                raise OSError("simulated installation failure")
            return original(source, target)

        with patch("ulsbs.multikey_publish.os.replace", side_effect=fail_at_index), \
                self.assertRaisesRegex(OSError, "simulated"):
            publish_package(final, output, self.canonical)
        self.assertEqual(original_bytes, {name: (output / name).read_bytes() for name in names})
        self.assertEqual(set(names), {path.name for path in output.iterdir()})

    def test_missing_or_corrupt_range_never_replaces_index(self):
        index = self.package(2)
        output = self.root / "output"
        names = publish_package(index, output, self.canonical).names
        original = (output / index.name).read_bytes()
        (index.parent / names[0]).write_bytes(b"broken")
        with self.assertRaises(ValueError):
            publish_package(index, output, self.canonical)
        self.assertEqual((output / index.name).read_bytes(), original)

    def test_untrusted_previous_inventory_cannot_delete_neighbors(self):
        index = self.root / "Book_A5_MULTIKEY_RANGES.json"
        index.write_text(json.dumps({"format": "ulsbs:multikey-ranges", "ranges": [
            {"file": "../outside.pdf"}, {"file": "other_RANGE_1-2.pdf"},
            {"file": "Book_A5_MULTIKEY_RANGE_1-2.pdf"},
        ]}))
        self.assertEqual(owned_ranges(index), {"Book_A5_MULTIKEY_RANGE_1-2.pdf"})

    def test_owned_inventory_enforces_size_limit_before_parsing(self):
        index = self.root / "Book_A5_MULTIKEY_RANGES.json"
        name = "Book_A5_MULTIKEY_RANGE_1-2.pdf"
        data = json.dumps({"format": "ulsbs:multikey-ranges", "ranges": [{"file": name}]}).encode()
        index.write_bytes(data)
        with patch("ulsbs.multikey_publish.MULTIKEY_INDEX_MAX_BYTES", len(data)):
            self.assertEqual(owned_ranges(index), {name})
        with patch("ulsbs.multikey_publish.MULTIKEY_INDEX_MAX_BYTES", len(data) - 1), \
                patch("ulsbs.multikey_publish.json.loads", side_effect=AssertionError("Must not parse")):
            self.assertEqual(owned_ranges(index), set())

    def test_disabled_edition_cleanup_uses_previous_owned_inventory(self):
        index = self.package(2)
        output = self.root / "output"
        publish_package(index, output, self.canonical)
        unrelated = output / "notes.pdf"
        unrelated.write_bytes(b"not generated")
        remove_package(output / index.name)
        self.assertEqual(list(output.iterdir()), [unrelated])

    def test_legacy_cleanup_only_changes_the_final_edition_suffix(self):
        multikey, metadata = self.root / "multikey", self.root / "json"
        multikey.mkdir()
        metadata.mkdir()
        for canonical, legacy in (
            ("Book_A5", "Book_MULTIKEY_A5"),
            ("Book_CHARANGO_A5_LANDSCAPE", "Book_MULTIKEY_CHARANGO_A5_LANDSCAPE"),
            ("Book_BASSCLEF", "Book_MULTIKEY_BASSCLEF"),
            ("Book_A4_Appendix_A5", "Book_A4_Appendix_MULTIKEY_A5"),
        ):
            with self.subTest(canonical=canonical):
                (multikey / f"{legacy}.pdf").write_bytes(b"legacy")
                (metadata / f"{legacy}.json").write_bytes(b"legacy")
                neighbor = multikey / f"{canonical}_OTHER.pdf"
                neighbor.write_bytes(b"unrelated")
                self.assertTrue(remove_legacy_outputs(multikey, metadata, canonical))
                self.assertFalse(remove_legacy_outputs(multikey, metadata, canonical))
                self.assertFalse((multikey / f"{legacy}.pdf").exists())
                self.assertFalse((metadata / f"{legacy}.json").exists())
                self.assertEqual(neighbor.read_bytes(), b"unrelated")

    def test_legacy_cleanup_preserves_planned_and_existing_ordinary_json(self):
        multikey, metadata = self.root / "multikey", self.root / "json"
        multikey.mkdir()
        metadata.mkdir()
        planned = metadata / "Book_A5_MULTIKEY.json"
        paired = metadata / "Book_MULTIKEY_A5.json"
        for path in (planned, paired, self.root / "Book_MULTIKEY_A5.pdf"):
            path.write_bytes(b"ordinary")
        for stem in (planned.stem, paired.stem):
            (multikey / f"{stem}.pdf").write_bytes(b"legacy")
        self.assertTrue(remove_legacy_outputs(multikey, metadata, "Book_A5", ordinary_json={planned.name}))
        self.assertEqual(list(multikey.iterdir()), [])
        self.assertEqual(planned.read_bytes(), b"ordinary")
        self.assertEqual(paired.read_bytes(), b"ordinary")

    def test_deployment_failure_restores_canonical_and_range_family_together(self):
        first = self.package(1)
        output, deployed_canonical = self.root / "output", self.root / "deployed.pdf"
        deployed_canonical.write_bytes(b"previous ordinary edition")
        names = publish_package(first, output, self.canonical).names
        before = {name: (output / name).read_bytes() for name in names}
        second = self.package(2, "second")
        import os
        original = os.replace

        def fail_index(source, target):
            if Path(target).name == second.name and Path(source).name.isdigit():
                raise OSError("deployment error")
            return original(source, target)

        with patch("ulsbs.multikey_publish.os.replace", side_effect=fail_index), \
                self.assertRaisesRegex(OSError, "deployment error"):
            publish_package(second, output, self.canonical,
                            canonical_destination=deployed_canonical)
        self.assertEqual(deployed_canonical.read_bytes(), b"previous ordinary edition")
        self.assertEqual(before, {name: (output / name).read_bytes() for name in names})

    def test_deploy_preflights_and_routes_complete_package_before_metadata(self):
        result, deploy = self.root / "result", self.root / "deploy"
        result.mkdir()
        deploy.mkdir()
        shutil.copy2(self.canonical, result / self.canonical.name)
        index = self.package(2)
        names = publish_package(index, result / "multikey", self.canonical).names
        cfg = replace(Config(), deploy_dir=deploy,
                      runtime=SimpleNamespace(in_container=False,
                                              project_paths=SimpleNamespace(result_dir=result)))
        inventory = RunInventory(result, "test")
        inventory.write_header()
        # Deliberately put entry point before its canonical PDF in the inventory.
        inventory.commit_job([
            Artifact(ArtifactKind.INDEX, index.name), Artifact(ArtifactKind.PDF, self.canonical.name),
            *(Artifact(ArtifactKind.RANGE, name) for name in names[:-1]),
            Artifact(ArtifactKind.RANGE, "Book_MULTIKEY_A5.pdf"),  # pre-v1 full master
        ])
        with patch("ulsbs.deploy.MULTIKEY_INDEX_MAX_BYTES", index.stat().st_size - 1), \
                patch("ulsbs.deploy.json.loads", side_effect=AssertionError("Must not parse")), \
                self.assertRaisesRegex(ValueError, "MULTIKEY index exceeds"):
            deploy_results(Mock(), cfg, inventory)
        self.assertEqual(list(deploy.iterdir()), [])
        missing = result / "multikey" / names[0]
        saved = missing.read_bytes()
        missing.unlink()
        with self.assertRaises((ValueError, OSError)):
            deploy_results(Mock(), cfg, inventory)
        self.assertEqual(list(deploy.iterdir()), [])
        missing.write_bytes(saved)
        metadata_name = f"{self.canonical.stem}.json"
        inventory.commit_job([Artifact(ArtifactKind.JSON, metadata_name)])
        ui = Mock()
        deploy_results(ui, cfg, inventory)
        ui.warning_line.assert_any_call(f"Could not access {result / 'json' / metadata_name} for deployment")
        self.assertFalse((deploy / "json" / metadata_name).exists())
        self.assertEqual({path.name for path in (deploy / "multikey").iterdir()}, set(names))
        self.assertFalse((deploy / "multikey" / self.master.name).exists())
        self.assertEqual((deploy / self.canonical.name).read_bytes(), self.canonical.read_bytes())

    def test_checked_deploy_installs_only_verified_editions_and_rolls_back_json_failure(self):
        result, deploy = self.root / "result", self.root / "deploy"
        result.mkdir()
        deploy.mkdir()
        (result / "json").mkdir()
        index = self.package(2)
        pdf_name = self.canonical.name
        result_pdf = result / pdf_name
        shutil.copy2(self.canonical, result_pdf)
        names = publish_package(index, result / "multikey", result_pdf).names
        metadata = result / "json/Book_A5.json"
        metadata.write_text(json.dumps({"book_info": {"multikey_json_file": f"multikey/{index.name}"}}))
        cfg = replace(Config(), deploy_dir=deploy, require_multikey_for_pdf_deploy=True,
                      require_json_for_pdf_deploy=True,
                      runtime=SimpleNamespace(in_container=False,
                                              project_paths=SimpleNamespace(result_dir=result)))
        inventory = RunInventory(result, "checked")
        inventory.write_header()
        inventory.commit_job([
            Artifact(ArtifactKind.PDF, pdf_name), Artifact(ArtifactKind.JSON, metadata.name),
            Artifact(ArtifactKind.INDEX, index.name),
            *(Artifact(ArtifactKind.RANGE, name) for name in names[:-1]),
            Artifact(ArtifactKind.RANGE, "Book_A5_MULTIKEY.pdf"),  # pre-v1 full master
            OrdinaryReceipt(pdf_name, "default", resultlist.file_sha256(result_pdf), "before-linking"),
            CompanionReceipt(pdf_name, resultlist.file_sha256(result / "multikey" / index.name),
                             resultlist.file_sha256(metadata)),
        ])
        original_inventory = inventory.path.read_bytes()
        (deploy / pdf_name).write_bytes(b"old PDF")
        replace_file = os.replace

        def fail_at_metadata(source, target):
            if Path(target).name == metadata.name and Path(source).name.isdigit():
                raise OSError("injected metadata write failure")
            return replace_file(source, target)

        for checked in (False, True):
            with self.subTest(checked=checked):
                settings = replace(cfg, require_multikey_for_pdf_deploy=checked, require_json_for_pdf_deploy=checked)
                with patch("ulsbs.multikey_publish.os.replace", side_effect=fail_at_metadata), \
                        self.assertRaisesRegex(OSError, "injected metadata write failure"):
                    deploy_results(Mock(), settings, inventory)
                self.assertEqual((deploy / pdf_name).read_bytes(), b"old PDF")
                self.assertEqual(list((deploy / "multikey").iterdir()), [])
                self.assertFalse((deploy / "json" / metadata.name).exists())
                self.assertEqual(inventory.path.read_bytes(), original_inventory)

        ui = Mock()
        outcome = deploy_results(ui, cfg, inventory)
        self.assertEqual(outcome.installed, [pdf_name])
        ui.nodeploy_line.assert_not_called()
        self.assertEqual((deploy / pdf_name).read_bytes(), result_pdf.read_bytes())
        self.assertEqual((deploy / "json" / metadata.name).read_bytes(), metadata.read_bytes())
        self.assertEqual({part.name for part in (deploy / "multikey").iterdir()}, set(names))

        replay = InventoryFile(RunInventory(result, "unchanged").path)
        replay.path.write_bytes(original_inventory)
        outcome = deploy_results(ui, cfg, replay)
        self.assertEqual(outcome.unchanged, [pdf_name])
        self.assertEqual(outcome.installed, [])
        self.assertTrue(outcome.successful)
        self.assertFalse(replay.path.exists())


if __name__ == "__main__":
    unittest.main()
