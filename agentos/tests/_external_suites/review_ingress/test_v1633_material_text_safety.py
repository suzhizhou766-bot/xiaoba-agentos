"""Local, synthetic checks of staged material security and compatibility."""
import base64
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from xiaoba_agentos.task_context import material_digest
from xiaoba_review.agent_workspace import WorkspaceError
from xiaoba_review.resource_cli import CliWorklogResource


class MaterialTextSafetyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "workspace").mkdir()
        self.runner = CliWorklogResource({
            "kind": "review", "reviewer_id": "synthetic", "source_ref": "fixture:synthetic",
            "node": {"name": "Fixture", "entry": "/TEST/not-executed", "model": "synthetic"},
        }, self.root / "workspace")

    def fixture(self, name, body):
        source = self.root / name
        source.write_text(body, encoding="utf-8")
        return {"material_files": [{"path": str(source), "sha256": material_digest(source)}]}

    def test_text_rejections_have_no_path_or_content_and_never_launch(self):
        sentinel = "SYNTHETIC_MATERIAL_NOT_A_CREDENTIAL"
        for suffix in (".md", ".py", ".diff"):
            with self.subTest(suffix=suffix):
                name = "fixture-note" + suffix
                materials = self.fixture(name, sentinel)
                with patch("xiaoba_agentos.task_context._looks_like_task_credential",
                           side_effect=lambda text: sentinel in text) as check, \
                     patch.object(self.runner, "resource_identity", return_value={}), \
                     patch.object(self.runner, "_start") as start, \
                     self.assertRaises(WorkspaceError) as denied:
                    self.runner.run_task("synthetic-" + suffix, "WORK-01", "Read the fixture", materials)
                self.assertEqual("material_sensitive", denied.exception.code)
                self.assertNotIn(sentinel, str(denied.exception))
                self.assertNotIn(name, denied.exception.user_message)
                self.assertTrue(any(call.args == (sentinel,) for call in check.call_args_list))
                start.assert_not_called()
                self.assertFalse(list(self.runner.workspace.path.rglob("材料/" + name)))

    def test_plain_text_technical_prose_still_stages_exact_read_only_copy(self):
        text = "通过 Keychain 管理凭据；不要把授权头写进日志。"
        materials = self.fixture("documentation.md", text)
        record = self.runner.workspace.begin("work", "benign-doc", materials)
        source, = self.runner._stage_materials(record, materials)
        self.assertEqual(text, source.read_text(encoding="utf-8"))
        self.assertEqual(0, source.stat().st_mode & 0o222)

    def test_source_and_diff_can_still_be_staged_with_benign_technical_examples(self):
        for name, body in (("example.py", "key_name = 'EXAMPLE_SETTING'\n"),
                           ("example.diff", "+ print('synthetic fixture')\n")):
            with self.subTest(name=name):
                materials = self.fixture(name, body)
                record = self.runner.workspace.begin("work", "benign-code-" + name, materials)
                staged, = self.runner._stage_materials(record, materials)
                self.assertEqual(body, staged.read_text(encoding="utf-8"))

    def test_marked_diff_does_not_export_private_key_shaped_test_data(self):
        # This is only base64 of a sentence, not any cryptographic key.
        payload = base64.b64encode(b"synthetic plain text fixture only").decode()
        body = "\n".join(("@@ -1,2 +1 @@", "-"+ "-----BEGIN " + "PRIVATE KEY-----",
                          "-"+payload, "+removed local calibration data", ""))
        materials = self.fixture("old-values.diff", body)
        record = self.runner.workspace.begin("work", "old-values", materials)
        with self.assertRaises(WorkspaceError) as denied:
            self.runner._stage_materials(record, materials)
        self.assertEqual("material_sensitive", denied.exception.code)
        self.assertNotIn(payload, denied.exception.user_message)

    def test_tagged_unicode_diff_is_inspected_as_text(self):
        sentinel = "synthetic_text_fixture"
        path = self.root / "tagged.diff"
        path.write_bytes(sentinel.encode("utf-16"))
        materials = {"material_files": [{"path": str(path), "sha256": material_digest(path)}]}
        record = self.runner.workspace.begin("work", "tagged-unicode", materials)
        with patch("xiaoba_agentos.task_context._looks_like_task_credential",
                   side_effect=lambda text: text == sentinel) as check, \
             self.assertRaises(WorkspaceError) as denied:
            self.runner._stage_materials(record, materials)
        self.assertEqual("material_sensitive", denied.exception.code)
        check.assert_called_once_with(sentinel)

    def test_binary_media_copy_keeps_exact_bytes_but_opaque_source_stops(self):
        data = b"\x89PNG\r\n\x1a\n\0" + b"synthetic" * 20000
        for file, accepted in (("synthetic.png", True), ("synthetic.py", False)):
            with self.subTest(file=file):
                path = self.root / file
                path.write_bytes(data)
                materials = {"material_files": [{"path": str(path), "sha256": material_digest(path)}]}
                record = self.runner.workspace.begin("work", file, materials)
                with patch("xiaoba_agentos.task_context._looks_like_task_credential") as check:
                    if accepted:
                        staged, = self.runner._stage_materials(record, materials)
                        self.assertEqual(data, staged.read_bytes())
                    else:
                        with self.assertRaises(WorkspaceError) as denied:
                            self.runner._stage_materials(record, materials)
                        self.assertEqual("missing_materials", denied.exception.code)
                    check.assert_not_called()

    def test_directory_uses_frozen_legacy_digest_and_only_stages_inspected_bytes(self):
        tree = self.root / "text-files"
        (tree / "a-subfolder").mkdir(parents=True)
        entries = {"z.py": "harmless example", "a-subfolder/b.py": "another example"}
        for relative, body in entries.items():
            (tree / relative).write_text(body, encoding="utf-8")
        legacy = hashlib.sha256()
        for relative, body in entries.items():
            legacy.update(relative.encode() + b"\0" + hashlib.sha256(body.encode()).hexdigest().encode() + b"\n")
        self.assertEqual(legacy.hexdigest(), material_digest(tree))
        materials = {"material_files": [{"path": str(tree), "sha256": legacy.hexdigest()}]}
        record = self.runner.workspace.begin("work", "directory-stability", materials)
        staged, = self.runner._stage_materials(record, materials)
        self.assertEqual(legacy.hexdigest(), material_digest(staged))
        self.assertEqual(entries, {str(p.relative_to(staged)): p.read_text() for p in staged.rglob("*.py")})

    def test_stage_copy_must_keep_the_checked_digest(self):
        materials = self.fixture("source.py", "ordinary authorised source")
        record = self.runner.workspace.begin("work", "bytes-binding", materials)
        with patch("xiaoba_review.resource_cli.shutil.copy2",
                   side_effect=lambda _, target: target.write_text("different harmless text")), \
             self.assertRaises(WorkspaceError) as denied:
            self.runner._stage_materials(record, materials)
        self.assertEqual("material_hash_mismatch", denied.exception.code)
        self.assertFalse(list(self.runner.workspace.path.rglob("材料/source.py")))


if __name__ == "__main__":
    unittest.main()
