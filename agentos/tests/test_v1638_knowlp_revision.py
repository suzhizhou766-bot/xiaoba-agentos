"""Regression tests for v1.6.38 KnowLP _index_revision fix and --caller 32-char alignment (2026-12-21)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from xiaoba_agentos.config import AppConfig  # noqa: E402
from xiaoba_agentos.memory import MemoryBridge  # noqa: E402


def _make_config(root: Path, graph_dir: Path, module_path: Path, vault: Path) -> AppConfig:
    cfg_path = root / "agentos.json"
    raw = {
        "project_dir": str(ROOT),
        "runtime_dir": str(root / "runtime"),
        "memory": {
            "knowlp_enabled": True,
            "knowlp_graph_dir": str(graph_dir),
            "knowlp_module": str(module_path),
            "knowlp_python": sys.executable,
            "obsidian_vault": str(vault),
            "knowlp_vault": str(vault),
            "knowlp_limit": 6,
            "knowlp_timeout_seconds": 15,
        },
    }
    cfg_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    return AppConfig(cfg_path, raw)


class KnowLPRevisionAndCallerAlignmentTest(unittest.TestCase):
    """← 2026-12-21 踩坑：KnowLP v3.0.12 在检索期间追加 trajectory.jsonl 曾触发 memory.py:_index_revision 误报索引变化降级。"""

    def test_retrieve_succeeds_when_knowlp_appends_trajectory_during_search_and_blocks_static_graph_mutation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            vault = root / "vault"
            vault.mkdir()
            (vault / "note.md").write_text(
                "---\nstatus: active\n---\n# 音调音效规范\n实景底噪与削槌钢琴衔接配乐。\n",
                encoding="utf-8",
            )
            graph_dir = root / "knowlp"
            graph_dir.mkdir()
            (graph_dir / "meta_index.json").write_text('{"nodes": 1}', encoding="utf-8")
            (graph_dir / "dual_graph.json").write_text('{"edges": 0}', encoding="utf-8")
            (graph_dir / "trajectory.jsonl").write_text('{"step": 0, "query": "seed"}\n', encoding="utf-8")

            # Case 1: Stub KnowLP appends to trajectory.jsonl & feedback_log.jsonl DURING search (mirrors KnowLP v3.0.12).
            stub_append_log = root / "stub_knowlp_log.py"
            stub_append_log.write_text(
                "import json, os\n"
                "from pathlib import Path\n"
                "def knowlp_search(query, limit=6, engines=None):\n"
                "    g = Path(os.environ['KNOWLP_GRAPH_DIR'])\n"
                "    with (g / 'trajectory.jsonl').open('a', encoding='utf-8') as f:\n"
                "        f.write(json.dumps({'step': 1, 'query': query, 'caller': os.environ.get('KNOWLP_CALLER', '')}) + '\\n')\n"
                "    with (g / 'feedback_log.jsonl').open('a', encoding='utf-8') as f:\n"
                "        f.write(json.dumps({'ts': 1}) + '\\n')\n"
                "    return {'query': query, 'total': 1, 'engines_used': ['knowlp'], 'hits': [\n"
                "        {'title': '音调音效规范', 'path': 'note.md', 'score': 0.95, 'source': 'knowlp', 'snippet': '实景底噪'}\n"
                "    ]}\n",
                encoding="utf-8",
            )
            cfg = _make_config(root, graph_dir, stub_append_log, vault)
            bridge = MemoryBridge(cfg)
            res = bridge.retrieve_with_receipt("音调音效")
            self.assertEqual("canonical_match", res["retrieval_status"], res)
            self.assertEqual(1, len(res["hits"]), res)
            self.assertEqual("note.md", res["hits"][0]["path"])
            # Confirm trajectory.jsonl genuinely grew during retrieve_with_receipt().
            traj_lines = (graph_dir / "trajectory.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(2, len(traj_lines))

            # Case 2: Stub KnowLP mutates a real static graph file (meta_index.json) DURING search -> MUST still degrade!
            stub_mutate_graph = root / "stub_knowlp_mutate.py"
            stub_mutate_graph.write_text(
                "import os\n"
                "from pathlib import Path\n"
                "def knowlp_search(query, limit=6, engines=None):\n"
                "    g = Path(os.environ['KNOWLP_GRAPH_DIR'])\n"
                "    (g / 'meta_index.json').write_text('{\"nodes\": 999}', encoding='utf-8')\n"
                "    return {'query': query, 'total': 1, 'engines_used': ['knowlp'], 'hits': [\n"
                "        {'title': '音调音效规范', 'path': 'note.md', 'score': 0.95, 'source': 'knowlp', 'snippet': '实景底噪'}\n"
                "    ]}\n",
                encoding="utf-8",
            )
            cfg2 = _make_config(root, graph_dir, stub_mutate_graph, vault)
            bridge2 = MemoryBridge(cfg2)
            res2 = bridge2.retrieve_with_receipt("音调音效")
            self.assertEqual("degraded", res2["retrieval_status"], res2)
            self.assertTrue(any("发生变化" in p for p in res2.get("problems", [])), res2)

    def test_index_revision_excludes_runtime_logs_and_tracks_static_files(self):
        with tempfile.TemporaryDirectory() as td:
            graph = Path(td)
            (graph / "meta_index.json").write_text('{"nodes": 1}', encoding="utf-8")
            rev1 = MemoryBridge._index_revision(graph)
            (graph / "trajectory.jsonl").write_text('{"step": 0}\n', encoding="utf-8")
            (graph / "feedback_log.jsonl").write_text('{"ts": 1}\n', encoding="utf-8")
            self.assertEqual(rev1, MemoryBridge._index_revision(graph))
            (graph / "meta_index.json").write_text('{"nodes": 2}', encoding="utf-8")
            self.assertNotEqual(rev1, MemoryBridge._index_revision(graph))

    def test_caller_truncation_aligned_to_32_chars_in_memory_and_bridge(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            vault = root / "vault"
            vault.mkdir()
            (vault / "note.md").write_text("# Note\n", encoding="utf-8")
            graph_dir = root / "knowlp"
            graph_dir.mkdir()
            stub = root / "stub_caller.py"
            stub.write_text(
                "import os\n"
                "def knowlp_search(query, limit=6, engines=None):\n"
                "    c = os.environ.get('KNOWLP_CALLER', '')\n"
                "    return {'query': query, 'total': 1, 'engines_used': ['knowlp'], 'hits': [\n"
                "        {'title': c, 'path': 'note.md', 'score': 1.0, 'source': 'knowlp', 'snippet': c}\n"
                "    ]}\n",
                encoding="utf-8",
            )
            long_caller = "a" * 50
            cfg = _make_config(root, graph_dir, stub, vault)
            bridge = MemoryBridge(cfg)
            cmd = bridge._query_command("q", 5, caller=long_caller)
            self.assertEqual("a" * 32, cmd[cmd.index("--caller") + 1])

            # Direct CLI bridge invocation with >32-char caller must also cap at 32.
            direct_cmd = [
                sys.executable, str(ROOT / "scripts/knowlp_query.py"),
                "--module", str(stub), "--vault", str(vault), "--graph-dir", str(graph_dir),
                "--query", "q", "--caller", long_caller, "--limit", "5",
            ]
            proc = subprocess.run(direct_cmd, capture_output=True, text=True, check=True)
            payload = json.loads(proc.stdout)
            self.assertEqual("a" * 32, payload["hits"][0]["title"])


if __name__ == "__main__":
    unittest.main()
