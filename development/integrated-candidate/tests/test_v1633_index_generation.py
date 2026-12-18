"""M11 interruption/verification fixtures. No production graph or Vault."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from xiaoba_agentos.index_generation import (
    GRAPH_ARTIFACTS, MARKER_NAME, GenerationError, generation_pending, generation_write,
)

BUILDER = Path(__file__).resolve().parents[1] / "scripts" / "build_knowlp_index.py"
INTERRUPT = """
import os, runpy, sys
script = sys.argv.pop(1)
real_replace = os.replace
def interrupted(source, target, *args, **kwargs):
    real_replace(source, target, *args, **kwargs)
    if os.path.basename(target) == 'dual_graph.json':
        os._exit(93)
os.replace = interrupted
sys.argv[0] = script
runpy.run_path(script, run_name='__main__')
"""


class GenerationFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.vault = self.root / "vault"
        self.graph = self.root / "graph"
        self.vault.mkdir()
        self._write_vault()
        self.marker = self.graph / MARKER_NAME

    def _write_vault(self, child=False):
        note = '---\nid: "root"\nparent: ""\nstatus: "active"\n---\n\n# Root\n'
        if child:
            (self.vault / "child.md").write_text(
                '---\nid: "child"\nparent: "root"\nstatus: "active"\n---\n\nFixture Child\n',
                encoding="utf-8",
            )
            note += "\n- [[child]]\n"
        (self.vault / "root.md").write_text(note, encoding="utf-8")

    def run_builder(self, *flags, interrupt=False):
        call = ["-c", INTERRUPT, str(BUILDER)] if interrupt else [str(BUILDER)]
        return subprocess.run(
            [sys.executable, "-B", "-I", *call, "--vault", str(self.vault), "--graph-dir", str(self.graph), *flags],
            cwd=self.root, env={"HOME": str(self.root), "TMPDIR": str(self.root), "PATH": "/usr/bin:/bin"},
            capture_output=True, text=True, timeout=15, check=False,
        )

    def assert_build_ok(self, *flags):
        done = self.run_builder(*flags)
        self.assertEqual(0, done.returncode, done.stderr + done.stdout)
        return done

    def _artifact_bytes(self):
        return {name: (self.graph / name).read_bytes() for name in GRAPH_ARTIFACTS}

    def test_process_exit_between_real_artifact_replacements_requires_verified_rebuild(self):
        self.assert_build_ok()
        old = self._artifact_bytes()
        self._write_vault(child=True)
        done = self.run_builder(interrupt=True)
        self.assertEqual(93, done.returncode, done.stderr + done.stdout)
        self.assertTrue(generation_pending(self.graph))
        mixed = self._artifact_bytes()
        self.assertNotEqual(old["dual_graph.json"], mixed["dual_graph.json"])
        self.assertEqual(old["meta_index.json"], mixed["meta_index.json"])
        previous_marker = self.marker.read_bytes(), self.marker.stat().st_ino
        self.assertNotEqual(0, self.run_builder("--verify").returncode)
        self.assertEqual(previous_marker, (self.marker.read_bytes(), self.marker.stat().st_ino))
        self.assertEqual(mixed, self._artifact_bytes())
        self.assert_build_ok()
        self.assert_build_ok("--verify")
        self.assertFalse(generation_pending(self.graph))
        self.assertEqual(set(GRAPH_ARTIFACTS), {p.name for p in self.graph.iterdir()})

    def test_read_only_verify_works_while_parent_holds_a_valid_mark(self):
        self.assert_build_ok()
        old = self._artifact_bytes()
        with generation_write(self.graph):
            marker = self.marker.read_bytes(), self.marker.stat().st_ino
            self.assert_build_ok("--verify")
            self.assertEqual(marker, (self.marker.read_bytes(), self.marker.stat().st_ino))
            self.assertEqual(old, self._artifact_bytes())
            self.assertTrue(generation_pending(self.graph))
        self.assertFalse(generation_pending(self.graph))

    def test_other_writer_cannot_replace_or_remove_a_live_mark(self):
        self.assert_build_ok()
        with generation_write(self.graph):
            marker = self.marker.read_bytes(), self.marker.stat().st_ino
            self.assertNotEqual(0, self.run_builder().returncode)
            self.assertEqual(marker, (self.marker.read_bytes(), self.marker.stat().st_ino))
        self.assertFalse(generation_pending(self.graph))

    def test_corrupt_and_symlink_markers_are_not_adopted_or_removed(self):
        self.assert_build_ok()
        artifacts = self._artifact_bytes()
        self.marker.write_bytes(b"unrelated note contents")
        self.marker.chmod(0o600)
        previous = self.marker.stat().st_ino
        self.assertTrue(generation_pending(self.graph))
        self.assertNotEqual(0, self.run_builder().returncode)
        self.assertEqual(b"unrelated note contents", self.marker.read_bytes())
        self.assertEqual(previous, self.marker.stat().st_ino)
        self.assertEqual(artifacts, self._artifact_bytes())

        self.marker.unlink()
        target = self.root / "unrelated.txt"
        target.write_bytes(b"unrelated marker target")
        self.marker.symlink_to(target)
        self.assertTrue(generation_pending(self.graph))
        self.assertNotEqual(0, self.run_builder().returncode)
        self.assertTrue(self.marker.is_symlink())
        self.assertEqual(b"unrelated marker target", target.read_bytes())
        self.assertEqual(artifacts, self._artifact_bytes())

    def test_replacement_marker_is_preserved_at_successful_owner_exit(self):
        self.assert_build_ok()
        foreign = self.graph / ".foreign_marker"
        with self.assertRaises(GenerationError):
            with generation_write(self.graph):
                foreign.write_bytes(b"unknown marker")
                os.replace(foreign, self.marker)
        self.assertEqual(b"unknown marker", self.marker.read_bytes())
        self.assertTrue(generation_pending(self.graph))

    def test_missing_output_does_not_clear_marker(self):
        with self.assertRaises(FileNotFoundError):
            with generation_write(self.graph):
                self.assertTrue(generation_pending(self.graph))
        self.assertTrue(generation_pending(self.graph))
        self.assert_build_ok()
        self.assertFalse(generation_pending(self.graph))

    def test_pending_observer_makes_no_changes(self):
        self.assertFalse(generation_pending(self.graph))
        self.assertFalse(self.graph.exists())
        with patch.object(Path, "lstat", side_effect=PermissionError):
            self.assertTrue(generation_pending(self.graph))
        self.assertFalse(self.graph.exists())


    def test_legacy_cli_sync_recovers_default_graph_generation_without_note_changes(self):
        import hashlib
        import json
        import shutil
        from fixtures_review import _raw_config
        from xiaoba_agentos import content_notes

        source = BUILDER.parents[1]
        root = self.root.resolve()
        (root / "runtime").mkdir()
        locator = self.graph / "runtime" / "fixture_locator.py"
        locator.parent.mkdir(parents=True)
        locator.write_text("def knowlp_search(query, limit, engines):\n    return {'hits': []}\n", encoding="utf-8")
        for rel in ("scripts/build_knowlp_index.py", "scripts/knowlp_query.py", "src/xiaoba_agentos/index_generation.py"):
            destination = root / rel
            destination.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(source / rel, destination)
        skills, knowledge = root / "skills/index.json", root / "knowledge/index.json"
        for path in (skills, knowledge):
            path.parent.mkdir()
            path.write_text('{"schema_version":1,"entries":[]}', encoding="utf-8")
        value_file = knowledge.parent / "fixture.md"
        value_file.write_bytes(b"synthetic value")
        knowledge.write_text(json.dumps({"schema_version": 1, "entries": [{
            "id": "fixture", "path": str(value_file), "index_mode": "semantic_source",
            "sha256": hashlib.sha256(value_file.read_bytes()).hexdigest(),
        }]}), encoding="utf-8")
        cfg = _raw_config(root)
        cfg["memory"].update(knowlp_enabled=True, knowlp_module=str(locator.resolve()), knowlp_python=sys.executable)
        cfg["skills"] = {"root_dir": str(skills.parent), "index_path": str(skills), "max_selected": 1}
        cfg["knowledge"] = {"index_path": str(knowledge), "allowed_roots": [str(knowledge.parent)]}
        config = root / "config.json"
        config.write_text(json.dumps(cfg), encoding="utf-8")
        for rel, identifier, parent, links in (
            ("root.md", "root", "", ["20_能力与技能", "50_资产与索引"]),
            ("20_能力与技能.md", "capabilities", "root", []),
            ("50_资产与索引.md", "assets", "root", ["50_资产与索引/价值文件索引"]),
        ):
            (self.vault / rel).write_text(content_notes.render({
                "id": identifier, "parent": parent, "authority": True, "type": "branch",
                "title": identifier, "body": "fixture", "children": links,
            }), encoding="utf-8")
        for generated in content_notes.derived_notes(skills, skills.parent, knowledge):
            path = self.vault / generated["path"]
            path.parent.mkdir(exist_ok=True)
            path.write_text(generated["text"], encoding="utf-8")

        def invoke(*args):
            run = subprocess.run(
                [sys.executable, "-B", "-m", "xiaoba_agentos.cli", "--config", str(config), *args],
                cwd=root, env={"HOME": str(root), "TMPDIR": str(root), "PATH": "/usr/bin:/bin",
                               "PYTHONPATH": str(source / "src"), "PYTHONDONTWRITEBYTECODE": "1"},
                capture_output=True, text=True, timeout=20,
            )
            self.assertTrue(run.stdout, run.stderr)
            return run.returncode, json.loads(run.stdout)

        def snapshot():
            return {str(p.relative_to(self.vault)): (p.stat().st_ino, p.stat().st_mtime_ns,
                                                    hashlib.sha256(p.read_bytes()).hexdigest())
                    for p in self.vault.rglob("*.md")}

        with self.assertRaisesRegex(RuntimeError, "synthetic interruption"):
            with generation_write(self.graph):
                (self.graph / "dual_graph.json").write_text("{}", encoding="utf-8")
                raise RuntimeError("synthetic interruption")
        before = snapshot()
        marker_bytes = self.marker.read_bytes(), self.marker.stat().st_ino
        self.graph.chmod(0o750)
        graph_mode = self.graph.stat().st_mode
        code, value = invoke("memory-retrieve", "fixture")
        self.assertEqual((1, "degraded"), (code, value["retrieval_status"]))
        code, value = invoke("content-notes-sync", "--verify")
        self.assertEqual((1, True, []), (code, value.get("index_generation_pending"), value["written"]))
        self.assertEqual(marker_bytes, (self.marker.read_bytes(), self.marker.stat().st_ino))
        code, value = invoke("content-notes-sync")
        self.assertEqual(0, code, value)
        self.assertTrue(value["index_rebuilt"])
        self.assertFalse(generation_pending(self.graph))
        self.assertEqual(before, snapshot())
        self.assertEqual(graph_mode, self.graph.stat().st_mode)
        self.assertTrue(all((self.graph / name).is_file() for name in GRAPH_ARTIFACTS))
        code, value = invoke("memory-retrieve", "fixture")
        self.assertEqual((0, "miss"), (code, value["retrieval_status"]))


if __name__ == "__main__":
    unittest.main()
