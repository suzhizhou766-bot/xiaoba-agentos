"""S03: actual HTTP/monitor registration, pinned CLI and a synthetic SQLite store."""
import hashlib
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request

MONITOR = Path(__file__).resolve().parents[1]
CORE = MONITOR.parent / "development/integrated-candidate"
sys.path.insert(0, str(CORE / "src"))
from xiaoba_agentos.store import EventStore

OLD = "fixture-legacy-oldest"
REPORT_ONLY = "never-ship-fixture-result"
SNAPSHOT = "{}"
SNAPSHOT_HASH = hashlib.sha256(SNAPSHOT.encode()).hexdigest()
RECEIPT = json.dumps({"execution_snapshot_hash": SNAPSHOT_HASH, "frozen_at": 1},
                     separators=(",", ":"), sort_keys=True)
FREEZE_HASH = hashlib.sha256(RECEIPT.encode()).hexdigest()


class FrozenPaginationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="xiaoba-frozen-pagination-")
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name)
        home = root / "home"
        home.mkdir()
        cls.env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home),
                   "TMPDIR": str(root), "PYTHONDONTWRITEBYTECODE": "1"}
        cls.config = root / "core.json"
        cls.config.write_text(json.dumps({"schema_version": 1, "runtime_dir": str(root / "runtime"),
            "project_dir": str(root), "agents": [{"name": "fixture", "type": "mock", "enabled": True}],
            "worker": {}, "memory": {"knowlp_enabled": False}, "release": {"acceptance_mode": True}}))
        cls.store = EventStore(root / "runtime/agentos.sqlite3")
        cls.store.initialize()
        cls.eligible = [f"fixture-frozen-{i:04}" for i in range(1105)][::-1] + [OLD]
        with cls.store.connect() as db:
            rows = ([(tid, "frozen_paused", 2) for tid in cls.eligible[:-1]] +
                    [(OLD, "resume_ready", 1)] +
                    [(f"fixture-recent-{i:04}", "completed", 3) for i in range(1200)])
            db.executemany(
                """INSERT INTO tasks(id,status,created_at,updated_at,prompt,max_attempts,run_after,result,
                           execution_snapshot_json,execution_snapshot_hash,freeze_json,freeze_hash)
                   VALUES(?,?,?,1,'synthetic title',3,1,?,?,?,?,?)""",
                [(tid, status, created, REPORT_ONLY, SNAPSHOT, SNAPSHOT_HASH, RECEIPT, FREEZE_HASH)
                 for tid, status, created in rows],
            )

        external = root / "external-monitor"
        external.mkdir()
        shutil.copytree(MONITOR / "monitor_core", external / "monitor_core",
                        ignore=shutil.ignore_patterns("__pycache__"))
        for f in ("xiaoba_monitor.py", "xiaoba-monitor.html", "monitor-review-center.js", "monitor-keypool.js"):
            shutil.copy2(MONITOR / f, external / f)
        # Emulate an untouched pre-install asset outside the 20-file install set.
        cls.old_module = external / "monitor_core/modules/frozen.py"
        cls.old_bytes = b'raise AssertionError("old unmanaged FrozenModule must not be imported")\n'
        cls.old_module.write_bytes(cls.old_bytes)
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            port = reserve.getsockname()[1]
        cls.base = f"http://127.0.0.1:{port}"
        outer = root / "monitor.json"
        outer.write_text(json.dumps({"port": port, "agentos_config": str(cls.config),
            "agentos_project": str(root), "review": {"cli": str(CORE / "bin/agentos")}}))
        # Real packaged registration + HTTP, without starting background modules.
        server = (
            "import sys\n"
            "import xiaoba_monitor as m\n"
            "a=m.build_app(m.cfg.load(sys.argv[1]),m.logs.setup(None))\n"
            "assert 'monitor_core.modules.frozen' not in sys.modules\n"
            "assert a.ctx.modules['frozen'].__class__.__module__.endswith('.review')\n"
            "h=a.server()\n"
            "print(a.ctx.page_token,flush=True)\n"
            "h.serve_forever()\n"
        )
        cls.proc = subprocess.Popen([sys.executable, "-c", server, str(outer)], cwd=external,
                                    env=cls.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def stop():
            cls.proc.terminate()
            try:
                cls.proc.communicate(timeout=4)
            except subprocess.TimeoutExpired:
                cls.proc.kill()
                cls.proc.communicate(timeout=4)
        cls.addClassCleanup(stop)

        collected = []
        wait = threading.Thread(target=lambda: collected.append(cls.proc.stdout.readline()), daemon=True)
        wait.start()
        wait.join(timeout=12)
        if not collected or not collected[0]:
            if cls.proc.poll() is None:
                raise AssertionError("temporary monitor did not become ready")
            raise AssertionError(cls.proc.stderr.read())
        cls.token = collected[0].strip()

    @classmethod
    def request(cls, path="/api/review/frozen", *, data=None):
        headers = {"Origin": cls.base, "X-Xiaoba-Token": cls.token, "Content-Type": "application/json"}
        body = None if data is None else json.dumps(data).encode()
        req = urllib.request.Request(cls.base + path, data=body, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read()

    def page(self, query=""):
        code, raw = self.request("/api/review/frozen" + query)
        return code, json.loads(raw), raw

    def cli(self, args, config=None):
        result = subprocess.run([str(CORE / "bin/agentos"), "--config", str(config or self.config), *args],
                                env=self.env, capture_output=True, check=False, timeout=10)
        return result.returncode, json.loads(result.stdout)

    def test_actual_cli_selects_frozen_states_before_limit_and_does_not_initialize(self):
        code, r = self.cli(["task-frozen-list", "--limit", "1", "--json"])
        self.assertEqual((code, r["total"], r["tasks"][0]["id"]), (0, len(self.eligible), self.eligible[0]))
        code, r = self.cli(["task-frozen-list", "--task-id", OLD])
        self.assertEqual((code, r["task"]["status"], r["task"]["id"]), (0, "resume_ready", OLD))
        raw = json.loads(self.config.read_text())
        never_runtime = self.config.parent / "never-initialized"
        raw["runtime_dir"] = str(never_runtime)
        absent = self.config.with_name("never-config.json")
        absent.write_text(json.dumps(raw))
        code, r = self.cli(["task-frozen-list"], config=absent)
        self.assertEqual((code, r["ok"], r["error_code"]), (1, False, "database_schema"))
        self.assertFalse(never_runtime.exists())

    def test_actual_http_walks_more_than_one_thousand_tasks_with_stable_ties(self):
        seen = []
        cursor = None
        count = 0
        while count < 20:
            query = "?" + urllib.parse.urlencode({"limit": 100, **({"cursor": cursor} if cursor else {})})
            code, page, raw = self.page(query)
            self.assertEqual((code, page["ok"], page["total"]), (200, True, len(self.eligible)))
            self.assertEqual(page["count"], len(page["items"]))
            self.assertLessEqual(page["count"], 100)
            self.assertFalse(page["complete"])  # this response is only one page, including the last one
            self.assertNotIn(REPORT_ONLY.encode(), raw)
            self.assertNotIn(b"freeze_json", raw)
            seen.extend(it["id"] for it in page["items"])
            cursor = page["nextCursor"]
            count += 1
            if cursor is None:
                self.assertTrue(page["items"][-1]["legacy"])
                break
        self.assertEqual(seen, self.eligible)
        self.assertEqual((count, len(set(seen)), seen[-1]), (12, len(seen), OLD))

    def test_malformed_page_is_not_reported_as_empty(self):
        for query in ("?limit=0", "?limit=101", "?limit=2&limit=3", "?cursor=not-a-cursor"):
            with self.subTest(query=query):
                code, issue, _ = self.page(query)
                self.assertEqual((code, issue["ok"]), (400, False))
                self.assertNotIn("total", issue)

    def test_cursor_anchors_boundary_when_a_newer_item_arrives(self):
        _, first, _ = self.page("?limit=2")
        insertion = "fixture-newly-frozen"
        with self.store.connect() as db:
            db.execute("""INSERT INTO tasks(id,status,created_at,updated_at,prompt,max_attempts,run_after)
                          VALUES(?,'frozen_paused',4,4,'synthetic addition',3,4)""", (insertion,))
        try:
            cursor = urllib.parse.quote(first["nextCursor"])
            code, second, _ = self.page(f"?limit=2&cursor={cursor}")
            self.assertEqual((code, second["total"]), (200, len(self.eligible)+1))
            self.assertEqual([it["id"] for it in second["items"]], self.eligible[2:4])
            self.assertEqual((self.page("?limit=1")[1]["items"][0]["id"]), insertion)
        finally:
            with self.store.connect() as db:
                db.execute("DELETE FROM tasks WHERE id=?", (insertion,))

    def test_managed_host_assets_serve_page_while_old_module_remains_untouched(self):
        self.assertEqual(self.old_module.read_bytes(), self.old_bytes)
        code, html = self.request("/")
        self.assertEqual(code, 200)
        self.assertIn(b'id="rcFrozenNext"', html)
        self.assertIn(b'aria-controls="rcFrozenList"', html)
        code, js = self.request("/monitor-review-center.js")
        self.assertEqual(code, 200)
        self.assertIn(b'encodeURIComponent(cursor)', js)

    def test_oldest_action_uses_exact_row_and_preserves_atomic_hash_gate(self):
        path = "/api/review/frozen/abandon"
        before = self.page("?limit=1")[1]
        self.assertNotIn(OLD, [item["id"] for item in before["items"]])
        code, raw = self.request(path, data={"taskId": OLD, "freezeHash": "0"*64})
        self.assertEqual((code, json.loads(raw)["kind"]), (409, "hash_mismatch"))
        self.assertEqual(self.cli(["task-frozen-list", "--task-id", OLD])[1]["task"]["id"], OLD)
        code, raw = self.request(path, data={"taskId": OLD, "freezeHash": FREEZE_HASH})
        self.assertEqual((code, json.loads(raw)["abandoned"]), (200, True))
        try:
            self.assertIsNone(self.cli(["task-frozen-list", "--task-id", OLD])[1]["task"])
            self.assertEqual(self.page("?limit=1")[1]["total"], before["total"]-1)
            with self.store.read_only() as db:
                result = db.execute("SELECT status,freeze_hash FROM tasks WHERE id=?", (OLD,)).fetchone()
                self.assertEqual(tuple(result), ("failed", FREEZE_HASH))
        finally:
            with self.store.connect() as db:
                db.execute("UPDATE tasks SET status='resume_ready' WHERE id=?", (OLD,))

