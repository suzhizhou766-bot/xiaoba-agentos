"""Regression tests for v1.6.37 KnowLP v3.0.12 trajectory integration and skill-review contract (2026-12-20)."""
from __future__ import annotations

import datetime
import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from xiaoba_agentos import content_index  # noqa: E402
from xiaoba_agentos.config import AppConfig  # noqa: E402
from xiaoba_agentos.memory import MemoryBridge  # noqa: E402
from xiaoba_agentos.repo_paths import resolve_monitor_root  # noqa: E402

MONITOR_DIR = resolve_monitor_root(ROOT.parents[1])
if str(MONITOR_DIR) not in sys.path:
    sys.path.insert(0, str(MONITOR_DIR))

from monitor_core.modules import overview as ov  # noqa: E402


def _make_config(root: Path, graph_dir: Path, module_path: Path, vault: Path) -> AppConfig:
    cfg_path = root / "agentos.json"
    raw = {
        "project_dir": str(ROOT),
        "runtime_dir": str(root / "runtime"),
        "memory": {
            "knowlp_graph_dir": str(graph_dir),
            "knowlp_module": str(module_path),
            "knowlp_python": sys.executable,
            "obsidian_vault": str(vault),
            "knowlp_vault": str(vault),
        },
    }
    cfg_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    return AppConfig(cfg_path, raw)


class SkillReviewPromptContractTest(unittest.TestCase):
    """← 2026-12-20 踩坑：skill-review-prompt 曾漏写字面量 PASS/FAIL，导致适配器和裁判未启用结论强约束；同时须兼容历史已发技能审查记录。"""

    def _sample_entry(self, draft: Path) -> dict:
        skill_md = draft / "SKILL.md"
        skill_md.write_text("---\nname: sound\ndescription: demo\n---\n# Sound\n", encoding="utf-8")
        digest = hashlib.sha256(skill_md.read_bytes()).hexdigest()
        return {
            "id": "sound",
            "name": "sound",
            "directory": "sound",
            "entrypoint": "sound/SKILL.md",
            "entrypoint_sha256": digest,
            "files_sha256": {"SKILL.md": digest},
            "status": "active",
            "callable": True,
            "category": "audio",
            "description": "demo",
            "triggers": ["sound"],
            "capabilities": ["sfx-search"],
        }

    def test_skill_review_prompt_declares_both_final_acceptance_literals(self):
        with tempfile.TemporaryDirectory() as td:
            draft = Path(td) / "sound"
            draft.mkdir()
            entry = self._sample_entry(draft)
            prompt = content_index.review_prompt(entry, draft)
            self.assertIn("FINAL_ACCEPTANCE: PASS", prompt)
            self.assertIn("FINAL_ACCEPTANCE: FAIL", prompt)

    def test_publication_problems_still_verifies_historical_legacy_prompt_while_rejecting_tampered_prompt(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = root / "project"
            (project / "config").mkdir(parents=True)
            (project / "config" / "content_baseline.json").write_text(
                json.dumps({"schema_version": 1, "skills": {}}, ensure_ascii=False),
                encoding="utf-8",
            )
            skills_root = root / "skills"
            draft = skills_root / "sound"
            draft.mkdir(parents=True)
            entry = self._sample_entry(draft)
            entry["review_task"] = "task-legacy-1"
            legacy_prompt = content_index.review_prompt(entry, draft, legacy_verdict_clause=True)

            db_path = root / "agentos.sqlite3"
            con = sqlite3.connect(db_path)
            con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, status TEXT, prompt TEXT)")
            con.execute("CREATE TABLE agent_runs (id TEXT PRIMARY KEY, task_id TEXT, agent_name TEXT, status TEXT, output TEXT, created_at REAL)")
            con.execute("INSERT INTO tasks VALUES (?, 'completed', ?)", ("task-legacy-1", legacy_prompt))
            con.execute("INSERT INTO agent_runs VALUES ('r1', 'task-legacy-1', 'agy', 'completed', 'ok\nFINAL_ACCEPTANCE: PASS\n', 1.0)")
            con.execute("INSERT INTO agent_runs VALUES ('r2', 'task-legacy-1', 'codex', 'completed', 'ok\nFINAL_ACCEPTANCE: PASS\n', 2.0)")
            con.commit()
            con.close()

            # Historical published skill with pre-v1.6.37 prompt wording MUST pass verification.
            self.assertEqual([], content_index.publication_problems({"entries": [entry]}, project, skills_root, db_path))

            # Tampered content/prompt MUST still fail verification.
            con = sqlite3.connect(db_path)
            con.execute("UPDATE tasks SET prompt = prompt || 'TAMPERED' WHERE id='task-legacy-1'")
            con.commit()
            con.close()
            problems = content_index.publication_problems({"entries": [entry]}, project, skills_root, db_path)
            self.assertTrue(any("不是同一份" in p for p in problems), problems)


class KnowLPTrajectoryAndCallerTest(unittest.TestCase):
    """Verify KnowLP v3.0.12 passive trajectory compatibility: stable index_sha256 & --caller propagation."""

    def test_index_sha256_ignores_trajectory_and_feedback_logs_but_tracks_graph_changes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            graph_dir = root / "knowlp"
            graph_dir.mkdir()
            (graph_dir / "meta_index.json").write_text('{"nodes": 2}', encoding="utf-8")
            (graph_dir / "graph.json").write_text('{"edges": 1}', encoding="utf-8")

            cfg = _make_config(root, graph_dir, root / "knowlp_mcp.py", root / "vault")
            mem = MemoryBridge(cfg)
            sha_before = mem.index_sha256()
            self.assertIsNotNone(sha_before)

            # KnowLP v3.0.12 appends passive trajectory.jsonl & feedback_log.jsonl inside graph_dir.
            (graph_dir / "trajectory.jsonl").write_text(
                json.dumps({"step": 0, "query": "音调音效", "retrieved": ["规则A"]}) + "\n",
                encoding="utf-8",
            )
            (graph_dir / "feedback_log.jsonl").write_text(
                json.dumps({"ts": 1, "consumed": ["规则A"]}) + "\n",
                encoding="utf-8",
            )
            self.assertEqual(sha_before, mem.index_sha256())

            # Real graph update MUST still change index_sha256.
            (graph_dir / "meta_index.json").write_text('{"nodes": 3}', encoding="utf-8")
            self.assertNotEqual(sha_before, mem.index_sha256())

    def test_query_command_and_bridge_propagate_knowlp_caller(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            vault.mkdir()
            (vault / "note.md").write_text("# Note\nhello\n", encoding="utf-8")
            graph_dir = root / "knowlp"
            graph_dir.mkdir()
            stub_mod = root / "stub_knowlp.py"
            stub_mod.write_text(
                "import os\n"
                "def knowlp_search(query, limit=6, engines=None):\n"
                "    caller = os.environ.get('KNOWLP_CALLER', '')\n"
                "    return {'query': query, 'total': 1, 'engines_used': ['knowlp'], 'hits': ["
                "{'title': caller, 'path': 'note.md', 'score': 1.0, 'source': 'knowlp', 'snippet': caller}]}\n",
                encoding="utf-8",
            )
            cfg = _make_config(root, graph_dir, stub_mod, vault)
            mem = MemoryBridge(cfg)
            cmd = mem._query_command("音调音效", 5)
            self.assertIn("--caller", cmd)
            self.assertEqual("agentos", cmd[cmd.index("--caller") + 1])

            proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
            payload = json.loads(proc.stdout)
            self.assertEqual(1, len(payload["hits"]))
            self.assertEqual("agentos", payload["hits"][0]["title"])


class OverviewKnowLPTelemetryTest(unittest.TestCase):
    """Read-only KnowLP telemetry aggregation in monitor overview module."""

    def test_missing_file_is_available_empty_not_error(self):
        with tempfile.TemporaryDirectory() as td:
            res = ov.read_knowlp_telemetry(Path(td) / "trajectory.jsonl")
            self.assertTrue(res["available"])
            self.assertEqual(0, res["total"])
            self.assertEqual([], res["topHits"])
            self.assertEqual([], res["zeroHitQueries"])
            self.assertEqual([], res["problems"])

    def test_aggregates_hits_zero_hits_callers_drift_and_isolates_malformed_lines(self):
        with tempfile.TemporaryDirectory() as td:
            traj = Path(td) / "trajectory.jsonl"
            ts1 = datetime.datetime(2026, 12, 20, 21, 0, tzinfo=ov.SHANGHAI_ZONE).timestamp()
            ts2 = datetime.datetime(2026, 12, 20, 22, 15, tzinfo=ov.SHANGHAI_ZONE).timestamp()
            rows = [
                json.dumps({
                    "step": 0, "ts": ts1, "session_id": "mcp-session-20261220-agentos",
                    "query": "音调音效", "retrieved": ["音调规范", "音调规范", "配乐规则"], "drift_score": 0.1,
                }, ensure_ascii=False),
                json.dumps({
                    "step": 1, "ts": ts2, "session_id": "mcp-session-20261220",
                    "query": "AgentOS health probe", "retrieved": ["探针噪音文档"], "drift_score": 0.0,
                }, ensure_ascii=False),
                json.dumps({
                    "step": 2, "ts": ts2, "session_id": "mcp-session-20261220",
                    "query": "冷门盲区词", "retrieved": [], "drift_score": 0.3,
                }, ensure_ascii=False),
                json.dumps({
                    "step": 3, "ts": ts1, "session_id": "mcp-session-codex-20261220",
                    "query": "再查一次", "retrieved": ["音调规范"], "drift_score": 0.2,
                }, ensure_ascii=False),
                "{broken json line",
                json.dumps(["not", "a", "dict"]),
            ]
            traj.write_text("\n".join(rows) + "\n", encoding="utf-8")

            res = ov.read_knowlp_telemetry(traj)
            self.assertTrue(res["available"])
            self.assertEqual(3, res["total"])
            self.assertEqual(1, res["healthProbes"])
            self.assertEqual([{"title": "音调规范", "count": 2}, {"title": "配乐规则", "count": 1}], res["topHits"])
            self.assertEqual([{"query": "冷门盲区词", "count": 1}], res["zeroHitQueries"])
            callers = {c["caller"]: c["count"] for c in res["callers"]}
            self.assertEqual({"agentos": 1, "mcp": 1, "codex": 1}, callers)
            self.assertEqual("2026-12-20 22:15:00", res["lastQueryAt"])
            self.assertAlmostEqual(0.2, res["avgDrift"], places=4)
            self.assertEqual(1, len(res["problems"]))
            self.assertIn("2 条", res["problems"][0])

    def test_rejects_symlink_trajectory_path(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            real = root / "real.jsonl"
            real.write_text('{"query": "x", "retrieved": []}\n', encoding="utf-8")
            link = root / "trajectory.jsonl"
            link.symlink_to(real)
            res = ov.read_knowlp_telemetry(link)
            self.assertFalse(res["available"])
            self.assertTrue(res["problems"])


class SwitchReleaseGraphSnapshotTest(unittest.TestCase):
    """← 2026-12-20 踩坑：switch_release.snapshot() 曾对 .runtime/knowlp/trajectory.jsonl 求哈希，导致 doctor 探针写日志触发 scene changed after preflight。"""

    def test_graph_snapshot_ignores_knowlp_runtime_logs_but_detects_static_graph_edits_and_symlinks(self):
        scripts_dir = str(ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import switch_release as sr  # noqa: E402

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            runtime = root / "runtime"
            vault = root / "vault"
            graph = root / "graph"
            pkg = root / "pkg"
            entry = root / "entry"
            for d in (runtime, vault, graph, pkg, entry):
                d.mkdir(parents=True)
            for name in sr.SOURCE_FILES:
                (runtime / name).write_text("{}", encoding="utf-8")
            (graph / "meta_index.json").write_text('{"nodes": 2}', encoding="utf-8")
            (graph / "graph.json").write_text('{"edges": 1}', encoding="utf-8")
            (pkg / "RELEASE.json").write_text('{"version": "v1.6.37"}', encoding="utf-8")
            cfg = root / "config.json"
            cfg.write_text("{}", encoding="utf-8")
            plist = root / "worker.plist"
            plist.write_text("<plist/>", encoding="utf-8")

            layout = sr.Layout(runtime, cfg, pkg, vault, graph, (entry,), plist)
            spec = {"steps": []}
            snap_before = sr.snapshot(layout, spec)

            # Appending KnowLP v3.0.12 trajectory.jsonl / feedback_log.jsonl MUST keep graph snapshot identical.
            (graph / "trajectory.jsonl").write_text('{"step": 0, "query": "AgentOS health probe"}\n', encoding="utf-8")
            (graph / "feedback_log.jsonl").write_text('{"ts": 1}\n', encoding="utf-8")
            self.assertEqual(snap_before["graph"], sr.snapshot(layout, spec)["graph"])

            # Editing a real static graph file MUST still change graph snapshot.
            (graph / "meta_index.json").write_text('{"nodes": 3}', encoding="utf-8")
            self.assertNotEqual(snap_before["graph"], sr.snapshot(layout, spec)["graph"])

            # A symlinked trajectory.jsonl MUST still be rejected by files() symlink checks.
            outside = root / "outside.jsonl"
            outside.write_text("x", encoding="utf-8")
            (graph / "trajectory.jsonl").replace(root / "moved.jsonl")
            (graph / "trajectory.jsonl").symlink_to(outside)
            with self.assertRaises(sr.SwitchError):
                sr.snapshot(layout, spec)


if __name__ == "__main__":
    unittest.main()
