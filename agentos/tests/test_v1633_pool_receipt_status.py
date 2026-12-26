"""A structurally valid non-completion is not a bad receipt or a vote."""
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fixtures_review import _event_count, _run_cli
from test_pool_dispatch import _config, _seed, _source, _FakePoolResource
from xiaoba_agentos.adapters import PermanentAdapterError, PoolCliAdapter
from xiaoba_agentos.orchestrator import Orchestrator
from xiaoba_agentos.pool_faults import classify_pool, cooldown
from xiaoba_agentos.recovery import classify_failure
from xiaoba_agentos.store import EventStore


CODES = {"blocked": "receipt_reported_blocked", "failed": "receipt_reported_failed"}
PRIVATE = "TEST detail that must stay in the work receipt"


class PoolReceiptStatusTests(unittest.TestCase):
    def test_known_non_completion_is_a_content_free_permanent_fault_even_for_safe_review(self):
        with tempfile.TemporaryDirectory() as folder:
            adapter = PoolCliAdapter(SimpleNamespace(name="TEST", raw={
                "pool_source": {"reviewer_id": "TEST"},
                "workspace_root": folder,
                "safe_review_retry": True,
            }))
            for status, code in CODES.items():
                with self.subTest(status=status):
                    def run_task(*_args, **_kwargs):
                        return {"status": status, "body": PRIVATE + " HTTP 429",
                                "metadata": {"verdict": "PASS"}}

                    resource = SimpleNamespace(run_task=run_task)
                    with patch("xiaoba_agentos.adapters._pool_cli_factory", return_value=lambda *_: resource):
                        with self.assertRaises(PermanentAdapterError) as result:
                            adapter.run("TEST", "")
                    error = result.exception
                    self.assertFalse(error.transient)
                    self.assertEqual(code, classify_pool(error))
                    classified = classify_failure(error)
                    self.assertEqual(code, classified.name)
                    self.assertTrue(classified.user_action_required)
                    self.assertFalse(classified.external)
                    self.assertIn("工作回执", str(error))
                    self.assertNotIn(PRIVATE, str(error))
                    self.assertNotIn("429", str(error))

    def test_missing_unknown_or_nontext_fields_stay_format_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            adapter = PoolCliAdapter(SimpleNamespace(name="TEST", raw={
                "pool_source": {"reviewer_id": "TEST"},
                "workspace_root": folder,
            }))
            for payload in (None, [], {"body": "text"}, {"status": "unknown", "body": "text"},
                            {"status": [], "body": "text"}, {"status": "blocked"},
                            {"status": "failed", "body": " \n "},
                            {"status": "completed", "body": {"not": "text"}},
                            {"status": "blocked", "body": 42}):
                with self.subTest(payload=payload):
                    resource = SimpleNamespace(run_task=lambda *_: payload)
                    with patch("xiaoba_agentos.adapters._pool_cli_factory", return_value=lambda *_: resource):
                        with self.assertRaises(PermanentAdapterError) as result:
                            adapter.run("TEST", "")
                    self.assertEqual("receipt_format_invalid", result.exception.pool_failure_code)

    def test_blocked_receipts_do_not_count_toward_node_cooldown_or_clear_prior_faults(self):
        with tempfile.TemporaryDirectory() as folder:
            store = EventStore(Path(folder).resolve() / "agentos.sqlite3")
            store.initialize()
            task = store.submit("TEST cooldown", max_attempts=3)

            def finished(code):
                store.append_event(task, "agent.finished", {
                    "agent": "node", "status": "permanent_error", "pool_failure_code": code,
                })

            def state():
                with store.read_only() as db:
                    return cooldown(db, "node")

            for _ in range(4):
                finished(CODES["blocked"])
            self.assertIsNone(state())
            finished("external_cli_failed")
            finished("external_cli_failed")
            finished(CODES["blocked"])
            self.assertIsNone(state())
            finished("external_cli_failed")
            self.assertEqual("external_cli_failed", state()["failure_code"])

    def test_worker_keeps_the_good_peer_but_rejects_non_completion_without_retry(self):
        for status, code in CODES.items():
            with self.subTest(status=status), tempfile.TemporaryDirectory() as folder:
                config = _config(Path(folder).resolve(), [])
                store = EventStore(config.database_path)
                store.initialize()
                _seed(store, [_source("good", "cli:one", "m1"), _source("not-done", "cli:two", "m2")])
                task = store.submit("TEST two independent reviews", max_attempts=3)
                invocations = []

                class Resource(_FakePoolResource):
                    def run_task(self, task_id, step_code, instruction, materials):
                        node = self.source["reviewer_id"]
                        invocations.append(node)
                        if node == "not-done":
                            return {"status": status, "body": PRIVATE,
                                    "metadata": {"verdict": "PASS"}}
                        return super().run_task(task_id, step_code, instruction, materials)

                with patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}), \
                        patch("xiaoba_agentos.adapters._pool_cli_factory", return_value=Resource):
                    result = Orchestrator(config, store).run_once()
                    self.assertEqual("frozen_paused", result["status"], result)
                    self.assertEqual("idle", Orchestrator(config, store).run_once()["status"])
                self.assertCountEqual(invocations, ["good", "not-done"])
                current = store.get_task(task)
                self.assertEqual(1, current["attempts"])
                self.assertIsNone(current["result"])
                self.assertIsNone(store.get_memory_candidate(task))
                self.assertEqual(code, current["failure_class"])
                runs = store.latest_agent_runs(task)
                self.assertEqual("completed", runs["good"]["status"])
                self.assertEqual("permanent_error", runs["not-done"]["status"])
                self.assertEqual(code, runs["not-done"]["failure_class"])
                self.assertIsNone(runs["not-done"]["output"])
                rows = store.agent_health(enabled_names=["not-done"])
                if status == "blocked":
                    self.assertEqual([], rows)
                else:
                    self.assertEqual(["degraded"], [row["status"] for row in rows])
                freeze = json.loads(current["freeze_json"])
                self.assertEqual(["good"], [run["agent"] for run in freeze["completed_runs"]])
                with store.read_only() as db:
                    events = db.execute("SELECT event_type,payload_json FROM events WHERE task_id=?", (task,)).fetchall()
                self.assertNotIn("task.completed", {row["event_type"] for row in events})
                reported = [json.loads(row["payload_json"]) for row in events if row["event_type"] == "agent.finished"]
                self.assertIn(code, [event.get("pool_failure_code") for event in reported])
                self.assertNotIn(PRIVATE, json.dumps([result, current, runs, reported], ensure_ascii=False))
                self.assertTrue(store.verify_event_chain()["ok"])

    def test_reported_block_allows_only_explicit_resume_without_new_node_test(self):
        with tempfile.TemporaryDirectory() as folder:
            config = _config(Path(folder).resolve(), [])
            store = EventStore(config.database_path)
            store.initialize()
            good = _source("good", "cli:one", "m1")
            blocked = _source("blocked", "cli:two", "m2")
            # A ready seat was attested before freezing; this is not a post-freeze test.
            blocked["node"]["test"]["finished_at"] = time.time() - 60
            _seed(store, [good, blocked])
            task = store.submit("TEST recover task permissions", max_attempts=3)
            cmd = ["--config", str(config.path), "task-resume", task, "--freeze-hash"]
            calls = []
            permission_restored = False

            class Resource(_FakePoolResource):
                def run_task(self, task_id, step_code, instruction, materials, *, attempt=0):
                    node = self.source["reviewer_id"]
                    calls.append((node, attempt))
                    if node == "blocked" and not permission_restored:
                        return {"status": "blocked", "body": PRIVATE}
                    return super().run_task(task_id, step_code, instruction, materials)

            with patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}), \
                 patch("xiaoba_agentos.adapters._pool_cli_factory", return_value=Resource):
                worker = Orchestrator(config, store)
                first = worker.run_once()
                self.assertEqual("frozen_paused", first["status"], first)
                self.assertEqual("idle", worker.run_once()["status"])
                wrong = _run_cli(cmd + ["0" * 64])
                self.assertEqual(1, wrong[0], wrong)
                self.assertIn("freeze hash mismatch", wrong[1]["error"])
                accepted = _run_cli(cmd + [first["freeze_hash"]])
                self.assertEqual(0, accepted[0], accepted)
                self.assertEqual("retry", accepted[1]["status"])
                duplicate = _run_cli(cmd + [first["freeze_hash"]])
                self.assertEqual(1, duplicate[0], duplicate)
                second = worker.run_once()
                self.assertEqual("frozen_paused", second["status"], second)
                self.assertEqual("idle", worker.run_once()["status"])
                self.assertEqual(2, store.get_task(task)["attempts"])
                self.assertIsNone(store.get_task(task)["result"])
                stale = _run_cli(cmd + [first["freeze_hash"]])
                self.assertEqual(1, stale[0], stale)
                permission_restored = True
                accepted = _run_cli(cmd + [second["freeze_hash"]])
                self.assertEqual(0, accepted[0], accepted)
                final = worker.run_once()
            self.assertEqual("completed", final["status"], final)
            self.assertCountEqual([("good", 0), ("blocked", 0), ("blocked", 1), ("blocked", 2)], calls)
            self.assertEqual([], store.agent_health(enabled_names=["blocked"]))
            self.assertEqual(2, _event_count(store, task, "task.resumed"))
            self.assertTrue(store.verify_event_chain()["ok"])

    def test_mixed_or_unknown_faults_keep_their_health_gate(self):
        with tempfile.TemporaryDirectory() as folder:
            store = EventStore(Path(folder).resolve() / "test.sqlite3")
            store.initialize()
            task_scope = {"agent": "task-blocked", "failure_class": CODES["blocked"], "external": False}
            for agent, failure_class, external in (
                ("task-blocked", "external_auth_failed", True),
                ("provider", "external_disconnect", True),
                ("provider", CODES["failed"], False),
                ("provider", "receipt_format_invalid", False),
                ("provider", CODES["blocked"], True),
                ("provider", ["receipt_reported_blocked"], False),
            ):
                with self.subTest(agent=agent, failure_class=failure_class, external=external):
                    task = store.submit("TEST keep strict resume health", max_attempts=3)
                    immutable = store.freeze_task(
                        task, failure_class=CODES["blocked"],
                        failures=[task_scope, {"agent": agent, "failure_class": failure_class,
                                               "external": external, "error": "TEST"}])
                    stamp = immutable["frozen_at"]
                    resume = lambda evidence: store.resume_task(
                        task, immutable["freeze_hash"], enabled_names=[], health_max_age_seconds=3600,
                        retested_nodes=evidence)
                    no_new_test = {"task-blocked": stamp - 60}
                    if agent != "task-blocked":
                        # A newly tested task-local failed seat cannot stand in for a second
                        # failed provider seat; this would count the same seat twice.
                        no_new_test["task-blocked"] = stamp + 1
                    with self.assertRaisesRegex(ValueError, "no current healthy probe"):
                        resume(no_new_test)
                    self.assertEqual("frozen_paused", store.get_task(task)["status"])
                    self.assertEqual(0, _event_count(store, task, "task.resumed"))
                    self.assertEqual("retry", resume({agent: stamp + 1})["status"])
            self.assertTrue(store.verify_event_chain()["ok"])
