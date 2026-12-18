"""First-write concurrency contract, exercised with real macOS no-replace moves."""

import errno
import hashlib
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

from xiaoba_agentos import content_notes, retained


class NoClobberPrimitiveTest(unittest.TestCase):
    def test_unsupported_atomic_move_does_not_fall_back_to_replace(self):
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory)
            note = vault / "note.md"
            note.write_bytes(b"ORIGINAL")
            original = note.stat()
            planned = {"ok": True, "writes": [{
                "path": note.name, "action": "update", "text": "GENERATED",
                "expected_sha256": hashlib.sha256(b"ORIGINAL").hexdigest(),
            }]}
            with patch.object(retained, "_EXCLUSIVE_MOVE", None):
                with self.assertRaisesRegex(content_notes.ContentNotesError, f"errno={errno.ENOSYS}"):
                    content_notes.apply(vault, planned)
            self.assertEqual(b"ORIGINAL", note.read_bytes())
            self.assertEqual(original.st_ino, note.stat().st_ino)
            self.assertEqual([note], list(vault.iterdir()))


@unittest.skipUnless(sys.platform == "darwin" and retained._EXCLUSIVE_MOVE is not None,
                     "macOS exclusive rename required")
class FirstWriteRaceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name)
        self.note = self.vault / "note.md"
        self.note.write_bytes(b"INITIAL")
        self.note.chmod(0o640)
        self.prior_inode = self.note.stat().st_ino
        self.installed = {}
        self.planned = {"ok": True, "_installed": self.installed, "writes": [{
            "path": self.note.name, "action": "update", "text": "GENERATED",
            "expected_sha256": hashlib.sha256(b"INITIAL").hexdigest(),
        }]}
        self.claimed = self.note.with_name(f".{self.note.name}.{os.getpid()}.rollback")
        self.real_move = retained._rename_exclusive

    def user_atomic_save(self, body):
        stage = self.vault / ".editor-tmp"
        stage.write_bytes(body)
        inode = stage.stat().st_ino
        os.replace(stage, self.note)
        return inode

    def assert_clean(self):
        self.assertEqual([self.note], list(self.vault.iterdir()))
        self.assertFalse(self.claimed.exists())

    def test_normal_update_keeps_mode_and_leaves_no_backup(self):
        self.assertEqual([self.note.name], content_notes.apply(self.vault, self.planned))
        self.assertEqual(b"GENERATED", self.note.read_bytes())
        self.assertEqual(0o640, stat.S_IMODE(self.note.stat().st_mode))
        sha, dev, ino = self.installed[self.note.name]
        self.assertEqual(hashlib.sha256(b"GENERATED").hexdigest(), sha)
        self.assertEqual((self.note.stat().st_dev, self.note.stat().st_ino), (dev, ino))
        self.assert_clean()

    def test_atomic_user_save_just_before_claim_puts_the_saved_inode_back(self):
        saved = []
        def race(src, dst):
            if src == self.note and dst == self.claimed and not saved:
                saved.append(self.user_atomic_save(b"EDITOR_ATOMIC"))
            return self.real_move(src, dst)
        with patch.object(retained, "_rename_exclusive", side_effect=race):
            with self.assertRaises(content_notes.ContentNoteWriteConflict) as ctx:
                content_notes.apply(self.vault, self.planned)
        self.assertEqual((), ctx.exception.retained)
        self.assertEqual(b"EDITOR_ATOMIC", self.note.read_bytes())
        self.assertEqual(saved[0], self.note.stat().st_ino)
        self.assertEqual({}, self.installed)
        self.assert_clean()

    def test_editor_writing_through_existing_fd_after_claim_gets_original_back(self):
        with self.note.open("ab", buffering=0) as editor:
            def race(src, dst):
                result = self.real_move(src, dst)
                if src == self.note and dst == self.claimed and result[0]:
                    editor.write(b"-EDITOR_IN_PLACE")
                return result
            with patch.object(retained, "_rename_exclusive", side_effect=race):
                with self.assertRaises(content_notes.ContentNoteWriteConflict) as ctx:
                    content_notes.apply(self.vault, self.planned)
        self.assertEqual((), ctx.exception.retained)
        self.assertEqual(b"INITIAL-EDITOR_IN_PLACE", self.note.read_bytes())
        self.assertEqual(self.prior_inode, self.note.stat().st_ino)
        self.assertEqual({}, self.installed)
        self.assert_clean()

    def test_editor_winning_empty_destination_does_not_lose_the_claimed_original(self):
        saved = []
        def race(src, dst):
            if dst == self.note and ".content-sync-" in src.name and not saved:
                saved.append(self.user_atomic_save(b"EDITOR_WON"))
            return self.real_move(src, dst)
        with patch.object(retained, "_rename_exclusive", side_effect=race):
            with self.assertRaises(content_notes.ContentNoteWriteConflict) as ctx:
                content_notes.apply(self.vault, self.planned)
        self.assertEqual((self.claimed,), ctx.exception.retained)
        self.assertEqual(b"EDITOR_WON", self.note.read_bytes())
        self.assertEqual(saved[0], self.note.stat().st_ino)
        self.assertEqual(b"INITIAL", self.claimed.read_bytes())
        self.assertEqual(self.prior_inode, self.claimed.stat().st_ino)
        self.assertEqual({}, self.installed)
        self.assertEqual({self.note, self.claimed}, set(self.vault.iterdir()))

    def test_late_fd_edit_remains_in_the_retained_original_and_reports_conflict(self):
        with self.note.open("ab", buffering=0) as editor:
            def race(src, dst):
                result = self.real_move(src, dst)
                if dst == self.note and ".content-sync-" in src.name and result[0]:
                    editor.write(b"-EDITOR_LATE")
                return result
            with patch.object(retained, "_rename_exclusive", side_effect=race):
                with self.assertRaises(content_notes.ContentNoteWriteConflict) as ctx:
                    content_notes.apply(self.vault, self.planned)
        self.assertEqual((self.claimed,), ctx.exception.retained)
        self.assertEqual(b"INITIAL-EDITOR_LATE", self.claimed.read_bytes())
        self.assertEqual(self.prior_inode, self.claimed.stat().st_ino)
        self.assertEqual(b"GENERATED", self.note.read_bytes())
        self.assertEqual({}, self.installed)  # do not let higher-level rollback erase the conflict

    def test_older_reported_claim_path_is_never_reused_or_removed(self):
        self.claimed.write_bytes(b"OLDER RETAINED OBJECT")
        with self.assertRaisesRegex(content_notes.ContentNotesError, f"errno={errno.EEXIST}"):
            content_notes.apply(self.vault, self.planned)
        self.assertEqual(b"INITIAL", self.note.read_bytes())
        self.assertEqual(b"OLDER RETAINED OBJECT", self.claimed.read_bytes())
        self.assertEqual({self.note, self.claimed}, set(self.vault.iterdir()))


if __name__ == "__main__":
    unittest.main()
