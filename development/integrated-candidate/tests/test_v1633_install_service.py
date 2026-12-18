"""Real installer/rollback orchestration against a fake launchd/Runner and disposable files."""
from contextlib import ExitStack
from pathlib import Path
import plistlib
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from fixtures_review import _config
from test_install_service_no_backup import PREFLIGHT_READY
from xiaoba_agentos import cli
from xiaoba_agentos.config import file_identity


class FakeLaunchd:
    def __init__(self, fixture):
        self.f = fixture
        self.state = "old"
        self.bootstraps = 0
        self.commands = []
        self.stop_rollback_rc = 0
        self.bootstrap_new_rc = 0
        self.bootstrap_old_rc = 0
        self.new_worker = "fresh"
        self.old_worker = "fresh"
        self.inspect_unknown = False
        self.inspect_unknown_when_stopping = False
        self.drift_new_plist = False
        self.leave_worker_on_bootout = False
        self.orphan = False
        self.during_start = 0.0

    def __call__(self, args, **_):
        def result(rc=0, out="", err=""):
            return subprocess.CompletedProcess(args, rc, out, err)
        if args[:1] == ["/usr/bin/plutil"]:
            return result()
        if args[:1] == ["/bin/ps"]:
            if self.state == "absent" and not self.orphan:
                return result()
            runner = {"old": 1001, "new": 1002, "restored": 1003, "absent": 1}[self.state]
            worker = runner + 10
            actual = f"{worker} {runner} /TEST/python -m xiaoba_agentos.cli --config {self.f.config.path} run"
            if self.state == "new" and self.new_worker == "duplicate":
                actual += f"\n{worker + 90} {runner} /TEST/python -m xiaoba_agentos.cli --config {self.f.config.path} run"
            return result(out=actual)
        if args[:1] != ["/bin/launchctl"]:
            raise AssertionError(args[0])
        verb = args[1]
        self.commands.append((verb, self.state))
        if verb == "print":
            if self.inspect_unknown or (self.inspect_unknown_when_stopping and self.state == "absent"):
                return result(1, err="permission denied")
            if self.state == "absent":
                return result(113, err='Could not find service "com.xiaoba.agentos" in domain for user gui: 501')
            runner = {"old": 1001, "new": 1002, "restored": 1003}[self.state]
            return result(out=f"\tpath = {self.f.plist}\n\tprogram = {self.f.runner}\n\tstate = running\n\tpid = {runner}\n")
        if verb == "bootout":
            if self.state == "new" and self.stop_rollback_rc:
                return result(self.stop_rollback_rc, err="stop refused")
            self.state = "absent"
            self.orphan = self.leave_worker_on_bootout
            return result()
        if verb == "bootstrap":
            self.bootstraps += 1
            self.during_start = time.time()
            if self.bootstraps == 1:
                if self.drift_new_plist:
                    self.f.plist.write_bytes(b"newer user edit")
                if self.bootstrap_new_rc:
                    return result(self.bootstrap_new_rc, err="new bootstrap refused")
                self.state = "new"
            else:
                if self.bootstrap_old_rc:
                    return result(self.bootstrap_old_rc, err="old bootstrap refused")
                self.state = "restored"
            return result()
        raise AssertionError(verb)

    def runtime(self, _):
        mode = self.new_worker if self.state == "new" else self.old_worker
        pid = 1002 + 10 if self.state == "new" else 1003 + 10
        return {"ok": True, "pid": pid, "started_at": self.during_start if mode != "stale" else 1.0,
                "process_generation": f"{pid}:fixture", "config_path": str(self.f.config.path),
                "config_sha256": self.f.config.config_sha256 if mode != "wrong_config" else "f" * 64,
                "database_path": str(self.f.config.database_path),
                "database_identity": file_identity(self.f.config.database_path)}


class InstallReadbackTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name).resolve()
        self.config = _config(self.root)
        self.config.database_path.parent.mkdir()
        self.config.database_path.write_bytes(b"synthetic database; no migrations executed")
        self.store = Mock()
        self.plist = self.root / "Library/LaunchAgents/com.xiaoba.agentos.plist"
        self.plist.parent.mkdir(parents=True)
        self.runner = self.root / ("Applications/" + cli.RUNNER_APP_NAME + "/Contents/MacOS/" + cli.RUNNER_EXECUTABLE_NAME)
        self.rendered = self.root / "rendered/com.xiaoba.agentos.plist"
        self.rendered.parent.mkdir()
        self.original = self.payload("old")
        self.new = self.payload("new")
        self.plist.write_bytes(self.original)
        self.plist.chmod(0o640)
        self.rendered.write_bytes(self.new)
        self.fake = FakeLaunchd(self)

    def payload(self, note):
        return plistlib.dumps({"Label": "com.xiaoba.agentos", "ProgramArguments": [str(self.runner)],
                               "EnvironmentVariables": {"XIAOBA_CONFIG": str(self.config.path),
                                                        "XIAOBA_PROJECT_DIR": str(self.config.project_dir / "launchd/worker")},
                               "TestNote": note})

    def run_install(self):
        patches = (
            patch.object(Path, "home", return_value=self.root),
            patch.object(cli, "doctor", return_value=dict(PREFLIGHT_READY, ok=True)),
            patch.object(cli, "_render_launchagent", return_value=self.rendered),
            patch.object(cli, "_verify_runner_app", return_value={"ok": True}),
            patch.object(cli, "_prepare_database_for_install", return_value=None),
            patch.object(cli, "_worker_runtime_status", side_effect=self.fake.runtime),
            patch.object(cli, "_INSTALL_START_TIMEOUT", 0.0),
            patch.object(subprocess, "run", side_effect=self.fake),
        )
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            return cli._install_service(self.config, self.store)

    def leftovers(self):
        return list((self.config.runtime_dir / "backups/launchd").glob("failed-install-*.plist"))

    def test_success_requires_fresh_identity_and_unique_runner_child(self):
        result = self.run_install()
        self.assertEqual(result["status"], "installed_and_running")
        self.assertEqual(result["runtime"]["pid"], 1012)
        self.assertEqual(self.plist.read_bytes(), self.new)
        self.assertEqual(self.fake.state, "new")
        self.assertEqual(self.leftovers(), [])

    def test_stale_worker_not_success_and_verified_rollback_restores_bits_and_mode(self):
        self.fake.new_worker = "stale"
        with self.assertRaisesRegex(RuntimeError, "已回滚"):
            self.run_install()
        self.assertEqual(self.plist.read_bytes(), self.original)
        self.assertEqual(self.plist.stat().st_mode & 0o777, 0o640)
        self.assertEqual(self.fake.state, "restored")
        self.assertEqual(self.fake.bootstraps, 2)
        self.assertEqual([p.read_bytes() for p in self.leftovers()], [self.new])

    def test_bootstrap_success_without_old_ready_cannot_claim_rollback_success(self):
        self.fake.new_worker = "wrong_config"
        self.fake.old_worker = "stale"
        with self.assertRaisesRegex(RuntimeError, "rollback_incomplete.*未证实就绪") as caught:
            self.run_install()
        self.assertNotIn("已回滚", str(caught.exception))
        self.assertEqual(self.plist.read_bytes(), self.original)
        self.assertEqual(self.fake.bootstraps, 2)

    def test_failed_bootout_leaves_installed_bytes_in_place(self):
        self.fake.new_worker = "stale"
        self.fake.stop_rollback_rc = 5
        with self.assertRaisesRegex(RuntimeError, "rollback_incomplete.*停止失败") as caught:
            self.run_install()
        self.assertNotIn("已回滚", str(caught.exception))
        self.assertEqual(self.plist.read_bytes(), self.new)
        self.assertEqual(self.fake.bootstraps, 1)
        self.assertEqual(self.leftovers(), [])

    def test_duplicate_worker_leaves_plist_and_processes_for_human_check(self):
        self.fake.new_worker = "duplicate"
        with self.assertRaisesRegex(RuntimeError, "rollback_incomplete.*重复"):
            self.run_install()
        self.assertEqual(self.plist.read_bytes(), self.new)
        self.assertEqual(self.fake.bootstraps, 1)
        self.assertNotIn(("bootout", "new"), self.fake.commands)

    def test_unknown_launchctl_state_does_not_move_or_install_anything(self):
        self.fake.inspect_unknown = True
        with self.assertRaisesRegex(RuntimeError, "无法核实 LaunchAgent"):
            self.run_install()
        self.assertEqual(self.plist.read_bytes(), self.original)
        self.assertEqual(self.fake.commands, [("print", "old")])
        self.store.initialize.assert_not_called()

    def test_unknown_service_after_bootout_is_not_an_absence(self):
        self.fake.inspect_unknown_when_stopping = True
        with self.assertRaisesRegex(RuntimeError, "无法核实 LaunchAgent"):
            self.run_install()
        self.assertEqual(self.plist.read_bytes(), self.original)
        self.assertEqual(self.fake.bootstraps, 0)
        self.store.initialize.assert_not_called()

    def test_bootstrap_refusal_with_concurrent_plist_edit_does_not_replace_edit(self):
        self.fake.drift_new_plist = True
        self.fake.bootstrap_new_rc = 5
        with self.assertRaisesRegex(RuntimeError, "rollback_incomplete.*其他操作替换"):
            self.run_install()
        self.assertEqual(self.plist.read_bytes(), b"newer user edit")
        self.assertEqual(self.leftovers(), [])

    def test_bootstrap_old_refusal_is_incomplete_even_after_original_plist_restored(self):
        self.fake.bootstrap_new_rc = 5
        self.fake.bootstrap_old_rc = 5
        with self.assertRaisesRegex(RuntimeError, "rollback_incomplete.*原服务重启失败"):
            self.run_install()
        self.assertEqual(self.plist.read_bytes(), self.original)
        self.assertEqual(self.fake.state, "absent")
