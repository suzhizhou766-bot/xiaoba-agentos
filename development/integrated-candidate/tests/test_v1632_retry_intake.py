"""v1.6.32 M06: bounded lease recovery, real CLI intake failure response."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from fixtures_review import _event_count, _raw_config
from xiaoba_agentos.receipts import ExecutionReceiptStore
from xiaoba_agentos.store import EventStore, LeaseLostError


ROOT = Path(__file__).resolve().parents[1]


class RetryLeaseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = EventStore(self.root / "runtime" / "agentos.sqlite3")
        self.store.initialize()

    def test_expired_lease_freezes_at_limit_preserves_evidence_and_requires_explicit_resume(self):
        task = self.store.submit("TEST repeated worker exits", max_attempts=3)
        sibling = self.store.submit("TEST unrelated live lease", max_attempts=1)
        self.store.lease_next(1800, sibling)
        for attempt in range(1, 4):
            current = self.store.lease_next(1800, task)
            self.assertEqual(attempt, current["attempts"])
            if attempt == 1:
                completed = self.store.start_agent_run(task, "finished", expected_attempt=attempt)
                receipt_path = self.store.path.parent / "receipts" / task / (completed + ".json")
                receipt = ExecutionReceiptStore(receipt_path)
                receipt.record_call({
                    "task_id": task, "step_id": "TEST", "agent": "finished", "tool": "mock",
                    "tool_call_id": completed, "command_hash": "test",
                })
                receipt.associate_result(completed, "TEST result")
                self.store.finish_agent_run(
                    completed, "completed", "TEST done", None, 0, expected_attempt=attempt,
                )
            interrupted = self.store.start_agent_run(task, "unfinished", expected_attempt=attempt)
            self.assertEqual(1, self.store.release_task_lease(task, attempt))
            self.assertEqual(1, self.store.recover_expired())
            current = self.store.get_task(task)
            self.assertEqual("retry" if attempt < 3 else "frozen_paused", current["status"])
            self.assertIsNone(current["lease_until"])
            self.assertTrue(self.store.owns_lease(sibling, 1))
            self.assertEqual("interrupted", self.store.latest_agent_runs(task)["unfinished"]["status"])

        self.assertIsNone(self.store.lease_next(1800, task))
        self.assertEqual(0, self.store.recover_expired())
        self.assertEqual(1, _event_count(self.store, task, "task.frozen"))
        self.assertEqual(3, _event_count(self.store, task, "task.leased"))
        self.assertEqual(1, _event_count(self.store, task, "task.lease_attempt_budget_exhausted"))
        self.assertEqual(3, _event_count(self.store, task, "task.lease_recovered"))
        current = self.store.get_task(task)
        frozen = json.loads(current["freeze_json"])
        self.assertEqual({"attempts": 3, "max_attempts": 3}, frozen["lease_budget"])
        self.assertEqual([completed], [r["run_id"] for r in frozen["completed_runs"]])
        self.assertEqual(hashlib.sha256(receipt_path.read_bytes()).hexdigest(),
                         frozen["execution_receipts"][0]["sha256"])
        with self.assertRaises(LeaseLostError):
            self.store.finish_agent_run(interrupted, "completed", "stale", None, 0, expected_attempt=3)
        with self.assertRaisesRegex(ValueError, "freeze hash"):
            self.store.resume_task(task, "incorrect", receipt_root=receipt_path.parent.parent,
                                   enabled_names=[], health_max_age_seconds=60)
        resumed = self.store.resume_task(task, current["freeze_hash"], receipt_root=receipt_path.parent.parent,
                                         enabled_names=[], health_max_age_seconds=60)
        self.assertEqual("retry", resumed["status"])
        self.assertEqual(4, self.store.lease_next(1800, task)["attempts"])
        self.assertTrue(self.store.verify_event_chain()["ok"])

    def test_preexisting_exhausted_retry_does_not_block_next_ready_task(self):
        task = self.store.submit("TEST old exhausted row", max_attempts=1, priority=2)
        sibling = self.store.submit("TEST eligible row", max_attempts=1)
        self.store.lease_next(1800, task)
        # Seed what an older recovery implementation could leave on disk.
        with self.store.connect() as db:
            db.execute("UPDATE tasks SET status='retry',lease_until=NULL WHERE id=?", (task,))
        self.assertEqual(sibling, self.store.lease_next(1800)["id"])
        self.assertEqual("frozen_paused", self.store.get_task(task)["status"])
        self.assertEqual(1, self.store.get_task(task)["attempts"])
        self.assertEqual(1, _event_count(self.store, task, "task.lease_attempt_budget_exhausted"))
        self.assertTrue(self.store.verify_event_chain()["ok"])


class IntakeTests(unittest.TestCase):
    def test_failed_intake_is_blocked_and_corrected_message_can_be_resubmitted_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            config = _raw_config(root)
            skills = ROOT / "tests" / "fixtures" / "content" / "skills"
            config.update(release={"expected_version": "1.6.32"},
                          skills={"root_dir": str(skills), "index_path": str(skills / "index.json"),
                                  "max_selected": 0})
            path = root / "agentos.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            context = root / "context.txt"
            cmd = [str(ROOT / "bin" / "agentos"), "--config", str(path), "intake", "TEST review",
                   "--message-id", "intake-fixture-1", "--explicit-agentos", "--submit",
                   "--context-file", str(context)]
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", HOME=str(root))
            env.pop("PYTHONPATH", None)

            def invoke():
                result = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=30)
                return result.returncode, json.loads(result.stdout)

            store = EventStore(root / "runtime" / "agentos.sqlite3")
            code, missing = invoke()
            self.assertEqual(1, code)
            self.assertEqual("blocked", missing["status"])
            self.assertEqual("not_submitted", missing["submission"])
            self.assertNotIn("task_id", missing)
            self.assertNotIn("route_id", missing)
            self.assertIsNone(store.active_session())
            self.assertEqual([], store.list_tasks())
            context.write_bytes(b"x" * 65537)
            code, oversized = invoke()
            self.assertEqual(1, code)
            self.assertEqual("blocked", oversized["status"])
            self.assertEqual("not_submitted", oversized["submission"])
            self.assertNotIn("route_id", oversized)
            self.assertIsNone(store.active_session())
            self.assertIn("64 KiB", oversized["error"])
            self.assertEqual([], store.list_tasks())
            context.write_text("TEST Source context", encoding="utf-8")
            code, accepted = invoke()
            self.assertEqual(0, code, accepted)
            self.assertEqual("pending", accepted["status"])
            self.assertTrue(accepted["route_id"])
            code, repeated = invoke()
            self.assertEqual(0, code, repeated)
            self.assertEqual(accepted["task_id"], repeated["task_id"])
            self.assertEqual(accepted["route_id"], repeated["route_id"])
            self.assertEqual(1, len(store.list_tasks()))
            self.assertTrue(store.verify_event_chain()["ok"])
