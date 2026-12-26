"""M05: only read this candidate, expose identities not Markdown, never repair implicitly."""
from contextlib import closing, nullcontext, redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import unittest
from unittest.mock import patch

from fixtures_review import _config
from xiaoba_agentos import cli
from xiaoba_agentos.store import EventStore


class RejectedArchivePlanTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.config = _config(self.root)
        self.store = EventStore(self.config.database_path)
        self.store.initialize(allow_migration=False)
        self.task = self.store.submit("isolated test candidate", 1)
        self.staged_sha = "c" * 64
        self.vault = Path(self.config.memory["obsidian_vault"])
        self.source = self.vault / self.config.memory["obsidian_subdir"] / f"样例-{self.task[:8]}.md"
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(self.note(self.task))
        self.catalog = self.vault / "70_复利规则/经验索引.md"
        self.catalog.parent.mkdir()
        self.link = f"- [[{self.source.relative_to(self.vault).with_suffix('')}]]"
        self.catalog.write_text("# 经验索引\n\n" + self.link + "\n", encoding="utf-8")
        self.archive = self.config.runtime_dir / "memory-retired" / (self.task + ".md")
        self.review = "TEST-final-reject"
        # Explicit fixture seed (not a call into publication/review/retirement).
        with closing(sqlite3.connect(self.store.path)) as conn:
            conn.execute("PRAGMA journal_mode=DELETE").fetchone()
            conn.execute(
                "INSERT INTO memory_candidates(task_id,status,staged_path,published_path,evidence_sha256,"
                "created_at,updated_at,published_at) VALUES(?,?,?,?,?,1,3,2)",
                (self.task, "final_rejected", str(self.root / "draft.md"), str(self.source), self.staged_sha),
            )
            conn.execute(
                "INSERT INTO memory_reviews(id,task_id,stage,decision,note,candidate_sha256,created_at)"
                " VALUES(?,?,'final','reject','not included in receipt',?,3)",
                (self.review,self.task,self.staged_sha),
            )
            conn.commit()

    def note(self, task):
        # Published bytes intentionally have a different hash than the staged candidate.
        return (f'---\ntype: "experience"\nstatus: "revalidation_required"\nsource_task_id: "{task}"\n'
                '---\n\n# Fixture\n\nDO-NOT-PRINT-THIS-CONTENT\n').encode("utf-8")

    def snapshot(self):
        return {
            str(path.relative_to(self.root)): (
                (path.lstat().st_ino, stat.S_IMODE(path.lstat().st_mode)),
                os.readlink(path) if path.is_symlink() else path.read_bytes() if path.is_file() else None,
            )
            for path in self.root.rglob("*")
        }

    def run_plan(self, *args):
        output = io.StringIO()
        with redirect_stdout(output), patch.object(self.store.__class__, "initialize",
                                                   side_effect=AssertionError("read-only planner initialized the DB")):
            code = cli.main(["--config", str(self.config.path), "memory-rejected-archive", self.task, "--plan", *args])
        result = json.loads(output.getvalue())
        self.assertNotIn("DO-NOT-PRINT-THIS-CONTENT", output.getvalue())
        self.assertNotIn("not included in receipt", output.getvalue())
        self.assertEqual(0, result["writes_performed"])
        self.assertFalse(result["apply_available"])
        return code, result

    def test_plan_is_repeatable_and_has_exact_separate_bindings(self):
        before = self.snapshot()
        code, first = self.run_plan()
        self.assertEqual(0, code)
        self.assertEqual("active_note_requires_reconciliation", first["status"])
        self.assertEqual(self.review, first["final_reject_review_id"])
        self.assertEqual(self.staged_sha, first["candidate_sha256"])
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(), first["source"]["object"]["sha256"])
        self.assertEqual(self.source.lstat().st_ino, first["source"]["object"]["ino"])
        self.assertNotEqual(first["candidate_sha256"], first["source"]["object"]["sha256"])
        self.assertEqual(self.catalog.lstat().st_ino, first["catalog"]["object"]["ino"])
        self.assertEqual(1, first["catalog"]["exact_generated_links"])
        self.assertEqual(str(self.archive), first["destination"]["path"])
        self.assertIsNone(first["destination"]["object"])
        self.assertIsNone(first["destination"]["parent"])
        self.assertEqual((0, first), self.run_plan("--expect-plan-sha256", first["plan_sha256"]))
        self.assertEqual(before, self.snapshot())
        self.assertEqual("final_rejected", self.store.get_memory_candidate(self.task)["status"])

    def test_catalog_content_edit_and_destination_directory_creation_invalidate_snapshot(self):
        _, first = self.run_plan()
        self.catalog.write_text(self.catalog.read_text() + "\n- other user note\n")
        self.archive.parent.mkdir()
        before = self.snapshot()
        code, changed = self.run_plan("--expect-plan-sha256", first["plan_sha256"])
        self.assertEqual((1, "plan_changed"), (code, changed["status"]))
        self.assertNotEqual(first["plan_sha256"], changed["plan_sha256"])
        self.assertEqual(before, self.snapshot())

    def test_same_bytes_new_inode_also_invalidates_snapshot(self):
        _, first = self.run_plan()
        other = self.source.with_name("same-bytes.md")
        other.write_bytes(self.source.read_bytes())
        os.replace(other, self.source)
        before = self.snapshot()
        code, result = self.run_plan("--expect-plan-sha256", first["plan_sha256"])
        self.assertEqual((1, "plan_changed"), (code, result["status"]))
        self.assertEqual(before, self.snapshot())

    def test_occupied_dest_and_alias_link_are_conflicts_and_leave_both_objects(self):
        self.archive.parent.mkdir()
        self.archive.write_bytes(self.note("foreign-task"))
        self.catalog.write_text(f"[[{self.source.stem}|别名]]\n", encoding="utf-8")
        before = self.snapshot()
        code, report = self.run_plan()
        self.assertEqual((1, "conflict"), (code, report["status"]))
        self.assertCountEqual(report["problems"], ["source_and_destination_both_present",
                                                    "destination_task_identity_mismatch",
                                                    "catalog_links_not_a_single_plain_generated_line"])
        self.assertEqual(before, self.snapshot())

    def test_existing_archive_is_never_claimed_as_verified_recovery(self):
        self.archive.parent.mkdir()
        self.source.rename(self.archive)
        self.catalog.write_text("# 经验索引\n", encoding="utf-8")
        before = self.snapshot()
        code, report = self.run_plan()
        self.assertEqual((0, "archive_present_manual_verify"), (code, report["status"]))
        self.assertTrue(report["needs_manual_reconciliation"])
        self.assertEqual(before, self.snapshot())

    def test_note_symlink_is_blocked_without_reading_its_target(self):
        foreign = self.root / "foreign.md"
        foreign.write_bytes(b"unrelated")
        self.source.unlink()
        self.source.symlink_to(foreign)
        before = self.snapshot()
        code, report = self.run_plan()
        self.assertEqual((1, "blocked"), (code, report["status"]))
        self.assertEqual(before, self.snapshot())

    def test_stale_final_receipt_and_no_apply_flag(self):
        with closing(sqlite3.connect(self.store.path)) as conn, conn:
            conn.execute("UPDATE memory_reviews SET candidate_sha256=? WHERE id=?", ("b" * 64, self.review))
        before = self.snapshot()
        code, report = self.run_plan()
        self.assertEqual((1, "blocked"), (code, report["status"]))
        self.assertIn("终审", report["error"])
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as err:
            cli.main(["--config", str(self.config.path), "memory-rejected-archive", self.task, "--apply"])
        self.assertEqual(2, err.exception.code)
        self.assertEqual(before, self.snapshot())

    def seed_history(self, task, status, path, at):
        with closing(sqlite3.connect(self.store.path)) as conn, conn:
            conn.execute("INSERT INTO memory_candidates(task_id,status,staged_path,published_path,evidence_sha256,"
                         "created_at,updated_at,published_at) VALUES(?,?,?,?,?,1,5,?)",
                         (task, status, str(self.root / "instance.md"), path, self.staged_sha, at))

    def run_inventory(self, *args, note_file_guard=True):
        from xiaoba_agentos import rejected_archive
        out = io.StringIO()
        real_file = rejected_archive._file

        def catalog_only(fd, name):
            if name != self.catalog.name:
                raise AssertionError(f"inventory opened a non-catalog object: {name}")
            return real_file(fd, name)

        with redirect_stdout(out), patch.object(self.store.__class__, "initialize",
                                                side_effect=AssertionError("inventory initialized the DB")):
            guard = patch.object(rejected_archive, "_file", side_effect=catalog_only) if note_file_guard else nullcontext()
            with guard:
                code = cli.main(["--config", str(self.config.path), "memory-rejected-archive", "--list", *args])
        self.assertNotIn("DO-NOT-PRINT-THIS-CONTENT", out.getvalue())
        self.assertNotIn(self.source.name, out.getvalue())
        self.assertNotIn(str(self.archive), out.getvalue())
        result = json.loads(out.getvalue())
        self.assertEqual(0, result["writes_performed"])
        self.assertFalse(result["apply_available"])
        return code, result

    def test_inventory_pages_only_historical_final_rejections_and_opens_no_note_bodies(self):
        next_task = self.store.submit("isolated second historical row", 1)
        never_published = self.store.submit("did not publish", 1)
        current = self.store.submit("published and still active", 1)
        self.seed_history(next_task, "final_rejected", None, 2)
        self.seed_history(never_published, "final_rejected", None, None)
        self.seed_history(current, "published", str(self.vault / "unrelated.md"), 2)
        with closing(sqlite3.connect(self.store.path)) as conn:
            conn.execute("PRAGMA journal_mode=DELETE").fetchone()
        self.archive.parent.mkdir()
        self.archive.write_bytes(self.note(self.task))
        before = self.snapshot()
        code, page = self.run_inventory("--limit", "1")
        self.assertEqual((0, 1, True), (code, page["count"], page["has_more"]))
        first, = page["items"]
        self.assertEqual(first["task_id"], self.task)
        self.assertTrue(first["historical_receipt_bound"])
        self.assertEqual(first["source_entry"], "present_unverified")
        self.assertIn("source_and_destination_both_present", first["reasons"])
        self.assertIn("catalog_still_links", page["reason_text"])
        self.assertIn(" --plan", first["next"])
        resume = str(page["next_after_rowid"])
        code, second = self.run_inventory("--limit", "1", "--after-rowid", resume)
        self.assertEqual((0, 1, False), (code, second["count"], second["has_more"]))
        missing, = second["items"]
        self.assertEqual(next_task, missing["task_id"])
        self.assertIn("source_path_unbound", missing["reasons"])
        self.assertIn("final_reject_binding_unknown", missing["reasons"])
        self.assertIsNone(missing["next"])
        self.assertEqual(before, self.snapshot())

    def test_inventory_never_follows_links_and_names_ambiguous_history_without_overclaim(self):
        self.archive.parent.mkdir()
        foreign = self.root / "unrelated-file.md"
        foreign.write_bytes(b"unrelated target")
        self.source.unlink()
        self.source.symlink_to(foreign)
        self.archive.symlink_to(foreign)
        (self.archive.parent / f"{self.task}-old.md").write_bytes(b"unknown old archive")
        self.catalog.write_text(f"[[{self.source.stem}#小节|别名]]\n", encoding="utf-8")
        before = self.snapshot()
        code, page = self.run_inventory()
        self.assertEqual(code, 0)
        one, = page["items"]
        self.assertEqual(one["source_entry"], "untrusted")
        self.assertEqual(one["destination_entry"], "untrusted")
        self.assertEqual(1, one["catalog_link_observations"])
        self.assertCountEqual(one["reasons"], ["source_entry_untrusted", "destination_entry_untrusted",
                                              "legacy_archive_name_present", "catalog_reference_ambiguous",
                                              "catalog_still_links"])
        self.assertEqual(before, self.snapshot())

    def test_inventory_surfaces_bounded_scan_and_missing_catalog_separately(self):
        from xiaoba_agentos import rejected_archive
        self.archive.parent.mkdir()
        for index in range(3):
            (self.archive.parent / f"foreign-{index}.md").write_bytes(b"cannot be searched")
        self.catalog.unlink()
        before = self.snapshot()
        with patch.object(rejected_archive, "_LEGACY_SCAN_LIMIT", 2):
            code, page = self.run_inventory()
        self.assertEqual(code, 0)
        self.assertFalse(page["legacy_name_scan_complete"])
        self.assertEqual("missing", page["catalog_state"])
        one, = page["items"]
        self.assertIsNone(one["catalog_link_observations"])
        self.assertIn("legacy_archive_search_incomplete", one["reasons"])
        self.assertIn("catalog_unavailable", one["reasons"])
        self.assertEqual(before, self.snapshot())

    def test_inventory_rejects_out_of_bounds_parameters(self):
        before = self.snapshot()
        for args in (("--limit", "0"), ("--limit", "51"), ("--after-rowid", "-1"),
                     ("--after-rowid", str(1 << 63)), ("--expect-plan-sha256", "c" * 64)):
            with self.subTest(args=args):
                code, result = self.run_inventory(*args)
                self.assertEqual((1, "blocked"), (code, result["status"]))
        self.assertEqual(before, self.snapshot())

    def test_sparse_inventory_window_advances_without_declaring_no_cases(self):
        from xiaoba_agentos import rejected_archive
        later = self.store.submit("historical row after sparse region", 1)
        sparse = self.store.submit("unpublished historical row", 1)
        self.seed_history(sparse, "final_rejected", None, None)
        self.seed_history(later, "final_rejected", None, 4)
        with closing(sqlite3.connect(self.store.path)) as conn:
            conn.execute("PRAGMA journal_mode=DELETE").fetchone()
        before = self.snapshot()
        with patch.object(rejected_archive, "_ROW_WINDOW", 1):
            _, first = self.run_inventory()
            self.assertTrue(first["has_more"])
            _, middle = self.run_inventory("--after-rowid", str(first["next_after_rowid"]))
            self.assertEqual("scan_page_empty", middle["status"])
            self.assertTrue(middle["has_more"])
            self.assertEqual(0, middle["count"])
            self.assertEqual(1, middle["candidate_window"])
            _, last = self.run_inventory("--after-rowid", str(middle["next_after_rowid"]))
        self.assertEqual(later, last["items"][0]["task_id"])
        self.assertFalse(last["has_more"])
        self.assertEqual(before, self.snapshot())
