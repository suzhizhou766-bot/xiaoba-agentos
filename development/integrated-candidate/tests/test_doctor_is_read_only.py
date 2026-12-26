"""Read-only contract tests for `xiaoba doctor` / `health.doctor()` (Cut 3)."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from xiaoba_agentos.config import AppConfig
from xiaoba_agentos.health import doctor
from xiaoba_agentos.store import EventStore

EXPECTED_DOCTOR_KEYS = frozenset({
    "cli_execution_policy",
    "config_consistency",
    "credentials",
    "database_schema",
    "enabled_agents",
    "event_chain",
    "intake_routing",
    "interpreter",
    "knowledge_catalog",
    "local_cli_routes",
    "memory_lifecycle",
    "memory_probe",
    "memory_publish_enabled",
    "memory_review",
    "minimum_successful_agents",
    "model_path",
    "model_paths",
    "ok",
    "paths",
    "primary_agents",
    "ready_for_external_tasks",
    "recovery",
    "rejected_memory_archive",
    "release_binding",
    "release_read_only",
    "retained_manual_review",
    "retained_objects",
    "reuse_scores",
    "review_node_error_tails",
    "review_nodes",
    "skill_registry",
    "standby_cli_routes",
    "task_scores",
    "warnings",
    "workday",
})


def _snapshot_tree(root: Path) -> dict[str, dict]:
    snap: dict[str, dict] = {}
    for dirpath, _dirnames, filenames in os.walk(root, followlinks=False):
        cur = Path(dirpath)
        snap[f"DIR:{cur.relative_to(root).as_posix()}"] = {"type": "dir"}
        for name in sorted(filenames):
            p = cur / name
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                snap[f"LINK:{rel}"] = {"type": "symlink", "target": os.readlink(p)}
            else:
                data = p.read_bytes()
                snap[f"FILE:{rel}"] = {
                    "type": "file",
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
    return snap


def _build_temp_home(root: Path, *, init_db: bool, delete_journal_mode: bool = False) -> tuple[Path, Path]:
    home = root / "home"
    proj = home / "proj"
    vault = home / "vault"
    runtime = proj / ".runtime"
    (vault / "70_复利规则").mkdir(parents=True, exist_ok=True)
    (vault / "70_复利规则" / "经验索引.md").write_text("# 经验索引\n", encoding="utf-8")
    (proj / "skills").mkdir(parents=True, exist_ok=True)
    (proj / "skills" / "index.json").write_text(
        json.dumps({"schema_version": 1, "entries": []}, ensure_ascii=False), encoding="utf-8"
    )
    (proj / "knowledge").mkdir(parents=True, exist_ok=True)
    (proj / "knowledge" / "index.json").write_text(
        json.dumps({"schema_version": 1, "entries": []}, ensure_ascii=False), encoding="utf-8"
    )
    fake_knowlp = proj / "fake_knowlp.py"
    fake_knowlp.write_text(
        "def knowlp_search(query, limit=6, engines=None):\n"
        "    return {'query': query, 'total': 0, 'engines_used': ['knowlp'], 'hits': []}\n",
        encoding="utf-8",
    )
    node_cmd = shutil.which("node") or sys.executable
    cfg_data = {
        "schema_version": 1,
        "project_dir": str(proj),
        "runtime_dir": str(runtime),
        "database_path": str(runtime / "agentos.sqlite3"),
        "worker": {"minimum_successful_agents": 2, "parallelism": 2, "health_max_age_seconds": 86400},
        "recovery": {"resume_requires_user": True},
        "integrations": {"node_command": node_cmd},
        "memory": {
            "obsidian_vault": str(vault),
            "obsidian_subdir": "70_复利规则/经验",
            "catalog_note": "70_复利规则/经验索引.md",
            "knowlp_python": sys.executable,
            "knowlp_module": str(fake_knowlp),
            "knowlp_vault": str(vault),
            "knowlp_graph_dir": str(runtime / "knowlp"),
            "knowlp_enabled": False,
            "knowlp_limit": 6,
            "publish_enabled": False,
        },
        "skills": {
            "index_path": str(proj / "skills" / "index.json"),
            "root_dir": str(proj / "skills"),
            "max_selected": 3,
        },
        "knowledge": {
            "index_path": str(proj / "knowledge" / "index.json"),
            "allowed_roots": [str(proj)],
        },
        "agents": [
            {"name": "mock_a", "type": "mock", "enabled": True},
            {"name": "mock_b", "type": "mock", "enabled": True},
        ],
    }
    cfg_path = proj / "config" / "agentos.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(cfg_data, ensure_ascii=False, indent=2), encoding="utf-8")

    if init_db:
        store = EventStore(runtime / "agentos.sqlite3")
        store.initialize()
        if delete_journal_mode:
            conn = sqlite3.connect(str(runtime / "agentos.sqlite3"))
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.execute("PRAGMA journal_mode=DELETE")
            finally:
                conn.close()
    return home, cfg_path


def _run_cli_doctor(home: Path, cfg_path: Path, extra_args: list[str]) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["HOME"] = str(home)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(SRC_DIR)
    return subprocess.run(
        [sys.executable, "-B", "-m", "xiaoba_agentos.cli", "--config", str(cfg_path), "doctor", *extra_args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


class DoctorReadOnlyTest(unittest.TestCase):
    def test_doctor_is_read_only(self):
        """Both default and --json modes leave temp HOME byte-for-byte unchanged (no new files/dirs/-wal/-shm)."""
        with tempfile.TemporaryDirectory() as directory:
            home, cfg_path = _build_temp_home(Path(directory), init_db=True, delete_journal_mode=True)
            for extra in ([], ["--json"]):
                with self.subTest(args=extra):
                    before = _snapshot_tree(home)
                    proc = _run_cli_doctor(home, cfg_path, extra)
                    after = _snapshot_tree(home)
                    self.assertEqual(0, proc.returncode, proc.stderr or proc.stdout)
                    payload = json.loads(proc.stdout)
                    self.assertTrue(payload["ok"])
                    self.assertTrue(payload["ready_for_external_tasks"])
                    self.assertEqual(EXPECTED_DOCTOR_KEYS, set(payload.keys()))
                    self.assertEqual(before, after)

            # In-process check: doctor() never calls store.connect().
            config = AppConfig.load(cfg_path)
            store = EventStore(config.database_path)
            with patch.object(store, "connect", side_effect=AssertionError("doctor must never open a RW connection")):
                result = doctor(config, store)
            self.assertTrue(result["ok"])
            self.assertTrue(result["ready_for_external_tasks"])
            self.assertEqual(EXPECTED_DOCTOR_KEYS, set(result.keys()))

    def test_doctor_is_read_only_when_active_wal_writer_holds_sidecars(self):
        """Against an active WAL database (matching live worker), doctor writes 0 bytes and opens no RW handle."""
        with tempfile.TemporaryDirectory() as directory:
            home, cfg_path = _build_temp_home(Path(directory), init_db=True, delete_journal_mode=False)
            db_path = home / "proj" / ".runtime" / "agentos.sqlite3"
            holder = sqlite3.connect(str(db_path))
            try:
                holder.execute("PRAGMA journal_mode=WAL")
                holder.execute("SELECT COUNT(*) FROM events").fetchone()
                for extra in ([], ["--json"]):
                    with self.subTest(args=extra):
                        before = _snapshot_tree(home)
                        proc = _run_cli_doctor(home, cfg_path, extra)
                        after = _snapshot_tree(home)
                        self.assertEqual(0, proc.returncode, proc.stderr or proc.stdout)
                        payload = json.loads(proc.stdout)
                        self.assertTrue(payload["ok"])
                        self.assertTrue(payload["ready_for_external_tasks"])
                        self.assertEqual(EXPECTED_DOCTOR_KEYS, set(payload.keys()))
                        self.assertEqual(before, after)
            finally:
                holder.close()

    def test_doctor_is_read_only_when_database_is_uninitialized(self):
        """Missing database reports uninitialized with all 35 keys and creates no directory, DB, -wal, or -shm."""
        with tempfile.TemporaryDirectory() as directory:
            home, cfg_path = _build_temp_home(Path(directory), init_db=False)
            for extra in ([], ["--json"]):
                with self.subTest(args=extra):
                    before = _snapshot_tree(home)
                    proc = _run_cli_doctor(home, cfg_path, extra)
                    after = _snapshot_tree(home)
                    self.assertEqual(1, proc.returncode, proc.stderr or proc.stdout)
                    self.assertEqual("", proc.stderr.strip())
                    payload = json.loads(proc.stdout)
                    self.assertFalse(payload["ok"])
                    self.assertFalse(payload["ready_for_external_tasks"])
                    self.assertEqual(EXPECTED_DOCTOR_KEYS, set(payload.keys()))
                    self.assertFalse(payload["database_schema"]["ok"])
                    self.assertIn("database_missing", payload["database_schema"]["problems"])
                    self.assertFalse(payload["event_chain"]["ok"])
                    self.assertIn("未初始化", payload["event_chain"]["reason"])
                    self.assertTrue(any("未初始化" in w for w in payload["warnings"]))
                    self.assertEqual(before, after)
                    self.assertFalse((home / "proj" / ".runtime").exists())

    def test_pending_notifications_read_only_never_opens_writer(self):
        """pending_notifications(acknowledge=False) stays strictly read-only while acknowledge=True still updates."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            missing_store = EventStore(root / "absent" / "agentos.sqlite3")
            with self.assertRaises(sqlite3.OperationalError):
                missing_store.pending_notifications(acknowledge=False)
            self.assertFalse((root / "absent").exists())

            store = EventStore(root / "live" / "agentos.sqlite3")
            store.initialize()
            store.create_notification("test.notice", {"k": 1})
            with patch.object(store, "connect", side_effect=AssertionError("must not call connect() when acknowledge=False")):
                pending = store.pending_notifications(acknowledge=False)
            self.assertEqual(1, len(pending))
            acked = store.pending_notifications(acknowledge=True)
            self.assertEqual(1, len(acked))
            self.assertEqual([], store.pending_notifications(acknowledge=False))


if __name__ == "__main__":
    unittest.main()
