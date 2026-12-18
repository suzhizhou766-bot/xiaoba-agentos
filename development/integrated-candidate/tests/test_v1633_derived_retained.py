from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from xiaoba_agentos import retained


class DerivedNotesInterruptedClaimTest(unittest.TestCase):
    def test_only_known_content_directories_are_scanned_without_touching_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            vault = Path(d).resolve() / "vault"
            vault.mkdir()
            paths = []
            ignored = vault / "off-scope" / ".unrelated.md.123.rollback"
            for p in (vault / "20_能力与技能" / ".demo.md.123.rollback",
                      vault / "50_资产与索引" / ".价值文件索引.md.123.rollback", ignored):
                p.parent.mkdir()
                p.write_text("fixture", encoding="utf-8")
                before = p.stat().st_ino
                paths.append((p, before))
            cfg = SimpleNamespace(memory={"obsidian_vault": str(vault)})
            objects, _, problems = retained.scan_retained(cfg)
            self.assertEqual(problems, [])
            found = {item["retained_path"] for item in objects}
            self.assertEqual(found, {str(p) for p, _ in paths if p != ignored})
            for p, inode in paths:
                self.assertEqual(p.stat().st_ino, inode)
                self.assertEqual(p.read_text(encoding="utf-8"), "fixture")

    def test_root_branch_interrupted_claim_is_discovered_but_other_root_objects_are_not(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            vault = root / "vault"
            vault.mkdir()
            runtime = root / "runtime"
            runtime.mkdir()
            exact = vault / ".20_能力与技能.md.149.rollback"
            unrelated = vault / ".用户笔记.md.149.rollback"
            similar_name = vault / ".20_能力与技能.md.extra.149.rollback"
            for path in (exact, unrelated, similar_name):
                path.write_bytes(b"unchanged fixture")
            before = {p.name: (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes()) for p in vault.iterdir()}
            cfg = SimpleNamespace(runtime_dir=runtime, memory={"obsidian_vault": str(vault)})
            report = retained.collect(cfg)
            self.assertEqual(str(vault / "20_能力与技能.md"), report["discovery_exact_note"])
            self.assertNotIn(str(vault), report["discovery_scope"])
            self.assertEqual({str(exact)}, {entry["retained_path"] for entry in report["objects"]})
            exact_note = vault / "20_能力与技能.md"
            self.assertTrue(retained._within_scope(str(exact), report["discovery_scope"], exact_note))
            for p in (unrelated, similar_name):
                self.assertFalse(retained._within_scope(str(p), report["discovery_scope"], exact_note))
            self.assertEqual(before, {p.name: (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes()) for p in vault.iterdir()})


if __name__ == "__main__":
    unittest.main()
