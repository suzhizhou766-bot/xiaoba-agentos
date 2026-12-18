"""v1.6.32 M05: check historical archive residue without acting or weakening gates."""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fixtures_review import _config
from xiaoba_agentos.health import doctor
from xiaoba_agentos.memory import MemoryBridge
from xiaoba_agentos.review_flow import execute_review
from xiaoba_agentos.store import EventStore


class RejectedArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.config = _config(self.root)
        self.vault = self.root / "vault"
        self.notes = self.vault / "AgentOS"
        self.notes.mkdir(parents=True)
        self.catalog = self.vault / "70_复利规则" / "经验索引.md"
        self.catalog.parent.mkdir()
        self.catalog.write_text("# 测试经验索引\n", encoding="utf-8")
        self.config.raw["memory"].update({
            "knowlp_python": sys.executable,
            "knowlp_module": sys.executable,
            "knowlp_graph_dir": str(self.root / "runtime" / "graph"),
        })
        self.config.raw["integrations"]["node_command"] = sys.executable
        index = self.root / "empty-index.json"
        index.write_text(json.dumps({"schema_version": 1, "entries": []}), encoding="utf-8")
        self.config.raw["skills"] = {"root_dir": str(self.root / "skills"), "index_path": str(index)}
        self.config.raw["knowledge"] = {"allowed_roots": [str(self.vault)], "index_path": str(index)}
        self.store = EventStore(self.config.database_path)
        self.store.initialize()
        deps = patch("xiaoba_agentos.health.config_consistency", return_value={"ok": True, "warnings": []})
        deps.start()
        self.addCleanup(deps.stop)
        binding = patch("xiaoba_agentos.health.release_binding_status", return_value={"ok": True})
        binding.start()
        self.addCleanup(binding.stop)

    def seed(self, state, *, note_name=None, note_status="revalidation_required"):
        task_id = self.store.submit("测试经验", 1)
        staged = self.root / f"{task_id}.md"
        stage_bytes = b"fixture"
        staged.write_bytes(stage_bytes)
        evidence = hashlib.sha256(stage_bytes).hexdigest()
        note = self.notes / note_name if note_name is not None else None
        if note is not None:
            note.write_text(
                f'---\nstatus: "{note_status}"\nsource_task_id: "{task_id}"\n---\n\n测试正文\n',
                encoding="utf-8",
            )
        with self.store.connect() as db:
            db.execute(
                """INSERT INTO memory_candidates(task_id,status,staged_path,published_path,
                              evidence_sha256,created_at,updated_at,published_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (task_id, state, str(staged), str(note) if note else None, evidence, 1, 1, 1 if note else None),
            )
            if state == "revalidation_required":
                db.execute(
                    """INSERT INTO memory_reviews(id,task_id,stage,decision,note,candidate_sha256,created_at)
                       VALUES(?,?,'delivery','approve','',?,1)""",
                    (task_id, task_id, evidence),
                )
        return task_id, note

    def test_final_reject_observed_through_doctor_without_edit_or_block(self):
        rejected, note = self.seed("final_rejected", note_name="已改名的旧经验.md")
        self.seed("final_rejected")  # A never-published rejection is not an anomaly.
        original_note, original_catalog = note.read_bytes(), self.catalog.read_bytes()
        checks = doctor(self.config, self.store)
        self.assertTrue(checks["ok"], checks)
        self.assertTrue(checks["ready_for_external_tasks"], checks)
        self.assertTrue(checks["memory_lifecycle"]["ok"], checks)
        audit = checks["rejected_memory_archive"]
        self.assertFalse(audit["ok"], audit)
        self.assertEqual(2, audit["checked"], audit)
        self.assertEqual([f"{rejected}:final_rejected_note_still_active"], audit["problems"])
        self.assertTrue(any("rejected_memory_archive" in warning for warning in checks["warnings"]))
        self.assertFalse(MemoryBridge(self.config, self.store)._database_active(
            {"source_task_id": rejected, "path": str(note.relative_to(self.vault))}
        ))
        self.assertEqual(original_note, note.read_bytes())
        self.assertEqual(original_catalog, self.catalog.read_bytes())
        self.assertEqual("final_rejected", self.store.get_memory_candidate(rejected)["status"])

    def test_preexisting_published_gate_still_fails(self):
        self.seed("published", note_name="发布状态损坏.md")
        checks = doctor(self.config, self.store)
        self.assertFalse(checks["memory_lifecycle"]["ok"], checks)
        self.assertFalse(checks["ok"], checks)
        self.assertFalse(checks["ready_for_external_tasks"], checks)

    def test_archive_failure_receipt_only_recommends_read_only_diagnosis(self):
        task_id, note = self.seed("revalidation_required", note_name="待归档.md")
        with patch("xiaoba_agentos.review_flow.MemoryBridge.retire_candidate", side_effect=OSError("fixture")):
            rc, receipt = execute_review(self.config, self.store, task_id, "final", "reject", "不采用")
        self.assertEqual(1, rc, receipt)
        self.assertEqual("rejected_note_archive", receipt["operation"], receipt)
        self.assertEqual(f"xiaoba memory-rejected-archive {task_id} --plan", receipt["recovery_command"], receipt)
        self.assertTrue(receipt["manual_action_required"], receipt)
        self.assertIn("不能自动移动", receipt["recovery_hint"])
        self.assertTrue(note.is_file())
        self.assertEqual("final_rejected", self.store.get_memory_candidate(task_id)["status"])


if __name__ == "__main__":
    unittest.main()
