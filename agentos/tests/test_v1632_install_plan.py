"""M02: installation preview and database version safety, using disposable fixtures only."""
import io
import json
import plistlib
import sqlite3
import stat
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from fixtures_review import _raw_config
from xiaoba_agentos import cli
from xiaoba_agentos.store import EventStore
from xiaoba_agentos.store_events import DatabaseInitializationError


class InstallPlanAndSchemaGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve() / "小八 & macOS"
        self.root.mkdir()
        self.home = Path(self.tmp.name).resolve() / "测试用户"
        self.home.mkdir()
        self.patch_home = patch("pathlib.Path.home", return_value=self.home)
        self.patch_home.start()
        self.addCleanup(self.patch_home.stop)
        raw = _raw_config(self.root)
        raw["integrations"]["node_command"] = str(self.root / "bin & tools" / "node")
        self.config = self.root / "示例 & config.json"
        self.config.write_text(json.dumps(raw), encoding="utf-8")
        template = self.root / "launchd" / "com.xiaoba.agentos.plist.template"
        template.parent.mkdir()
        original = Path(__file__).resolve().parents[1] / "launchd" / template.name
        template.write_bytes(original.read_bytes())
        self.db = EventStore(self.root / "runtime" / "agentos.sqlite3")

    def _cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["--config", str(self.config), *args])
        return code, json.loads(out.getvalue()) if out.getvalue() else None, err.getvalue()

    def _snapshot(self):
        return {
            str(p.relative_to(self.root)): (
                stat.S_IMODE(p.stat().st_mode), p.read_bytes() if p.is_file() else None
            )
            for p in self.root.rglob("*")
        }

    def _seed(self, version, *, current_tables=False):
        if current_tables:
            self.db.initialize()
        self.db.path.parent.mkdir(exist_ok=True)
        with closing(sqlite3.connect(self.db.path)) as conn:
            conn.execute("PRAGMA journal_mode=DELETE").fetchone()
            conn.execute("CREATE TABLE IF NOT EXISTS preserved_fixture(id INTEGER PRIMARY KEY)")
            conn.execute("INSERT INTO preserved_fixture VALUES (1)")
            conn.execute(f"PRAGMA user_version={version}")
            conn.commit()
        self.db.path.chmod(0o640)

    def test_preview_does_not_create_database_plist_logs_or_locks(self):
        before = self._snapshot()
        with patch.object(EventStore, "initialize", side_effect=AssertionError("no database writes")), \
             patch.object(cli.subprocess, "run", side_effect=AssertionError("no subprocesses")):
            code, report, _ = self._cli("install-plan")
        self.assertEqual(code, 0)
        self.assertTrue(report["ok"])
        self.assertIsNone(report["path"])
        plist = plistlib.loads(report["plist"].encode())
        self.assertEqual(plist["Label"], "com.xiaoba.agentos")
        self.assertEqual(plist["EnvironmentVariables"]["XIAOBA_CONFIG"], str(self.config))
        self.assertEqual(plist["WorkingDirectory"], str(self.root))
        self.assertEqual(before, self._snapshot())
        self.assertEqual(list(self.home.iterdir()), [])

    def test_explicit_export_creates_one_file_and_never_overwrites(self):
        output = self.root / "preview.plist"
        before = self._snapshot()
        code, report, _ = self._cli("install-plan", "--output", str(output))
        self.assertEqual(code, 0)
        self.assertEqual(output.read_text(encoding="utf-8"), report["plist"])
        after = self._snapshot()
        self.assertEqual(set(after) - set(before), {"preview.plist"})
        self.assertEqual({k: after[k] for k in before}, before)
        code, report, _ = self._cli("install-plan", "--output", str(output))
        self.assertEqual(code, 1)
        self.assertFalse(report["ok"])
        self.assertEqual(after, self._snapshot())

    def test_preview_keeps_existing_plist_and_legacy_database_byte_exact(self):
        self._seed(6)
        old_plist = self.root / "artifacts" / "com.xiaoba.agentos.plist"
        old_plist.parent.mkdir()
        old_plist.write_bytes(b"existing fixture")
        before = self._snapshot()
        code, report, _ = self._cli("install-plan")
        self.assertEqual(code, 0)
        self.assertTrue(report["ok"])
        self.assertEqual(before, self._snapshot())

    def test_advice_view_does_not_initialize_absent_legacy_or_current_database(self):
        before = self._snapshot()
        self.assertEqual(self._cli("memory-advice-view")[0], 1)
        self.assertEqual(before, self._snapshot())
        self._seed(6)
        before = self._snapshot()
        self.assertEqual(self._cli("memory-advice-view")[0], 1)
        self.assertEqual(before, self._snapshot())
        self.db.initialize(allow_migration=True)
        with closing(sqlite3.connect(self.db.path)) as conn:
            conn.execute("PRAGMA journal_mode=DELETE").fetchone()
        before = self._snapshot()
        code, report, _ = self._cli("memory-advice-view")
        self.assertEqual(code, 0)
        self.assertTrue(report["ok"])
        self.assertEqual(before, self._snapshot())

    def test_normal_cli_does_not_migrate_legacy_database(self):
        self._seed(6)
        before = self._snapshot()
        code, _, err = self._cli("init")
        self.assertEqual(code, 2)
        self.assertIn("需要迁移", err)
        self.assertIn("--backup-database", err)
        self.assertEqual(before, self._snapshot())

    def test_future_database_refused_at_store_and_installer_entry_points(self):
        self._seed(8, current_tables=True)
        before = self._snapshot()
        with self.assertRaisesRegex(DatabaseInitializationError, "高于"):
            self.db.initialize()
        with patch.object(cli, "_install_service", side_effect=AssertionError("installer not invoked")):
            for argv in (["init"], ["install-service"], ["install-service", "--backup-database"]):
                with self.subTest(argv=argv):
                    code, _, err = self._cli(*argv)
                    self.assertEqual(code, 2)
                    self.assertIn("高于", err)
        self.assertEqual(before, self._snapshot())

    def test_string_database_paths_work_for_read_only_and_version_guard(self):
        path = self.root / "runtime # % 中文" / "state.sqlite3"
        string_store = EventStore(str(path))
        string_store.initialize(allow_migration=False)
        with string_store.read_only() as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 7)
        self.assertTrue(string_store.validate_initialization(allow_migration=False))
        self.assertTrue(string_store.schema_status()["ok"])

    def test_new_database_initializes_and_current_database_remains_usable(self):
        self.assertEqual(self._cli("init")[0], 0)
        self.assertTrue(self.db.schema_status()["ok"])
        self.assertEqual(self._cli("init")[0], 0)
        self.assertEqual(self.db.schema_status()["current_version"], 7)

    def test_runner_and_demo_do_not_initialize_the_formal_database(self):
        self._seed(6)
        before = self._snapshot()
        with patch.object(cli, "_build_runner_app", return_value={"ok": True}):
            self.assertEqual(self._cli("install-runner")[0], 0)
        self.assertEqual(before, self._snapshot())
        with patch.object(cli, "Orchestrator") as mock:
            mock.return_value.run_once.return_value = {"status": "completed"}
            code, report, _ = self._cli("demo")
        self.assertEqual(code, 0)
        self.assertEqual(Path(report["database"]), self.db.path.parent / "demo" / self.db.path.name)
        after = self._snapshot()
        self.assertEqual({k: after[k] for k in before}, before)
