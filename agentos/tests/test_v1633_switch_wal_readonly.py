"""Read-only switch inspection uses real WAL semantics on a synthetic database."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from test_switch_release import Fixture, switch


class SwitchWalReadOnlyTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="xb-wal-switch-")
        self.addCleanup(temporary.cleanup)
        self.fixture = Fixture(Path(temporary.name))
        self.layout = self.fixture.layout
        self.database = self.layout.database
        with closing(sqlite3.connect(self.database)) as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")

    def test_closed_wal_preflight_only_permits_sqlite_coordination_files(self):
        sidecars = {
            str(self.database.with_name(self.database.name + suffix).relative_to(self.fixture.root))
            for suffix in ("-wal", "-shm")
        }
        baseline = self.fixture.whole_tree()
        self.assertTrue(set(baseline).isdisjoint(sidecars))
        for command in (switch.plan, switch.preflight, switch.readback):
            report = command(self.layout, self.fixture.system)
            self.assertTrue(report["ok"], report)
            self.assertEqual(report["writes_performed"], 0)
            actual = self.fixture.whole_tree()
            self.assertEqual({key: value for key, value in actual.items() if key not in sidecars}, baseline)
        self.assertFalse(any(call[0] == "launchctl" for call in self.fixture.system.calls))

    def test_preflight_rejects_a_running_task_committed_in_wal_not_in_main_file(self):
        baseline = self.database.read_bytes()
        with closing(sqlite3.connect(self.database)) as writer:
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("INSERT INTO tasks (status, attempts) VALUES ('running', 1)")
            before_commit = switch.preflight(self.layout, self.fixture.system)
            self.assertTrue(before_commit["ok"], before_commit)
            writer.commit()
            self.assertEqual(baseline, self.database.read_bytes())
            self.assertGreater(self.database.with_name(self.database.name + "-wal").stat().st_size, 0)
            after_commit = switch.preflight(self.layout, self.fixture.system)
            self.assertFalse(after_commit["ok"], after_commit)
            self.assertIn("queue is not idle: unfinished=1", after_commit["error"])
            self.assertEqual(after_commit["writes_performed"], 0)
            self.assertEqual(baseline, self.database.read_bytes())
        self.assertFalse(any(call[0] == "launchctl" for call in self.fixture.system.calls))


if __name__ == "__main__":
    unittest.main()
