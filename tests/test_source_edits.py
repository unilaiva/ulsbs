"""Exercise the v1 migration and bookmeta source-edit safety contracts."""

import io
import os
import stat
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from ulsbs.tools import bookmeta, migrate_syntax_v1 as v1, source_edit


LEGACY = b"\\[\\mnc{C}]\n"
MIGRATED = b"\\[<C>]\n"
SONG = b"\\beginsong{Local}\n\\endsong\n"
WITH_ID = b"\\beginsong{Local}[id={local-abc123}]\n\\endsong\n"


class SourceEditTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.main = self.project / "book.tex"

    def file(self, name, data):
        path = self.project / name
        path.write_bytes(data)
        return path

    def migrate(self, *args):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = v1.main([str(arg) for arg in args])
        return code, out.getvalue() + err.getvalue()

    def create(self, answer="y", path=None, extra=()):
        with (
            redirect_stdout(io.StringIO()) as out,
            redirect_stderr(io.StringIO()) as err,
            patch.object(bookmeta, "_random_id_suffix", return_value="abc123"),
            patch("builtins.input", side_effect=answer if callable(answer) else None, return_value=answer),
        ):
            code = bookmeta.main(["--create-song-ids", str(path or self.main), *extra])
        return code, out.getvalue() + err.getvalue()

    def assert_no_stage(self):
        self.assertEqual(list(self.root.rglob(".ulsbs-source-*")), [])

    def test_v1_modes_keep_line_endings_and_mode(self):
        original = b"% mixed\n\\beginverse\r\n\\[\\madii{E}{C}Am]\r\n\\endverse\r\n% end\r"
        expected = b"% mixed\n\\beginverse\r\n\\melodySecondaryPosition{below}\r\n\\[<C;E>Am]\r\n\\endverse\r\n% end\r"
        path = self.file("song.tex", original)
        path.chmod(0o751)
        self.assertEqual(self.migrate("--check", path)[0], 1)
        code, diff = self.migrate("--diff", path)
        self.assertEqual(code, 0, diff)
        self.assertIn("+\\melodySecondaryPosition{below}\r\n", diff)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.migrate("--write", path)[0], 0)
        self.assertEqual(path.read_bytes(), expected)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o751)
        self.assertEqual(self.migrate("--check", path)[0], 0)
        self.assert_no_stage()

    def test_bookmeta_decline_and_apply_reviewed_mixed_newline_spans(self):
        self.file("book.tex", b"\\input{songs}\r\n\\input{songs}\r\n")
        original = (b"% Unicode: \xc3\xa4\r\n\\beginsong{Local}\r\n[by = {Name},\r\n id=BAD,\r\n ititle]\r\n"
                    b"\\endsong\n% body\r\\beginsong{Missing}\r\n\\endsong\r\n")
        path = self.file("songs.tex", original)
        path.chmod(0o640)
        code, output = self.create(answer="")
        self.assertEqual(code, 0, output)
        self.assertIn("Apply these 2 changes?", output)
        self.assertEqual(path.read_bytes(), original)
        code, output = self.create()
        self.assertEqual(code, 0, output)
        self.assertEqual(path.read_bytes(), original.replace(b"id=BAD", b"id={local-abc123}")
                         .replace(b"{Missing}", b"{Missing}[id={missing-abc123}]"))
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)
        self.assert_no_stage()

    def test_invalid_utf8_v1_continues_bookmeta_aborts_planning(self):
        bad = self.file("b.tex", LEGACY + b"% \xff\n")
        good = self.file("a.tex", LEGACY)
        code, output = self.migrate("--write", self.project)
        self.assertEqual(code, 1, output)
        self.assertIn("invalid UTF-8", output)
        self.assertEqual(good.read_bytes(), MIGRATED)
        self.assertEqual(bad.read_bytes(), LEGACY + b"% \xff\n")
        self.file("book.tex", b"\\input{a}\n\\input{b}\n")
        good.write_bytes(SONG)
        bad.write_bytes(SONG + b"% \xff\n")
        code, output = self.create()
        self.assertEqual(code, 1, output)
        self.assertIn("invalid UTF-8", output)
        self.assertNotIn("Apply these", output)
        self.assertEqual(good.read_bytes(), SONG)
        self.assertEqual(bad.read_bytes(), SONG + b"% \xff\n")
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(bookmeta.main(["--json", str(self.main)]), 0)
        self.assertIn('"total_songs": 2', out.getvalue())
        self.assert_no_stage()

    def test_v1_refuses_external_links_including_directory_components(self):
        outside = self.root / "external"
        outside.mkdir()
        target = outside / "song.tex"
        target.write_bytes(SONG + LEGACY)
        link = self.project / "link.tex"
        link.symlink_to(target)
        linked_dir = self.project / "linked-dir"
        linked_dir.symlink_to(outside, target_is_directory=True)
        for selected in (self.project, link, linked_dir, linked_dir / "song.tex"):
            code, output = self.migrate("--write", selected)
            self.assertEqual(code, 1, output)
            self.assertIn("symlink", output)
        self.assertTrue(link.is_symlink())
        self.assertTrue(linked_dir.is_symlink())
        self.assertEqual(target.read_bytes(), SONG + LEGACY)
        self.assert_no_stage()

    def test_bookmeta_valid_shared_ids_do_not_block_local_edits(self):
        shared = self.root / "shared.tex"
        original = b"\\beginsong{Shared}[id={shared-id}]\r\n\\endsong\r\n"
        shared.write_bytes(original)
        link = self.project / "link.tex"
        link.symlink_to(shared)
        local = self.file("local.tex", SONG)
        self.file("book.tex", b"\\input{link}\n\\input{local}\n")

        code, output = self.create()
        self.assertEqual(code, 0, output)
        self.assertIn("Apply these 1 changes?", output)
        self.assertEqual(local.read_bytes(), WITH_ID)
        self.assertEqual(shared.read_bytes(), original)
        self.assertTrue(link.is_symlink())
        self.assert_no_stage()

    def test_bookmeta_edits_in_project_alias_target_once_after_normal_confirmation(self):
        self.file("ulsbs-config.toml", b"")
        books = self.project / "books"
        books.mkdir()
        target = self.file("songs.tex", SONG)
        target.chmod(0o640)
        link = books / "songs.tex"
        link.symlink_to(target)
        main = self.file("books/book.tex", b"\\input{songs}\n\\input{../songs}\n")
        prompts = []

        def answer(prompt):
            prompts.append(prompt)
            return "y"

        code, output = self.create(answer=answer, path=main)
        self.assertEqual(code, 0, output)
        self.assertIn(f"{target}:1", output)
        self.assertIn("Apply these 1 changes?", output)
        self.assertEqual(len(prompts), 1)
        self.assertNotIn("read-only", output)
        self.assertTrue(link.is_symlink())
        self.assertEqual(target.read_bytes(), WITH_ID)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)
        self.assert_no_stage()

    def test_bookmeta_rechecks_an_in_project_alias_after_preview(self):
        first = self.file("first.tex", SONG)
        second = self.file("second.tex", SONG)
        shared = self.root / "shared.tex"
        shared.write_bytes(SONG)
        link = self.project / "alias.tex"
        link.symlink_to(second)
        self.file("book.tex", b"\\input{first}\n\\input{alias}\n")

        def answer(_):
            link.unlink()
            link.symlink_to(shared)
            return "y"

        code, output = self.create(answer=answer)
        self.assertEqual(code, 1, output)
        self.assertIn("symlink target changed", output)
        self.assertEqual(first.read_bytes(), SONG)
        self.assertEqual(second.read_bytes(), SONG)
        self.assertEqual(shared.read_bytes(), SONG)
        self.assert_no_stage()

    def test_bookmeta_reports_linked_id_issues_and_still_offers_local_edits(self):
        shared = self.root / "shared.tex"
        original = SONG + b"\\beginsong{Other}[id={BAD}]\n\\endsong\n"
        shared.write_bytes(original)
        link = self.project / "link.tex"
        link.symlink_to(shared)
        local = self.file("local.tex", SONG)
        # A target reached by both spellings must not become writable by include order.
        self.file("book.tex", b"\\input{../shared}\n\\input{link}\n\\input{local}\n")

        code, output = self.create(answer="n")
        self.assertEqual(code, 1, output)
        self.assertEqual(local.read_bytes(), SONG)
        code, output = self.create()
        self.assertEqual(code, 1, output)
        self.assertIn(str(link), output)
        self.assertIn(str(shared), output)
        self.assertIn("missing ID", output)
        self.assertIn("malformed ID", output)
        self.assertIn("Apply these 1 changes?", output)
        self.assertEqual(local.read_bytes(), WITH_ID)
        self.assertEqual(shared.read_bytes(), original)
        self.assertTrue(link.is_symlink())
        self.assert_no_stage()

    def test_bookmeta_linked_include_dir_and_nested_inputs_are_read_only(self):
        outside = self.root / "external"
        outside.mkdir()
        (outside / "ulsbs-config.toml").touch()
        collection = outside / "collection.tex"
        collection.write_bytes(b"\\input{song}\n")
        target = outside / "song.tex"
        target.write_bytes(SONG)
        linked_dir = self.project / "linked-dir"
        linked_dir.symlink_to(outside, target_is_directory=True)
        self.file("book.tex", b"\\input{collection}\n")

        for path, extra in ((self.main, ("-I", str(linked_dir))),
                            (linked_dir / collection.name, ())):
            code, output = self.create(path=path, extra=extra)
            self.assertEqual(code, 1, output)
            self.assertIn(str(linked_dir / collection.name), output)
            self.assertIn(str(target), output)
            self.assertNotIn("Apply these", output)
        self.assertEqual(target.read_bytes(), SONG)
        self.assertTrue(linked_dir.is_symlink())
        self.assert_no_stage()

    def test_bookmeta_does_not_follow_a_symlink_substituted_after_preview(self):
        local = self.file("book.tex", SONG)
        shared = self.root / "shared.tex"
        shared.write_bytes(SONG)

        def answer(_):
            local.unlink()
            local.symlink_to(shared)
            return "y"

        code, output = self.create(answer=answer)
        self.assertEqual(code, 1, output)
        self.assertIn("symlink", output)
        self.assertTrue(local.is_symlink())
        self.assertEqual(shared.read_bytes(), SONG)
        self.assert_no_stage()

    def test_bookmeta_stale_later_file_after_review_prevents_all_writes(self):
        self.file("book.tex", b"\\input{a}\n\\input{b}\n")
        first = self.file("a.tex", SONG)
        second = self.file("b.tex", SONG)

        def answer(_):
            # Only change the body, not the reviewed header or its offset.
            second.write_bytes(SONG + b"% concurrent edit\n")
            return "y"

        code, output = self.create(answer=answer)
        self.assertEqual(code, 1, output)
        self.assertIn("source changed", output)
        self.assertEqual(first.read_bytes(), SONG)
        self.assertEqual(second.read_bytes(), SONG + b"% concurrent edit\n")
        self.assert_no_stage()

    def test_v1_rechecks_after_staging(self):
        path = self.file("song.tex", LEGACY)

        def edit_during_sync(_fd):
            path.write_bytes(b"% newer file\n")

        with patch.object(source_edit.os, "fsync", side_effect=edit_during_sync):
            code, output = self.migrate("--write", path)
        self.assertEqual(code, 1, output)
        self.assertIn("source changed", output)
        self.assertEqual(path.read_bytes(), b"% newer file\n")
        self.assert_no_stage()

    def test_substituting_directory_symlink_during_staging_cannot_redirect_write(self):
        self.file("song.tex", LEGACY)
        renamed = self.root / "renamed"
        outside = self.root / "external"
        outside.mkdir()
        (outside / "song.tex").write_bytes(LEGACY)

        def link_during_sync(_fd):
            self.project.rename(renamed)
            self.project.symlink_to(outside, target_is_directory=True)

        with patch.object(source_edit.os, "fsync", side_effect=link_during_sync):
            code, output = self.migrate("--write", self.project / "song.tex")
        self.assertEqual(code, 1, output)
        self.assertIn("symlink", output)
        self.assertEqual((renamed / "song.tex").read_bytes(), LEGACY)
        self.assertEqual((outside / "song.tex").read_bytes(), LEGACY)
        self.assert_no_stage()

    def test_partial_stage_write_never_touches_source(self):
        fdopen = os.fdopen

        @contextmanager
        def fault(fd, mode):
            with fdopen(fd, mode) as stream:
                if mode == "wb":
                    write = stream.write

                    def partial(data):
                        write(data[:4])
                        raise OSError("injected stage write failure")

                    with patch.object(stream, "write", side_effect=partial):
                        yield stream
                else:
                    yield stream

        for contents in (LEGACY, SONG):
            path = self.file("book.tex", contents)
            with patch.object(source_edit.os, "fdopen", side_effect=fault):
                code, output = self.migrate("--write", path) if contents == LEGACY else self.create()
            self.assertEqual(code, 1, output)
            self.assertIn("injected stage write failure", output)
            self.assertEqual(path.read_bytes(), contents)
            self.assert_no_stage()

    def test_later_replace_failure_keeps_successes_and_v1_continues(self):
        replace = os.replace

        def fail_second(stage, name, **kwargs):
            if name == "b.tex":
                raise OSError("injected replacement failure")
            return replace(stage, name, **kwargs)

        self.file("book.tex", b"\\input{a}\n\\input{b}\n\\input{c}\n")
        paths = [self.file(name, LEGACY) for name in ("a.tex", "b.tex", "c.tex")]
        with patch.object(source_edit.os, "replace", side_effect=fail_second):
            code, output = self.migrate("--write", self.project)
        self.assertEqual(code, 1, output)
        self.assertIn("b.tex: injected replacement failure", output)
        self.assertEqual([p.read_bytes() for p in paths], [MIGRATED, LEGACY, MIGRATED])
        for path in paths:
            path.write_bytes(SONG)
        with patch.object(source_edit.os, "replace", side_effect=fail_second):
            code, output = self.create()
        self.assertEqual(code, 1, output)
        self.assertIn("injected replacement failure", output)
        self.assertIn("Stopped after updating 1 of 3 files", output)
        self.assertEqual([p.read_bytes() for p in paths], [WITH_ID, SONG, SONG])
        self.assert_no_stage()

    def test_bookmeta_interrupt_during_later_apply_keeps_first_edit(self):
        self.file("book.tex", b"\\input{a}\n\\input{b}\n")
        first = self.file("a.tex", SONG)
        second = self.file("b.tex", SONG)
        with patch.object(source_edit.os, "fsync", side_effect=[None, KeyboardInterrupt]):
            code, output = self.create()
        self.assertEqual(code, 130, output)
        self.assertIn("completed replacements were kept", output)
        self.assertEqual(first.read_bytes(), WITH_ID)
        self.assertEqual(second.read_bytes(), SONG)
        self.assert_no_stage()
