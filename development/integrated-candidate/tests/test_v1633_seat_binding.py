"""S01: queue contracts, independent seat context, and stale-boundary regressions."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fixtures_review import _run_cli
from test_pool_dispatch import _FakePoolResource, _config, _seed, _source
from xiaoba_agentos.config import AppConfig
from xiaoba_agentos.memory import MemoryBridge
from xiaoba_agentos.orchestrator import Orchestrator
from xiaoba_agentos.pool_dispatch import load_nodes, review_report, worker_roster, select_resume_reviewers
from xiaoba_agentos.store import EventStore
from xiaoba_agentos.store_common import _canonical
from xiaoba_agentos.task_context import freeze_context


class SeatBindingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        config = _config(self.root, [])
        raw = json.loads(config.path.read_text(encoding="utf-8"))
        raw["memory"]["knowlp_vault"] = str(self.root / "vault")
        config.path.write_text(json.dumps(raw), encoding="utf-8")
        self.config = AppConfig.load(config.path)
        self.store = EventStore(self.config.database_path)
        self.store.initialize()
        self.vault = Path(self.config.memory["obsidian_vault"]).resolve()
        self.vault.mkdir(parents=True, exist_ok=True)
        self.sources = (_source("actual-a", "cli:A", "m-a"), _source("actual-b", "cli:B", "m-b"))
        self.enterContext(patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}))

    def task(self, *, method=True, hits=None):
        prompt = "TEST seat binding"
        return self.store.submit(prompt, 3, snapshot={
            "prompt": prompt, "task_context": freeze_context("TEST authorized user evidence"),
            "experience_policy": {"version": 1, "kind": "method" if method else "audit", "problem_key": ""},
            # These older fields use names that are not in the real pool.
            "agent_memory_contexts": {"legacy-nickname": "TEST old context mapping"},
            "knowlp_context": "TEST legacy global context fallback", "memory_hits": hits or [],
            "skill_context": "",
        })

    def hits(self):
        bridge = MemoryBridge(self.config, self.store)
        hits = []
        for name, text in (("first.md", "TEST PRIMARY HISTORIC NOTE"), ("second.md", "TEST CONTRAST HISTORIC NOTE")):
            (self.vault / name).write_text("---\nstatus: active\n---\n" + text + "\n", encoding="utf-8")
            verified = bridge._verified_source({"path": name})
            self.assertIsNotNone(verified)
            hits.append({**verified, "title": name})
        return hits

    def started(self, task):
        with self.store.read_only() as db:
            return [json.loads(v[0]) for v in db.execute(
                "SELECT payload_json FROM events WHERE task_id=? AND event_type='agent.started'", (task,))]

    def test_real_pool_ids_derive_different_contexts_from_original_frozen_sources(self):
        _seed(self.store, self.sources)
        hits = self.hits()
        task = self.task(hits=hits)
        before = self.store.get_task(task)
        received = {}

        class Resource(_FakePoolResource):
            def run_task(self, task, step, prompt, materials, **kwargs):
                received[self.source["reviewer_id"]] = materials["context"]
                return super().run_task(task, step, prompt, materials, **kwargs)

        with patch("xiaoba_agentos.adapters._pool_cli_factory", return_value=Resource):
            outcome = Orchestrator(self.config, self.store).run_once()
        self.assertEqual("completed", outcome["status"], outcome)
        self.assertEqual({"actual-a", "actual-b"}, set(received))
        self.assertIn("TEST PRIMARY HISTORIC NOTE", received["actual-a"])
        self.assertNotIn("TEST CONTRAST HISTORIC NOTE", received["actual-a"])
        self.assertIn("TEST PRIMARY HISTORIC NOTE", received["actual-b"])
        self.assertIn("TEST CONTRAST HISTORIC NOTE", received["actual-b"])
        for context in received.values():
            self.assertIn("TEST authorized user evidence", context)
            self.assertNotIn("TEST legacy global context fallback", context)
            self.assertNotIn("TEST old context mapping", context)
        for event in self.started(task):
            binding = dict(event["execution"]["seat_binding"])
            expected = binding.pop("sha256")
            self.assertEqual(expected, hashlib.sha256(_canonical(binding).encode()).hexdigest())
            self.assertEqual(before["execution_snapshot_hash"], binding["snapshot_sha256"])
            self.assertEqual(task, binding["task_id"])
            self.assertEqual(event["agent"], binding["node_id"])
            self.assertEqual(1, binding["attempt"])
            self.assertEqual(hashlib.sha256(received[event["agent"]].encode()).hexdigest(), binding["context_sha256"])
            self.assertNotIn("HISTORIC NOTE", json.dumps(event, ensure_ascii=False))
            self.assertEqual(1 if event["agent"] == "actual-a" else 2, len(binding["memory_sources"]))
        self.assertEqual(before["execution_snapshot_json"], self.store.get_task(task)["execution_snapshot_json"])
        self.assertTrue(self.store.verify_event_chain()["ok"])

    def test_revoked_or_changed_frozen_note_stops_new_dispatch_without_mutating_snapshot(self):
        _seed(self.store, self.sources)
        for replacement in ("---\nstatus: retired\n---\nTEST prior text\n",
                            "---\nstatus: active\n---\nTEST edited text\n"):
            with self.subTest(replacement=replacement):
                task = self.task(hits=self.hits())
                before = self.store.get_task(task)
                (self.vault / "second.md").write_text(replacement, encoding="utf-8")
                with patch("xiaoba_agentos.adapters._pool_cli_factory") as adapter:
                    result = Orchestrator(self.config, self.store).run_once()
                adapter.assert_not_called()
                self.assertEqual("stale_frozen_context", result["reason_code"], result)
                self.assertTrue(result["rebuild_required"])
                self.assertEqual([], self.started(task))
                self.assertIsNone(self.store.get_task(task)["result"])
                self.assertIsNone(self.store.get_memory_candidate(task))
                self.assertEqual(before["execution_snapshot_json"], self.store.get_task(task)["execution_snapshot_json"])

    def test_formal_database_withdrawal_blocks_even_if_old_note_is_still_active(self):
        source = self.store.submit("TEST historical note", 3)
        self.store.complete_manually(source, "TEST old work")
        path = self.vault / "formal.md"
        path.write_text(f"---\nstatus: active\nsource_task_id: {source}\n---\nTEST formal evidence\n")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        with self.store.connect() as db:
            db.execute("INSERT INTO memory_candidates(task_id,status,staged_path,published_path,"
                       "evidence_sha256,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                       (source, "published", str(path), str(path), digest, 1, 1))
        bridge = MemoryBridge(self.config, self.store)
        hits = [{**bridge._verified_source({"path": path.name}), "title": path.name}]
        bridge.verify_frozen_hits(hits)
        with self.store.connect() as db:
            db.execute("UPDATE memory_candidates SET status='revalidation_required' WHERE task_id=?", (source,))
        self.assertEqual(digest, hashlib.sha256(path.read_bytes()).hexdigest())
        with self.assertRaisesRegex(ValueError, "撤回"):
            bridge.verify_frozen_hits(hits)

    def test_recovery_does_not_count_two_names_for_the_same_executable_as_two_votes(self):
        entry = self.root / "fixture-executable"
        entry.write_text("TEST file is never executed", encoding="utf-8")
        entry.chmod(0o700)
        alias = self.root / "fixture-alias"
        alias.symlink_to(entry)
        family = {"kind": "review", "role": "review", "interface": "cli", "ready_review": True, "model": "test"}
        node_a = {**family, "node_id": "A", "entry": str(entry), "entry_program": "fixture:A",
                  "independence": ("fixture:A", "test")}
        node_b = {**family, "node_id": "B", "entry": str(alias), "entry_program": "fixture:B",
                  "independence": ("fixture:B", "test")}
        task = self.store.submit("TEST synthetic old receipt", 3)
        run = self.store.start_agent_run(task, "A")
        self.store.finish_agent_run(run, "completed", "TEST good conclusion", None, 0)
        self.store.freeze_task(task, failure_class="test", failures=[{"agent": "B", "error": "fixture"}])
        frozen = dict(self.store.get_task(task), resume_generation=1)
        result = select_resume_reviewers(self.store, frozen, [node_a, node_b])
        self.assertEqual("blocked", result["route"], result)
        self.assertEqual(["A"], [node["node_id"] for node in result["reviewers"]])

    def test_changed_selected_node_is_refused_under_run_start_fence(self):
        _seed(self.store, self.sources)
        task = self.task(method=False)
        launched = []
        real = EventStore.start_agent_run

        class Resource(_FakePoolResource):
            def run_task(self, task, step, prompt, materials, **kwargs):
                launched.append((self.source["reviewer_id"], kwargs.get("attempt", 0)))
                self_outer.assertIn("TEST authorized user evidence", materials["context"])
                self_outer.assertNotIn("TEST legacy global", materials["context"])
                return super().run_task(task, step, prompt, materials)

        def changed_after_selection(store, task_id, name, metadata=None, *, expected_attempt=None):
            if name == "actual-b":
                source = _source("actual-b", "cli:B", "new-model", tested=False)
                _seed(store, [source])
            return real(store, task_id, name, metadata, expected_attempt=expected_attempt)

        self_outer = self
        with patch.object(EventStore, "start_agent_run", new=changed_after_selection), \
                patch("xiaoba_agentos.adapters._pool_cli_factory", return_value=Resource):
            outcome = Orchestrator(self.config, self.store).run_once()
            self.assertEqual("idle", Orchestrator(self.config, self.store).run_once()["status"])
        self.assertEqual([("actual-a", 0)], launched)
        self.assertEqual("frozen_paused", outcome["status"], outcome)
        self.assertEqual("worker_seat_stale", self.store.get_task(task)["failure_class"])
        self.assertEqual(["actual-a"], [event["agent"] for event in self.started(task)])
        self.assertEqual([], self.store.agent_health(enabled_names=["actual-b"]))
        code, resume = _run_cli(["--config", str(self.config.path), "task-resume", task,
                                "--freeze-hash", outcome["freeze_hash"]])
        self.assertEqual(0, code, resume)
        self.assertEqual("retry", resume["status"], resume)
        with patch("xiaoba_agentos.adapters._pool_cli_factory", return_value=Resource):
            worker = Orchestrator(self.config, self.store)
            for _ in range(2):
                waiting = worker.run_once()
                self.assertIn(waiting["status"], ("ask_user", "blocked_review_nodes"), waiting)
            self.assertEqual([("actual-a", 0)], launched)
            self.assertEqual(1, self.store.get_task(task)["attempts"])
            _seed(self.store, [_source("actual-b", "cli:B", "new-model")])
            finished = worker.run_once()
        self.assertEqual("completed", finished["status"], finished)
        self.assertEqual([("actual-a", 0), ("actual-b", 1)], launched)
        bound = self.started(task)[-1]["execution"]["seat_binding"]
        self.assertEqual("actual-b", bound["node_id"])
        self.assertEqual(2, bound["attempt"])
        self.assertTrue(self.store.verify_event_chain()["ok"])

    def test_resource_review_and_attended_nodes_are_not_worker_seats(self):
        generic = self.root / "custom-stdio"
        generic.write_text("TEST fixture, never executed", encoding="utf-8")
        generic.chmod(0o700)
        resource = _source("resource-only", str(generic), "mock", kind="both")
        attended = _source("attended", "lease-fixture", "mock", kind="collaborate")
        attended["node"]["interface"] = "tmux"
        _seed(self.store, [resource, attended, *self.sources])

        def ready(db, source, factory):
            adapter = factory(source)
            self.assertTrue(callable(getattr(adapter, "run", None)))
            return {"ready": True, "reason": "tested"}

        with patch("xiaoba_review.node_runtime.readiness", new=ready):
            nodes = load_nodes(self.store)
            by_id = {node["node_id"]: node for node in nodes}
            self.assertTrue(by_id["resource-only"]["ready_review"])
            self.assertTrue(by_id["attended"]["ready_collab"])
            self.assertFalse(by_id["resource-only"]["worker_capable"])
            self.assertFalse(by_id["attended"]["worker_capable"])
            self.assertEqual(["attended", "resource-only"], review_report(nodes)["not_worker_nodes"])
            selected = worker_roster(self.config, self.store)
            self.assertCountEqual(["actual-a", "actual-b"], [agent.name for agent in selected["agents"]])
            work = {"execution_snapshot_json": json.dumps({"workflow": {"phase": "work"}})}
            self.assertEqual("blocked", worker_roster(self.config, self.store, task=work)["mode"])
