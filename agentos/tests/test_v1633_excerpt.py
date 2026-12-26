"""S04: excerpt placement is only on verified local Markdown bytes."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

from fixtures_review import _raw_config
from xiaoba_agentos.memory import MemoryBridge

SOURCE = Path(__file__).resolve().parents[1]
HEADER = '---\nid: "fixture"\nstatus: "active"\n---\n\n'


class ExcerptPlacementTest(unittest.TestCase):
    def setUp(self):
        dir_ = tempfile.TemporaryDirectory()
        self.addCleanup(dir_.cleanup)
        self.root = Path(dir_.name).resolve()
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.runtime = self.root / "runtime"
        self.runtime.mkdir()
        self.note = self.vault / "fixture.md"
        self.bridge = MemoryBridge(SimpleNamespace(
            project_dir=self.root, runtime_dir=self.runtime,
            memory={"obsidian_vault": str(self.vault), "knowlp_graph_dir": str(self.runtime/"graph"),
                    "knowlp_module": "mock_locator.py", "knowlp_python": sys.executable, "knowlp_enabled": True},
        ))
        self.hit = {"path": "fixture.md", "title": "fixture", "snippet": "UNVERIFIED PAYLOAD"}

    def test_literal_tail_prefers_local_anchor_even_with_stale_locator_line(self):
        text = HEADER + "BEGINNING\n" + ("x" * 3000) + "\n" + ("q" * 1300) + "目 标: AnChOr" + ("t" * 1000)
        self.note.write_bytes(text.encode("utf-8"))
        self.hit.update(source="ripgrep", sub_source="line 1")
        located = self.bridge._verified_source(self.hit, query="目 标: anchor")
        self.assertIn("目 标: AnChOr", located["excerpt"])
        self.assertNotIn("BEGINNING", located["excerpt"])
        self.assertNotIn("UNVERIFIED PAYLOAD", located["excerpt"])
        self.assertEqual("literal_match", located["excerpt_kind"])
        self.assertEqual(text[:text.index("目 标")].count("\n") + 1, located["excerpt_line"])
        self.assertEqual(hashlib.sha256(self.note.read_bytes()).hexdigest(), located["source_sha256"])
        self.assertLessEqual(len(located["excerpt"]), 1200)
        self.assertTrue(located["excerpt_truncated"])

    def test_ripgrep_regex_line_hint_reads_local_line_and_labels_it_as_hint(self):
        text = HEADER + "BEGINNING\n" + ("x" * 2600) + "\n本机分隔 时间: 10:30\n最后一行。\n"
        self.note.write_bytes(text.replace("\n","\r\n").encode("utf-8"))
        line = text[:text.index("本机分隔")].count("\n") + 1
        self.hit.update(source="ripgrep", sub_source=f"line {line}")
        located = self.bridge._verified_source(self.hit, query=r"时间:\s+\d")
        self.assertEqual(("locator_line", line), (located["excerpt_kind"], located["excerpt_line"]))
        self.assertIn("本机分隔 时间: 10:30", located["excerpt"])
        self.assertNotIn("UNVERIFIED PAYLOAD", located["excerpt"])

    def test_no_local_anchor_or_valid_hint_keeps_the_original_head_excerpt(self):
        text = HEADER + "BEGINNING\n" + ("x" * 3000)
        self.note.write_text(text, encoding="utf-8")
        for source, hint in (("ripgrep","line 2"),("ripgrep","line 999"),("ripgrep","not a line"),
                             ("other","line 7")):
            with self.subTest(source=source, hint=hint):
                self.hit.update(source=source, sub_source=hint)
                located = self.bridge._verified_source(self.hit, query="absent")
                self.assertEqual((text.strip()[:1200],"head",None,True),
                                 (located["excerpt"],located["excerpt_kind"],located["excerpt_line"],located["excerpt_truncated"]))

    def test_public_cli_reports_literal_excerpt_from_local_bytes_not_locator(self):
        self.note.write_text(HEADER + "BEGINNING\n" + ("Z." * 1500) + "\n真实结论: 10:30\n", encoding="utf-8")
        (self.root / "scripts").mkdir()
        shutil.copyfile(SOURCE/"scripts/knowlp_query.py", self.root/"scripts/knowlp_query.py")
        locator = self.root/"mock_locator.py"
        locator.write_text("def knowlp_search(query, limit, engines):\n"
                           "    return {'hits': [{'path': 'fixture.md', 'snippet': 'UNVERIFIED PAYLOAD'}]}\n",
                           encoding="utf-8")
        config = _raw_config(self.root)
        config["memory"].update(knowlp_enabled=True, knowlp_module=str(locator), knowlp_python=sys.executable,
                                knowlp_graph_dir=str(self.runtime/"graph"))
        cfg_path = self.root/"config.json"
        cfg_path.write_text(json.dumps(config), encoding="utf-8")
        env = {"PATH":"/usr/bin:/bin","HOME":str(self.root),"TMPDIR":str(self.root),
               "PYTHONDONTWRITEBYTECODE":"1","PYTHONPATH":str(SOURCE/"src")}
        proc = subprocess.run([sys.executable,"-B","-m","xiaoba_agentos.cli","--config",str(cfg_path),
                               "memory-retrieve","真实结论:"],
                              cwd=self.root, env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        receipt = json.loads(proc.stdout)
        self.assertEqual("canonical_match", receipt["retrieval_status"])
        hit = receipt["hits"][0]
        self.assertEqual("literal_match", hit["excerpt_kind"])
        self.assertIn("真实结论: 10:30", hit["excerpt"])
        self.assertNotIn("UNVERIFIED PAYLOAD", proc.stdout)


if __name__ == "__main__":
    unittest.main()
