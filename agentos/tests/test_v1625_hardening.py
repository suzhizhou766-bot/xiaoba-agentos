"""v1.6.25 second-batch hardening regressions: R1, R10, R3, doctor.memory_review, R5, and normal E2E."""
from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from fixtures_review import _config, _event_count, _sha
from test_pool_dispatch import _config as _pool_config, _page_source, _patch_pool_cli, _seed
from xiaoba_agentos.adapters import AgentResult, PermanentAdapterError
from xiaoba_agentos.cli import main
from xiaoba_agentos.config import AppConfig, file_identity
from xiaoba_agentos.experience_workflow import complete_audit
from xiaoba_agentos.health import config_consistency, doctor, monitor_database_identity, runtime_identity_check
from xiaoba_agentos.orchestrator import Orchestrator
from xiaoba_agentos.pool_dispatch import worker_roster
from xiaoba_agentos.review_ui_install import ASSETS as UI_ASSETS, resolve_asset_path
from xiaoba_agentos.store import EventStore, LeaseLostError

CANDIDATE_CONFIG = Path(__file__).resolve().parents[1] / "config" / "agentos.json"


class R1LeaseFenceTests(unittest.TestCase):
    """R1: Every formal Worker write tx verifies (task_id, attempt, running, live lease)."""

    def _takeover(self, store: EventStore, task_id: str) -> tuple[dict, dict]:
        attempt1 = store.lease_next(60, task_id=task_id)
        self.assertEqual(1, attempt1["attempts"])
        self.assertEqual(1, store.release_task_lease(task_id, 1))
        self.assertEqual(1, store.recover_expired())
        attempt2 = store.lease_next(60, task_id=task_id)
        self.assertEqual(2, attempt2["attempts"])
        return attempt1, attempt2

    def test_r1_stale_worker_blocked_across_collaboration_fail_retry_freeze_hold_and_judge(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = _config(root)
            store = EventStore(config.database_path)
            store.initialize()

            # 1) Collaboration work completion (complete + extra_events atomic)
            t_collab = store.submit("协作任务", 3)
            a1, a2 = self._takeover(store, t_collab)
            with self.assertRaises(LeaseLostError):
                store.complete(
                    t_collab, '{"phase":"work"}', provenance_kind="agentos_collaboration_work",
                    expected_attempt=1, require_live_lease=True,
                    extra_events=[("collaboration.work_completed", {"contributions": []})],
                )
            self.assertEqual(0, _event_count(store, t_collab, "collaboration.work_completed"))
            self.assertEqual("running", store.get_task(t_collab)["status"])
            self.assertTrue(store.owns_lease(t_collab, 2))
            store.complete(
                t_collab, '{"phase":"work"}', provenance_kind="agentos_collaboration_work",
                expected_attempt=2, require_live_lease=True,
                extra_events=[("collaboration.work_completed", {"contributions": []})],
            )
            self.assertEqual(1, _event_count(store, t_collab, "collaboration.work_completed"))
            self.assertEqual("completed", store.get_task(t_collab)["status"])

            # 2) fail(require_live_lease=True)
            t_fail = store.submit("失败任务", 3)
            self._takeover(store, t_fail)
            with self.assertRaises(LeaseLostError):
                store.fail(
                    t_fail, "stale failure", expected_attempt=1, require_live_lease=True,
                    extra_events=[("execution.budget_exhausted", {"needed": 1})],
                )
            self.assertEqual(0, _event_count(store, t_fail, "execution.budget_exhausted"))
            self.assertEqual("running", store.get_task(t_fail)["status"])
            self.assertTrue(store.owns_lease(t_fail, 2))

            # 3) retry_or_fail checks attempts == task["attempts"]
            t_retry = store.submit("重试任务", 3)
            stale_snap, live_snap = self._takeover(store, t_retry)
            with self.assertRaises(LeaseLostError):
                store.retry_or_fail(stale_snap, "stale retry", 10)
            self.assertEqual("running", store.get_task(t_retry)["status"])
            self.assertTrue(store.owns_lease(t_retry, live_snap["attempts"]))

            # 4) freeze_task with expected_attempt + atomic on_frozen_events
            t_freeze = store.submit("冻结任务", 3)
            self._takeover(store, t_freeze)
            with self.assertRaises(LeaseLostError):
                store.freeze_task(
                    t_freeze, failure_class="needs_info", failures=[{"agent": "a", "error": "stale"}],
                    expected_attempt=1,
                    on_frozen_events=lambda fh: [("review.needs_info", {"freeze_hash": fh})],
                )
            self.assertEqual(0, _event_count(store, t_freeze, "task.frozen"))
            self.assertEqual(0, _event_count(store, t_freeze, "review.needs_info"))
            self.assertTrue(store.owns_lease(t_freeze, 2))

            # 5) hold_constraint_task with expected_attempt + atomic judge events
            t_hold = store.submit("约束暂留任务", 3)
            self._takeover(store, t_hold)
            with self.assertRaises(LeaseLostError):
                store.hold_constraint_task(
                    t_hold, "held", {"status": "unresolved_partial"},
                    expected_attempt=1,
                    extra_events=[("judge.breakdown", {}), ("judge.decided", {"winner": "a"})],
                )
            self.assertIsNone(store.get_constraint_hold(t_hold))
            self.assertEqual(0, _event_count(store, t_hold, "judge.decided"))
            self.assertTrue(store.owns_lease(t_hold, 2))

            # 6) Judge + audit settlement atomic under live lease
            t_audit = store.submit("审计任务", 3, snapshot={"prompt": "审计任务", "experience_policy": {"version": 1, "kind": "audit"}})
            self._takeover(store, t_audit)
            with self.assertRaises(LeaseLostError):
                complete_audit(
                    store, t_audit, "stale audit", expected_attempt=1,
                    extra_events=[("judge.breakdown", {}), ("judge.decided", {"winner": "a"})],
                )
            self.assertEqual(0, _event_count(store, t_audit, "judge.decided"))
            self.assertEqual(0, _event_count(store, t_audit, "audit.settled"))
            self.assertTrue(store.owns_lease(t_audit, 2))

    def test_r1_orchestrator_returns_lease_lost_without_orphan_judge_events(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = _config(root)
            store = EventStore(config.database_path)
            store.initialize()
            task_id = store.submit("裁判前失去租约", 3)
            real_stage = Orchestrator._stage_judge_and_settle

            def expire_before_judge(orch, claim, exec_ctx, state, task_result):
                store.release_task_lease(claim["task"]["id"], claim["task"]["attempts"])
                store.recover_expired()
                store.lease_next(60, task_id=claim["task"]["id"])
                return real_stage(orch, claim, exec_ctx, state, task_result)

            with patch.object(Orchestrator, "_stage_judge_and_settle", new=expire_before_judge):
                result = Orchestrator(config, store).run_once()
            self.assertEqual("lease_lost", result["status"], result)
            self.assertEqual(0, _event_count(store, task_id, "judge.breakdown"))
            self.assertEqual(0, _event_count(store, task_id, "judge.decided"))
            self.assertEqual(0, _event_count(store, task_id, "task.completed"))
            self.assertTrue(store.owns_lease(task_id, 2))

    def test_r1_manual_host_settlement_and_normal_task_e2e_remain_unaffected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = _config(root)
            store = EventStore(config.database_path)
            store.initialize()
            # Manual host completion & failure stay unrestricted by lease attempt.
            t_manual = store.submit("宿主直办完成", 1)
            store.complete_manually(t_manual, "宿主手工完成结果")
            self.assertEqual("completed", store.get_task(t_manual)["status"])
            t_manual_fail = store.submit("宿主手工终止", 1)
            store.fail_manually(t_manual_fail, "用户取消")
            self.assertEqual("failed", store.get_task(t_manual_fail)["status"])
            # Normal task full E2E submit -> run_once -> completed + judge events + candidate staged
            t_normal = store.submit("普通任务全链路回归", 3)
            outcome = Orchestrator(config, store).run_once()
            self.assertEqual("completed", outcome["status"], outcome)
            self.assertEqual("completed", store.get_task(t_normal)["status"])
            self.assertEqual(1, _event_count(store, t_normal, "judge.breakdown"))
            self.assertEqual(1, _event_count(store, t_normal, "judge.decided"))
            self.assertEqual(1, _event_count(store, t_normal, "task.completed"))
            self.assertTrue(store.verify_event_chain()["ok"])


class R10TargetedLeaseReleaseTests(unittest.TestCase):
    """R10: Worker exceptions release only the exact (task_id, attempt) owned by this poll."""

    def test_r10_stale_attempt_release_cannot_expire_reclaimed_attempt_and_recovers_cleanly(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = _config(root)
            store = EventStore(config.database_path)
            store.initialize()
            t1 = store.submit("任务1", 3)
            t2 = store.submit("任务2", 3)
            c1 = store.lease_next(1800, task_id=t1)
            c2 = store.lease_next(1800, task_id=t2)
            # Reclaim t1 to attempt 2
            self.assertEqual(1, store.release_task_lease(t1, 1))
            self.assertEqual(1, store.recover_expired())
            c1_v2 = store.lease_next(1800, task_id=t1)
            self.assertEqual(2, c1_v2["attempts"])
            # Stale attempt 1 releasing its old lease must NOT touch attempt 2 or t2
            self.assertEqual(0, store.release_task_lease(t1, 1))
            self.assertTrue(store.owns_lease(t1, 2))
            self.assertTrue(store.owns_lease(t2, c2["attempts"]))
            # Releasing attempt 2 of t1 expires only t1, then next poll recovers and completes t1
            self.assertEqual(1, store.release_task_lease(t1, 2))
            self.assertTrue(store.owns_lease(t2, c2["attempts"]))
            res = Orchestrator(config, store).run_once()
            self.assertEqual("completed", res["status"], res)
            self.assertEqual(t1, res["task_id"])
            self.assertTrue(store.owns_lease(t2, c2["attempts"]))


class R3SharedConfigIdentityAndMemoryReviewTests(unittest.TestCase):
    """R3: B09 parsed-bytes digest + DB inode + generation + Worker unified gate + doctor.memory_review."""

    def test_r3_same_path_content_swap_and_db_swap_caught_everywhere(self):
        import sys
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = _config(root / "project", "config/agentos.json")
            raw_init = json.loads(config.path.read_text(encoding="utf-8"))
            raw_init["memory"]["knowlp_graph_dir"] = str(root / "knowlp")
            config.path.write_text(json.dumps(raw_init, ensure_ascii=False), encoding="utf-8")
            config = AppConfig.load(config.path)
            store = EventStore(config.database_path)
            store.initialize()
            # Prepare monitor.json + shared agentos_config.py
            monitor_json = root / "monitor.json"
            shared = root / "monitor_core/agentos_config.py"
            shared.parent.mkdir()
            shared.write_bytes(resolve_asset_path(UI_ASSETS, "agentos_config.py").read_bytes())
            monitor_json.write_text(json.dumps({
                "agentos_project": str(config.project_dir),
                "agentos_config": str(config.path),
            }), encoding="utf-8")
            initial_sha = config.config_sha256
            initial_db_id = file_identity(config.database_path)
            # Simulate a live review_backend started BEFORE same-path config edit
            state = config.runtime_dir / "review-center" / "backend-state.json"
            state.parent.mkdir(parents=True, exist_ok=True)
            state.write_text(json.dumps({
                "pid": os.getpid(),
                "port": 8797,
                "config_path": str(config.path),
                "config_sha256": initial_sha,
                "database_path": str(config.database_path.resolve()),
                "database_identity": initial_db_id,
                "process_generation": "test-gen-1",
            }), encoding="utf-8")

            # Baseline is clean
            ok_mon = monitor_database_identity(config, monitor_json, env={}, worker_plist=root / "none.plist")
            self.assertTrue(ok_mon["ok"], ok_mon)
            ok_cc = config_consistency(config, home=root / "empty-home", monitor_json=monitor_json)
            self.assertTrue(ok_cc["ok"], ok_cc)

            # Mutate config AT THE SAME PATH
            raw = json.loads(config.path.read_text(encoding="utf-8"))
            raw["worker"]["poll_seconds"] = 99
            config.path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            reloaded = AppConfig.load(config.path)
            self.assertNotEqual(initial_sha, reloaded.config_sha256)

            # 1) Old in-memory `config` fails runtime_identity_check & Worker auto_dispatch_value_review gate
            self.assertFalse(runtime_identity_check(config, store)["ok"])
            config.raw["worker"]["auto_dispatch_value_review"] = True
            blocked = Orchestrator(config, store).run_once(preflight_when_idle=False)
            self.assertEqual("blocked_configuration", blocked["status"], blocked)

            # 2) monitor_database_identity & config_consistency catch stale review_backend snapshot even on SAME path!
            drift_mon = monitor_database_identity(reloaded, monitor_json, env={}, worker_plist=root / "none.plist")
            self.assertFalse(drift_mon["ok"])
            self.assertEqual("different_config", drift_mon["status"])
            drift_cc = config_consistency(reloaded, home=root / "empty-home", monitor_json=root / "absent-monitor.json")
            self.assertFalse(drift_cc["ok"])

            # 3) Update backend-state sha to reloaded, then SWAP database file on disk (new inode at same path)
            state.write_text(json.dumps({
                "pid": os.getpid(),
                "port": 8797,
                "config_path": str(reloaded.path),
                "config_sha256": reloaded.config_sha256,
                "database_path": str(reloaded.database_path.resolve()),
                "database_identity": initial_db_id,
                "process_generation": "test-gen-2",
            }), encoding="utf-8")
            replacement = reloaded.database_path.with_name("replacement.sqlite3")
            replacement.write_bytes(reloaded.database_path.read_bytes())
            os.replace(replacement, reloaded.database_path)
            self.assertNotEqual(initial_db_id["ino"], file_identity(reloaded.database_path)["ino"])

            swap_mon = monitor_database_identity(reloaded, monitor_json, env={}, worker_plist=root / "none.plist")
            self.assertFalse(swap_mon["ok"])
            self.assertEqual("different_database", swap_mon["status"])
            swap_cc = config_consistency(reloaded, home=root / "empty-home", monitor_json=root / "absent-monitor.json")
            self.assertFalse(swap_cc["ok"])
            self.assertFalse(runtime_identity_check(reloaded, store, expected_db_identity=initial_db_id)["ok"])

            # 4) Center.verify() fails closed on same-path config edit and DB replacement
            import importlib.util
            server_path = resolve_asset_path(UI_ASSETS, "server.py")
            spec = importlib.util.spec_from_file_location("test_r3_review_server", server_path)
            srv_mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(srv_mod)
            center = srv_mod.Center(root=reloaded.project_dir, port=8797, config_path=reloaded.path)
            self.assertEqual(reloaded.config_sha256, center.config_sha256)
            raw["worker"]["poll_seconds"] = 77
            reloaded.path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "配置内容在启动后已变化"):
                center.verify()

    def test_doctor_memory_review_reports_manual_final_review_only_and_shipped_config_cleaned(self):
        import sys
        shipped_raw = json.loads(CANDIDATE_CONFIG.read_text(encoding="utf-8"))
        self.assertNotIn("retire_after_failed_reuses", shipped_raw["memory"])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = _config(root)
            raw = json.loads(config.path.read_text(encoding="utf-8"))
            raw["memory"].update(
                knowlp_python=sys.executable,
                knowlp_module=str(root / "missing-module"),
                knowlp_graph_dir=str(root / "knowlp"),
                retire_after_failed_reuses=2,
            )
            raw["integrations"]["node_command"] = sys.executable
            raw["skills"] = {"root_dir": str(root / "skills"), "index_path": str(root / "skills/index.json"), "max_selected": 4}
            raw["knowledge"] = {"index_path": str(root / "knowledge.json"), "allowed_roots": [str(root)]}
            config.path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            config = AppConfig.load(config.path)
            store = EventStore(config.database_path)
            store.initialize()
            report = doctor(config, store, entity_root=root / "entities")
            mr = report["memory_review"]
            self.assertFalse(mr["formal_auto_retirement"])
            self.assertEqual("manual_final_review_only", mr["retirement_policy"])
            self.assertNotIn("retire_after_failed_reuses", mr)
            self.assertEqual(2, mr["legacy_retire_after_failed_reuses_declared"])


class R5FrozenResumeSeatPreservationTests(unittest.TestCase):
    """R5: Decouple new-task ranking from frozen-task resume seat preservation & explicit substitute."""

    def _seed_pool(self, store: EventStore, specs: list[tuple[str, str, str]]) -> None:
        sources = []
        for nid, entry, model in specs:
            src = _page_source(nid, entry, model, agent_type="other")
            src["node"]["test"] = {"status": "passed", "finished_at": time.time()}
            sources.append(src)
        _seed(store, sources)

    def _freeze_with_one_completed(self, config, store, completed_id: str, failed_id: str, completed_model: str = "m1"):
        task_id = store.submit("R5 冻结恢复测试", 2, snapshot={"prompt": "R5 冻结恢复测试", "needs_review": True})
        claimed = store.lease_next(300, task_id=task_id)
        run_id = store.start_agent_run(
            task_id,
            completed_id,
            {"driver": "other", "purpose": "review", "configured_model": completed_model,
             "pool_source_ref": f"agent-entry:{completed_id}"},
            expected_attempt=claimed["attempts"],
        )
        store.finish_agent_run(
            run_id, "completed",
            "审查结论: PASS\n评分: 8\n重复经验: 无\n---\n已完成的一侧有效回执。",
            None, 120, expected_attempt=claimed["attempts"],
        )
        frozen = store.freeze_task(
            task_id,
            failure_class="external_timeout",
            failures=[{"agent": failed_id, "error": "timeout", "failure_class": "external_timeout", "external": True}],
            expected_attempt=claimed["attempts"],
        )
        return task_id, frozen["freeze_hash"], run_id

    def test_r5_resume_preserves_completed_seat_despite_weekly_ranking_change(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = _pool_config(root, [])
            store = EventStore(config.database_path)
            store.initialize()
            self._seed_pool(store, [
                ("n1", "cli:n1", "m1"),
                ("n2", "cli:n2", "m2"),
                ("n3", "cli:n3", "m3"),
                ("n4", "cli:n4", "m4"),
            ])
            task_id, freeze_hash, _ = self._freeze_with_one_completed(config, store, "n1", "n2", "m1")
            # Retest n2 after freeze
            with store.connect() as conn:
                row = conn.execute("SELECT data FROM ri_sources WHERE id='n2'").fetchone()
                src = json.loads(row[0])
                src["node"]["test"] = {"status": "passed", "finished_at": time.time() + 1}
                conn.execute("UPDATE ri_sources SET data=? WHERE id='n2'", (json.dumps(src),))
            store.resume_task(
                task_id, freeze_hash,
                enabled_names=[], health_max_age_seconds=86400,
                retested_nodes={"n2": time.time() + 1},
            )
            task = store.get_task(task_id)
            # Even when choose_pair ranks n3 & n4 first (cross-week ranking rotation!),
            # resuming MUST preserve n1's completed seat and pair it with recovered n2!
            with patch("xiaoba_agentos.task_scores.choose_pair", side_effect=lambda ns: sorted(ns, key=lambda x: x["node_id"], reverse=True)[:2]):
                roster = worker_roster(config, store, task=task)
            self.assertEqual("pool", roster["mode"], roster)
            self.assertEqual({"n1", "n2"}, {a.name for a in roster["agents"]})
            sel = roster["resume_selection"]
            self.assertEqual(["n1"], sel["preserved_seats"])
            self.assertTrue(sel["ranking_bypassed_for_preserved"])
            reasons = {item["node_id"]: item["reason"] for item in sel["seat_reasons"]}
            self.assertEqual("valid_frozen_receipt", reasons["n1"])
            self.assertEqual("original_failed_node_recovered", reasons["n2"])

            # Run orchestrator: n1 must NOT be re-invoked, only n2 runs, and audit event is recorded!
            called = []

            class _FakeAdapter:
                def __init__(self, agent_cfg):
                    self.agent_cfg = agent_cfg

                def run(self, prompt, context):
                    called.append(self.agent_cfg.name)
                    return AgentResult(self.agent_cfg.name, "审查结论: PASS\n评分: 8\n重复经验: 无\n---\n补跑完成。", 50, model=str(self.agent_cfg.raw.get("model") or ""))

            with patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}), \
                 patch("xiaoba_agentos.orchestrator.build_adapter", side_effect=lambda cfg: _FakeAdapter(cfg)), \
                 patch("xiaoba_agentos.task_scores.choose_pair", side_effect=lambda ns: sorted(ns, key=lambda x: x["node_id"], reverse=True)[:2]):
                out = Orchestrator(config, store).run_once()
            self.assertEqual("completed", out["status"], out)
            self.assertEqual(["n2"], called)
            self.assertEqual(1, _event_count(store, task_id, "task.resume_roster_selected"))

    def test_r5_model_change_on_preserved_seat_and_collision_rejection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = _pool_config(root, [])
            store = EventStore(config.database_path)
            store.initialize()
            self._seed_pool(store, [
                ("n1", "cli:shared", "m-alpha"),
                ("n2", "cli:shared", "m-beta"),
            ])
            task_id, freeze_hash, _ = self._freeze_with_one_completed(config, store, "n1", "n2", "m-alpha")
            # Edit n1 live model to m-gamma AND edit n2 live model to m-alpha (collides with n1's FROZEN identity!)
            with store.connect() as conn:
                for nid, model in (("n1", "m-gamma"), ("n2", "m-alpha")):
                    src = json.loads(conn.execute("SELECT data FROM ri_sources WHERE id=?", (nid,)).fetchone()[0])
                    src["node"]["model"] = model
                    src["node"]["test"] = {"status": "passed", "finished_at": time.time() + 2}
                    conn.execute("UPDATE ri_sources SET data=? WHERE id=?", (json.dumps(src), nid))
            store.resume_task(
                task_id, freeze_hash,
                enabled_names=[], health_max_age_seconds=86400,
                retested_nodes={"n1": time.time() + 2, "n2": time.time() + 2},
            )
            roster = worker_roster(config, store, task=store.get_task(task_id))
            # n2 now collides with n1's frozen (cli:shared, m-alpha) -> must block SAME_ENTRY, NOT pair duplicate!
            self.assertEqual("blocked", roster["mode"], roster)
            self.assertIn("同一入口", roster["message"])

    def test_r5_explicit_substitute_via_cli_task_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = _pool_config(root, [])
            store = EventStore(config.database_path)
            store.initialize()
            self._seed_pool(store, [
                ("n1", "cli:n1", "m1"),
                ("n2", "cli:n2", "m2"),
                ("n3", "cli:n3", "m3"),
            ])
            task_id, freeze_hash, _ = self._freeze_with_one_completed(config, store, "n1", "n2", "m1")
            # Disable n2 (still broken); user explicitly runs `task-resume --substitute n3`
            with store.connect() as conn:
                src = json.loads(conn.execute("SELECT data FROM ri_sources WHERE id='n2'").fetchone()[0])
                src["node"]["enabled"] = False
                conn.execute("UPDATE ri_sources SET data=? WHERE id='n2'", (json.dumps(src),))
            # Reject already-completed seat as substitute
            out_bad = io.StringIO()
            with redirect_stdout(out_bad):
                code_bad = main(["--config", str(config.path), "task-resume", task_id,
                                 "--freeze-hash", freeze_hash, "--substitute", "n1"])
            self.assertEqual(1, code_bad)
            # Accept ready independent substitute n3
            out_ok = io.StringIO()
            with redirect_stdout(out_ok):
                code_ok = main(["--config", str(config.path), "task-resume", task_id,
                                "--freeze-hash", freeze_hash, "--substitute", "n3"])
            self.assertEqual(0, code_ok, out_ok.getvalue())
            resumed = json.loads(out_ok.getvalue())
            self.assertEqual(["n3"], resumed["explicit_substitutes"])
            roster = worker_roster(config, store, task=store.get_task(task_id))
            self.assertEqual("pool", roster["mode"], roster)
            self.assertEqual({"n1", "n3"}, {a.name for a in roster["agents"]})
            reasons = {item["node_id"]: item["reason"] for item in roster["resume_selection"]["seat_reasons"]}
            self.assertEqual("valid_frozen_receipt", reasons["n1"])
            self.assertEqual("explicit_user_substitute", reasons["n3"])


if __name__ == "__main__":
    unittest.main()
