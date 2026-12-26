"""v1.6.32 regression fixtures: locator health and graph integrity."""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from xiaoba_agentos.memory import MemoryBridge

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
BUILDER = importlib.util.spec_from_file_location("v1632_index_fixture", SCRIPTS / "build_knowlp_index.py")
assert BUILDER and BUILDER.loader
MODULE = importlib.util.module_from_spec(BUILDER)
BUILDER.loader.exec_module(MODULE)


class RetrievalEnvelopeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.locator = self.root / "mock_locator.py"
        self.bridge = MemoryBridge(SimpleNamespace(
            project_dir=SCRIPTS.parent,
            runtime_dir=self.root / "runtime",
            memory={
                "knowlp_enabled": True,
                "knowlp_python": sys.executable,
                "knowlp_module": str(self.locator),
                "knowlp_graph_dir": str(self.root / "graph"),
                "obsidian_vault": str(self.root),
            },
        ))

    def write_locator(self, body):
        self.locator.write_text("def knowlp_search(query, limit, engines):\n    " + body, encoding="utf-8")

    def _seed_valid_graph(self):
        graph = self.root / "graph"
        graph.mkdir(parents=True, exist_ok=True)
        (graph / "dual_graph.json").write_text('{"prerequisite": {}, "similarity": {}}', encoding="utf-8")
        (graph / "meta_index.json").write_text("[]", encoding="utf-8")

    def test_error_and_invalid_envelopes_are_not_a_miss_or_healthy(self):
        for response in (
            "{'error': 'PRIVATE backend details'}", "['bad']",
            "{'hits': None}", "{'hits': ['bad']}", "{'other': 1}",
            "{'hits': [{'title': 'path missing'}]}",
        ):
            with self.subTest(response=response):
                self.write_locator(f"return {response}\n")
                receipt = self.bridge.retrieve_with_receipt("synthetic", purpose="diagnostic")
                self.assertEqual("degraded", receipt["retrieval_status"])
                self.assertEqual([], receipt["hits"])
                self.assertNotIn("PRIVATE backend details", json.dumps(receipt))
        # Static probe rejects missing graph files without invoking the locator script.
        self.assertFalse(self.bridge.probe()["ok"])

    def test_explicit_legacy_error_is_not_promoted_to_success(self):
        self.write_locator(
            "import sys\n    print('  [KnowLP] Error: PRIVATE backend details', file=sys.stderr)"
            "\n    return {'hits': []}\n"
        )
        receipt = self.bridge.retrieve_with_receipt("synthetic", purpose="diagnostic")
        self.assertEqual("degraded", receipt["retrieval_status"])
        self.assertNotIn("PRIVATE backend details", json.dumps(receipt))
        self.assertFalse(self.bridge.probe()["ok"])

    def test_true_empty_result_and_benign_warning_keep_compatibility(self):
        self.write_locator(
            "import sys\n    print('legacy informational warning', file=sys.stderr)"
            "\n    return {'hits': [], 'engines_used': []}\n"
        )
        receipt = self.bridge.retrieve_with_receipt("synthetic", purpose="diagnostic")
        self.assertEqual("miss", receipt["retrieval_status"])
        self._seed_valid_graph()
        probe = self.bridge.probe()
        self.assertTrue(probe["ok"])
        self.assertEqual("static", probe["mode"])
        self.assertEqual(0, probe["hit_count"])

    def test_mixed_legacy_result_retains_only_the_verified_source(self):
        (self.root / "fixture.md").write_text(
            '---\nid: "fixture"\nstatus: "active"\n---\n\n## Fixture\n',
            encoding="utf-8",
        )
        self.write_locator(
            "return {'hits': ['bad', {'snippet': 'discard'}, {'path': 'fixture.md'}], 'total': 3}\n"
        )
        receipt = self.bridge.retrieve_with_receipt("synthetic", purpose="diagnostic")
        self.assertEqual("canonical_match", receipt["retrieval_status"])
        self.assertEqual(["fixture.md"], [hit["path"] for hit in receipt["hits"]])
        self._seed_valid_graph()
        probe = self.bridge.probe()
        self.assertTrue(probe["ok"])
        self.assertEqual("static", probe["mode"])
        self.assertEqual(0, probe["hit_count"])

    def test_failing_child_and_decoder_dont_echo_diagnostics(self):
        self._seed_valid_graph()
        cases = [
            subprocess.TimeoutExpired(["PRIVATE argv"], 1),
            OSError("PRIVATE path failure"),
            subprocess.CompletedProcess([], 0, "[]", ""),
            subprocess.CompletedProcess([], 0, '{"error":"PRIVATE"}', ""),
            subprocess.CompletedProcess([], 1, "", "PRIVATE stderr"),
        ]
        for result in cases:
            with self.subTest(result=type(result).__name__):
                kwargs = {"side_effect": result} if isinstance(result, Exception) else {"return_value": result}
                with patch("xiaoba_agentos.memory.subprocess.run", **kwargs):
                    probe = self.bridge.probe()
                    receipt = self.bridge.retrieve_with_receipt("synthetic", purpose="diagnostic")
                if isinstance(result, Exception) or result.returncode != 0:
                    self.assertFalse(probe["ok"])
                self.assertEqual("degraded", receipt["retrieval_status"])
                self.assertNotIn("PRIVATE", json.dumps([receipt, probe]))


class GraphValidationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.vault = Path(temp.name)

    def note(self, location, node_id, parent, children=()):
        path = self.vault / f"{location}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        links = "".join(f"- [[{child}]]\n" for child in children)
        path.write_text(
            f'---\nid: "{node_id}"\nparent: "{parent}"\nstatus: "active"\n---\n\n{links}',
            encoding="utf-8",
        )

    def test_disconnected_cycle_with_correct_edge_count_is_rejected(self):
        self.note("root", "root", "")
        self.note("a", "a", "b", ("b",))
        self.note("b", "b", "a", ("a",))
        result = MODULE.diagnose(self.vault)
        self.assertEqual(result["links"], result["expected_links"])
        self.assertFalse(result["ok"])
        self.assertEqual(
            {"a.md", "b.md"}, {p["note"] for p in result["problems"] if p["kind"] == "unreachable_node"}
        )
        with self.assertRaisesRegex(RuntimeError, "从根笔记不可达"):
            MODULE.build(self.vault)

    def test_equal_titles_in_distinct_directories_do_not_overwrite_graph_keys(self):
        self.note("root", "root", "", ("a/repeat", "b/repeat"))
        self.note("a/repeat", "child-a", "root")
        self.note("b/repeat", "child-b", "root")
        result = MODULE.diagnose(self.vault)
        self.assertFalse(result["ok"])
        self.assertEqual({"duplicate_graph_name"}, {p["kind"] for p in result["problems"]})
        with self.assertRaisesRegex(RuntimeError, "文件名重复"):
            MODULE.build(self.vault)

    def test_valid_tree_retains_stem_keyed_artifact_shape(self):
        self.note("root", "root-id", "", ("nested/child",))
        self.note("nested/child", "child-id", "root-id")
        self.assertTrue(MODULE.diagnose(self.vault)["ok"])
        self.assertEqual({"root": ["child"]}, MODULE.build(self.vault)["dual_graph.json"]["prerequisite"])


if __name__ == "__main__":
    unittest.main()
