"""Compatibility checks for read-only event store diagnostics."""
from contextlib import nullcontext
from pathlib import Path
import sqlite3
import unittest

from xiaoba_agentos.store import EventStore


class EventDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.store = EventStore(Path(__file__))  # Existing path for schema_status.
        self.store.read_only = lambda: nullcontext(self.db)

    def test_partial_schema_reports_original_labels_in_order(self):
        self.db.execute("CREATE TABLE tasks (session_id TEXT, freeze_json TEXT)")
        problems = self.store.schema_status()["problems"]
        self.assertEqual(problems[0], f"schema_version=0, expected={self.store.DATABASE_SCHEMA_VERSION}")
        self.assertTrue(problems[1].startswith("missing_tables=agent_health,agent_runs,"))
        self.assertEqual(problems[2:], [
            "missing_task_columns=execution_mode,execution_snapshot_hash,execution_snapshot_json,"
            "failure_class,freeze_hash,idempotency_key,provenance_json,resume_generation,route_decision_id",
            "missing_agent_run_columns=failure_class",
            "missing_review_columns=candidate_sha256",
            "missing_route_columns=policy_version",
            "missing_repair_columns=lease_until",
        ])

    def test_summary_streams_pending_rows_and_excludes_resolved_recovery(self):
        self.db.executescript("""
            CREATE TABLE tasks(status);
            CREATE TABLE route_decisions(route);
            CREATE TABLE memory_candidates(status);
            CREATE TABLE repair_jobs(status);
            CREATE TABLE work_sessions(status,created_at);
            CREATE TABLE constraint_holds(status);
            CREATE TABLE events(task_id,event_type);
            CREATE TABLE notifications(task_id,kind,status,created_at);
            INSERT INTO events VALUES ('a','task.cancelled');
            INSERT INTO notifications VALUES ('a','task.recovery_blocked','pending',1),
                ('a','notice','pending',3),('b','task.recovery_blocked','pending',2),
                ('b','notice','acknowledged',4);
        """)
        rows = self.store._pending_notifications_tx(self.db)
        self.assertIs(iter(rows), rows)
        self.assertEqual([row["task_id"] for row in rows], ["b", "a"])
        self.assertEqual(self.store.summary()["pending_notifications"], 2)

    def test_local_history_uses_owner_but_cross_task_audit_still_checks_payload(self):
        from xiaoba_agentos.delivery_events import rows
        from xiaoba_agentos.experience_loop import _application_payload_problems, _events
        self.db.executescript("""
            CREATE TABLE events(sequence INTEGER PRIMARY KEY, event_id, task_id, event_type, payload_json);
            INSERT INTO events VALUES
                (1, 'a', 'A', 'memory.reviewed', '{"n":1}'),
                (2, 'b', 'B', 'memory.reviewed', '{"n":2}'),
                (3, 'c', 'A', 'memory.reviewed', 'bad'),
                (4, 'd', 'B', 'memory.application_recorded', '{"candidate_id":"A"}');
        """)
        local = _events(self.db, "memory.reviewed", "A")
        self.assertEqual(local, [{"n": 1, "event_id": "a", "sequence": 1}])
        self.assertEqual(len(_events(self.db, "memory.reviewed")), 2)
        _, errors = rows(self.db, ("memory.reviewed",), task_id="A")
        self.assertEqual([error["event_id"] for error in errors], ["c"])
        self.assertEqual([e["event_id"] for e in _application_payload_problems(self.db, "A")], ["d"])
