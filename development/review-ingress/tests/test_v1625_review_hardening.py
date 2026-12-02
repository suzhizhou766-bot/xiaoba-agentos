"""v1.6.25 review-ingress hardening regressions: O3, O10, and R4 crash/generation matrix."""
from __future__ import annotations

import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from xiaoba_agentos.store import EventStore
from xiaoba_review.agent_pool import AgentPool
from xiaoba_review.backends import BackendRegistry
from xiaoba_review.monitor import OpenReviewModule
from xiaoba_review.store import Conflict, DecisionInbox, ReviewStore, canonical, digest


class _StubAdapter:
    def __init__(self, reviewer_id: str, kind: str, source_ref: str, *, score: int = 8, verdict: str = "PASS"):
        self.reviewer_id = reviewer_id
        self.kind = kind
        self.source_ref = source_ref
        self.score = score
        self.verdict = verdict
        self.calls = 0
        self.on_run = None

    def run(self, card):
        self.calls += 1
        if self.on_run is not None:
            self.on_run(card)
        return {
            "verdict": self.verdict,
            "findings": f"独立审查结论（{self.reviewer_id}）：满足要求。",
            "evidence_refs": [card["evidence_refs"][0]["ref"]],
            "review_type": card.get("review_type") or "new_experience",
            "score": self.score,
            "applicability": "适用于隔离测试夹具场景",
            "duplicate_of": None,
        }


class V1625ReviewHardeningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.native = EventStore(self.root / "agentos.sqlite3")
        self.native.initialize()
        self.outbox = self.root / "memory-outbox"
        self.outbox.mkdir(parents=True, exist_ok=True)
        self.store = ReviewStore(self.native, self.outbox)
        self.backends = BackendRegistry(self.store)
        self.pool = AgentPool(self.store, self.backends)
        self.inbox = DecisionInbox(True)

    def _seed_candidate(self, *, approved: bool = True, prompt: str = "R4 测试候选"):
        task_id = self.native.submit(prompt, 1)
        staged = self.outbox / f"{task_id}.md"
        staged.write_text("# 经验正文\n\n测试材料。", encoding="utf-8")
        sha = hashlib.sha256(staged.read_bytes()).hexdigest()
        self.native.complete_with_memory_candidate(task_id, "完成结果", str(staged), sha, [], expected_attempt=0)
        if approved:
            self.native.review_memory(task_id, "delivery", "approve", "初审通过", sha)
        return task_id, staged, sha

    def _register_pair(self):
        for rid, kind, ref in (("rev-a", "dsh", "stub://a"), ("rev-b", "peer", "stub://b")):
            self.store.register_source({
                "reviewer_id": rid, "kind": kind, "source_ref": ref,
                "provenance": "TEST independent",
            })
            self.backends.register(rid, _StubAdapter(rid, kind, ref))

    # ---- O3: Transactional node remove + tmux wait cancellation ----

    def test_o3_stale_revision_missing_and_duplicate_remove_never_cancel_tmux_wait(self):
        workdir = self.root / "tmux-work"
        workdir.mkdir()
        self.pool.add({
            "node_id": "tmux-1", "name": "TMUX协作", "agent": "Claude",
            "kind": "collaborator", "interface": "tmux",
            "entry": "/bin/sh", "model": "claude-sonnet",
            "tmux_session": "xiaoba_test", "working_directory": str(workdir.resolve()),
        })
        self.pool.change("tmux-1", 1, "toggle", enabled=True)
        # Seed a live waiting_user_agent tmux job
        job = {
            "job_id": "job-o3-1", "node_id": "tmux-1", "session": "xiaoba_test",
            "input_digest": "d" * 64, "record": {}, "ticket": {"card": "/tmp/c", "log": "/tmp/l"},
            "status": "waiting_user_agent", "created_at": time.time(),
        }
        with self.store.transaction() as db:
            self.pool.tmux._save(db, job)

        # 1) Stale revision (expected=1, actual=2) MUST be rejected with ZERO tmux cancel side effect!
        with self.assertRaises(Conflict):
            self.pool.change("tmux-1", 1, "remove")
        with self.native.read_only() as db:
            self.assertEqual("waiting_user_agent", self.pool.tmux.jobs(db)["job-o3-1"]["status"])

        # 2) Missing node MUST fail with ZERO tmux cancel side effect
        with self.assertRaises(ValueError):
            self.pool.change("missing-node", 1, "remove")
        with self.native.read_only() as db:
            self.assertEqual("waiting_user_agent", self.pool.tmux.jobs(db)["job-o3-1"]["status"])

        # 3) Valid revision (2 -> 3) atomically removes node AND cancels the waiting tmux job in same tx
        removed = self.pool.change("tmux-1", 2, "remove")
        self.assertTrue(removed["node"]["removed"])
        with self.native.read_only() as db:
            self.assertEqual("cancelled", self.pool.tmux.jobs(db)["job-o3-1"]["status"])
            ev = db.execute("SELECT payload_json FROM events WHERE event_type='agent_pool.remove' ORDER BY sequence DESC LIMIT 1").fetchone()
            self.assertEqual(["job-o3-1"], json.loads(ev[0])["cancelled_tmux_jobs"])
            ev_count = db.execute("SELECT count(*) FROM events").fetchone()[0]

        # 4) Exact retry (expected=2) & duplicate remove (expected=3) are idempotent no-ops (0 new events)
        self.pool.change("tmux-1", 2, "remove")
        self.pool.change("tmux-1", 3, "remove")
        with self.native.read_only() as db:
            self.assertEqual(ev_count, db.execute("SELECT count(*) FROM events").fetchone()[0])

    # ---- O10: HTTP value queue exposes queue_status, sanitized queue_error, and allowed_actions ----

    def test_o10_http_value_queue_diagnostics_and_blocked_event_refusal(self):
        created_ok = self.native.create_authored_candidate(
            "正常待评分规则", "# 规则\n\n正文 A。", self.outbox, author="host",
        )
        created_conflict = self.native.create_authored_candidate(
            "冲突待评分规则", "# 规则\n\n正文 B。", self.outbox, author="host",
        )
        # Inject a conflicting deferral for the same (task_id, candidate_sha256) with different reason
        with self.native.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self.native._append_event_tx(conn, created_conflict["task_id"], "memory.value_unscored", {
                "version": 1,
                "staged_path": str(self.outbox / (created_conflict["task_id"] + ".md")),
                "candidate_sha256": created_conflict["evidence_sha256"],
                "source_task_ids": [],
                "reason": "conflicting_reason_trigger",
            })

        module = object.__new__(OpenReviewModule)
        module.store = self.store
        module.backends = self.backends
        module.pool = self.pool
        module.inbox = self.inbox

        code, body = module.value_review_queue(SimpleNamespace())
        self.assertEqual(200, code)
        self.assertTrue(body["ok"])
        by_id = {row["task_id"]: row for row in body["items"] if row["task_id"]}
        normal_row = by_id[created_ok["task_id"]]
        self.assertEqual("awaiting_value_review", normal_row["queue_status"])
        self.assertIsNone(normal_row["queue_error"])
        self.assertEqual(["dispatch"], normal_row["allowed_actions"])

        conflict_row = by_id[created_conflict["task_id"]]
        self.assertEqual("blocked_event", conflict_row["queue_status"])
        self.assertIn("冲突", conflict_row["queue_error"])
        self.assertEqual([], conflict_row["allowed_actions"])

        # Attempting HTTP value_review_dispatch on blocked_event refuses cleanly without writing started!
        req = SimpleNamespace(json=lambda: {
            "candidate_id": created_conflict["task_id"],
            "candidate_sha256": created_conflict["evidence_sha256"],
        })
        with self.native.read_only() as db:
            events_before = db.execute("SELECT count(*) FROM events").fetchone()[0]
        dcode, dbody = module.value_review_dispatch(req)
        self.assertEqual(200, dcode)
        self.assertEqual("blocked_event", dbody["result"]["route"])
        self.assertIsNone(dbody["result"]["request_id"])
        with self.native.read_only() as db:
            events_after = db.execute("SELECT count(*) FROM events").fetchone()[0]
        self.assertEqual(events_before, events_after)

    # ---- R4: Assignment generation, card_digest, atomic receipt commit, and 4-breakpoint crash matrix ----

    def test_r4_crash_after_claim_reclaimed_and_stale_generation_rejected(self):
        task_id, staged, sha = self._seed_candidate(approved=False)
        self._register_pair()
        req = self.store.create(
            task_id, "rev-a", "rev-b", "R4 崩溃接管测试",
            [{"ref": str(staged), "sha256": sha}],
            dsh_channel="backend_adapter", peer_channel="backend_adapter",
            review_type="new_experience",
        )
        asg_a = next(a for a in req["assignments"] if a["role"] == "dsh")
        # Simulate process crash right after claiming generation 1 (dead PID 997311)
        dead_token = "dead-gen1-token"
        with self.store.transaction() as db:
            db.execute("UPDATE ri_assignments SET running=? WHERE id=?", (dead_token, asg_a["id"]))
            self.store.event(db, req["id"], "backend_started", {
                "assignment_id": asg_a["id"], "attempt": dead_token, "generation": 1,
                "card_digest": asg_a["card"]["card_digest"], "pid": 997311, "started_at": time.time() - 5,
            })

        # Next execute reconciles dead PID, claims generation 2, and commits cleanly!
        res = self.backends.execute(asg_a["id"])
        self.assertEqual("valid", res["status"])
        with self.native.read_only() as db:
            orphans = db.execute("SELECT payload_json FROM events WHERE event_type='open_review.backend_orphaned'").fetchall()
            self.assertEqual(1, len(orphans))
            self.assertEqual("released_for_reclaim", json.loads(orphans[0][0])["resolution"])
            starts = [json.loads(r[0]) for r in db.execute("SELECT payload_json FROM events WHERE event_type='open_review.backend_started' ORDER BY sequence")]
            self.assertEqual([1, 2], [s["generation"] for s in starts])

        # Stale generation 1 waking up late MUST be rejected at commit & attest!
        stale_payload = {
            **{k: asg_a["card"][k] for k in (
                "review_request_id", "assignment_id", "reviewer_role", "plan_revision",
                "reviewer_id", "source_ref", "candidate_sha256", "input_digest", "card_digest",
            )},
            "receipt_id": dead_token, "verdict": "PASS", "findings": "迟到旧世代回执",
            "evidence_refs": [str(staged)], "review_type": "new_experience",
            "score": 8, "applicability": "test", "started_at": time.time() - 4, "finished_at": time.time(),
        }
        with self.assertRaises(Conflict):
            self.store.commit_backend_receipt(
                asg_a["id"], stale_payload, dead_token, 1, asg_a["card"]["card_digest"], "stale",
            )
        rec = self.store.receive(stale_payload)
        with self.assertRaises(Conflict):
            self.store.attest(dead_token, rec["digest"], "stale attest", backend_attempt=dead_token)

    def test_r4_crash_after_receive_before_attest_reconciles_without_rerunning_adapter(self):
        task_id, staged, sha = self._seed_candidate(approved=False)
        self._register_pair()
        req = self.store.create(
            task_id, "rev-a", "rev-b", "R4 收票后认定前中断测试",
            [{"ref": str(staged), "sha256": sha}],
            dsh_channel="backend_adapter", peer_channel="backend_adapter",
            review_type="new_experience",
        )
        asg_a = next(a for a in req["assignments"] if a["role"] == "dsh")
        asg_b = next(a for a in req["assignments"] if a["role"] == "peer")
        # Complete rev-b normally first
        self.assertEqual("valid", self.backends.execute(asg_b["id"])["status"])
        # Simulate rev-a crashed AFTER receive() wrote identity_pending, BEFORE attest()!
        crashed_token = "crashed-after-receive"
        payload_a = {
            **{k: asg_a["card"][k] for k in (
                "review_request_id", "assignment_id", "reviewer_role", "plan_revision",
                "reviewer_id", "source_ref", "candidate_sha256", "input_digest", "card_digest",
            )},
            "receipt_id": crashed_token, "verdict": "PASS", "findings": "收票后进程中断的有效结论",
            "evidence_refs": [str(staged)], "review_type": "new_experience",
            "score": 8, "applicability": "test", "started_at": time.time() - 3, "finished_at": time.time(),
        }
        with self.store.transaction() as db:
            db.execute("UPDATE ri_assignments SET running=? WHERE id=?", (crashed_token, asg_a["id"]))
            self.store.event(db, req["id"], "backend_started", {
                "assignment_id": asg_a["id"], "attempt": crashed_token, "generation": 1,
                "card_digest": asg_a["card"]["card_digest"], "pid": 997311, "started_at": time.time() - 3,
            })
        received = self.store.receive(payload_a)
        self.assertEqual("identity_pending", received["status"])

        # Reconcile request: attests pending receipt + delivers outbox WITHOUT calling rev-a adapter again!
        adapter_a = self.backends.adapters["rev-a"]
        self.assertEqual(0, adapter_a.calls)
        actions = self.store.reconcile_request(req["id"], inbox=self.inbox)
        self.assertEqual("attested_pending", actions[asg_a["id"]]["action"])
        self.assertEqual(0, adapter_a.calls)
        after = self.store.get(req["id"])
        self.assertEqual("submitted", after["state"])
        self.assertIsNone(next(a for a in after["assignments"] if a["id"] == asg_a["id"])["running"])

    def test_r4_crash_after_outbox_pending_before_ack_replays_delivery_only(self):
        task_id, staged, sha = self._seed_candidate(approved=False)
        self._register_pair()
        req = self.store.create(
            task_id, "rev-a", "rev-b", "R4 应答前中断重放测试",
            [{"ref": str(staged), "sha256": sha}],
            dsh_channel="backend_adapter", peer_channel="backend_adapter",
            review_type="new_experience",
        )
        for asg in req["assignments"]:
            self.assertEqual("valid", self.backends.execute(asg["id"])["status"])
        # Simulate inbox failure before ACK -> packet stays pending in ri_outbox
        self.store.deliver(DecisionInbox(False))
        mid = self.store.get(req["id"])
        self.assertEqual("pending_center", mid["state"])
        calls_before = (self.backends.adapters["rev-a"].calls, self.backends.adapters["rev-b"].calls)
        # Reconcile with online inbox -> replays delivery to submitted with ZERO adapter re-runs!
        self.store.reconcile_request(req["id"], inbox=self.inbox)
        after = self.store.get(req["id"])
        self.assertEqual("submitted", after["state"])
        self.assertEqual(calls_before, (self.backends.adapters["rev-a"].calls, self.backends.adapters["rev-b"].calls))


if __name__ == "__main__":
    unittest.main()
