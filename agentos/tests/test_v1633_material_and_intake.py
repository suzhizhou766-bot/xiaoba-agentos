"""Material-gate diagnostics and immutable ordinary intake replays."""
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fixtures_review import _raw_config, _run_cli
from test_pool_dispatch import _config, _seed, _source, _FakePoolResource
from xiaoba_agentos.bridge import dispatch
from xiaoba_agentos.config import AppConfig
from xiaoba_agentos.orchestrator import Orchestrator
from xiaoba_agentos.pool_faults import adapter_fault, cooldown, MATERIAL_FAILURE_LABELS
from xiaoba_agentos.recovery import classify_failure
from xiaoba_agentos.store import EventStore
from xiaoba_review.agent_workspace import WorkspaceError
from xiaoba_review.resource_cli import CliWorklogResource


class MaterialFaultTests(unittest.TestCase):
    def test_only_known_structured_material_failures_have_task_scoped_guidance(self):
        self.assertEqual({"missing_materials", "material_missing", "material_hash_mismatch",
                          "material_symlink", "material_sensitive", "material_limit"},
                         set(MATERIAL_FAILURE_LABELS))
        for code, label in MATERIAL_FAILURE_LABELS.items():
            with self.subTest(code=code):
                failure = adapter_fault(WorkspaceError(code, "TEST private local path; HTTP 429"),
                                        safe_review=True)
                self.assertEqual(code, classify_failure(failure).name)
                self.assertTrue(classify_failure(failure).user_action_required)
                self.assertFalse(failure.transient)
                self.assertIn(label, str(failure))
                self.assertNotIn("private local path", str(failure))
                self.assertNotIn("429", str(failure))
        for error in (ValueError("material_hash_mismatch"), WorkspaceError("material_unrecognized", "test")):
            self.assertEqual("internal_unknown_candidate", adapter_fault(error).pool_failure_code)

    def test_worker_preserves_completed_peer_and_refuses_changed_material_after_explicit_resume(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            config = _config(root, [])
            store = EventStore(config.database_path)
            store.initialize()
            sources = [_source("good", "cli:one", "m1"), _source("staging", "cli:two", "m2")]
            _seed(store, sources)
            material = root / "declared.txt"
            old_data = b"TEST authorized frozen bytes"
            workdir = root / "staging"
            (workdir / "任务记录" / "TEST-record").mkdir(parents=True)
            task = store.submit("TEST ordinary audit", max_attempts=3, snapshot={
                "prompt": "TEST ordinary audit", "experience_policy": {"version": 1, "kind": "audit"},
                "material_files": [{"path": str(material), "sha256": hashlib.sha256(old_data).hexdigest()}],
            })
            invoked_after_staging = []

            class Resource(_FakePoolResource):
                declared_materials = staticmethod(CliWorklogResource.declared_materials)
                material_file_limit = CliWorklogResource.material_file_limit
                material_byte_limit = CliWorklogResource.material_byte_limit
                _readonly_tree = staticmethod(CliWorklogResource._readonly_tree)
                _material_refused = CliWorklogResource._material_refused
                _stage_materials = CliWorklogResource._stage_materials

                def run_task(self, task_id, step_code, instruction, materials, **_kwargs):
                    node = self.source["reviewer_id"]
                    if node == "staging":
                        self.workspace = SimpleNamespace(ensure=lambda: workdir)
                        self._stage_materials("TEST-record", materials)
                    invoked_after_staging.append(node)
                    return super().run_task(task_id, step_code, instruction, materials)

            def resume(frozen):
                # No node has been retested and no health data was forced.
                return store.resume_task(task, frozen["freeze_hash"],
                                         receipt_root=config.runtime_dir / "receipts",
                                         enabled_names=[], health_max_age_seconds=60)

            with patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}), \
                    patch("xiaoba_agentos.adapters._pool_cli_factory", return_value=Resource):
                first = Orchestrator(config, store).run_once()
                self.assertEqual("frozen_paused", first["status"], first)
                self.assertEqual("material_missing", store.get_task(task)["failure_class"], first)
                self.assertEqual(["good"], invoked_after_staging)
                self.assertEqual("idle", Orchestrator(config, store).run_once()["status"])
                self.assertEqual([], store.agent_health(enabled_names=["staging"]))
                self.assertIsNone(store.get_task(task)["result"])
                material.write_bytes(b"TEST changed material, not authorized by the frozen binding")
                self.assertEqual("retry", resume(first)["status"])
                second = Orchestrator(config, store).run_once()
                self.assertEqual("frozen_paused", second["status"], second)
                self.assertEqual("material_hash_mismatch", store.get_task(task)["failure_class"], second)
                self.assertEqual(["good"], invoked_after_staging)
                self.assertEqual([], store.agent_health(enabled_names=["staging"]))
                self.assertIn("重新声明并提交", store.latest_agent_runs(task)["staging"]["error"])
                self.assertNotIn(str(material), store.latest_agent_runs(task)["staging"]["error"])
                self.assertIsNone(store.get_task(task)["result"])
                material.write_bytes(old_data)
                self.assertEqual("retry", resume(second)["status"])
                completed = Orchestrator(config, store).run_once()
                self.assertEqual("completed", completed["status"], completed)
            self.assertCountEqual(invoked_after_staging, ["good", "staging"])
            with store.read_only() as db:
                self.assertIsNone(cooldown(db, "staging"))
            self.assertTrue(store.verify_event_chain()["ok"])


class IntakeReplayTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        raw = _raw_config(self.root)
        skills = Path(__file__).resolve().parent / "fixtures/content/skills"
        raw.update(release={"expected_version": "1.6.33"},
                   skills={"root_dir": str(skills), "index_path": str(skills / "index.json"), "max_selected": 0})
        self.config_path = self.root / "config.json"
        self.config_path.write_text(json.dumps(raw), encoding="utf-8")
        self.cfg = AppConfig.load(self.config_path)
        self.store = EventStore(self.cfg.database_path)
        self.store.initialize()

    def task_fields(self, task):
        row = self.store.get_task(task)
        return row["execution_snapshot_json"], row["execution_snapshot_hash"]

    def test_cli_and_bridge_replay_report_original_advice_in_both_directions(self):
        ok = {"trial_suggestions": [], "trial_suggestion_status": "ok"}
        unavailable = {"trial_suggestions": [], "trial_suggestion_status": "unavailable",
                       "trial_suggestion_error": "TEST index unavailable"}
        context = self.root / "context.txt"
        context.write_text("TEST original evidence", encoding="utf-8")
        cli = ["--config", str(self.config_path), "intake", "TEST request",
               "--explicit-agentos", "--submit", "--context-file", str(context)]
        for name, first, second in (("cli", ok, unavailable), ("bridge", unavailable, ok)):
            with self.subTest(name=name):
                if name == "cli":
                    def invoke():
                        code, result = _run_cli(cli + ["--message-id", name])
                        self.assertEqual(0, code, result)
                        return result
                else:
                    def invoke():
                        response = dispatch({"command": "intake", "prompt": "TEST request",
                                             "submit": True, "explicit_agentos": True,
                                             "message_id": name, "task_context": "TEST original evidence"},
                                            self.store, self.cfg)
                        self.assertTrue(response["ok"], response)
                        return response["result"]
                with patch("xiaoba_agentos.experience_workflow.suggest_trials", return_value=first):
                    accepted = invoke()
                unchanged = self.task_fields(accepted["task_id"])
                with patch("xiaoba_agentos.experience_workflow.suggest_trials", return_value=second):
                    replayed = invoke()
                self.assertEqual(accepted["task_id"], replayed["task_id"])
                self.assertEqual(first["trial_suggestion_status"], replayed["trial_suggestion_status"])
                self.assertEqual(first.get("trial_suggestion_error"), replayed.get("trial_suggestion_error"))
                self.assertEqual(unchanged, self.task_fields(replayed["task_id"]))
        self.assertEqual(2, len(self.store.list_tasks()))
        context.write_text("TEST different evidence", encoding="utf-8")
        with patch("xiaoba_agentos.experience_workflow.suggest_trials", return_value=unavailable):
            code, conflict = _run_cli(cli + ["--message-id", "cli"])
        self.assertEqual(1, code, conflict)
        self.assertEqual("blocked", conflict["status"])
        self.assertIn("different content", conflict["error"])
        self.assertEqual(2, len(self.store.list_tasks()))

    def test_material_change_and_non_intake_controlled_purposes_still_conflict(self):
        user_snapshot = {"prompt": "TEST material", "task_purpose": "user_task",
                         "experience_policy": {"kind": "method"},
                         "material_files": [{"path": "/TEST only", "sha256": "a"*64}],
                         "trial_suggestion_status": "ok"}
        task = self.store.submit("TEST material", 3, snapshot=user_snapshot, idempotency_key="intake:test")
        with self.assertRaisesRegex(ValueError, "different content"):
            self.store.submit("TEST material", 3, snapshot={
                **user_snapshot, "material_files": [{"path": "/TEST only", "sha256": "b"*64}],
                "trial_suggestion_status": "unavailable"}, idempotency_key="intake:test")
        self.assertEqual(user_snapshot, json.loads(self.task_fields(task)[0]))
        for index, guard in enumerate(({"task_purpose": "release_acceptance"},
                                        {"workflow": {"phase": "review"}},
                                        {"review_context": {"release_acceptance": True}},
                                        {"runtime_manifest_sha256": "original"})):
            with self.subTest(guard=guard):
                guarded = {**user_snapshot, **guard}
                key = f"intake:controlled-{index}"
                self.store.submit("TEST material", 3, snapshot=guarded, idempotency_key=key)
                revised = {**guarded, "trial_suggestion_status": "unavailable"}
                if "runtime_manifest_sha256" in revised:
                    revised["runtime_manifest_sha256"] = "different"
                with self.assertRaisesRegex(ValueError, "different content"):
                    self.store.submit("TEST material", 3, snapshot=revised, idempotency_key=key)

    def test_blocked_intake_still_reports_route_advice_without_submitting(self):
        offline = {"trial_suggestions": [], "trial_suggestion_status": "unavailable",
                   "trial_suggestion_error": "TEST stale advice index"}
        with patch("xiaoba_agentos.cli.execution_blockers", return_value=["TEST blocked"]), \
             patch("xiaoba_agentos.experience_workflow.suggest_trials", return_value=offline):
            code, result = _run_cli(["--config", str(self.config_path), "intake", "TEST request",
                                     "--explicit-agentos", "--submit", "--message-id", "TEST blocked"])
        self.assertEqual(1, code, result)
        self.assertEqual("blocked_local_health", result["status"])
        self.assertEqual(offline["trial_suggestion_status"], result["trial_suggestion_status"])
        self.assertEqual(offline["trial_suggestion_error"], result["trial_suggestion_error"])
        self.assertEqual([], self.store.list_tasks())
