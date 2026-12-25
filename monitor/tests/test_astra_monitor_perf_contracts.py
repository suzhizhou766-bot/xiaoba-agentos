"""Astra review §4.2 Monitor & ReviewModule performance/safety contracts."""
from __future__ import annotations

import concurrent.futures
import http.server
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

MONITOR = Path(__file__).resolve().parents[1]
if MONITOR.name == "xiaoba_monitor_shared":
    core = MONITOR.parent.parent
    module_roots = [core / "src", core / "tests", MONITOR]
else:
    development = MONITOR.parent / "development"
    core = development / "integrated-candidate"
    module_roots = [core / "src", core / "tests", development / "review-ingress", MONITOR]
sys.path[:0] = [str(p) for p in module_roots]

import test_card51_scoring as scoring_fixtures  # noqa: E402
from monitor_core import config as cfg, logs  # noqa: E402
from monitor_core.modules import overview as ov  # noqa: E402
from monitor_core.modules.review import ReviewModule  # noqa: E402
from monitor_core.web import Context  # noqa: E402
from test_monitor import free_port  # noqa: E402
from xiaoba_agentos.store import EventStore  # noqa: E402


class _SplitEndpointBackend:
    """Backend supporting /api/health, /api/summary, /api/state and CSRF rotation."""

    def __init__(self, support_new_endpoints: bool = True, config_sha256: str | None = None):
        self.port = free_port()
        self.support_new = support_new_endpoints
        self.config_sha256 = config_sha256
        self.csrf = "csrf-gen-1"
        self.rotate_between_fetch_and_post = False
        self.hits = []
        backend = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, code: int, payload: dict):
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                backend.hits.append(("GET", self.path))
                if self.path == "/api/health" and backend.support_new:
                    payload = {"ok": True, "release": "v2.0-test"}
                    if backend.config_sha256 is not None:
                        payload["config_sha256"] = backend.config_sha256
                    return self._reply(200, payload)
                if self.path == "/api/summary" and backend.support_new:
                    return self._reply(
                        200,
                        {
                            "ok": True,
                            "total": 1,
                            "holds": 0,
                            "release": "v2.0-test",
                            "updated": "now",
                            "sync": {"ok": True, "state": "synced", "at": "now"},
                            "reviews": [{"task_id": "a" * 36, "stage": "delivery", "decision": "approve", "created_at": 10}],
                            "items": [
                                {
                                    "task_id": "11111111-2222-3333-4444-555555555555",
                                    "title": "轻量摘要条目",
                                    "stage": "delivery",
                                    "status": "pending_delivery_review",
                                    "status_label": "待初审",
                                    "created_at": 1,
                                    "updated_at": 2,
                                }
                            ],
                        },
                    )
                if self.path == "/api/state":
                    issued_csrf = backend.csrf
                    if backend.rotate_between_fetch_and_post:
                        backend.rotate_between_fetch_and_post = False
                        backend.csrf = "csrf-rotated-mid-flight"
                    return self._reply(
                        200,
                        {
                            "ok": True,
                            "csrf": issued_csrf,
                            "total": 1,
                            "holds": 0,
                            "reviews": [],
                            "sync": {"ok": True, "state": "synced"},
                            "items": [],
                        },
                    )
                return self._reply(404, {"error": "not found"})

            def do_POST(self):
                backend.hits.append(("POST", self.path, self.headers.get("X-Review-CSRF")))
                expected_origin = f"http://127.0.0.1:{backend.port}"
                if self.headers.get("Origin") != expected_origin or self.headers.get("X-Review-CSRF") != backend.csrf:
                    return self._reply(403, {"ok": False, "error": "forbidden"})
                return self._reply(200, {"ok": True, "state": "synced"})

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class MonitorPerfContractTests(unittest.TestCase):
    def _make_review_module(self, root: Path, port: int) -> ReviewModule:
        config = cfg.load(
            root / "none.json",
            {
                "port": free_port(),
                "agentos_project": str(root),
                "agentos_config": str(root / "agentos.json"),
                "run_dir": str(root / "run"),
                "log": {"dir": str(root / "logs")},
                "review": {"port": port, "script": "missing-server.py"},
            },
        )
        ctx = Context(config, logs.setup(None), config["port"])
        return ReviewModule(ctx, manage=False)

    def test_review_module_uses_health_and_summary_and_rotates_cached_csrf_on_403(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backend = _SplitEndpointBackend(support_new_endpoints=True)
            self.addCleanup(backend.close)
            mod = self._make_review_module(root, backend.port)

            self.assertTrue(mod._alive())
            self.assertIsNone(mod._cached_csrf)
            self.assertEqual([("GET", "/api/health")], backend.hits)

            backend.hits.clear()
            summary = mod.queue_summary()
            self.assertTrue(summary["online"])
            self.assertEqual(1, summary["pending"])
            self.assertEqual([("GET", "/api/summary")], backend.hits)
            self.assertIsNone(mod._cached_csrf)

            # First state() populates server-side _cached_csrf while stripping csrf from client payload.
            backend.hits.clear()
            code, state_payload = mod.state()
            self.assertEqual(200, code)
            self.assertNotIn("csrf", state_payload)
            self.assertEqual((backend.port, "csrf-gen-1"), mod._cached_csrf)

            # Subsequent _post reuses _cached_csrf without extra GET /api/state!
            backend.hits.clear()
            code, sync_res = mod._post("/api/sync", {}, timeout=5)
            self.assertEqual(200, code)
            self.assertTrue(sync_res["ok"])
            self.assertEqual([("POST", "/api/sync", "csrf-gen-1")], backend.hits)

            # Backend rotates CSRF (e.g., after restart) -> _post auto-refreshes once on 403 and succeeds.
            backend.csrf = "csrf-gen-2"
            backend.hits.clear()
            code, sync_res2 = mod._post("/api/sync", {}, timeout=5)
            self.assertEqual(200, code)
            self.assertTrue(sync_res2["ok"])
            self.assertEqual(
                [
                    ("POST", "/api/sync", "csrf-gen-1"),
                    ("GET", "/api/state"),
                    ("POST", "/api/sync", "csrf-gen-2"),
                ],
                backend.hits,
            )

    def test_review_module_falls_back_cleanly_on_legacy_404_backend(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = _SplitEndpointBackend(support_new_endpoints=False)
            self.addCleanup(legacy.close)
            mod = self._make_review_module(root, legacy.port)

            self.assertTrue(mod._alive())
            summary = mod.queue_summary()
            self.assertTrue(summary["online"])
            self.assertEqual((legacy.port, "csrf-gen-1"), mod._cached_csrf)

    def test_alive_verifies_config_sha256_and_cold_post_retries_once_on_midflight_rotation(self):
        import hashlib

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_file = root / "agentos.json"
            cfg_file.write_text('{"runtime_dir": "/tmp/r"}\n', encoding="utf-8")
            real_sha = hashlib.sha256(cfg_file.read_bytes()).hexdigest()

            backend = _SplitEndpointBackend(support_new_endpoints=True, config_sha256="0" * 64)
            self.addCleanup(backend.close)
            mod = self._make_review_module(root, backend.port)

            # Impostor/mismatched config_sha256 on port must be rejected by _alive()!
            self.assertFalse(mod._alive())
            backend.config_sha256 = real_sha
            self.assertTrue(mod._alive())

            # Cold _post (mod._cached_csrf is initially None) where backend rotates CSRF right after first fetch:
            self.assertIsNone(mod._cached_csrf)
            backend.rotate_between_fetch_and_post = True
            backend.hits.clear()
            code, res = mod._post("/api/sync", {}, timeout=5)
            self.assertEqual(200, code)
            self.assertTrue(res["ok"])
            self.assertEqual((backend.port, "csrf-rotated-mid-flight"), mod._cached_csrf)

    def test_monitor_snapshot_runs_review_queue_outside_lock_and_coalesces_polls(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            runtime = root / "runtime"
            runtime.mkdir(parents=True)
            cfg_path = root / "agentos.json"
            cfg_path.write_text(json.dumps({"runtime_dir": str(runtime), "agents": []}), encoding="utf-8")
            store = EventStore(runtime / "agentos.sqlite3")
            store.initialize()

            entered = threading.Event()
            release = threading.Event()
            calls = 0

            class SlowReviewStub:
                def queue_summary(self, ts_text=str):
                    nonlocal calls
                    calls += 1
                    entered.set()
                    release.wait(5)
                    return {"online": True, "items": [], "pending": 7, "byStage": {"delivery": 7}, "recentDecisions": []}

            mon = ov.Monitor(root, cfg_path, review=SlowReviewStub())
            with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
                futs = [pool.submit(mon.snapshot) for _ in range(5)]
                self.assertTrue(entered.wait(3))
                # While review_queue HTTP wait is in progress, mon.lock MUST NOT be held!
                acquired = mon.lock.acquire(blocking=False)
                if acquired:
                    mon.lock.release()
                self.assertTrue(acquired, "Monitor.lock must not be held during review_queue network wait")
                time.sleep(0.05)
                release.set()
                snaps = [f.result(timeout=5) for f in futs]

            self.assertEqual(1, calls)
            self.assertTrue(all(s["reviewQueue"]["pending"] == 7 for s in snaps))

    def test_overview_shares_single_assessments_pass_and_invalidates_knowlp_cache(self):
        class _ScoringHarness(unittest.TestCase):
            setUp = scoring_fixtures.Card51ScoringTests.setUp
            run_node = scoring_fixtures.Card51ScoringTests.run_node
            settle = scoring_fixtures.Card51ScoringTests.settle

            def runTest(self):
                pass

        harness = _ScoringHarness("runTest")
        harness.setUp()
        try:
            for status in ("completed", "permanent_error", "permanent_error"):
                harness.settle(status=status)

            cfg_path = harness.root / "monitor-agentos.json"
            traj = harness.store.path.parent / "knowlp" / "trajectory.jsonl"
            traj.parent.mkdir(parents=True, exist_ok=True)
            traj.write_text(
                json.dumps({"ts": time.time(), "query": "first query", "retrieved": ["Note A"], "caller": "cli"}) + "\n",
                encoding="utf-8",
            )
            cfg_path.write_text(
                json.dumps(
                    {
                        "runtime_dir": str(harness.store.path.parent),
                        "memory": {"knowlp_graph_dir": str(traj.parent)},
                        "agents": [],
                    }
                ),
                encoding="utf-8",
            )

            mon = ov.Monitor(harness.root, cfg_path)
            with patch.object(ov, "_assessments", wraps=ov._assessments) as spy_assess, patch.object(
                ov, "read_knowlp_telemetry", wraps=ov.read_knowlp_telemetry
            ) as spy_knowlp:
                snap1 = mon.snapshot()
                self.assertEqual(1, spy_assess.call_count)
                self.assertEqual(1, spy_knowlp.call_count)

                snap2 = mon.snapshot()
                self.assertEqual(2, spy_assess.call_count)
                self.assertEqual(1, spy_knowlp.call_count)  # Cached while trajectory.jsonl is unchanged

                # Appending a new trajectory line changes file size/mtime -> immediate invalidation!
                with traj.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"ts": time.time(), "query": "miss query", "retrieved": [], "caller": "cli"}) + "\n")
                snap3 = mon.snapshot()
                self.assertEqual(2, spy_knowlp.call_count)

            with harness.store.read_only() as db:
                expected_weekly = ov.weekly_agent_model_scores(db)
                expected_b19 = ov.b19_consecutive_failures(db)

            self.assertEqual(expected_weekly, snap1["ops"]["weeklyScores"])
            self.assertEqual(expected_b19, snap1["ops"]["b19"])
            self.assertEqual(1, snap1["ops"]["knowlpTelemetry"]["total"])
            self.assertEqual(1, snap2["ops"]["knowlpTelemetry"]["total"])
            self.assertEqual(2, snap3["ops"]["knowlpTelemetry"]["total"])
        finally:
            harness.doCleanups()


if __name__ == "__main__":
    unittest.main()
