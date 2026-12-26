import fcntl
import multiprocessing
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch
from contextlib import contextmanager

from xiaoba_agentos.memory import KnowLPLocatorError, MemoryBridge
from xiaoba_agentos import review_flow
from xiaoba_agentos.index_generation import MARKER_NAME


def hold_runtime(directory, ready, release):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        ready.set()
        release.wait(5)
    finally:
        os.close(fd)


class PublicationOrderingTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.graph = self.root / "graph"
        self.graph.mkdir()
        self.runtime = self.root / "runtime"
        self.runtime.mkdir()
        self.cfg = SimpleNamespace(runtime_dir=self.runtime,
             memory={"knowlp_enabled": True, "knowlp_graph_dir": str(self.graph)})

    def test_other_process_holding_publication_lock_reports_retry_without_launch(self):
        c = multiprocessing.get_context("spawn")
        ready, release = c.Event(), c.Event()
        process = c.Process(target=hold_runtime, args=(str(self.runtime), ready, release))
        process.start()
        self.addCleanup(process.close)
        try:
            self.assertTrue(ready.wait(5))
            with patch.object(MemoryBridge, "_locator_hits") as locator:
                result = MemoryBridge(self.cfg).retrieve_with_receipt("fixture", purpose="diagnostic")
            locator.assert_not_called()
            self.assertEqual(result["retrieval_status"], "degraded")
            self.assertEqual(result["hits"], [])
            self.assertTrue(any("更新" in x for x in result["problems"]))
        finally:
            release.set()
            process.join(5)
            if process.is_alive():
                process.terminate()
                process.join(5)
        self.assertEqual(process.exitcode, 0)

    def test_interrupted_generation_rejects_retrieval_without_locator(self):
        (self.graph / MARKER_NAME).write_text("simulated interruption", encoding="utf8")
        with patch.object(MemoryBridge, "_locator_hits") as locator:
            result = MemoryBridge(self.cfg).retrieve_with_receipt("fixture", purpose="diagnostic")
        self.assertTrue(result["retrieval_status"] == "degraded" and not result["hits"])
        locator.assert_not_called()

    def test_uncoordinated_graph_change_during_read_rejects_mixed_result(self):
        graph_file = self.graph / "nodes.json"
        graph_file.write_text("before", encoding="utf-8")
        def read(*_):
            graph_file.write_text("another version", encoding="utf-8")
            return [], False, False
        with patch.object(MemoryBridge, "_locator_hits", side_effect=read):
            result = MemoryBridge(self.cfg).retrieve_with_receipt("fixture", purpose="diagnostic")
        self.assertEqual(result["retrieval_status"], "degraded")
        self.assertIn("检索期间", result["problems"][0])

    def test_publication_lock_precedes_sqlite_and_spans_settlement(self):
        events = []
        bridge = Mock()
        store = Mock()
        @contextmanager
        def lock():
            events.append("lock")
            yield
            events.append("unlock")
        @contextmanager
        def db(*_):
            events.append("begin")
            yield SimpleNamespace(settle=lambda path: events.append("settle") or {"path":path})
            events.append("commit")
        bridge._publication_lock.side_effect = lock
        bridge._publish_candidate_unlocked.side_effect = lambda *_: events.append("write") or {"path":"fixture.md"}
        store.publication_transaction.side_effect = db
        with patch.object(review_flow, "MemoryBridge", return_value=bridge):
            review_flow.publish_approved_candidate(self.cfg, store, "fixture", "fixture-sha")
        self.assertEqual(events, ["lock", "begin", "write", "settle", "commit", "unlock"])
        bridge.publish_candidate.assert_not_called()
