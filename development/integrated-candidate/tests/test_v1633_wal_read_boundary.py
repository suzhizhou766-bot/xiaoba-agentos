"""M02: read committed WAL state without application writes or implicit migration."""
import io
import json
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


class WalReadBoundaryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        user_home = patch("pathlib.Path.home", return_value=self.home)
        user_home.start()
        self.addCleanup(user_home.stop)
        self.store = EventStore(self.root / "runtime" / "agentos.sqlite3")
        self.store.initialize()
        raw = _raw_config(self.root)
        raw["integrations"]["node_command"] = str(self.root / "bin" / "node")
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps(raw), encoding="utf-8")
        template = self.root / "launchd" / "com.xiaoba.agentos.plist.template"
        template.parent.mkdir()
        template.write_bytes((Path(__file__).resolve().parents[1] / "launchd" / template.name).read_bytes())

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["--config", str(self.config), *args])
        return code, out.getvalue(), err.getvalue()

    def runtime_names(self):
        return {p.name for p in self.store.path.parent.iterdir()}

    def main_file(self):
        p = self.store.path
        return p.read_bytes(), stat.S_IMODE(p.stat().st_mode)

    def test_install_plan_does_not_create_sidecars_for_closed_wal(self):
        before = self.runtime_names()
        self.assertNotIn("agentos.sqlite3-wal", before)
        self.assertNotIn("agentos.sqlite3-shm", before)
        before_main = self.main_file()
        with patch.object(EventStore, "read_only", side_effect=AssertionError("preview never opens a database")):
            code, out, _ = self.cli("install-plan")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["ok"])
        self.assertEqual(self.runtime_names(), before)
        self.assertEqual(self.main_file(), before_main)

    def test_read_only_health_can_open_closed_wal_without_app_writes(self):
        before = self.runtime_names()
        self.assertNotIn("agentos.sqlite3-wal", before)
        self.assertNotIn("agentos.sqlite3-shm", before)
        before_main = self.main_file()
        no_writer = AssertionError("read-only advice must never initialize or open a writer")
        with patch.object(EventStore, "initialize", side_effect=no_writer), patch.object(EventStore, "connect", side_effect=no_writer):
            code, out, _ = self.cli("memory-advice-view")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["ok"])
        self.assertEqual(self.main_file(), before_main)
        self.assertTrue(self.runtime_names() - before <= {"agentos.sqlite3-wal", "agentos.sqlite3-shm"},
                        "only SQLite coordination sidecars may appear")

    def test_query_only_sees_committed_rows_that_are_not_yet_checkpointed(self):
        before_main = self.main_file()
        with closing(sqlite3.connect(self.store.path)) as writer:
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("CREATE TABLE example_material (note TEXT)")
            writer.execute("INSERT INTO example_material VALUES ('普通示例')")
            writer.commit()
            self.assertEqual(self.main_file(), before_main)
            with self.store.read_only() as reader:
                self.assertEqual(reader.execute("PRAGMA query_only").fetchone()[0], 1)
                self.assertEqual(reader.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                self.assertEqual(reader.execute("SELECT note FROM example_material").fetchone()[0], "普通示例")
                with self.assertRaises(sqlite3.OperationalError):
                    reader.execute("CREATE TEMP TABLE should_not_be_created (n INT)")
            self.assertEqual(self.main_file(), before_main)

    def test_future_schema_committed_only_in_wal_still_refuses_install_and_init(self):
        baseline = self.main_file()
        supported = self.store.DATABASE_SCHEMA_VERSION
        self.assertEqual(int.from_bytes(baseline[0][60:64], "big"), supported)
        with closing(sqlite3.connect(self.store.path)) as writer:
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute(f"PRAGMA user_version={supported + 1}")
            writer.commit()
            self.assertEqual(self.main_file(), baseline)
            self.assertGreater(self.store.path.with_name(self.store.path.name + "-wal").stat().st_size, 0)
            before = self.runtime_names()
            with self.assertRaisesRegex(DatabaseInitializationError, "高于"):
                self.store.validate_initialization(allow_migration=True)
            with patch.object(cli, "_install_service", side_effect=AssertionError("no install, no backup")), \
                    patch.object(EventStore, "_migration_lock", side_effect=AssertionError("no migration lock")):
                for args in (("init",), ("install-service", "--backup-database")):
                    rc, _, err = self.cli(*args)
                    self.assertEqual(rc, 2)
                    self.assertIn("高于", err)
            self.assertEqual(self.runtime_names(), before)
            self.assertEqual(self.main_file(), baseline)
            self.assertEqual(writer.execute("PRAGMA user_version").fetchone()[0], supported + 1)
