import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/run_parallel_suites.py"


def load_runner_module():
    spec = importlib.util.spec_from_file_location("run_parallel_suites_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class ParallelPredecessorTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "repo"
        docs = self.source / "development/integrated-candidate/docs"
        docs.mkdir(parents=True)
        self.manifest_bytes = b'{"algorithm":"sha256","files":{}}\n'
        self.bound = hashlib.sha256(self.manifest_bytes).hexdigest()
        (docs / "DEPLOYMENT.json").write_text(
            json.dumps({"from_source_manifest_sha256": self.bound}), encoding="utf-8"
        )
        self.releases = self.root / "releases"
        self.releases.mkdir()
        self.runner = load_runner_module()
        self.addCleanup(self.temp.cleanup)

    def write_release(self, name, payload=None):
        manifest = self.releases / name / "agentos/SOURCE_MANIFEST.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_bytes(self.manifest_bytes if payload is None else payload)
        return manifest.parent

    def test_matches_exactly_one_release(self):
        expected = self.write_release("v2.0.2")
        info = self.runner.resolve_predecessor(self.source, releases_root=self.releases, environ={})
        self.assertEqual({"path": str(expected), "source": "auto", "reason": None}, info)

    def test_no_match_reports_reason_and_does_not_set_path(self):
        self.write_release("v2.0.1", b"other")
        info = self.runner.resolve_predecessor(self.source, releases_root=self.releases, environ={})
        self.assertIsNone(info["path"])
        self.assertEqual("auto", info["source"])
        self.assertIn("no release matches", info["reason"])

    def test_existing_environment_is_preserved(self):
        supplied = "/tmp/already-selected/agentos"
        with patch.dict(os.environ, {"XIAOBA_TEST_PREDECESSOR": supplied}, clear=False):
            info = self.runner.resolve_predecessor(self.source, releases_root=self.releases)
        self.assertEqual({"path": supplied, "source": "env", "reason": None}, info)


if __name__ == "__main__":
    unittest.main()
