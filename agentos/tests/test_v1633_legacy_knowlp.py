import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

BRIDGE = Path(__file__).resolve().parents[1] / "scripts" / "knowlp_query.py"
SPEC = importlib.util.spec_from_file_location("v1633_locator_bridge", BRIDGE)
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)

LEGACY = """
import sys
def _search_knowlp(query, limit):
    return []
def _search_ripgrep(query, limit):
    raise AssertionError("must not call the legacy full-text adapter")
ENGINE_MAP = {"knowlp": _search_knowlp, "ripgrep": _search_ripgrep}
def knowlp_search(query, limit, engines):
    assert engines == ["knowlp"], engines
    if query == "graph-error":
        print("[KnowLP] Error: raw diagnostic not for the user", file=sys.stderr)
    return {"hits": [{"path": "graph.md", "score": 0.4}] if query == "graph-hit" else [],
            "engines_used": ["knowlp"] if query == "graph-hit" else []}
"""


class LegacyLocatorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.legacy = self.root / "knowlp_mcp.py"
        self.legacy.write_text(LEGACY, encoding="utf-8")

    def invoke(self, query, reply=None, failure=None, *, module=None):
        out, err = io.StringIO(), io.StringIO()
        argv = [str(BRIDGE), "--module", str(module or self.legacy),
                "--vault", str(self.vault), "--graph-dir", str(self.root / "graph"),
                "--query", query, "--limit", "6"]
        with (patch.object(sys, "argv", argv), patch.dict(os.environ),
              patch.object(mod.subprocess, "run", return_value=reply, side_effect=failure) as runner,
              redirect_stdout(out), redirect_stderr(err)):
            original_path = sys.path[:]
            try:
                rc = mod.main()
            finally:
                sys.path[:] = original_path
        return rc, out.getvalue(), err.getvalue(), runner

    @staticmethod
    def result(code, stdout="", stderr=""):
        return subprocess.CompletedProcess([], code, stdout, stderr)

    def event(self):
        return json.dumps({"type": "match", "data": {
            "path": {"text": str(self.vault / "时间:记录.md")},
            "lines": {"text": "计划: 10:30\u2028复核: 11:00\n"}, "line_number": 4
        }}, ensure_ascii=False) + "\n"

    def test_true_no_hit_is_not_degraded(self):
        rc, out, err, _ = self.invoke("nothing", self.result(1))
        self.assertEqual((rc, err, json.loads(out)["hits"]), (0, "", []))

    def test_exit_error_process_missing_and_timeout_never_become_a_miss(self):
        for reply, failure in ((self.result(2, self.event(), "private command output"), None),
                               (None, FileNotFoundError("raw private path")),
                               (None, subprocess.TimeoutExpired([], 15))):
            with self.subTest(failure=failure, exit_code=getattr(reply, "returncode", None)):
                rc, out, err, _ = self.invoke("nothing", reply, failure)
                self.assertEqual((rc, out, err), (2, "", "knowlp_backend_error\n"))

    def test_partial_good_graph_hit_survives_full_text_failure(self):
        rc, out, err, _ = self.invoke("graph-hit", self.result(2, "", "private command output"))
        self.assertEqual((rc, err), (0, "knowlp_partial_failure\n"))
        self.assertEqual([x["path"] for x in json.loads(out)["hits"]], ["graph.md"])

    def test_graph_error_with_full_text_result_marks_degraded(self):
        rc, out, err, _ = self.invoke("graph-error", self.result(0, self.event()))
        self.assertEqual((rc, err), (0, "knowlp_partial_failure\n"))
        self.assertEqual(json.loads(out)["hits"][0]["path"], "时间:记录.md")

    def test_colons_and_unicode_line_separator_preserved(self):
        rc, out, err, run = self.invoke("计划", self.result(0, self.event()))
        self.assertEqual((rc, err), (0, ""))
        hit = json.loads(out)["hits"][0]
        self.assertEqual(hit["path"], "时间:记录.md")
        self.assertEqual(hit["sub_source"], "line 4")
        self.assertEqual(hit["snippet"], "计划: 10:30\u2028复核: 11:00")
        argv = run.call_args.args[0]
        self.assertIn("--json", argv)
        self.assertIn("--no-config", argv)
        self.assertEqual(argv[-3:], ["-e", "计划", str(self.vault)])

    def test_custom_locator_contract_unchanged(self):
        module = self.root / "other.py"
        module.write_text("def knowlp_search(query, limit, engines):\n"
                          "    assert engines == ['knowlp', 'ripgrep']\n"
                          "    return {'hits': [{'path': 'custom.md'}]}\n", encoding="utf-8")
        rc, out, err, run = self.invoke("custom", module=module)
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(json.loads(out)["hits"], [{"path": "custom.md"}])
        run.assert_not_called()

    def test_invalid_json_stream_is_degraded(self):
        rc, out, err, _ = self.invoke("nothing", self.result(0, "{bad json"))
        self.assertEqual((rc, out, err), (2, "", "knowlp_backend_error\n"))


if __name__ == "__main__":
    unittest.main()
