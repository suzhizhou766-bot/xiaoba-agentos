"""Read-only static KnowLP probe contract tests for `xiaoba doctor` (Cut 4)."""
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

PROJECT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from test_doctor_is_read_only import EXPECTED_DOCTOR_KEYS, _snapshot_tree


_STUB_KNOWLP = """import json, os
from pathlib import Path

_sentinel = Path(os.environ.get("TEST_KNOWLP_SENTINEL", ""))
if _sentinel:
    _sentinel.write_text("imported-or-called\\n", encoding="utf-8")


def knowlp_search(query, limit=6, engines=None):
    graph_dir = Path(os.environ["KNOWLP_GRAPH_DIR"])
    with (graph_dir / "trajectory.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"step": 1, "query": query}, ensure_ascii=False) + "\\n")
    return {
        "query": query,
        "total": 1,
        "engines_used": ["knowlp"],
        "hits": [{"title": "note", "path": "note.md", "score": 0.9, "source": "knowlp"}],
    }
"""


def _build_knowlp_home(root: Path, *, with_fake_rg: bool = True) -> dict[str, Path]:
    home = root / "home"
    proj = home / "proj"
    vault = home / "vault"
    runtime = proj / ".runtime"
    graph_dir = runtime / "knowlp"
    knowlp_dir = home / "fake_knowlp_pkg"
    bin_dir = root / "fake_bin"

    (vault / "70_复利规则").mkdir(parents=True, exist_ok=True)
    (vault / "70_复利规则" / "经验索引.md").write_text("# 经验索引\n", encoding="utf-8")
    (vault / "note.md").write_text("---\nstatus: active\n---\nAgentOS fixture note\n", encoding="utf-8")

    (proj / "skills").mkdir(parents=True, exist_ok=True)
    (proj / "skills" / "index.json").write_text(
        json.dumps({"schema_version": 1, "entries": []}, ensure_ascii=False), encoding="utf-8"
    )
    (proj / "knowledge").mkdir(parents=True, exist_ok=True)
    (proj / "knowledge" / "index.json").write_text(
        json.dumps({"schema_version": 1, "entries": []}, ensure_ascii=False), encoding="utf-8"
    )
    (proj / "scripts").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(PROJECT / "scripts" / "knowlp_query.py", proj / "scripts" / "knowlp_query.py")

    graph_dir.mkdir(parents=True, exist_ok=True)
    dual_graph = graph_dir / "dual_graph.json"
    meta_index = graph_dir / "meta_index.json"
    trajectory = graph_dir / "trajectory.jsonl"
    dual_graph.write_text(json.dumps({"prerequisite": {}, "similarity": {}}, ensure_ascii=False), encoding="utf-8")
    meta_index.write_text(
        json.dumps([{"name": "note", "path": "note.md", "text": "AgentOS fixture note"}], ensure_ascii=False),
        encoding="utf-8",
    )
    trajectory.write_text(
        json.dumps({"step": 0, "ts": 1700000000.0, "session_id": "mcp-session-20261226-agentos", "query": "seed"})
        + "\n",
        encoding="utf-8",
    )

    knowlp_dir.mkdir(parents=True, exist_ok=True)
    stub_module = knowlp_dir / "stub_knowlp.py"
    stub_module.write_text(_STUB_KNOWLP, encoding="utf-8")
    sentinel = root / "sentinel.txt"

    bin_dir.mkdir(parents=True, exist_ok=True)
    if with_fake_rg:
        fake_rg = bin_dir / "rg"
        fake_rg.write_text("#!/bin/sh\necho 'ripgrep 14.1.0'\n", encoding="utf-8")
        os.chmod(fake_rg, 0o755)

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
            "knowlp_module": str(stub_module),
            "knowlp_vault": str(vault),
            "knowlp_graph_dir": str(graph_dir),
            "knowlp_enabled": True,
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

    from xiaoba_agentos.store import EventStore

    store = EventStore(runtime / "agentos.sqlite3")
    store.initialize()
    conn = sqlite3.connect(str(runtime / "agentos.sqlite3"))
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("PRAGMA journal_mode=DELETE")
    finally:
        conn.close()

    return {
        "home": home,
        "proj": proj,
        "cfg": cfg_path,
        "graph_dir": graph_dir,
        "dual_graph": dual_graph,
        "meta_index": meta_index,
        "trajectory": trajectory,
        "knowlp_dir": knowlp_dir,
        "stub_module": stub_module,
        "sentinel": sentinel,
        "bin_dir": bin_dir,
    }


def _run_doctor(paths: dict[str, Path], extra_args: list[str], *, path_env: str) -> subprocess.CompletedProcess:
    env = {
        "HOME": str(paths["home"]),
        "PATH": path_env,
        "TMPDIR": str(paths["home"].parent),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(SRC_DIR),
        "TEST_KNOWLP_SENTINEL": str(paths["sentinel"]),
    }
    return subprocess.run(
        [sys.executable, "-B", "-m", "xiaoba_agentos.cli", "--config", str(paths["cfg"]), "doctor", *extra_args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


class DoctorKnowLPReadOnlyProbeTest(unittest.TestCase):
    def test_doctor_knowlp_probe_is_read_only(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = _build_knowlp_home(Path(directory), with_fake_rg=True)
            traj_before_bytes = paths["trajectory"].read_bytes()
            traj_before_sha = hashlib.sha256(traj_before_bytes).hexdigest()
            path_env = f"{paths['bin_dir']}:/usr/bin:/bin"

            for extra in ([], ["--json"]):
                with self.subTest(args=extra):
                    before_tree = _snapshot_tree(paths["home"])
                    proc = _run_doctor(paths, extra, path_env=path_env)
                    after_tree = _snapshot_tree(paths["home"])

                    self.assertEqual(0, proc.returncode, proc.stderr or proc.stdout)
                    traj_after_bytes = paths["trajectory"].read_bytes()
                    self.assertEqual(traj_before_bytes, traj_after_bytes)
                    self.assertEqual(traj_before_sha, hashlib.sha256(traj_after_bytes).hexdigest())
                    self.assertFalse(paths["sentinel"].exists())
                    self.assertFalse((paths["knowlp_dir"] / "__pycache__").exists())
                    self.assertEqual(before_tree, after_tree)

                    payload = json.loads(proc.stdout)
                    self.assertEqual(EXPECTED_DOCTOR_KEYS, set(payload.keys()))
                    self.assertTrue(payload["ok"])
                    self.assertTrue(payload["ready_for_external_tasks"])

                    mp = payload["memory_probe"]
                    self.assertTrue(mp["ok"])
                    self.assertTrue(mp["enabled"])
                    self.assertEqual("static", mp["mode"])
                    self.assertEqual(0, mp["hit_count"])
                    self.assertIsNone(mp["warning"])
                    self.assertTrue(mp["checks"]["graph"]["ok"])
                    self.assertTrue(mp["checks"]["knowlp_python"]["ok"])
                    self.assertTrue(mp["checks"]["rg"]["ok"])

    def test_doctor_fails_when_knowlp_graph_missing_or_invalid_json(self):
        for case in ("missing_dual_graph", "invalid_meta_index_json"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                paths = _build_knowlp_home(Path(directory), with_fake_rg=True)
                if case == "missing_dual_graph":
                    paths["dual_graph"].unlink()
                else:
                    paths["meta_index"].write_text("{broken json", encoding="utf-8")

                before_tree = _snapshot_tree(paths["home"])
                proc = _run_doctor(paths, ["--json"], path_env=f"{paths['bin_dir']}:/usr/bin:/bin")
                after_tree = _snapshot_tree(paths["home"])

                self.assertEqual(1, proc.returncode, proc.stderr or proc.stdout)
                payload = json.loads(proc.stdout)
                self.assertEqual(EXPECTED_DOCTOR_KEYS, set(payload.keys()))
                self.assertFalse(payload["ok"])
                self.assertFalse(payload["ready_for_external_tasks"])
                mp = payload["memory_probe"]
                self.assertFalse(mp["ok"])
                self.assertEqual("static", mp["mode"])
                self.assertFalse(mp["checks"]["graph"]["ok"])
                self.assertTrue(mp.get("error"))
                self.assertFalse(paths["sentinel"].exists())
                self.assertEqual(before_tree, after_tree)

    def test_doctor_fails_when_knowlp_python_not_executable(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = _build_knowlp_home(Path(directory), with_fake_rg=True)
            bad_py = paths["home"] / "non_exec_python"
            bad_py.write_text("#!/bin/sh\necho Python 3.14.7\n", encoding="utf-8")
            os.chmod(bad_py, 0o644)  # exists as file (paths.knowlp_python=True), but not executable
            raw = json.loads(paths["cfg"].read_text(encoding="utf-8"))
            raw["memory"]["knowlp_python"] = str(bad_py)
            paths["cfg"].write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")

            before_tree = _snapshot_tree(paths["home"])
            proc = _run_doctor(paths, ["--json"], path_env=f"{paths['bin_dir']}:/usr/bin:/bin")
            after_tree = _snapshot_tree(paths["home"])

            self.assertEqual(1, proc.returncode, proc.stderr or proc.stdout)
            payload = json.loads(proc.stdout)
            self.assertEqual(EXPECTED_DOCTOR_KEYS, set(payload.keys()))
            self.assertTrue(payload["paths"]["knowlp_python"])
            self.assertFalse(payload["ok"])
            self.assertFalse(payload["ready_for_external_tasks"])
            mp = payload["memory_probe"]
            self.assertFalse(mp["ok"])
            self.assertEqual("static", mp["mode"])
            self.assertFalse(mp["checks"]["knowlp_python"]["ok"])
            self.assertTrue(mp.get("error"))
            self.assertFalse(paths["sentinel"].exists())
            self.assertEqual(before_tree, after_tree)

    def test_doctor_reports_rg_missing_with_legacy_degraded_ok_semantics(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = _build_knowlp_home(Path(directory), with_fake_rg=False)
            # Empty bin_dir only: guarantees `rg` cannot be found on PATH.
            empty_path = str(paths["bin_dir"])

            before_tree = _snapshot_tree(paths["home"])
            proc = _run_doctor(paths, ["--json"], path_env=empty_path)
            after_tree = _snapshot_tree(paths["home"])

            self.assertEqual(0, proc.returncode, proc.stderr or proc.stdout)
            payload = json.loads(proc.stdout)
            self.assertEqual(EXPECTED_DOCTOR_KEYS, set(payload.keys()))
            # Matches live v2.0.3 partial-degradation semantics when graph works and rg is absent:
            # doctor reports the rg failure & degraded warning while keeping ok/ready True.
            self.assertTrue(payload["ok"])
            self.assertTrue(payload["ready_for_external_tasks"])
            mp = payload["memory_probe"]
            self.assertTrue(mp["ok"])
            self.assertEqual("static", mp["mode"])
            self.assertTrue(mp["degraded"])
            self.assertIn("rg", mp["warning"])
            self.assertTrue(mp["checks"]["graph"]["ok"])
            self.assertTrue(mp["checks"]["knowlp_python"]["ok"])
            self.assertFalse(mp["checks"]["rg"]["ok"])
            self.assertTrue(mp["checks"]["rg"].get("error"))
            self.assertFalse(paths["sentinel"].exists())
            self.assertEqual(before_tree, after_tree)


if __name__ == "__main__":
    unittest.main()
