"""Tests for ordinary new_experience dual-seat verdict conflict visibility and v4 value scoring."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_card37 as card37_fixture
from test_pool_dispatch import (
    _FakePoolResource,
    _config as _pool_config,
    _page_source,
    _patch_pool_cli,
    _seed as _pool_seed,
    _source as _pool_source,
)
from test_v1639_skill_review_architecture import FAIL_BODY, PASS_BODY, _sample_skill_prompt
from xiaoba_agentos import cli
from xiaoba_agentos.adapters import AgentResult
from xiaoba_agentos.host_completion import complete_host
from xiaoba_agentos.orchestrator import DeterministicJudge, Orchestrator
from xiaoba_agentos.output_hygiene import contains_non_answer_markers, detect_reasoning_leak
from xiaoba_agentos.review_ui_assets.workflow_query import assessment_projection
from xiaoba_agentos.store import EventStore
from xiaoba_agentos.value_queue import (
    _assessment_payload,
    _versioned_payload,
    validated_assessment_tx,
)
from xiaoba_agentos.value_scoring import (
    ConflictingValueReceipt,
    decide,
    from_body,
    receipt_verdict,
)


def _receipt_body(task_id: str, verdict: str, score: float, detail: str, *, duplicate: str = "无") -> str:
    return (
        f"证据引用：task:{task_id}\n"
        f"审查结论：{verdict}\n"
        f"审查类型：new_experience\n"
        f"适用条件：仅适用于隔离测试夹具场景\n"
        f"评分：{score}\n"
        f"重复经验：{duplicate}\n"
        f"{detail}"
    )


class VerdictConflictValueUnitTests(unittest.TestCase):
    """Unit tests for receipt_verdict, from_body, decide, and v3/v4 event schemas."""

    def test_receipt_verdict_and_from_body_unify_json_and_text_rules(self):
        self.assertEqual("PASS", receipt_verdict('{"verdict": "PASS", "score": 8}'))
        self.assertEqual("FAIL", receipt_verdict('{"verdict": "FAIL", "score": 5}'))
        self.assertEqual("NEEDS_INFO", receipt_verdict('{"verdict": "NEEDS_INFO", "score": 4}'))
        self.assertIsNone(receipt_verdict('{"verdict": "UNKNOWN", "score": 5}'))
        self.assertIsNone(receipt_verdict('{"verdict": "PASS", "duplicate_of": "A", "重复经验": "B"}'))

        self.assertEqual("PASS", receipt_verdict("审查结论：PASS\n评分：8"))
        self.assertEqual("PASS", receipt_verdict("审查结论：PASS\n结论：PASS\n评分：8"))
        self.assertIsNone(receipt_verdict("审查结论：PASS\n审查结论：FAIL\n评分：8"))
        self.assertIsNone(receipt_verdict("无结论普通正文\n评分：8"))

        parsed_text = from_body("node-a", "审查结论：FAIL\n评分：6\n重复经验：无")
        self.assertEqual("FAIL", parsed_text["verdict"])
        self.assertEqual(6.0, parsed_text["score"])

        parsed_json = from_body("node-b", json.dumps({"verdict": "PASS", "score": 7, "duplicate_of": None}))
        self.assertEqual("PASS", parsed_json["verdict"])
        self.assertEqual(7, parsed_json["score"])

        with self.assertRaises(ConflictingValueReceipt):
            from_body("node-c", '{"verdict": "PASS", "score": 7, "duplicate_of": "X1", "重复经验": "X2"}')

    def test_decide_partial_or_missing_verdicts_falls_back_to_legacy_behavior(self):
        partial = decide([
            {"reviewer_id": "A", "score": 5, "verdict": "PASS"},
            {"reviewer_id": "B", "score": 4, "verdict": None},
        ])
        self.assertEqual({}, partial["verdicts"])
        self.assertFalse(partial["verdict_conflict"])
        self.assertEqual("below_threshold", partial["reason"])
        self.assertEqual("discard", partial["decision"])

        priority_dup = decide([
            {"reviewer_id": "A", "score": 7, "verdict": "PASS", "duplicate_of": "EXP-1"},
            {"reviewer_id": "B", "score": 6, "verdict": "FAIL"},
        ])
        self.assertEqual({"A": "PASS", "B": "FAIL"}, priority_dup["verdicts"])
        self.assertTrue(priority_dup["verdict_conflict"])
        self.assertEqual("duplicate", priority_dup["reason"])
        self.assertEqual("initial_review", priority_dup["decision"])

    def test_historical_v3_event_still_passes_assessment_payload(self):
        """Case 13f: historical v1-v3 events without verdicts continue to validate unchanged."""
        sha = "a" * 64
        v3_average = {
            "version": 3,
            "candidate_sha256": sha,
            "scores": {"A": 7, "B": 6},
            "samples": 2,
            "average": 6.5,
            "spread": 1,
            "duplicate_of": [],
            "reason": "average",
            "decision": "initial_review",
            "human_approval": False,
            "review_mode": "two_pool",
        }
        v3_discard = {
            "version": 3,
            "candidate_sha256": sha,
            "scores": {"A": 5, "B": 4},
            "samples": 2,
            "average": 4.5,
            "spread": 1,
            "duplicate_of": [],
            "reason": "below_threshold",
            "decision": "discard",
            "human_approval": False,
            "review_mode": "two_pool",
        }
        self.assertEqual(3, _versioned_payload(json.dumps(v3_average), "memory.value_assessed")["version"])
        normalized_avg = _assessment_payload(v3_average)
        self.assertEqual(v3_average, normalized_avg)
        self.assertNotIn("verdicts", normalized_avg)
        self.assertEqual(v3_discard, _assessment_payload(v3_discard))

    def test_forged_v4_events_are_rejected(self):
        """Case 13g: forged v4 payloads with mismatched verdict_conflict or wrong reason are rejected."""
        sha = "b" * 64
        valid_v4 = {
            "version": 4,
            "candidate_sha256": sha,
            "scores": {"A": 5, "B": 4},
            "samples": 2,
            "average": 4.5,
            "spread": 1,
            "duplicate_of": [],
            "reason": "disagreement",
            "decision": "initial_review",
            "human_approval": False,
            "review_mode": "two_pool",
            "verdicts": {"A": "PASS", "B": "FAIL"},
            "verdict_conflict": True,
        }
        self.assertEqual(valid_v4, _assessment_payload(valid_v4))
        self.assertEqual(4, _versioned_payload(json.dumps(valid_v4), "memory.value_assessed")["version"])

        # Empty verdicts with verdict_conflict=False uses 6/4 rule and is valid.
        empty_verdicts_v4 = dict(
            valid_v4,
            verdicts={},
            verdict_conflict=False,
            reason="below_threshold",
            decision="discard",
        )
        self.assertEqual(empty_verdicts_v4, _assessment_payload(empty_verdicts_v4))

        forged_cases = [
            ("conflict_flag_false_on_conflict", dict(valid_v4, verdict_conflict=False)),
            (
                "conflict_flag_true_on_agreement",
                dict(valid_v4, verdicts={"A": "PASS", "B": "PASS"}, verdict_conflict=True),
            ),
            ("conflict_flag_true_on_empty", dict(empty_verdicts_v4, verdict_conflict=True)),
            ("conflict_flag_int_not_bool", dict(valid_v4, verdict_conflict=1)),
            ("verdicts_not_dict", dict(valid_v4, verdicts=["PASS", "FAIL"])),
            ("verdicts_keys_mismatch_scores", dict(valid_v4, verdicts={"A": "PASS", "C": "FAIL"})),
            ("verdicts_partial_keys", dict(valid_v4, verdicts={"A": "PASS"})),
            ("verdicts_invalid_value", dict(valid_v4, verdicts={"A": "PASS", "B": "HOLD"})),
            (
                "reason_average_instead_of_disagreement",
                dict(
                    valid_v4,
                    scores={"A": 7, "B": 6},
                    average=6.5,
                    spread=1,
                    reason="average",
                    decision="initial_review",
                ),
            ),
            (
                "reason_below_threshold_on_conflict",
                dict(valid_v4, reason="below_threshold", decision="discard"),
            ),
            (
                "reason_disagreement_instead_of_duplicate",
                dict(valid_v4, duplicate_of=["EXP-DUP"], reason="disagreement"),
            ),
            (
                "reason_disagreement_without_conflict_or_spread",
                dict(
                    valid_v4,
                    verdicts={"A": "PASS", "B": "PASS"},
                    verdict_conflict=False,
                    reason="disagreement",
                ),
            ),
        ]
        for label, payload in forged_cases:
            with self.subTest(case=label), self.assertRaises(ValueError):
                _assessment_payload(payload)


class VerdictConflictOrchestratorTests(unittest.TestCase):
    """End-to-end Worker + SQLite tests for ordinary new_experience reviews and skill review isolation."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = card37_fixture._isolated_config(self.root, [])
        self.store = EventStore(self.config.database_path)
        self.store.initialize()
        self.enterContext(patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}))
        self.enterContext(
            patch("xiaoba_agentos.health.runtime_identity_check", return_value={"ok": True, "problems": []})
        )
        self.enterContext(_patch_pool_cli())
        # Seed B before A to verify deterministic alphabetical sorting (A=..., B=...) in banners.
        _pool_seed(
            self.store,
            [
                _page_source("B", "cli:fake-b", "model-b", agent_type="other"),
                _page_source("A", "cli:fake-a", "model-a", agent_type="other"),
            ],
        )

    def _run_experience_review(self, seat_specs: dict[str, tuple[str, float, str]], *, kind: str = "method"):
        prompt = "TEST 提炼可复用经验并执行双席审查"
        task_id = cli._submit_task(self.config, self.store, prompt, experience_kind=kind)

        def fake_run(resource, tid, step_code, instruction, materials):
            node_id = str(resource.source["reviewer_id"])
            verdict, score, detail = seat_specs[node_id]
            return {
                "status": "completed",
                "body": _receipt_body(tid, verdict, score, detail),
                "execution_evidence": {"provider": "fake", "route_source": "test"},
            }

        with _patch_pool(fake_run):
            outcome = Orchestrator(self.config, self.store).run_once()
        return task_id, prompt, outcome

    def _latest_event(self, task_id: str, event_type: str) -> dict:
        with self.store.read_only() as db:
            row = db.execute(
                "SELECT payload_json FROM events WHERE task_id=? AND event_type=? ORDER BY sequence DESC LIMIT 1",
                (task_id, event_type),
            ).fetchone()
        self.assertIsNotNone(row, f"missing event {event_type} for {task_id}")
        return json.loads(row[0])

    def test_a_pass_8_and_pass_7_averages_without_conflict_banner(self):
        """Case 13a: PASS 8 + PASS 7 -> reason=average, verdict_conflict=false, no conflict banner."""
        task_id, _, outcome = self._run_experience_review({
            "A": ("PASS", 8, "A 席审查通过：步骤清晰可验证。"),
            "B": ("PASS", 7, "B 席审查通过：适用边界清楚。"),
        })
        self.assertEqual("completed", outcome["status"], outcome)
        candidate = self.store.get_memory_candidate(task_id)
        self.assertIsNotNone(candidate)
        self.assertEqual("pending_delivery_review", candidate["status"])

        assessed = self._latest_event(task_id, "memory.value_assessed")
        self.assertEqual(4, assessed["version"])
        self.assertEqual("average", assessed["reason"])
        self.assertEqual("initial_review", assessed["decision"])
        self.assertEqual({"A": "PASS", "B": "PASS"}, assessed["verdicts"])
        self.assertFalse(assessed["verdict_conflict"])

        decided = self._latest_event(task_id, "judge.decided")
        self.assertEqual({"A": "PASS", "B": "PASS"}, decided["seat_verdicts"])
        self.assertFalse(decided["verdict_conflict"])

        delivered = outcome["result"]
        self.assertNotIn("【审查结论分歧，需要用户裁决】", delivered)
        self.assertNotIn("胜出只决定采用哪份正文，不代表审查结论", delivered)
        self.assertEqual([], detect_reasoning_leak(delivered))
        self.assertFalse(contains_non_answer_markers(delivered))

    def test_b_pass_7_and_fail_6_records_disagreement_banner_and_preserves_winner(self):
        """Case 13b: PASS 7 + FAIL 6 -> disagreement, initial_review, banner lists A & B, winner unchanged."""
        detail_a = "A 席结论：总体可用。"
        detail_b = (
            "# B 席结构化审查意见\n"
            "1. 边界条件：缺少异常退出清理说明\n"
            "2. 风险评估：回放幂等性尚未验证\n"
            "3. 改进建议：补充失败回滚步骤后再入库"
        )
        task_id, prompt, outcome = self._run_experience_review({
            "A": ("PASS", 7, detail_a),
            "B": ("FAIL", 6, detail_b),
        })
        self.assertEqual("completed", outcome["status"], outcome)
        candidate = self.store.get_memory_candidate(task_id)
        self.assertIsNotNone(candidate)
        self.assertEqual("pending_delivery_review", candidate["status"])

        # Verify winner is identical to pure DeterministicJudge.choose without verdict logic.
        raw_results = [
            AgentResult("A", _receipt_body(task_id, "PASS", 7, detail_a), 1),
            AgentResult("B", _receipt_body(task_id, "FAIL", 6, detail_b), 1),
        ]
        expected_winner, _ = DeterministicJudge.choose(prompt, raw_results)
        self.assertEqual(expected_winner.agent, outcome["winner"])
        # Even when FAIL seat wins text selection, FAIL is not a veto and winner is unchanged.
        self.assertEqual("B", outcome["winner"])

        assessed = self._latest_event(task_id, "memory.value_assessed")
        self.assertEqual(4, assessed["version"])
        self.assertEqual("disagreement", assessed["reason"])
        self.assertEqual("initial_review", assessed["decision"])
        self.assertEqual({"A": "PASS", "B": "FAIL"}, assessed["verdicts"])
        self.assertTrue(assessed["verdict_conflict"])

        decided = self._latest_event(task_id, "judge.decided")
        self.assertEqual({"A": "PASS", "B": "FAIL"}, decided["seat_verdicts"])
        self.assertTrue(decided["verdict_conflict"])

        delivered = outcome["result"]
        self.assertTrue(
            delivered.startswith("【审查结论分歧，需要用户裁决】各席结论：A=PASS、B=FAIL\n\n"),
            delivered,
        )
        self.assertIn("；胜出只决定采用哪份正文，不代表审查结论", delivered)
        self.assertEqual([], detect_reasoning_leak(delivered))
        self.assertFalse(contains_non_answer_markers(delivered))

        with self.store.read_only() as db:
            self.assertTrue(validated_assessment_tx(db, task_id, candidate["evidence_sha256"]))
            proj = assessment_projection(db, task_id)
        self.assertEqual({"A": "PASS", "B": "FAIL"}, proj["value_assessed"]["verdicts"])
        self.assertTrue(proj["value_assessed"]["verdict_conflict"])

    def test_c_pass_5_and_fail_4_enters_initial_review_via_disagreement(self):
        """Case 13c: PASS 5 + FAIL 4 (avg 4.5 < 6, spread 1 < 4) -> disagreement / initial_review instead of discard."""
        task_id, _, outcome = self._run_experience_review(
            {
                "A": ("PASS", 5, "A 席认为经验可作为基础规则保留。"),
                "B": ("FAIL", 4, "B 席认为覆盖面偏窄，建议淘汰。"),
            },
            kind="rule",
        )
        self.assertEqual("completed", outcome["status"], outcome)
        self.assertEqual("pending_delivery_review", outcome["delivery_review"]["status"])
        candidate = self.store.get_memory_candidate(task_id)
        self.assertIsNotNone(candidate)
        self.assertEqual("pending_delivery_review", candidate["status"])
        self.assertTrue(Path(candidate["staged_path"]).is_file())

        assessed = self._latest_event(task_id, "memory.value_assessed")
        self.assertEqual(4, assessed["version"])
        self.assertEqual(4.5, assessed["average"])
        self.assertEqual(1.0, assessed["spread"])
        self.assertEqual("disagreement", assessed["reason"])
        self.assertEqual("initial_review", assessed["decision"])
        self.assertEqual({"A": "PASS", "B": "FAIL"}, assessed["verdicts"])
        self.assertTrue(assessed["verdict_conflict"])
        self.assertTrue(
            outcome["result"].startswith("【审查结论分歧，需要用户裁决】各席结论：A=PASS、B=FAIL\n\n")
        )

    def test_d_fail_3_and_fail_2_discards_without_conflict_and_fail_is_not_veto(self):
        """Case 13d: FAIL 3 + FAIL 2 -> below_threshold / discard, no conflict; FAIL 7 + FAIL 6 -> average / initial_review."""
        task_id, _, outcome = self._run_experience_review({
            "A": ("FAIL", 3, "A 席：价值不足。"),
            "B": ("FAIL", 2, "B 席：价值不足。"),
        })
        self.assertEqual("completed", outcome["status"], outcome)
        self.assertEqual("discarded", outcome["delivery_review"]["status"])
        self.assertIsNone(self.store.get_memory_candidate(task_id))

        assessed = self._latest_event(task_id, "memory.value_assessed")
        self.assertEqual(4, assessed["version"])
        self.assertEqual("below_threshold", assessed["reason"])
        self.assertEqual("discard", assessed["decision"])
        self.assertEqual({"A": "FAIL", "B": "FAIL"}, assessed["verdicts"])
        self.assertFalse(assessed["verdict_conflict"])

        decided = self._latest_event(task_id, "judge.decided")
        self.assertEqual({"A": "FAIL", "B": "FAIL"}, decided["seat_verdicts"])
        self.assertFalse(decided["verdict_conflict"])
        self.assertNotIn("【审查结论分歧，需要用户裁决】", outcome["result"])
        self.assertNotIn("胜出只决定采用哪份正文，不代表审查结论", outcome["result"])

        # Confirm FAIL is never a unilateral veto when scores meet threshold (FAIL 7 + FAIL 6 -> average).
        high_fail_id, _, high_fail_out = self._run_experience_review({
            "A": ("FAIL", 7, "A 席：结论保守给 FAIL，但经验参考价值高。"),
            "B": ("FAIL", 6, "B 席：结论给 FAIL，但记录本身有留存价值。"),
        })
        self.assertEqual("completed", high_fail_out["status"])
        self.assertEqual("pending_delivery_review", self.store.get_memory_candidate(high_fail_id)["status"])
        high_assessed = self._latest_event(high_fail_id, "memory.value_assessed")
        self.assertEqual("average", high_assessed["reason"])
        self.assertFalse(high_assessed["verdict_conflict"])

    def test_e_pass_and_needs_info_actual_worker_behavior_and_missing_verdict_freeze(self):
        """Case 13e: valid v2 NEEDS_INFO receipt is not frozen early in Worker; missing verdict freezes as needs_info."""
        # 1) Complete v2 receipt with explicit NEEDS_INFO verdict passes value_receipt_problem and settles as disagreement.
        task_id, _, outcome = self._run_experience_review({
            "A": ("PASS", 5, "A 席认为材料已够用。"),
            "B": ("NEEDS_INFO", 4, "B 席认为需补充线上回放证据。"),
        })
        self.assertEqual("completed", outcome["status"], outcome)
        self.assertEqual("pending_delivery_review", self.store.get_memory_candidate(task_id)["status"])
        assessed = self._latest_event(task_id, "memory.value_assessed")
        self.assertEqual({"A": "PASS", "B": "NEEDS_INFO"}, assessed["verdicts"])
        self.assertTrue(assessed["verdict_conflict"])
        self.assertEqual("disagreement", assessed["reason"])
        self.assertEqual("initial_review", assessed["decision"])
        self.assertTrue(
            outcome["result"].startswith("【审查结论分歧，需要用户裁决】各席结论：A=PASS、B=NEEDS_INFO\n\n")
        )

        # 2) Receipt with missing/conflicting verdict freezes earlier in _stage_verify_and_recover (frozen_paused).
        bad_task_id = cli._submit_task(self.config, self.store, "TEST 缺唯一结论冻结", experience_kind="method")

        def missing_verdict_run(resource, tid, step_code, instruction, materials):
            node_id = str(resource.source["reviewer_id"])
            if node_id == "A":
                body = _receipt_body(tid, "PASS", 8, "A 席正常回执")
            else:
                body = (
                    f"证据引用：task:{tid}\n"
                    "审查结论：PASS\n"
                    "审查结论：FAIL\n"
                    "审查类型：new_experience\n"
                    "适用条件：仅测试\n"
                    "评分：4\n"
                    "B 席结论自相矛盾"
                )
            return {"status": "completed", "body": body, "execution_evidence": {}}

        with _patch_pool(missing_verdict_run):
            frozen_out = Orchestrator(self.config, self.store).run_once()
        self.assertEqual("needs_info", frozen_out["status"], frozen_out)
        self.assertEqual("frozen_paused", self.store.get_task(bad_task_id)["status"])
        self.assertIsNone(self.store.get_memory_candidate(bad_task_id))

    def test_pool_plus_host_verdict_conflict_counts_as_disagreement_in_v4(self):
        """Host receipt (PASS) + single pool seat (FAIL) records pool_plus_host v4 conflict."""
        single_root = Path(self.tmp.name) / "single-pool"
        single_root.mkdir(parents=True, exist_ok=True)
        cfg = card37_fixture._isolated_config(single_root, [])
        store = EventStore(cfg.database_path)
        store.initialize()
        _pool_seed(store, [_page_source("0", "cli:fake-0", "model-0", agent_type="other")])
        host = {"id": "host", "entry": "cli:host", "model": "test"}

        def pool_fail(resource, tid, step_code, instruction, materials):
            return {
                "status": "completed",
                "body": _receipt_body(tid, "FAIL", 4, "池节点认为不达标"),
                "execution_evidence": {},
            }

        with _patch_pool(pool_fail):
            task_id = cli._submit_task(cfg, store, "TEST 池加宿主结论分歧", experience_kind="method", host=host)
            wait_out = Orchestrator(cfg, store).run_once()
        self.assertEqual("awaiting_host", wait_out["status"])
        snap_sha = store.get_task(task_id)["execution_snapshot_hash"]
        host_receipt = {
            "receipt_id": "host-" + task_id,
            "task_id": task_id,
            "snapshot_sha256": snap_sha,
            "reviewer_id": "host",
            "verdict": "PASS",
            "findings": "宿主认为经验有效",
            "evidence_refs": ["task:" + task_id],
            "review_type": "new_experience",
            "score": 5,
            "applicability": "仅限测试夹具",
            "duplicate_of": None,
            "started_at": 1.0,
            "finished_at": 2.0,
        }
        settled = complete_host(cfg, store, task_id, host_receipt)
        self.assertEqual("pending_delivery_review", settled["candidate_status"])
        with store.read_only() as db:
            row = db.execute(
                "SELECT payload_json FROM events WHERE task_id=? AND event_type='memory.value_assessed'",
                (task_id,),
            ).fetchone()
        assessed = json.loads(row[0])
        self.assertEqual(4, assessed["version"])
        self.assertEqual("pool_plus_host", assessed["review_mode"])
        self.assertEqual({"0": "FAIL", "host": "PASS"}, assessed["verdicts"])
        self.assertTrue(assessed["verdict_conflict"])
        self.assertEqual("disagreement", assessed["reason"])
        self.assertEqual("initial_review", assessed["decision"])

    def test_historical_v3_validated_assessment_still_reproduces_after_upgrade(self):
        """Historical v3 initial_review event remains reproducible via validated_assessment_tx."""
        task_id, _, _ = self._run_experience_review({
            "A": ("PASS", 7, "A 席通过"),
            "B": ("FAIL", 6, "B 席未通过"),
        })
        candidate = self.store.get_memory_candidate(task_id)
        sha = hashlib.sha256(b"historical-v3-bytes").hexdigest()
        v3_event = {
            "version": 3,
            "candidate_sha256": sha,
            "scores": {"A": 7.0, "B": 6.0},
            "samples": 2,
            "average": 6.5,
            "spread": 1.0,
            "duplicate_of": [],
            "reason": "average",
            "decision": "initial_review",
            "human_approval": False,
            "review_mode": "two_pool",
        }
        with self.store.connect() as db:
            EventStore._append_event_tx(db, task_id, "memory.value_assessed", v3_event)
            self.assertTrue(validated_assessment_tx(db, task_id, sha))
            self.assertTrue(validated_assessment_tx(db, task_id, candidate["evidence_sha256"]))

    def test_h_skill_review_fail_keeps_original_banner_without_duplicate_conflict_line(self):
        """Case 13h: managed skill review with one FAIL keeps original veto banner without duplicate conflict banner."""
        skill_root = Path(self.tmp.name) / "skill-env"
        skill_root.mkdir(parents=True, exist_ok=True)
        cfg = _pool_config(skill_root, [])
        cfg.raw["release"] = {"expected_version": "test-mock"}
        store = EventStore(cfg.database_path)
        store.initialize()
        _pool_seed(
            store,
            [
                _pool_source("seat_a", "cli:codex", "TEST model-a"),
                _pool_source("seat_b", "cli:claude", "TEST model-b"),
            ],
        )
        _, _, prompt = _sample_skill_prompt(skill_root, "demo_skill")
        task_id = cli._submit_task(cfg, store, prompt)
        outputs = {"seat_a": PASS_BODY, "seat_b": FAIL_BODY}

        class _SkillPoolResource:
            def __init__(self, node_id: str):
                self.node_id = node_id

            def run_task(self, tid, step, p, materials, attempt=0):
                return {
                    "status": "completed",
                    "body": outputs[self.node_id],
                    "metadata": {
                        "审查结论": "PASS" if self.node_id == "seat_a" else "FAIL",
                        "状态": "completed",
                    },
                    "evidence_refs": ["demo_skill/SKILL.md"],
                    "execution_evidence": {"provider": "pool_cli", "model": "TEST"},
                }

            def close(self):
                pass

        with patch(
            "xiaoba_agentos.adapters._pool_cli_factory",
            return_value=lambda src, r: _SkillPoolResource(src["reviewer_id"]),
        ):
            res = Orchestrator(cfg, store).run_once()

        self.assertEqual("completed", res["status"], res)
        delivered = res["result"]
        self.assertTrue(
            delivered.startswith(
                "【本轮双审存在有效否决（FAIL），禁止放行发布】各席结论：seat_a=PASS、seat_b=FAIL\n\n"
            ),
            delivered,
        )
        self.assertNotIn("【审查结论分歧，需要用户裁决】", delivered)
        self.assertNotIn("胜出只决定采用哪份正文，不代表审查结论", delivered)

        with store.read_only() as db:
            decided = json.loads(
                db.execute(
                    "SELECT payload_json FROM events WHERE task_id=? AND event_type='judge.decided' ORDER BY sequence DESC LIMIT 1",
                    (task_id,),
                ).fetchone()[0]
            )
        self.assertEqual({"seat_a": "PASS", "seat_b": "FAIL"}, decided["seat_verdicts"])
        self.assertTrue(decided["verdict_conflict"])


def _patch_pool(run_fn):
    return patch.object(_FakePoolResource, "run_task", run_fn)


if __name__ == "__main__":
    unittest.main()
