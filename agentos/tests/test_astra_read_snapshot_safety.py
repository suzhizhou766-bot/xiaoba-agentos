"""Astra review §4.1 & §4.3 safety, differential parity, lazy CLI, release & workday tests."""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from fixtures_review import _admit_authored_candidate, _config
from fixtures_validation import bound_diff, native_trial
from xiaoba_agentos import cli, formal_review, reuse_scores, store_events, workday_ledger
from xiaoba_agentos.experience_workflow import trial_summary
from xiaoba_agentos.read_snapshot import get_snapshot, read_tx_scope
from xiaoba_agentos.review_ui_assets.workflow_query import assessment_projection
from xiaoba_agentos.store import EventStore


def _canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class ReadSnapshotSafetyAndParityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.cfg = _config(self.root)
        self.store = EventStore(self.cfg.database_path)
        self.store.initialize()
        self.outbox = self.cfg.runtime_dir / "memory-outbox"

    def _make_candidate(self, title: str, body: str, kind: str = "method", approve: bool = False) -> dict:
        created = self.store.create_authored_candidate(
            title,
            body,
            self.outbox,
            author="test",
            experience_kind=kind,
            problem_key="astra-parity-" + kind,
        )
        admitted = _admit_authored_candidate(self.store, created)
        if approve:
            self.store.review_memory(
                admitted["task_id"],
                "delivery",
                "approve",
                "TEST initial delivery approval",
                admitted["evidence_sha256"],
            )
        return self.store.get_memory_candidate(admitted["task_id"])

    def test_single_tx_chain_reuses_within_scope_and_expires_between_requests(self):
        c1 = self._make_candidate("候选一", "正文内容一", kind="rule")
        self.assertIsNotNone(c1)

        with patch.object(
            store_events.EventChainStoreMixin,
            "_verify_event_chain_uncached",
            wraps=store_events.EventChainStoreMixin._verify_event_chain_uncached,
        ) as spy:
            with self.store.read_only() as conn:
                self.assertFalse(conn.in_transaction)
                with read_tx_scope(conn) as snap:
                    self.assertIsNotNone(snap)
                    # Snapshot must eagerly pin the read transaction upon entering read_tx_scope.
                    self.assertTrue(conn.in_transaction)
                    self.assertIs(get_snapshot(conn), snap)
                    results = [EventStore.verify_event_chain_tx(conn) for _ in range(5)]
                    self.assertTrue(all(r["ok"] for r in results))
                    self.assertEqual(1, spy.call_count)
                # Scope exit must roll back the started read transaction and expire the snapshot immediately.
                self.assertFalse(conn.in_transaction)
                self.assertIsNone(get_snapshot(conn))

            # Legitimate write committed between two separate read requests.
            c2 = self._make_candidate("候选二", "正文内容二", kind="rule")
            # Writes during _make_candidate independently verified the chain multiple times!
            self.assertGreater(spy.call_count, 1)
            before_second_read = spy.call_count
            with self.store.read_only() as conn:
                with read_tx_scope(conn):
                    for _ in range(4):
                        res = EventStore.verify_event_chain_tx(conn)
                        self.assertTrue(res["ok"])
                    ids = {
                        r["task_id"]
                        for r in conn.execute("SELECT task_id FROM memory_candidates")
                    }
            self.assertEqual(before_second_read + 1, spy.call_count)
            self.assertIn(c1["task_id"], ids)
            self.assertIn(c2["task_id"], ids)

    def test_write_transactions_and_direct_checks_never_use_cached_snapshot(self):
        c = self._make_candidate("写路径独立验链", "写路径候选正文", kind="method", approve=True)
        with patch.object(
            store_events.EventChainStoreMixin,
            "_verify_event_chain_uncached",
            wraps=store_events.EventChainStoreMixin._verify_event_chain_uncached,
        ) as spy:
            with self.store.connect() as conn:
                with read_tx_scope(conn):
                    self.assertTrue(EventStore.verify_event_chain_tx(conn)["ok"])
                    self.assertEqual(1, spy.call_count)
                    # Advancing total_changes on this connection must invalidate snapshot reuse.
                    self.store._append_event_tx(conn, None, "doctor.checked", {"probe": "write-invalidation"})
                    self.assertIsNone(get_snapshot(conn))
                    self.assertTrue(EventStore.verify_event_chain_tx(conn)["ok"])
                    self.assertEqual(2, spy.call_count)

            before_direct = spy.call_count
            self.assertTrue(self.store.verify_event_chain()["ok"])
            self.assertGreater(spy.call_count, before_direct)

            before_review = spy.call_count
            with self.assertRaises(ValueError):
                self.store.review_memory(
                    c["task_id"],
                    "final",
                    "approve",
                    "TEST write adjudication must independently verify chain",
                    c["evidence_sha256"],
                )
            self.assertGreater(spy.call_count, before_review)

    def test_differential_parity_middle_row_chain_corruption(self):
        self.store.apply_validation_extension()
        c_rule = self._make_candidate("中段篡改规则", "规则正文", kind="rule")
        c_method = self._make_candidate("中段篡改方法", "方法正文", kind="method", approve=True)
        for idx in range(12):
            self.store.append_event(None, "agent.progress", {"step": idx})

        # Tamper with an interior row (not the tail row!) so tail-only shortcuts would fail.
        with self.store.connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            mid_seq = total // 2
            conn.execute("UPDATE events SET payload_json='{\"tampered\":true}' WHERE sequence=?", (mid_seq,))

        with self.store.read_only() as conn:
            uncached_rule = trial_summary(conn, dict(self.store.get_memory_candidate(c_rule["task_id"])))
            uncached_method = trial_summary(conn, dict(self.store.get_memory_candidate(c_method["task_id"])))
            with self.assertRaisesRegex(ValueError, "event chain is invalid"):
                formal_review.items_tx(conn, include_closed=True)
            uncached_scores = reuse_scores.snapshot_tx(conn)

        with self.store.read_only() as conn:
            with read_tx_scope(conn) as snap:
                snap.register_candidates([c_rule["task_id"], c_method["task_id"]])
                scoped_rule = trial_summary(conn, dict(self.store.get_memory_candidate(c_rule["task_id"])))
                scoped_method = trial_summary(conn, dict(self.store.get_memory_candidate(c_method["task_id"])))
                with self.assertRaisesRegex(ValueError, "event chain is invalid"):
                    formal_review.items_tx(conn, include_closed=True)
                scoped_scores = reuse_scores.snapshot_tx(conn)

        self.assertEqual("invalid_event_chain", scoped_method["state"])
        self.assertFalse(scoped_scores["available"])
        self.assertEqual(_canonical(uncached_rule), _canonical(scoped_rule))
        self.assertEqual(_canonical(uncached_method), _canonical(scoped_method))
        self.assertEqual(_canonical(uncached_scores), _canonical(scoped_scores))

    def test_differential_parity_missing_staged_files_and_distinct_bodies(self):
        self.store.apply_validation_extension()
        cands = [
            self._make_candidate(f"独立正文候选-{i}", f"独立候选正文第 {i} 份\n细节={i * 17}", kind="method", approve=True)
            for i in range(6)
        ]
        # Delete staged file of candidate #1 (move into temp quarantine file to avoid rm)
        missing_src = Path(cands[1]["staged_path"])
        missing_src.replace(self.root / "quarantined-missing.md")
        # Drift bytes of candidate #3 on disk after initial approval
        Path(cands[3]["staged_path"]).write_text("磁盘正文已被篡改但未重新初审", encoding="utf-8")

        with self.store.read_only() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM memory_candidates ORDER BY created_at, task_id")]
            uncached = {
                r["task_id"]: {
                    "summary": trial_summary(conn, r),
                    "assessment": assessment_projection(conn, r["task_id"]),
                }
                for r in rows
            }

        with self.store.read_only() as conn:
            with read_tx_scope(conn) as snap:
                rows = [dict(r) for r in conn.execute("SELECT * FROM memory_candidates ORDER BY created_at, task_id")]
                snap.register_candidates(r["task_id"] for r in rows)
                scoped = {
                    r["task_id"]: {
                        "summary": trial_summary(conn, r),
                        "assessment": assessment_projection(conn, r["task_id"]),
                    }
                    for r in rows
                }

        self.assertFalse(scoped[cands[1]["task_id"]]["summary"]["ready"])
        self.assertFalse(scoped[cands[3]["task_id"]]["summary"]["ready"])
        self.assertEqual(_canonical(uncached), _canonical(scoped))

    def test_differential_parity_missing_trial_extension_tables(self):
        # Store intentionally lacks apply_validation_extension().
        c_rule = self._make_candidate("无扩展表规则", "规则内容", kind="rule")
        c_method = self._make_candidate("无扩展表方法", "方法内容", kind="method", approve=True)
        c_method2 = self._make_candidate("无扩展表方法二", "方法内容二", kind="method", approve=True)

        with self.store.read_only() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM memory_candidates ORDER BY task_id")]
            uncached = {r["task_id"]: trial_summary(conn, r) for r in rows}

        master_queries = []
        with self.store.read_only() as conn:
            conn.set_trace_callback(lambda sql: master_queries.append(sql) if "sqlite_master" in sql else None)
            try:
                with read_tx_scope(conn) as snap:
                    rows = [dict(r) for r in conn.execute("SELECT * FROM memory_candidates ORDER BY task_id")]
                    snap.register_candidates(r["task_id"] for r in rows)
                    scoped = {r["task_id"]: trial_summary(conn, r) for r in rows}
            finally:
                conn.set_trace_callback(None)

        self.assertEqual(_canonical(uncached), _canonical(scoped))
        self.assertFalse(scoped[c_method["task_id"]]["ready"])
        self.assertFalse(scoped[c_method2["task_id"]]["ready"])
        self.assertEqual("not_required", scoped[c_rule["task_id"]]["state"])
        self.assertEqual(1, len(master_queries))

    def test_differential_parity_stale_initial_approval_and_two_round_trial_evidence(self):
        self.store.apply_validation_extension()
        c_stale = self._make_candidate("失效初审候选", "初审前原始正文", kind="method", approve=True)
        # Simulate candidate hash changing after initial approval without re-approval.
        new_body = "初审后新增未审批改动"
        Path(c_stale["staged_path"]).write_text(new_body, encoding="utf-8")
        new_sha = hashlib.sha256(new_body.encode("utf-8")).hexdigest()
        with self.store.connect() as conn:
            conn.execute(
                "UPDATE memory_candidates SET evidence_sha256=? WHERE task_id=?",
                (new_sha, c_stale["task_id"]),
            )

        c_tworound = self._make_candidate("两轮验证候选", "两轮沙箱验证正文", kind="method", approve=True)
        native_trial(self.store, c_tworound, passed=False, card={"problem_key": "astra-parity-method"})
        native_trial(self.store, c_tworound, passed=True, card={"problem_key": "astra-parity-method"})
        self.store.submit_validation_diff_materials(
            c_tworound["task_id"],
            bound_diff(self.store, c_tworound["task_id"]),
        )

        c_rule = self._make_candidate("普通待初审规则", "普通规则正文", kind="rule", approve=False)

        with self.store.read_only() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM memory_candidates ORDER BY task_id")]
            uncached = {
                r["task_id"]: {
                    "summary": trial_summary(conn, r),
                    "assessment": assessment_projection(conn, r["task_id"]),
                }
                for r in rows
            }

        with self.store.read_only() as conn:
            with read_tx_scope(conn) as snap:
                rows = [dict(r) for r in conn.execute("SELECT * FROM memory_candidates ORDER BY task_id")]
                snap.register_candidates(r["task_id"] for r in rows)
                scoped = {
                    r["task_id"]: {
                        "summary": trial_summary(conn, r),
                        "assessment": assessment_projection(conn, r["task_id"]),
                    }
                    for r in rows
                }

        self.assertFalse(scoped[c_stale["task_id"]]["summary"]["ready"])
        self.assertTrue(scoped[c_tworound["task_id"]]["summary"]["ready"])
        self.assertEqual(2, len(scoped[c_tworound["task_id"]]["summary"]["trials"]))
        self.assertEqual("not_required", scoped[c_rule["task_id"]]["summary"]["state"])
        self.assertEqual(_canonical(uncached), _canonical(scoped))


class ReuseScoreCliReleaseAndWorkdayTests(unittest.TestCase):
    def test_reuse_scores_single_pass_and_withdrawal_reversal(self):
        import test_card52_reuse_scores as c52
        from xiaoba_agentos.experience_loop import record_application

        harness = c52.Card52ReuseTests("test_delivery_scores_once_even_for_new_message_artifact_and_concurrency")
        harness.setUp()
        try:
            formal = harness.formal()
            app = harness.app(formal)
            record_application(harness.store, app)
            accepted = harness.deliver(app, message_id="TEST-accept-1")

            with patch.object(reuse_scores, "score_events_tx", wraps=reuse_scores.score_events_tx) as spy:
                with harness.store.read_only() as conn:
                    snap = reuse_scores.snapshot_tx(conn)
                    proj = reuse_scores.projection_tx(conn)
                self.assertEqual(2, spy.call_count)  # 1 for snapshot_tx (not 2!), 1 for projection_tx

            self.assertTrue(snap["ok"])
            self.assertEqual(1, snap["scores"][formal["task_id"]]["score"])
            self.assertEqual(1, snap["scores"][formal["task_id"]]["use_count"])
            self.assertEqual(1, proj[formal["task_id"]]["score"])

            # Withdraw delivery and verify score reversal is preserved while keeping last_used_at.
            c52.record_delivery(
                harness.store,
                harness.delivery(
                    real_task_id=app["real_task"]["id"],
                    user_message="撤回验收",
                    decision="withdraw",
                    message_id="TEST-withdraw-1",
                    withdraws_delivery_event_id=accepted["event_id"],
                ),
            )
            with harness.store.read_only() as conn:
                after_snap = reuse_scores.snapshot_tx(conn)
                after_proj = reuse_scores.projection_tx(conn)
            self.assertTrue(after_snap["ok"])
            self.assertEqual(0, after_snap["scores"][formal["task_id"]]["score"])
            self.assertEqual(0, after_snap["scores"][formal["task_id"]]["use_count"])
            self.assertIsNotNone(after_snap["scores"][formal["task_id"]]["last_used_at"])
            self.assertEqual(0, after_proj[formal["task_id"]]["score"])
        finally:
            harness.doCleanups()

    def test_cli_lazy_import_and_monkeypatch_compatibility(self):
        src_dir = Path(__file__).resolve().parents[1] / "src"
        code = (
            "import json, sys\n"
            f"sys.path.insert(0, {str(src_dir)!r})\n"
            "import xiaoba_agentos.cli as cli\n"
            "heavy = ['orchestrator', 'memory', 'retained', 'health', 'recovery', 'review_flow', 'knowledge', 'skills']\n"
            "loaded = [m for m in heavy if f'xiaoba_agentos.{m}' in sys.modules]\n"
            "p = cli.build_parser()\n"
            "after_parser = [m for m in heavy if f'xiaoba_agentos.{m}' in sys.modules]\n"
            "print(json.dumps({'loaded_on_import': loaded, 'loaded_after_parser': after_parser, 'has_main': callable(cli.main)}))\n"
        )
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, env=env, timeout=15)
        self.assertEqual(0, proc.returncode, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual([], report["loaded_on_import"])
        self.assertEqual([], report["loaded_after_parser"])
        self.assertTrue(report["has_main"])

        # Every symbol in _LAZY_MODULES and _LAZY_ATTRS (31 total) must resolve cleanly without AttributeError.
        lazy_names = sorted(set(cli._LAZY_MODULES) | set(cli._LAZY_ATTRS))
        self.assertEqual(31, len(lazy_names))
        for sym in lazy_names:
            self.assertIn(sym, dir(cli))
            self.assertIsNotNone(getattr(cli, sym), sym)

        # Verify monkeypatching lazy attributes on xiaoba_agentos.cli works seamlessly.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            cfg = _config(root)
            store = EventStore(cfg.database_path)
            store.initialize()
            with patch.object(cli, "_load", return_value=(cfg, store)), patch.object(
                cli, "doctor", return_value={"ok": True, "marker": "patched-lazy-attr"}
            ):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = cli.main(["doctor", "--json"])
                self.assertEqual(0, rc)
                self.assertEqual("patched-lazy-attr", json.loads(buf.getvalue())["marker"])

    def test_release_binding_reuses_files_sha256_for_release_tree_and_catches_runtime_drift(self):
        import xiaoba_agentos.release as rel_mod
        from test_release import ReleaseBindingTest

        harness = ReleaseBindingTest("test_verified_runtime_is_bound_to_indexed_release")
        harness.setUp()
        try:
            hashed_paths = []
            orig_sha = rel_mod._sha256

            def counting_sha(path: Path) -> str:
                hashed_paths.append(Path(path).resolve())
                return orig_sha(path)

            with patch.object(rel_mod, "_sha256", side_effect=counting_sha):
                res = rel_mod.release_binding_status(harness._config())
            self.assertTrue(res["ok"], res)
            release_core = (harness.release_dir / "agentos/src/xiaoba_agentos/core.py").resolve()
            workspace_core = (harness.workspace / "src/xiaoba_agentos/core.py").resolve()
            # Release tree file hashed once (during FILES.sha256 check), runtime workspace file hashed once!
            self.assertEqual(1, hashed_paths.count(release_core))
            self.assertEqual(1, hashed_paths.count(workspace_core))

            # Drift in runtime workspace must fail closed immediately.
            workspace_core.write_text("VALUE = 999\n", encoding="utf-8")
            drifted = rel_mod.release_binding_status(harness._config())
            self.assertFalse(drifted["ok"])
            self.assertTrue(any("runtime source manifest mismatch" in p for p in drifted["problems"]))

            # Restore content, then add an unlisted extra file in release_dir/agentos -> must fail closed.
            workspace_core.write_text("VALUE = 1\n", encoding="utf-8")
            extra_rel = harness.release_dir / "agentos/src/xiaoba_agentos/unlisted.py"
            extra_rel.write_text("EXTRA = True\n", encoding="utf-8")
            extra_res = rel_mod.release_binding_status(harness._config())
            self.assertFalse(extra_res["ok"])
        finally:
            harness.tearDown()

    def test_workday_multiday_non_empty_continuation_and_bad_reference_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            assistant_root = root / "assistant"
            vault = assistant_root / "第二大脑"
            vault.mkdir(parents=True)
            cfg = _config(root)
            cfg.memory["obsidian_vault"] = str(vault)
            store = EventStore(cfg.database_path)
            store.initialize()
            workday_ledger.configure(store, cfg)
            ledger = workday_ledger.bound_ledger(store)
            self.assertIsNotNone(ledger)

            def ts_for(day_str: str, hour: int = 10) -> float:
                dt = datetime.fromisoformat(f"{day_str}T{hour:02d}:00:00+08:00")
                return dt.timestamp()

            # Create real files for workday references across 3 days.
            art1 = root / "day1-output.md"
            art1.write_text("Day 1 deliverable", encoding="utf-8")
            art2 = root / "day2-receipt.json"
            art2.write_text('{"ok": true}', encoding="utf-8")
            art3 = root / "day3-output.md"
            art3.write_text("Day 3 deliverable", encoding="utf-8")

            # Tasks across days: t_day1_open (unfinished), t_day1_done (completed), t_day2_open (unfinished), t_day3_open (unfinished).
            t_day1_open = store.submit("跨日未完任务一", 1)
            t_day1_done = store.submit("首日已完成任务", 1)
            t_day2_open = store.submit("次日未完任务二", 1)
            t_day3_open = store.submit("第三日新任务", 1)
            with store.connect() as db:
                db.execute("UPDATE tasks SET created_at=?, status='running' WHERE id=?", (ts_for("2026-12-23", 9), t_day1_open))
                db.execute("UPDATE tasks SET created_at=?, status='completed' WHERE id=?", (ts_for("2026-12-23", 11), t_day1_done))
                db.execute("UPDATE tasks SET created_at=?, status='pending' WHERE id=?", (ts_for("2026-12-24", 9), t_day2_open))
                db.execute("UPDATE tasks SET created_at=?, status='running' WHERE id=?", (ts_for("2026-12-25", 9), t_day3_open))

            # Record workday events + plenty of non-workday noise events.
            store.append_event(
                t_day1_done,
                "workday.output_recorded",
                {
                    "path": str(art1),
                    "sha256": hashlib.sha256(art1.read_bytes()).hexdigest(),
                    "node": "node-a",
                    "task_id": t_day1_done,
                    "agent": "codex",
                    "model": "gpt-5.4",
                    "kind": "产出",
                    "status": "completed",
                    "recorded_at": ts_for("2026-12-23", 12),
                },
            )
            with patch("time.time", return_value=ts_for("2026-12-24", 14)):
                store.append_event(
                    t_day2_open,
                    "agent.started",
                    {
                        "agent": "node-b",
                        "run_id": "run-b1",
                        "workday_identity": {"agent": "claude", "model": "opus"},
                    },
                )
                store.append_event(
                    t_day2_open,
                    "agent.finished",
                    {
                        "agent": "node-b",
                        "run_id": "run-b1",
                        "status": "completed",
                        "receipt_path": str(art2),
                        "receipt_file_sha256": hashlib.sha256(art2.read_bytes()).hexdigest(),
                    },
                )

            for idx in range(60):
                store.append_event(t_day1_open, "agent.progress", {"tick": idx})
                store.append_event(None, "doctor.checked", {"tick": idx})

            # Queue one valid reference for 2026-12-25 (pinned timestamp so test is wall-clock independent!) and one corrupt JSON sidecar file.
            with patch("time.time", return_value=ts_for("2026-12-25", 15)):
                reg = ledger.record(
                    art3,
                    node="node-c",
                    task_id=t_day3_open,
                    agent="gemini",
                    model="gemini-3.1-pro",
                    kind="产出",
                    status="running",
                )
            self.assertNotEqual("registration_failed", reg.get("warning_code") if isinstance(reg, dict) else None)
            queue_dir = cfg.database_path.parent / ".workday-references"
            queue_dir.mkdir(parents=True, exist_ok=True)
            (queue_dir / "corrupt-bad-entry.json").write_text("{not-valid-json", encoding="utf-8")

            # Verify filtered _snapshot matches reference unfiltered event projection on rows & tasks.
            rows_filtered, tasks_filtered, _ = ledger._snapshot()
            with patch.object(workday_ledger, "_WORKDAY_EVENT_TYPES", None):
                with store.read_only() as db:
                    all_types = tuple(
                        r[0] for r in db.execute("SELECT DISTINCT event_type FROM events ORDER BY event_type")
                    )
            with patch.object(workday_ledger, "_WORKDAY_EVENT_TYPES", all_types), patch.object(
                workday_ledger, "_WORKDAY_EVENT_MARKS", ",".join("?" for _ in all_types)
            ):
                rows_unfiltered, tasks_unfiltered, _ = ledger._snapshot()
            self.assertEqual(_canonical(rows_unfiltered), _canonical(rows_filtered))
            self.assertEqual(_canonical(tasks_unfiltered), _canonical(tasks_filtered))

            # Rebuild across days and verify non-empty entries, cross-day carry-over, and bad-data resilience.
            r23 = ledger.rebuild("2026-12-23")
            r24 = ledger.rebuild("2026-12-24")
            r25 = ledger.rebuild("2026-12-25")
            self.assertEqual(1, r23["entries"])
            self.assertEqual(0, r23["continuation"])
            self.assertEqual(1, r24["entries"])
            self.assertEqual(1, r24["continuation"])  # carries t_day1_open from 2026-12-23
            self.assertGreaterEqual(r25["entries"], 1)
            self.assertEqual(2, r25["continuation"])  # carries t_day1_open + t_day2_open into 2026-12-25

            cont_md = (Path(r25["directory"]) / "接续清单.md").read_text(encoding="utf-8")
            self.assertIn("最近台账：2026-12-24", cont_md)
            self.assertIn(t_day1_open, cont_md)
            self.assertIn(t_day2_open, cont_md)
            self.assertNotIn(t_day1_done, cont_md)

            catalog_rows = [
                json.loads(line)
                for line in (ledger.catalog / "_索引.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            by_date = {row["date"]: row for row in catalog_rows}
            self.assertEqual(1, by_date["2026-12-23"]["unfinished"])
            self.assertEqual(2, by_date["2026-12-24"]["unfinished"])
            self.assertEqual(3, by_date["2026-12-25"]["unfinished"])


if __name__ == "__main__":
    unittest.main()
