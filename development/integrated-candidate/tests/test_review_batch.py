"""Check queue projection, including the SQL budget independently of trial validation."""
import json
import sqlite3
import unittest
from contextlib import nullcontext
from unittest.mock import patch

from xiaoba_agentos.store import EventStore


class ReviewBatchTests(unittest.TestCase):
    def setUp(self):
        db = self.db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE tasks(id TEXT PRIMARY KEY, prompt, result, created_at, session_id, provenance_json);
            CREATE TABLE memory_candidates(task_id TEXT PRIMARY KEY, status);
            CREATE TABLE events(sequence INTEGER PRIMARY KEY, task_id, event_type, payload_json);
            CREATE INDEX ix_events ON events(task_id, event_type, sequence);
            CREATE TABLE agent_runs(task_id, agent_name, status, output, error, latency_ms, created_at, finished_at);
            CREATE TABLE memory_reviews(task_id, stage, decision, note, candidate_sha256, created_at);
        """)
        self.store = EventStore(":memory:")
        self.store.read_only = lambda: nullcontext(db)
        self.enterContext(patch("xiaoba_agentos.experience_workflow.trial_summary", return_value={}))
        self.enterContext(patch("xiaoba_agentos.reuse_scores.projection_tx", return_value={}))

    def populate(self, count):
        self.db.executemany("INSERT INTO tasks(id, created_at) VALUES (?, ?)",
                            [(str(i), i) for i in range(count)])
        self.db.execute("INSERT INTO memory_candidates SELECT id, 'pending_delivery_review' FROM tasks")
        for name, stamp in [("later", 2), ("first", 1), ("tied", 1)]:
            self.db.execute("INSERT INTO agent_runs(task_id, agent_name, created_at) VALUES ('0', ?, ?)", (name, stamp))
            self.db.execute("INSERT INTO memory_reviews(task_id, note, created_at) VALUES ('0', ?, ?)", (name, stamp))
        self.db.executemany("INSERT INTO events(task_id, event_type, payload_json) VALUES (?, ?, ?)", [
            ("0", "judge.decided", '{"v":1}'), ("0", "judge.decided", '{"v":2}'),
            ("1", "judge.decided", "bad"), ("2", "judge.decided", "[]"),
            ("0", "memory.value_assessed", "bad"), ("0", "memory.value_assessed", '{"score":3}'),
        ])

    def test_batched_history_preserves_order_fields_and_latest_events(self):
        self.assertEqual(self.store.review_queue("initial"), [])
        self.populate(17)
        self.db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 8)
        sql = []
        self.db.set_trace_callback(sql.append)
        rows = self.store.review_queue("delivery")
        self.assertEqual(len(sql), 7)  # one queue query plus two history queries per batch
        self.assertEqual([item["task_id"] for item in rows], list(map(str, range(17))))
        first = rows[0]
        for field, column in [("agent_runs", "agent_name"), ("reviews", "note")]:
            self.assertEqual([r[column] for r in first[field]], ["first", "tied", "later"])
            self.assertNotIn("task_id", first[field][0])
            self.assertEqual(rows[-1][field], [])
        self.assertIn("finished_at", first["agent_runs"][0])
        self.assertEqual(first["judge"], {"v": 2})
        self.assertEqual(first["value_assessment"], {"score": 3})
        self.assertTrue(all(item["judge"] is None for item in rows[1:]))
        self.assertNotIn("judge_json", first)
        self.assertNotIn("value_json", first)

    def test_session_has_shorter_run_fields_and_no_assessment(self):
        self.populate(1)
        tasks = [{"id": "0", "agent_runs": [], "reviews": []}]
        self.store._attach_review_history(self.db, tasks, session=True)
        self.assertEqual(set(tasks[0]["agent_runs"][0]), {"agent_name", "status", "output", "error", "latency_ms"})
        self.assertNotIn("value_assessment", tasks[0])

    def test_malformed_current_assessment_still_fails(self):
        self.populate(1)
        self.db.execute("INSERT INTO events(task_id,event_type,payload_json) VALUES ('0','memory.value_assessed','bad')")
        with self.assertRaises(json.JSONDecodeError):
            self.store.review_queue("delivery")


class SessionTimingTests(unittest.TestCase):
    def test_judgement_committed_during_close_is_included(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as root:
            store = EventStore(Path(root) / "session.sqlite")
            store.initialize()
            session = store.start_session()
            task = store.submit("TEST concurrent decision", 1, session_id=session["id"])
            original = store._session_value_queue_status_tx

            def worker_finishes(reader):
                if reader.in_transaction:
                    return original(reader)
                with store.connect(refresh_views=False, timeout=1) as writer:
                    store._append_event_tx(writer, task, "judge.decided", {"version": 2})
                return original(reader)

            with patch.object(store, "_session_value_queue_status_tx", side_effect=worker_finishes):
                result = store.session_review_packet(session["id"])
            self.assertEqual(result["tasks"][0]["judge"], {"version": 2})
