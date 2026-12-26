"""End-to-end architecture tests for v1.6.39 managed skill review gate & recovery.

Covers the 4 core architectural upgrades on real SQLite / Orchestrator flows:
  1. Structured file-receipt metadata preserved in `agent.finished` (in-toto)
  2. Unified single-source verdict evaluation across Worker pre-settlement,
     scoring, recovery, and skill publication (Prow/Tide + CyberSlots)
  3. Atomic `selected_runs` binding in settlement & idempotent scoring (Temporal)
  4. Single-seat freeze/resume preserving valid votes & locking valid FAIL (LangGraph)
  5.发版唯一十条第 1 条强制回归：普通任务从提交到完成全程不受受管技能门禁影响。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from xiaoba_agentos import cli, content_index, pool_dispatch, task_scores
from xiaoba_agentos.adapters import AgentResult, PoolCliAdapter
from xiaoba_agentos.config import AgentConfig, AppConfig
from xiaoba_agentos.experience_workflow import complete_audit
from xiaoba_agentos.orchestrator import Orchestrator
from xiaoba_agentos.skill_review_gate import (
    build_receipt_meta,
    evaluate_skill_receipt,
    is_managed_skill_review,
)
from xiaoba_agentos.store import EventStore
from test_pool_dispatch import _config as _pool_config, _seed as _pool_seed, _source as _pool_source

PASS_BODY = "核对清单与入口一致，无越权或外泄。\nFINAL_ACCEPTANCE: PASS\n"
FAIL_BODY = "发现越权修改系统目录指示，不符合规范。\nFINAL_ACCEPTANCE: FAIL\n"
MISSING_BODY = "核对完毕，一切正常，但忘记写标准结尾标记。\n"


def _make_config(root: Path, agents: list[dict] | None = None) -> AppConfig:
    runtime = root / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    vault = root / "vault"
    vault.mkdir(parents=True, exist_ok=True)
    cfg_path = root / "agentos.json"
    raw = {
        "project_dir": str(root / "project"),
        "runtime_dir": str(runtime),
        "release": {"expected_version": "test-mock"},
        "worker": {
            "minimum_successful_agents": 2,
            "max_attempts": 2,
            "lease_seconds": 120,
            "parallelism": 2,
            "retry_base_seconds": 1,
            "retry_max_seconds": 5,
        },
        "memory": {
            "obsidian_vault": str(vault),
            "knowlp_vault": str(vault),
        },
        "agents": agents or [
            {"name": "seat_a", "type": "mock", "enabled": True},
            {"name": "seat_b", "type": "mock", "enabled": True},
        ],
    }
    cfg_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    return AppConfig(cfg_path, raw)


def _sample_skill_prompt(root: Path, skill_id: str = "demo_skill") -> tuple[Path, dict, str]:
    draft = root / "drafts" / skill_id
    draft.mkdir(parents=True, exist_ok=True)
    skill_md = draft / "SKILL.md"
    skill_md.write_text(f"---\nname: {skill_id}\ndescription: demo\n---\n# {skill_id}\n", encoding="utf-8")
    digest = hashlib.sha256(skill_md.read_bytes()).hexdigest()
    entry = {
        "id": skill_id,
        "name": skill_id,
        "directory": skill_id,
        "entrypoint": f"{skill_id}/SKILL.md",
        "entrypoint_sha256": digest,
        "files_sha256": {"SKILL.md": digest},
        "status": "active",
        "callable": True,
        "category": "test",
        "description": "demo",
        "triggers": ["demo"],
        "capabilities": ["verify"],
    }
    return draft, entry, content_index.review_prompt(entry, draft)


def _seed_pool_sources(store: EventStore, nodes: list[tuple[str, str, str]]) -> None:
    """Create minimal ri_sources rows for pool scoring & independence checks."""
    with store.connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS ri_sources (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
        for node_id, entry_name, model in nodes:
            data = {
                "reviewer_id": node_id,
                "source_ref": f"agent-entry:{node_id}",
                "node": {
                    "node_id": node_id,
                    "name": node_id,
                    "agent": node_id,
                    "entry": entry_name,
                    "entry_program": entry_name,
                    "model": model,
                    "interface": "cli",
                    "role": "review",
                    "enabled": True,
                    "removed": False,
                    "test_passed": True,
                },
            }
            db.execute(
                "INSERT OR REPLACE INTO ri_sources(id, data) VALUES (?, ?)",
                (node_id, json.dumps(data, ensure_ascii=False)),
            )


class UnifiedSkillReceiptEvaluatorTest(unittest.TestCase):
    """Unified verdict evaluation across all canonical valid & invalid receipts."""

    def test_valid_pass_and_valid_fail_both_qualify(self):
        res_pass = evaluate_skill_receipt(PASS_BODY)
        self.assertTrue(res_pass["ok"])
        self.assertEqual(res_pass["verdict"], "PASS")

        res_fail = evaluate_skill_receipt(FAIL_BODY)
        self.assertTrue(res_fail["ok"])
        self.assertEqual(res_fail["verdict"], "FAIL")

    def test_header_vs_body_conflict_rejected_both_via_merged_text_and_meta(self):
        merged_conflict = "审查结论: FAIL\n---\n检查完毕。\nFINAL_ACCEPTANCE: PASS\n"
        res = evaluate_skill_receipt(merged_conflict)
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason_code"], "header_body_conflict")

        # Even if body alone says PASS, structured receipt_meta carrying FAIL header catches conflict.
        meta = build_receipt_meta({"metadata": {"verdict": "fail"}, "evidence_refs": []}, PASS_BODY)
        res_meta = evaluate_skill_receipt(PASS_BODY, receipt_meta=meta)
        self.assertFalse(res_meta["ok"])
        self.assertEqual(res_meta["reason_code"], "header_body_conflict")

    def test_missing_repeated_trailing_needs_info_and_bare_verdict_rejected(self):
        cases = [
            (MISSING_BODY, "missing_verdict"),
            ("审查结论: PASS\n---\n只写了页眉。\n", "missing_verdict"),
            ("审查结论: NEEDS_INFO\n---\n缺文件。\n", "needs_info"),
            ("审查结论: NEEDS_INFO\n---\n缺文件。\nFINAL_ACCEPTANCE: PASS\n", "needs_info"),
            ("检查完毕。\nFINAL_ACCEPTANCE: PASS\nFINAL_ACCEPTANCE: PASS\n", "repeated_verdict"),
            ("检查完毕。\nFINAL_ACCEPTANCE: PASS\n补充附注。\n", "not_final_line"),
            ("FINAL_ACCEPTANCE: PASS\n", "missing_findings"),
            ("结论是 FINAL_ACCEPTANCE: PASS 吧", "missing_verdict"),
            ("检查完毕。\n```text\nFINAL_ACCEPTANCE: PASS\n```\n", "missing_verdict"),
            ("检查完毕。<invoke name=\"Read\"></invoke>\nFINAL_ACCEPTANCE: PASS\n", "b19_violation"),
        ]
        for text, expected_code in cases:
            with self.subTest(expected_code=expected_code):
                res = evaluate_skill_receipt(text)
                self.assertFalse(res["ok"], res)
                self.assertEqual(res["reason_code"], expected_code)

    def test_legitimate_prose_and_fenced_example_not_falsely_blocked(self):
        # Reviewer discusses PASS/FAIL rules in prose or quotes template in fenced block.
        prose = (
            "已核查规则要求输出 PASS 或 FAIL，说明里给出了如下示例：\n"
            "```text\n"
            "FINAL_ACCEPTANCE: FAIL\n"
            "```\n"
            "本轮实际检查未发现越权或泄漏。\n"
            "FINAL_ACCEPTANCE: PASS\n"
        )
        res = evaluate_skill_receipt(prose)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["verdict"], "PASS")


class PoolAdapterStructuredMetaTest(unittest.TestCase):
    """Architecture #1: PoolCliAdapter preserves structured receipt_meta before merging."""

    def test_pool_cli_adapter_attaches_receipt_meta_before_merge(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_result = {
                "status": "completed",
                "body": PASS_BODY,
                "metadata": {"审查结论": "FAIL", "状态": "completed"},
                "evidence_refs": ["skill/SKILL.md"],
                "worklog": {
                    "path": "任务记录/2026-12-22.md",
                    "through_bytes": 128,
                    "prefix_sha256": "a" * 64,
                    "task_card": "任务记录/card.md",
                    "task_card_sha256": "b" * 64,
                },
            }

            class _FakeResource:
                def run_task(self, task_id, step, prompt, materials, attempt=0):
                    return fake_result

                def close(self):
                    pass

            cfg = _make_config(root)
            agent_cfg = AgentConfig(
                name="node_a",
                type="pool_cli",
                role="review",
                enabled=True,
                timeout_seconds=30,
                raw={
                    "pool_source": {"reviewer_id": "node_a", "node": {"entry": "cli:a", "model": "m1"}},
                    "workspace_root": str(root / "ws"),
                    "task_id": "t-meta-1",
                },
                app_config=cfg,
            )
            with patch("xiaoba_agentos.adapters._pool_cli_factory", return_value=lambda src, r: _FakeResource()):
                res = PoolCliAdapter(agent_cfg).run("prompt", "context")
            self.assertIsNotNone(res.receipt_meta)
            self.assertEqual(res.receipt_meta["header_verdicts"], ["FAIL"])
            self.assertEqual(res.receipt_meta["evidence_refs"], ["skill/SKILL.md"])
            self.assertEqual(res.receipt_meta["worklog"]["through_bytes"], 128)
            # Unified gate detects the header FAIL vs body PASS conflict directly.
            verdict = evaluate_skill_receipt(res.output, receipt_meta=res.receipt_meta)
            self.assertFalse(verdict["ok"])
            self.assertEqual(verdict["reason_code"], "header_body_conflict")


class EndToEndSkillReviewWorkflowTest(unittest.TestCase):
    """Real SQLite + Orchestrator end-to-end tests for freeze/resume, scoring, publish, and ordinary tasks."""

    def _new_env(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name).resolve()
        cfg = _make_config(root)
        store = EventStore(cfg.database_path)
        store.initialize()
        return root, cfg, store

    def test_missing_verdict_freezes_without_scoring_then_resumes_single_seat_and_passes_publish(self):
        root, cfg, store = self._new_env()
        draft, entry, prompt = _sample_skill_prompt(root, "sound")
        tid = cli._submit_task(cfg, store, prompt)
        task = store.get_task(tid)
        self.assertTrue(is_managed_skill_review(task))

        # Round 1: seat_a returns valid PASS, seat_b forgets FINAL_ACCEPTANCE marker.
        round_outputs = {"seat_a": [PASS_BODY], "seat_b": [MISSING_BODY, PASS_BODY]}
        call_counts = {"seat_a": 0, "seat_b": 0}

        class _ScriptedAdapter:
            def __init__(self, agent_cfg):
                self.agent_cfg = agent_cfg

            def run(self, prompt_arg, context_arg):
                name = self.agent_cfg.name
                idx = call_counts[name]
                call_counts[name] += 1
                out = round_outputs[name][min(idx, len(round_outputs[name]) - 1)]
                return AgentResult(name, out, 10, provider="mock", model="m-" + name)

        orch = Orchestrator(cfg, store)
        with patch("xiaoba_agentos.orchestrator.build_adapter", side_effect=_ScriptedAdapter), \
             patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}), \
             patch("xiaoba_agentos.health.runtime_identity_check", return_value={"ok": True, "problems": []}):
            r1 = orch.run_once()
            self.assertEqual(r1["status"], "needs_info", r1)
            self.assertEqual(store.get_task(tid)["status"], "frozen_paused")
            self.assertEqual(call_counts, {"seat_a": 1, "seat_b": 1})

            # Explicit user resume by freeze hash: ONLY seat_b re-runs; seat_a valid PASS is reused!
            freeze_hash = r1["freeze_hash"]
            store.resume_task(
                tid,
                expected_freeze_hash=freeze_hash,
                enabled_names=["seat_a", "seat_b"],
                health_max_age_seconds=3600,
                receipt_root=cfg.runtime_dir / "receipts",
            )
            r2 = orch.run_once()
            self.assertEqual(r2["status"], "completed", r2)
            self.assertEqual(call_counts, {"seat_a": 1, "seat_b": 2})

        # Publication check passes cleanly after controlled single-seat recovery!
        problems = content_index.review_problems(
            cfg.database_path, tid, prompt, ["seat_a", "seat_b"]
        )
        self.assertEqual(problems, [], problems)

    def test_valid_fail_settles_preserves_score_and_blocks_publication_even_if_later_pass_injected(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name).resolve()
        cfg = _pool_config(root, [])
        cfg.raw["release"] = {"expected_version": "test-mock"}
        store = EventStore(cfg.database_path)
        store.initialize()
        _pool_seed(store, [
            _pool_source("seat_a", "cli:codex", "TEST model-a"),
            _pool_source("seat_b", "cli:claude", "TEST model-b"),
        ])
        _, _, prompt = _sample_skill_prompt(root, "sound")
        tid = cli._submit_task(cfg, store, prompt)

        # Round 1: seat_a valid PASS, seat_b valid FAIL -> audit completes, BOTH earn +1, publish blocked!
        outputs = {"seat_a": PASS_BODY, "seat_b": FAIL_BODY}

        class _RealPoolReceiptResource:
            def __init__(self, node_id):
                self.node_id = node_id

            def run_task(self, task_id, step, p, materials, attempt=0):
                return {
                    "status": "completed",
                    "body": outputs[self.node_id],
                    "metadata": {"审查结论": "PASS" if self.node_id == "seat_a" else "FAIL", "状态": "completed"},
                    "evidence_refs": ["sound/SKILL.md"],
                    "execution_evidence": {"provider": "pool_cli", "model": "TEST"},
                }

            def close(self):
                pass

        orch = Orchestrator(cfg, store)
        with patch(
            "xiaoba_agentos.adapters._pool_cli_factory",
            return_value=lambda src, r: _RealPoolReceiptResource(src["reviewer_id"]),
        ), patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}), \
             patch("xiaoba_agentos.health.runtime_identity_check", return_value={"ok": True, "problems": []}):
            res = orch.run_once()
            self.assertEqual(res["status"], "completed", res)
            self.assertIn("存在有效否决（FAIL），禁止放行发布", res["result"])

        # Both seats earn +1 review score for valid review contribution (PASS and valid FAIL),
        # and agent.finished events retain structured receipt_meta!
        with store.read_only() as db:
            rows = db.execute("SELECT data FROM ri_task_assessments").fetchall()
            scores = {json.loads(r[0])["node_id"]: json.loads(r[0])["points"] for r in rows}
            self.assertEqual(scores, {"seat_a": 1, "seat_b": 1})
            finished = [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT payload_json FROM events WHERE task_id=? AND event_type='agent.finished'", (tid,)
                ).fetchall()
            ]
            meta_by_agent = {e["agent"]: e.get("receipt_meta") for e in finished}
            self.assertEqual(meta_by_agent["seat_a"]["header_verdicts"], ["PASS"])
            self.assertEqual(meta_by_agent["seat_b"]["header_verdicts"], ["FAIL"])

        # Skill publish gate MUST block because seat_b voted valid FAIL.
        problems = content_index.review_problems(cfg.database_path, tid, prompt, ["seat_a", "seat_b"])
        self.assertTrue(any("有效否决" in p for p in problems), problems)

        # Architecture #4 (LangGraph): injecting a later PASS run for seat_b CANNOT overwrite valid FAIL!
        stray_run = store.start_agent_run(tid, "seat_b", {"purpose": "review"})
        store.finish_agent_run(stray_run, "completed", PASS_BODY, None, 5)
        with store.read_only() as db:
            votes = pool_dispatch.review_vote_runs(db, tid)
            self.assertIn("FINAL_ACCEPTANCE: FAIL", votes["seat_b"]["output"])
        problems_after = content_index.review_problems(cfg.database_path, tid, prompt, ["seat_a", "seat_b"])
        self.assertTrue(any("有效否决" in p for p in problems_after), problems_after)

    def test_real_pool_freeze_resume_drops_invalid_seat_and_preserves_valid_seat(self):
        """Real pool_dispatch.select_resume_reviewers preserves valid PASS and re-runs only invalid seat."""
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name).resolve()
        cfg = _pool_config(root, [])
        cfg.raw["release"] = {"expected_version": "test-mock"}
        store = EventStore(cfg.database_path)
        store.initialize()
        _pool_seed(store, [
            _pool_source("seat_a", "cli:codex", "TEST model-a"),
            _pool_source("seat_b", "cli:claude", "TEST model-b"),
        ])
        _, _, prompt = _sample_skill_prompt(root, "sound")
        tid = cli._submit_task(cfg, store, prompt)

        # Round 1: seat_a valid PASS; seat_b has header FAIL vs body PASS conflict.
        # Round 2 (after resume): seat_b returns clean PASS.
        calls = {"seat_a": 0, "seat_b": 0}

        class _PoolRecoverResource:
            def __init__(self, node_id):
                self.node_id = node_id

            def run_task(self, task_id, step, p, materials, attempt=0):
                calls[self.node_id] += 1
                if self.node_id == "seat_a":
                    return {"status": "completed", "body": PASS_BODY, "metadata": {"审查结论": "PASS", "状态": "completed"}}
                if calls["seat_b"] == 1:
                    return {"status": "completed", "body": PASS_BODY, "metadata": {"审查结论": "FAIL", "状态": "completed"}}
                return {"status": "completed", "body": PASS_BODY, "metadata": {"审查结论": "PASS", "状态": "completed"}}

            def close(self):
                pass

        orch = Orchestrator(cfg, store)
        with patch(
            "xiaoba_agentos.adapters._pool_cli_factory",
            return_value=lambda src, r: _PoolRecoverResource(src["reviewer_id"]),
        ), patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}), \
             patch("xiaoba_agentos.health.runtime_identity_check", return_value={"ok": True, "problems": []}):
            r1 = orch.run_once()
            self.assertEqual(r1["status"], "needs_info", r1)
            self.assertEqual(store.get_task(tid)["status"], "frozen_paused")
            self.assertEqual(calls, {"seat_a": 1, "seat_b": 1})
            # Zero scores written while frozen!
            with store.read_only() as db:
                has_tbl = db.execute("SELECT 1 FROM sqlite_master WHERE name='ri_task_assessments'").fetchone()
                self.assertEqual(0, db.execute("SELECT COUNT(*) FROM ri_task_assessments").fetchone()[0] if has_tbl else 0)

            # Explicit user resume by freeze hash (no fake retest required for semantic needs_info!)
            store.resume_task(
                tid,
                expected_freeze_hash=r1["freeze_hash"],
                enabled_names=["seat_a", "seat_b"],
                health_max_age_seconds=3600,
                receipt_root=cfg.runtime_dir / "receipts",
            )
            r2 = orch.run_once()
            self.assertEqual(r2["status"], "completed", r2)
            # seat_a preserved (still 1 call), ONLY seat_b re-ran (2 calls)!
            self.assertEqual(calls, {"seat_a": 1, "seat_b": 2})

        with store.read_only() as db:
            rows = [json.loads(r[0]) for r in db.execute("SELECT data FROM ri_task_assessments").fetchall()]
            scores = {r["node_id"]: r["points"] for r in rows}
            self.assertEqual(scores, {"seat_a": 1, "seat_b": 1})
        problems = content_index.review_problems(cfg.database_path, tid, prompt, ["seat_a", "seat_b"])
        self.assertEqual(problems, [], problems)

    def test_selected_runs_binding_prevents_score_misattribution_and_double_scoring(self):
        root, cfg, store = self._new_env()
        _seed_pool_sources(store, [("seat_a", "cli:a", "m1"), ("seat_b", "cli:b", "m2")])
        _, _, prompt = _sample_skill_prompt(root, "demo")
        tid = cli._submit_task(cfg, store, prompt)

        r_a = store.start_agent_run(tid, "seat_a", {"purpose": "review"})
        store.finish_agent_run(r_a, "completed", PASS_BODY, None, 10)
        r_b1 = store.start_agent_run(tid, "seat_b", {"purpose": "review"})
        store.finish_agent_run(r_b1, "completed", PASS_BODY, None, 10)

        # Simulate a stray second start for seat_b AFTER r_b1 was selected!
        r_b2 = store.start_agent_run(tid, "seat_b", {"purpose": "review"})
        store.finish_agent_run(r_b2, "completed", MISSING_BODY, None, 10)

        # Settle binding explicitly to [r_a, r_b1].
        settled = complete_audit(
            store, tid, "settled",
            selected_runs=[{"agent": "seat_a", "run_id": r_a}, {"agent": "seat_b", "run_id": r_b1}],
        )
        self.assertTrue(settled)

        with store.connect() as db:
            rows = [json.loads(r[0]) for r in db.execute("SELECT data FROM ri_task_assessments").fetchall()]
            by_node = {r["node_id"]: r for r in rows}
            # seat_b's score MUST bind to r_b1 (+1), NOT stray r_b2 (0)!
            self.assertEqual(by_node["seat_a"]["run_id"], r_a)
            self.assertEqual(by_node["seat_b"]["run_id"], r_b1)
            self.assertEqual(by_node["seat_a"]["points"], 1)
            self.assertEqual(by_node["seat_b"]["points"], 1)
            # Idempotency: re-running settlement_tx must NOT insert duplicate scores.
            task_scores.settlement_tx(db, tid, True, 2_000_000_000.0)
            count = db.execute("SELECT COUNT(*) FROM ri_task_assessments").fetchone()[0]
            self.assertEqual(count, 2)

    def test_header_fail_with_pass_body_blocked_uniformly_in_scoring_and_publish(self):
        root, cfg, store = self._new_env()
        _seed_pool_sources(store, [("seat_a", "cli:a", "m1"), ("seat_b", "cli:b", "m2")])
        _, _, prompt = _sample_skill_prompt(root, "demo")
        tid = cli._submit_task(cfg, store, prompt)

        conflict_output = "审查结论: FAIL\n---\n看似通过。\nFINAL_ACCEPTANCE: PASS\n"
        r_a = store.start_agent_run(tid, "seat_a", {"purpose": "review"})
        store.finish_agent_run(
            r_a, "completed", conflict_output, None, 10,
            receipt_meta=build_receipt_meta({"metadata": {"审查结论": "FAIL"}}, PASS_BODY),
        )
        r_b = store.start_agent_run(tid, "seat_b", {"purpose": "review"})
        store.finish_agent_run(r_b, "completed", PASS_BODY, None, 10)

        # Direct audit settlement (bypassing Worker): scoring gives 0 to conflicting seat_a, +1 to seat_b.
        complete_audit(store, tid, "manual-audit")
        with store.read_only() as db:
            rows = [json.loads(r[0]) for r in db.execute("SELECT data FROM ri_task_assessments").fetchall()]
            points = {r["node_id"]: r["points"] for r in rows}
            self.assertEqual(points, {"seat_a": 0, "seat_b": 1})

        # Publication gate MUST also reject the conflict!
        problems = content_index.review_problems(cfg.database_path, tid, prompt, ["seat_a", "seat_b"])
        self.assertTrue(any("冲突" in p for p in problems), problems)

    def test_invalid_binding_cannot_fall_back_to_an_unselected_pass(self):
        from xiaoba_agentos.skill_review_gate import normalize_selected_runs
        a = {"agent": "a", "run_id": " 007 "}
        for bad in (None, [], [a, a], [a, {"agent": "b", "run_id": "007"}],
                    [a, {"agent": "a", "run_id": "008"}], [{"agent": " ", "run_id": 1}]):
            self.assertEqual([], normalize_selected_runs(bad))
        root, cfg, store = self._new_env()
        _, _, prompt = _sample_skill_prompt(root, "demo")
        tid = cli._submit_task(cfg, store, prompt)
        run = store.start_agent_run(tid, "seat_a", {"purpose":"review"})
        store.finish_agent_run(run, "completed", PASS_BODY, None, 10)
        other = store.start_agent_run(tid, "seat_b", {"purpose":"review"})
        store.finish_agent_run(other, "completed", PASS_BODY, None, 10)
        complete_audit(store, tid, "audit", selected_runs=[{"agent":"seat_a","run_id":run}])
        problems = content_index.review_problems(cfg.database_path, tid, prompt, ["seat_a", "seat_b"])
        self.assertIn("通过审查的后台不足两个", problems)

    def test_selected_id_and_receipt_fields_round_trip(self):
        from xiaoba_agentos.skill_review_gate import normalize_run_id, load_selected_runs
        self.assertEqual("12", normalize_run_id(12))
        self.assertEqual("001", normalize_run_id(" 001 "))
        for invalid in (None, {}, [], True, "   "):
            self.assertEqual("", normalize_run_id(invalid))
        root, cfg, store = self._new_env()
        _, _, prompt = _sample_skill_prompt(root, "demo")
        tid = cli._submit_task(cfg, store, prompt)
        run = store.start_agent_run(tid, "seat_a", {"purpose":"review"})
        store.finish_agent_run(run, "completed", PASS_BODY, None, 10)
        with self.assertRaises(ValueError):
            complete_audit(store, tid, "audit", selected_runs=[{"agent":"seat_a","run_id":run}]*2)
        complete_audit(store, tid, "audit", selected_runs=[{"agent":"seat_a","run_id":" "+run+" "}])
        with store.read_only() as db:
            self.assertEqual([{"agent":"seat_a","run_id":run}], load_selected_runs(db,tid))

    def test_ordinary_user_task_unaffected_end_to_end(self):
        """发版唯一十条第 1 条强制回归：普通任务从提交到完成全程不受受管技能门禁影响。"""
        root, cfg, store = self._new_env()
        with patch("xiaoba_agentos.cli.MemoryBridge") as mock_mem, \
             patch("xiaoba_agentos.cli.SkillRegistry") as mock_skills:
            mock_mem.return_value.agent_contexts.return_value = {"hits": [], "contexts": {}, "receipt": None}
            mock_mem.return_value.render_hits.return_value = ""
            mock_skills.return_value.select_context.return_value = {
                "selected": [], "context": "", "context_sha256": hashlib.sha256(b"").hexdigest(),
            }
            tid = cli._submit_task(cfg, store, "帮我总结今天的三条工作重点，不用任何审查标签。")

        task = store.get_task(tid)
        self.assertFalse(is_managed_skill_review(task))

        class _OrdinaryAdapter:
            def __init__(self, agent_cfg):
                self.agent_cfg = agent_cfg

            def run(self, p, c):
                # Ordinary helpful answer with NO FINAL_ACCEPTANCE tag at all!
                return AgentResult(self.agent_cfg.name, "今天三项重点：1. 核对方案；2. 完成验证；3. 汇报进度。", 8, provider="mock", model="m")

        orch = Orchestrator(cfg, store)
        with patch("xiaoba_agentos.orchestrator.build_adapter", side_effect=_OrdinaryAdapter), \
             patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}), \
             patch("xiaoba_agentos.health.runtime_identity_check", return_value={"ok": True, "problems": []}):
            res = orch.run_once()
        self.assertEqual(res["status"], "completed", res)
        self.assertEqual(store.get_task(tid)["status"], "completed")
        self.assertEqual(res["delivery_review"]["status"], "awaiting_value_review", res)
        self.assertTrue(bool(res["delivery_review"].get("candidate_sha256")), res)


if __name__ == "__main__":
    unittest.main()
