"""v1.6.33: an authorised real directory is handed to a file-read-only test node."""
import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from xiaoba_agentos.task_context import MaterialPathError, freeze_materials, material_digest
from xiaoba_review.agent_workspace import WorkspaceError
from xiaoba_review.resource_agy import AgyInteractiveResource
from xiaoba_review.resource_cli import CliWorklogResource
from xiaoba_review.workday import material_inventory, verify_worklog


class MaterialFileListTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        directory = self.root / "approved"
        directory.mkdir()
        self.directory = directory
        (directory / "nested").mkdir()
        (directory / "nested" / "具体笔记.md").write_text("SYNTHETIC_NOTE", encoding="utf-8")
        (directory / "other.txt").write_text("SYNTHETIC_SECOND", encoding="utf-8")
        (directory / ".git").mkdir()
        (directory / ".git" / "skip.txt").write_text("SYNTHETIC_EXCLUDED", encoding="utf-8")
        self.unapproved = self.root / "unapproved.txt"
        self.unapproved.write_text("SYNTHETIC_NOT_DECLARED", encoding="utf-8")
        workspace = self.root / "workspace"
        workspace.mkdir()
        self.source = {
            "kind": "review", "reviewer_id": "fixture-node", "source_ref": "fixture:isolated",
            "node": {"name": "Fixture", "entry": "/TEST/not-executed", "model": "synthetic"},
        }
        self.runner = CliWorklogResource(self.source, workspace)

    def card(self, path=None, digest=None):
        path = path or self.directory
        return {"assignment_id": "fixture-assignment", "task_id": "fixture-task", "step_code": "REVIEW-01",
                "receipt_contract": {"version": 2},
                "evidence_refs": [{"ref": str(path), "sha256": digest or material_digest(path)}]}

    def start_fixture(self, _directory, ticket, *_args):
        raw = ticket["card"].read_text()
        listing = raw.split("## 材料副本（只读）\n", 1)[1].split("\n当天文件不存在", 1)[0]
        lines = [line.removeprefix("- ") for line in listing.splitlines() if line.startswith("- ")]
        concrete, indexes = [], []
        for line in lines:
            path = Path(line.split(" · SHA-256 ", 1)[0])
            if path.name.startswith("材料索引-"):
                indexes.append(path)
                for row in path.read_text().splitlines():
                    concrete.append(Path(row.removeprefix("- ")))
            else:
                concrete.append(path)
        self.assertCountEqual(["具体笔记.md", "other.txt"], [p.name for p in concrete])
        self.assertTrue(all(p.is_file() and p.stat().st_mode & 0o222 == 0 for p in concrete))
        self.assertTrue(all(p.is_relative_to(self.runner.workspace.path) for p in concrete))
        self.assertNotIn(str(self.unapproved), listing)
        self.assertEqual({"SYNTHETIC_NOTE", "SYNTHETIC_SECOND"}, {p.read_text() for p in concrete})
        self.assertEqual(self.large, bool(indexes))
        selected = next(p for p in concrete if p.name.endswith(".md"))
        text = (ticket["header"] + "\n" + ticket["marker"] + "\n"
                + "任务ID: fixture-task\n步骤码: REVIEW-01\n状态: completed\n"
                + f"审查结论: PASS\n证据引用: {selected}\n审查类型: new_experience\n评分: 8\n"
                + "适用条件: synthetic content only\n---\n完成了两个测试文件的文件读取。\n"
                + ticket["done"] + "\n")
        ticket["log"].write_text(text)

    def run_card(self, *, index_pages):
        self.large = index_pages
        with patch.object(self.runner, "resource_identity", return_value={}), \
             patch.object(self.runner, "_start", side_effect=self.start_fixture), \
             patch.object(self.runner, "_wait", side_effect=lambda ticket, timeout: (
                 self.runner.workday.read(ticket), False)):
            result = self.runner.run(self.card())
        # The child is only a readable alias: no new digest, formal path, or
        # approval role is invented for the file inside the directory.
        self.assertEqual(result["evidence_refs"], [str(self.directory)])
        self.assertEqual(result["verdict"], "PASS")
        proof = result["execution_evidence"]["worklog"]
        verify_worklog(self.runner.workspace.path, proof)
        self.assertEqual(index_pages, bool(proof.get("material_indexes")))
        if index_pages:
            self.assertEqual(2, len(proof["material_indexes"]))

    def test_file_read_only_review_reads_nested_file_and_keeps_root_evidence(self):
        self.run_card(index_pages=False)

    def test_long_lists_are_paged_into_bound_readable_file_indexes(self):
        # A long test root must not consume the space for the first filename.
        # Require two pages even when the test runs under a short macOS TMPDIR.
        page_bytes = 210 + len(str(self.root).encode("utf-8"))
        with patch("xiaoba_review.workday.MATERIAL_INDEX_PAGE_BYTES", page_bytes):
            self.run_card(index_pages=True)

    def test_missing_or_empty_material_is_clear_before_launch(self):
        empty = self.root / "empty"
        empty.mkdir()
        with patch.object(self.runner, "resource_identity", return_value={}), \
             patch.object(self.runner, "_start") as start:
            for path, code, assignment in ((empty, "missing_materials", "empty-material"),
                                            (self.root / "absent", "material_missing", "absent-material")):
                with self.subTest(path=path.name), self.assertRaises(WorkspaceError) as error:
                    self.runner.run(dict(self.card(path, "0"*64), assignment_id=assignment))
                self.assertEqual(error.exception.code, code)
            start.assert_not_called()

    def test_unstaged_interactive_route_reports_missing_materials(self):
        alternate = AgyInteractiveResource(self.source, self.runner.workspace.root)
        with patch.object(alternate, "_turn") as turn, self.assertRaises(WorkspaceError) as error:
            alternate.run(self.card())
        self.assertEqual(error.exception.code, "missing_materials")
        turn.assert_not_called()

    def test_actual_git_linked_worktree_handoff_never_reads_or_copies_metadata(self):
        git = shutil.which("git")
        if not git:
            self.skipTest("local git is unavailable")
        main = self.root / "fixture-repo"
        main.mkdir()
        empty_template = self.root / "empty-git-template"
        empty_template.mkdir()
        linked = self.root / "fixture-worktree"
        env = {"PATH": os.defpath, "HOME": str(self.root), "LC_ALL": "C",
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"}

        def git_local(*args):
            subprocess.run([git, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                            "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={empty_template}", *args],
                           cwd=main, env=env, timeout=10, check=True, capture_output=True)

        git_local("init", "--quiet", "--initial-branch=fixture", f"--template={empty_template}")
        (main / "nested").mkdir()
        (main / "nested" / "具体笔记.md").write_text("SYNTHETIC_NOTE", encoding="utf-8")
        (main / "other.txt").write_text("SYNTHETIC_SECOND", encoding="utf-8")
        git_local("add", "--", "nested", "other.txt")
        git_local("commit", "--quiet", "-m", "fixture content")
        git_local("worktree", "add", "--quiet", "--detach", str(linked))
        self.assertTrue((main / ".git").is_dir())
        self.assertTrue((linked / ".git").is_file())

        real_open = open

        def open_ordinary_only(file, *args, **kwargs):
            if isinstance(file, (str, os.PathLike)):
                self.assertNotIn(".git", Path(file).parts)
            return real_open(file, *args, **kwargs)

        with patch("builtins.open", side_effect=open_ordinary_only):
            main_manifest, linked_manifest = freeze_materials([str(main), str(linked)])
            self.assertEqual(main_manifest["sha256"], linked_manifest["sha256"])
            self.directory = linked
            files, _ = material_inventory(linked)
            self.assertEqual(["other.txt", "nested/具体笔记.md"], [p.relative_to(linked).as_posix() for p in files])
            self.run_card(index_pages=False)
        self.assertFalse(list(self.runner.workspace.path.rglob(".git")))

    def test_legacy_pointer_inclusive_hash_is_not_silently_reaccepted(self):
        project = self.root / "pointer-project"
        project.mkdir()
        fake_pointer = b"gitdir: /synthetic-not-a-real-repository"
        note = b"synthetic ordinary source"
        (project / ".git").write_bytes(fake_pointer)
        (project / "source.txt").write_bytes(note)
        legacy = hashlib.sha256()
        for path, data in ((b".git", fake_pointer), (b"source.txt", note)):
            legacy.update(path + b"\0" + hashlib.sha256(data).hexdigest().encode() + b"\n")
        old_digest = legacy.hexdigest()
        frozen, = freeze_materials([str(project)])
        self.assertNotEqual(old_digest, frozen["sha256"])
        with patch.object(self.runner, "resource_identity", return_value={}), \
             patch.object(self.runner, "_start") as start, self.assertRaises(WorkspaceError) as refused:
            self.runner.run(self.card(project, old_digest))
        self.assertEqual("material_hash_mismatch", refused.exception.code)
        self.assertIn("重新声明", refused.exception.user_message)
        start.assert_not_called()
        self.assertFalse(list(self.runner.workspace.path.rglob(".git")))

    def test_metadata_paths_links_and_metadata_only_trees_are_refused_at_both_boundaries(self):
        flat = self.root / "flat"
        flat.mkdir()
        (flat / ".git").write_text("synthetic private metadata marker", encoding="utf-8")
        metadata = self.root / "metadata-directory"
        (metadata / ".git").mkdir(parents=True)
        (metadata / ".git" / "config").write_text("synthetic metadata", encoding="utf-8")
        linked = self.root / "metadata-link"
        linked.mkdir()
        (linked / ".git").symlink_to(metadata / ".git", target_is_directory=True)
        hardlinked = self.root / "metadata-hardlink"
        hardlinked.mkdir()
        os.link(flat / ".git", hardlinked / ".git")
        cases = ((flat / ".git", "missing_materials"),
                 (metadata / ".git", "missing_materials"),
                 (metadata / ".git" / "config", "missing_materials"),
                 (metadata, "missing_materials"),
                 (linked, "material_symlink"),
                 (hardlinked, "missing_materials"))
        for source, code in cases:
            with self.subTest(source=str(source.relative_to(self.root))):
                with self.assertRaises(MaterialPathError) as frozen:
                    freeze_materials([str(source)])
                self.assertEqual(code, frozen.exception.code)
                with self.assertRaises(WorkspaceError) as staged:
                    material_inventory(source)
                self.assertEqual(code, staged.exception.code)


if __name__ == "__main__":
    unittest.main()
