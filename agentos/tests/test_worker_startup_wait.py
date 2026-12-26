"""Startup timing regressions with synthetic releases and a monotonic clock."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_switch_release import FakeSystem, Fixture, switch, write


class Clock:
    def __init__(self):
        self.value = 1000.0

    def monotonic(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds


class DelayedWorker(FakeSystem):
    """Reproduce launchd registration before the Worker writes its ready state."""

    def __init__(self, layout, clock, delays, wrong_manifest=False):
        super().__init__(layout)
        self.clock = clock
        self.delays = iter(delays)
        self.pending = None
        self.wrong_manifest = wrong_manifest
        self.record_worker(100)

    def registered(self, layout):
        return self.pending is not None or super().registered(layout)

    def command(self, argv):
        if argv[:2] == ["launchctl", "bootout"]:
            self.pending = None
        if argv[:2] != ["launchctl", "bootstrap"]:
            return super().command(argv)
        self.calls.append(argv)
        self.next_pid += 1
        self.pending = self.next_pid, self.clock.value + next(self.delays)
        return subprocess.CompletedProcess(argv, 0, "", "")

    def wait(self, predicate, reason, timeout=45):
        def poll():
            if self.pending and self.clock.value >= self.pending[1]:
                pid, _ = self.pending
                self.pending = None
                self.record_worker(pid)
                if self.wrong_manifest and pid == 201:
                    state = json.loads(self.layout.worker.read_bytes())
                    state["manifest_fingerprint"] = "0" * 64
                    write(self.layout.worker, switch.encoded(state))
            return predicate()

        return switch.System.wait(self, poll, reason, timeout=timeout)


class WorkerStartupWaitTest(unittest.TestCase):
    def run_switch(self, delays, *, fault_after_ready=False, wrong_manifest=False):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        fixture = Fixture(Path(scratch.name))
        clock = Clock()
        system = DelayedWorker(fixture.layout, clock, delays, wrong_manifest)
        ticket = switch.preflight(fixture.layout, system, now=lambda: 1000.)
        self.assertTrue(ticket["ok"], ticket)

        def fail_after_ready(phase):
            if fault_after_ready and phase == "start_worker":
                raise switch.SwitchError("synthetic interruption after worker start")

        with patch.object(switch.time, "monotonic", clock.monotonic), patch.object(switch.time, "sleep", clock.sleep):
            result = switch.apply(fixture.layout, ticket, system, now=lambda: 1000., fault=fail_after_ready)
        active = switch.load(fixture.layout.index)["current_release"]
        return result, active

    def test_new_worker_ready_after_66_seconds(self):
        result, active = self.run_switch([66, 1])
        self.assertTrue(result["activated"], result)
        self.assertEqual("v9.0.1", active)
        elapsed = result["worker_startup"]["new"]["readiness_seconds"]
        self.assertGreaterEqual(elapsed, 66.)
        self.assertLess(elapsed, 67.)

    def test_previous_worker_can_take_66_seconds_after_undo(self):
        result, active = self.run_switch([1, 66], fault_after_ready=True)
        self.assertFalse(result["activated"], result)
        self.assertTrue(result["rollback"]["ok"], result)
        self.assertEqual("v9.0.0", active)
        info = result["worker_startup"]["previous"]
        self.assertTrue(info["ready"])
        self.assertGreaterEqual(info["readiness_seconds"], 66.)
        self.assertLess(info["readiness_seconds"], 67.)

    def test_worker_at_deadline_or_later_is_not_activated(self):
        for delay in (120, 121):
            with self.subTest(delay=delay):
                result, active = self.run_switch([delay, 1])
                self.assertFalse(result["activated"], result)
                self.assertIn("new worker did not become ready", result["error"])
                self.assertFalse(result["worker_startup"]["new"]["ready"])
                self.assertTrue(result["rollback"]["ok"], result)
                self.assertEqual("v9.0.0", active)

    def test_wrong_manifest_is_rejected_even_with_more_time(self):
        result, active = self.run_switch([66, 1], wrong_manifest=True)
        self.assertFalse(result["activated"], result)
        self.assertIn("new worker did not become ready", result["error"])
        self.assertTrue(result["rollback"]["ok"], result)
        self.assertEqual("v9.0.0", active)
