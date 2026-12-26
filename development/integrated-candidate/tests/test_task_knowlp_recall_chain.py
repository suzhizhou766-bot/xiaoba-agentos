"""End-to-end real-task KnowLP recall chain coverage (Cut 4 Step 4)."""
from __future__ import annotations

import json
import os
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

from test_doctor_knowlp_probe_is_read_only import _build_knowlp_home


_RECALL_STUB = """import json, os
from pathlib import Path

def knowlp_search(query, limit=6, engines=None):
    sentinel = Path(os.environ["TEST_KNOWLP_SENTINEL"])
    sentinel.write_text(json.dumps({"query": query, "limit": limit}, ensure_ascii=False), encoding="utf-8")
    return {
        "query": query,
        "total": 1,
        "engines_used": ["knowlp"],
        "hits": [{"title": "note", "path": "note.md", "score": 0.95, "source": "knowlp"}],
    }
"""


def _run_submit(paths: dict[str, Path], prompt: str) -> subprocess.CompletedProcess:
    env = {
        "HOME": str(paths["home"]),
        "PATH": f"{paths['bin_dir']}:/usr/bin:/bin",
        "TMPDIR": str(paths["home"].parent),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(SRC_DIR),
        "TEST_KNOWLP_SENTINEL": str(paths["sentinel"]),
    }
    return subprocess.run(
        [sys.executable, "-B", "-m", "xiaoba_agentos.cli", "--config", str(paths["cfg"]), "submit", prompt],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _load_snapshot(db_path: Path, task_id: str) -> dict:
    with sqlite3.connect(str(db_path)) as conn:
        row = conn.execute("SELECT execution_snapshot_json FROM tasks WHERE id=?", (task_id,)).fetchone()
    assert row is not None and row[0], f"missing snapshot for task {task_id}"
    return json.loads(row[0])


class TaskKnowLPRecallChainTest(unittest.TestCase):
    def test_task_knowlp_recall_runs_query_chain(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = _build_knowlp_home(Path(directory), with_fake_rg=True)
            paths["stub_module"].write_text(_RECALL_STUB, encoding="utf-8")
            raw_cfg = json.loads(paths["cfg"].read_text(encoding="utf-8"))
            raw_cfg["worker"]["max_attempts"] = 2
            raw_cfg["release"] = {"expected_version": "2.0.4"}
            paths["cfg"].write_text(json.dumps(raw_cfg, ensure_ascii=False, indent=2), encoding="utf-8")

            query_text = "请核对 AgentOS 夹具说明"
            proc = _run_submit(paths, query_text)
            self.assertEqual(0, proc.returncode, proc.stderr or proc.stdout)
            submitted = json.loads(proc.stdout)
            self.assertEqual("pending", submitted["status"])

            # 1. Real task submission launched knowlp_query.py subprocess with the exact prompt.
            self.assertTrue(paths["sentinel"].is_file(), "expected KnowLP subprocess sentinel to exist")
            recorded = json.loads(paths["sentinel"].read_text(encoding="utf-8"))
            self.assertEqual(query_text, recorded["query"])

            # 2. Parsed result entered frozen task snapshot and per-seat agent contexts.
            db_path = paths["proj"] / ".runtime" / "agentos.sqlite3"
            snapshot = _load_snapshot(db_path, submitted["task_id"])
            self.assertEqual("canonical_match", snapshot["retrieval_receipt"]["retrieval_status"])
            self.assertEqual(["note.md"], [hit["path"] for hit in snapshot["memory_hits"]])
            self.assertIn("AgentOS fixture note", snapshot["knowlp_context"])
            self.assertIn("AgentOS fixture note", snapshot["agent_memory_contexts"]["mock_a"])
            self.assertIn("AgentOS fixture note", snapshot["agent_memory_contexts"]["mock_b"])

            # 3. Subprocess failure degrades cleanly without crashing task submission.
            paths["sentinel"].unlink()
            paths["stub_module"].write_text("raise RuntimeError('synthetic knowlp crash')\n", encoding="utf-8")
            degraded_proc = _run_submit(paths, "子进程失败时必须降级不崩溃")
            self.assertEqual(0, degraded_proc.returncode, degraded_proc.stderr or degraded_proc.stdout)
            degraded_submitted = json.loads(degraded_proc.stdout)
            self.assertEqual("pending", degraded_submitted["status"])
            degraded_snapshot = _load_snapshot(db_path, degraded_submitted["task_id"])
            self.assertEqual("degraded", degraded_snapshot["retrieval_receipt"]["retrieval_status"])
            self.assertEqual([], degraded_snapshot["memory_hits"])
            self.assertEqual("", degraded_snapshot["knowlp_context"])
            self.assertEqual({}, degraded_snapshot["agent_memory_contexts"])


if __name__ == "__main__":
    unittest.main()
