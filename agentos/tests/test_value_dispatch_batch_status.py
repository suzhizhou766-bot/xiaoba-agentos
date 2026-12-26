"""The batch CLI communicates every selected candidate's actual dispatch outcome."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_w2_h_value_queue_and_cli import _make_config, _run_cli, _seed_unscored_candidate


class ValueDispatchBatchStatusTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.config, _, self.store = _make_config(self.root)

    def seed(self, name):
        return _seed_unscored_candidate(self.root, self.store, name)[0]

    def dispatch(self, *args):
        code, output, _ = _run_cli(["--config", str(self.config), "memory-value-dispatch", *args, "--json"])
        return code, json.loads(output)

    def test_actual_empty_pool_cannot_report_success(self):
        self.seed("first")
        self.seed("second")
        code, result = self.dispatch("--all")
        self.assertEqual(code, 1)
        self.assertEqual(result["status"], result["results"][0]["status"])
        self.assertNotEqual(result["status"], "ok")
        self.assertEqual([row["ok"] for row in result["results"]], [False, False])

    def test_empty_queue_is_a_successful_noop(self):
        self.assertEqual(self.dispatch("--all"), (0, {"status": "ok", "count": 0, "results": []}))

    def test_batch_summary_agrees_with_each_receipt(self):
        for counter, (states, expected, code) in enumerate([
            (["completed", "completed"], "ok", 0),
            (["completed", "failed"], "partial", 1),
            (["failed", "failed"], "failed", 1),
            (["waiting_receipts", "needs_info"], "incomplete", 1),
            (["needs_info"], "needs_info", 1),
        ]):
            with self.subTest(states=states):
                ids = [self.seed(f"candidate {counter} {index}") for index in range(len(states))]
                with patch("xiaoba_agentos.value_queue._default_value_review_runner",
                           side_effect=[{"status": state} for state in states]):
                    actual_code, result = self.dispatch("--all")
                self.assertEqual((actual_code, result["status"]), (code, expected))
                self.assertEqual([row["status"] for row in result["results"]], states)
                self.assertEqual([row["task_id"] for row in result["results"]], ids)

    def test_omitted_id_agrees_with_explicit_failure(self):
        task_id = self.seed("single")
        with patch("xiaoba_agentos.value_queue._default_value_review_runner", return_value={"status": "failed"}):
            first_code, first = self.dispatch()
            retry_code, retry = self.dispatch("--task-id", task_id)
        self.assertEqual((first_code, first["status"]), (1, "failed"))
        self.assertEqual((retry_code, retry["status"]), (first_code, first["status"]))

    def test_changed_candidate_keeps_previous_receipts_and_stops(self):
        first, second, _ = [self.seed(f"candidate {n}") for n in range(3)]
        with patch("xiaoba_agentos.value_queue.dispatch_value_review_item", side_effect=[
            {"ok": True, "status": "completed", "task_id": first},
            ValueError("候选已变化或不在待价值评分队列"),
        ]) as runner:
            code, result = self.dispatch("--all")
        self.assertEqual(runner.call_count, 2)
        self.assertEqual((code, result["status"], result["unattempted_count"]), (1, "partial", 1))
        self.assertEqual([row["task_id"] for row in result["results"]], [first, second])
