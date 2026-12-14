# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Exercise the inventory adapter and its on-disk publication boundaries."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ulsbs import resultlist
from ulsbs.constants import (
    RESULT_TYPE_EDITION, RESULT_TYPE_EDITION_MULTIKEY, RESULT_TYPE_INFO, RESULT_TYPE_MAIN_PDF,
    RESULTLIST_SEPARATOR,
)
from ulsbs.resultlist import (
    Artifact, ArtifactKind, CompanionReceipt, InventoryFile, OrdinaryReceipt, RunInventory, RunNote,
    UnrecognizedLine,
)


class ResultlistTransactionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.run = RunInventory(self.root, "transactions")
        self.run.write_header()
        self.success = Artifact(ArtifactKind.PDF, "success.pdf")
        self.outcome = SimpleNamespace(successes=[1], errors=[2], blocked=[3, 4], skipped=[5], total_warnings=3)

    def test_reads_legacy_text_and_preserves_original_bytes_while_adding_common(self):
        path = self.root / "legacy.txt"
        note = "Compilation started at: yesterday"
        records = [
            (RESULT_TYPE_INFO, note),
            (RESULT_TYPE_MAIN_PDF, "book.pdf"),
            (RESULT_TYPE_EDITION, '{ "pdf": "book.pdf", "variant": "default", "pdf_sha256": "hash" }'),
            (RESULT_TYPE_EDITION_MULTIKEY, '{"pdf":"book.pdf","index_sha256":"index"}'),
            (RESULT_TYPE_EDITION, 'invalid JSON'),
            ("FutureKind", "extra payload"),
        ]
        lines = [RESULTLIST_SEPARATOR.join(pair) for pair in records]
        original = "\r\n".join(lines).encode()
        path.write_bytes(original)
        inventory = InventoryFile(path)
        snapshot = inventory.read()
        self.assertEqual(snapshot.records, (
            RunNote(note), Artifact(ArtifactKind.PDF, "book.pdf"),
            OrdinaryReceipt("book.pdf", "default", "hash"), CompanionReceipt("book.pdf", "index"),
            *(UnrecognizedLine(line) for line in lines[-2:]),
        ))
        shorter, longer = (Artifact(ArtifactKind.COMMON_OTHER, name) for name in ("theme.css", "theme.css.map"))
        updated = inventory.add_common(snapshot, [longer, shorter, longer])
        self.assertEqual(inventory.read().records, snapshot.records + (longer, shorter))
        self.assertTrue(path.read_bytes().startswith(original + b"\n"))
        before = path.read_bytes()
        inventory.add_common(updated, [shorter, longer])
        self.assertEqual(path.read_bytes(), before)

    def test_receipt_lookup_excludes_identical_and_conflicting_duplicates_independently(self):
        ordinary = OrdinaryReceipt("book.pdf", "default", "pdf")
        companion = CompanionReceipt("book.pdf", "index", "json")
        other = CompanionReceipt("other.pdf", "other-index")
        records = [ordinary, ordinary, companion, other, CompanionReceipt("other.pdf", "different")]
        self.run.commit_job(iter(records))
        snapshot = InventoryFile(self.run.path).read()
        self.assertEqual(snapshot.records[-len(records):], tuple(records))
        self.assertEqual(snapshot.receipts(OrdinaryReceipt), {})
        self.assertEqual(snapshot.receipts(CompanionReceipt), {"book.pdf": companion})

    def test_abort_publishes_only_committed_records_and_keeps_predecessor(self):
        target = self.root / "result"
        target.mkdir()
        older = RunInventory(target, "older")
        older.write_header()
        previous = older.path.read_bytes()
        self.run.commit_job([self.success])
        staged = [Artifact(ArtifactKind.PDF, "partial.pdf")]
        published = self.run.abort(target)
        self.assertEqual(published.path, target / self.run.path.name)
        self.assertCountEqual(resultlist.resultfiles_in_dir(target), [older.path, published.path])
        self.assertEqual(published.read().artifacts, (self.success,))
        self.assertNotIn(staged[0], published.read().records)
        self.assertTrue(published.read().records[-1].text.startswith("Compilation ABORTED at:"))
        self.assertEqual(older.path.read_bytes(), previous)

    def test_finalize_in_place_preserves_active_inventory_and_retires_old(self):
        older = RunInventory(self.root, "older")
        older.write_header()
        self.run.commit_job([self.success])
        published = self.run.finalize(self.root, self.outcome)
        self.assertEqual(published.path, self.run.path)
        self.assertEqual(resultlist.resultfiles_in_dir(self.root), [self.run.path])
        snapshot = published.read()
        self.assertEqual(snapshot.artifacts, (self.success,))
        for status in ("Jobs succeeded: 1 (with 3 warnings)", "Jobs failed: 1",
                       "Jobs blocked: 2", "Jobs skipped: 1"):
            self.assertIn(RunNote(status), snapshot.records)

    def test_receipt_write_failure_leaves_metadata_and_inventory_unchanged(self):
        self.run.commit_job([self.success])
        before = self.run.path.read_bytes()
        original = self.root / "success.json"
        original.write_bytes(b"ordinary JSON")
        linked = self.root / "linked.json"
        linked.write_bytes(b"linked JSON")
        receipt = CompanionReceipt(self.success.name, "index", resultlist.file_sha256(linked))
        staged = [Artifact(ArtifactKind.INDEX, "success_MULTIKEY_RANGES.json"), receipt]
        encode = resultlist._encode

        def fail_receipt(record):
            if record == receipt:
                raise OSError("receipt write failed")
            return encode(record)

        with patch.object(resultlist, "_encode", side_effect=fail_receipt), \
                self.assertRaisesRegex(OSError, "receipt write failed"):
            self.run.commit_job(staged, metadata=(linked, original))
        self.assertEqual(self.run.path.read_bytes(), before)
        self.assertEqual(original.read_bytes(), b"ordinary JSON")
        self.assertFalse(list(self.root.glob(".ulsbs-inventory-*")))
        self.run.commit_job(staged, metadata=(linked, original))
        self.assertEqual(original.read_bytes(), b"linked JSON")
        self.assertEqual(self.run.read().receipts(CompanionReceipt), {self.success.name: receipt})

    def test_latest_staging_and_replace_failures_leave_previous_inventory_intact(self):
        target = self.root / "result"
        target.mkdir()
        older = RunInventory(target, "older")
        older.write_header()
        before = older.path.read_bytes()
        destination = target / self.run.path.name
        replace = resultlist.os.replace

        def partial_copy(source, staged):
            staged.write_bytes(b"incomplete inventory")
            self.assertEqual(resultlist.resultfiles_in_dir(target), [older.path])
            raise OSError("short write")

        def interrupt_replace(source, dest):
            if dest == destination:
                self.assertEqual(resultlist.resultfiles_in_dir(target), [older.path])
                raise KeyboardInterrupt()
            return replace(source, dest)

        for operation, fault, error in (("shutil.copyfile", partial_copy, OSError),
                                         ("os.replace", interrupt_replace, KeyboardInterrupt)):
            with self.subTest(operation=operation):
                self.run.write_header()
                self.run.commit_job([self.success])
                with patch(f"ulsbs.resultlist.{operation}", side_effect=fault), self.assertRaises(error):
                    self.run.finalize(target, self.outcome)
                self.assertEqual(list(target.iterdir()), [older.path])
                self.assertEqual(older.path.read_bytes(), before)
                scratch = self.run.read()
                self.assertEqual(scratch.artifacts, (self.success,))
                self.assertTrue(scratch.records[-1].text.startswith("Compilation ended at:"))

    def test_interrupted_retirement_leaves_new_complete_inventory_visible(self):
        self.run.commit_job([self.success])
        target = self.root / "result"
        target.mkdir()
        older = RunInventory(target, "older")
        older.write_header()
        latest = InventoryFile(target / self.run.path.name)
        unlink = Path.unlink

        def interrupt(path, *args, **kwargs):
            if path == older.path:
                self.assertCountEqual(resultlist.resultfiles_in_dir(target), [older.path, latest.path])
                snapshot = latest.read()
                self.assertEqual(snapshot.artifacts, (self.success,))
                self.assertTrue(snapshot.records[-1].text.startswith("Compilation ended at:"))
                raise KeyboardInterrupt()
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", interrupt), self.assertRaises(KeyboardInterrupt):
            self.run.finalize(target, self.outcome)
        self.assertEqual(latest.read().artifacts, (self.success,))
        self.assertTrue(older.path.exists())


if __name__ == "__main__":
    unittest.main()
