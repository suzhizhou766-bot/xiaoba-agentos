"""Astra review §4.2 Center health/summary separation, single-detail read, coalescing & cache invalidation."""
from __future__ import annotations

import concurrent.futures
import hashlib
import importlib.util
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path

from fixtures_review import _admit_authored_candidate, _config
from xiaoba_agentos.config import AppConfig
from xiaoba_agentos.experience_workflow import trial_summary
from xiaoba_agentos.store import EventStore

ASSETS = Path(__file__).resolve().parents[1] / "src/xiaoba_agentos/review_ui_assets"


def _load_server_module():
    spec = importlib.util.spec_from_file_location("astra_portal_server", ASSETS / "server.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


class PortalCacheAndContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        _config(self.root)
        self.config_path = self.root / "config.json"
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        raw["runtime_dir"] = str(self.root / ".runtime")
        raw["memory"]["knowlp_graph_dir"] = str(self.root / "graph")
        self.index_path = self.root / "releases-index.json"
        self.index_path.write_text(json.dumps({"current_release": "v2.0-test"}), encoding="utf-8")
        raw["release"] = {"index_path": str(self.index_path)}
        self.config_path.write_text(json.dumps(raw), encoding="utf-8")
        (self.root / "SOURCE_MANIFEST.json").write_text('{"algorithm":"sha256","files":{}}\n', encoding="utf-8")

        self.cfg = AppConfig.load(self.config_path)
        self.store = EventStore(self.cfg.database_path)
        self.store.initialize()
        self.server_mod = _load_server_module()
        self.center = self.server_mod.Center(root=self.root, config_path=self.config_path)
        self.center.binding = {"ok": True, "current_release": "v2.0-test", "files_manifest_sha256": "f" * 64}

        self.query_calls = []

        def fake_query(task_id=None):
            self.query_calls.append(task_id)
            with self.store.read_only() as conn:
                out = {
                    row["task_id"]: trial_summary(conn, row)
                    for row in conn.execute("SELECT * FROM memory_candidates")
                    if task_id is None or row["task_id"] == task_id
                }
                out["_formal"] = list(self.formal_rows)
                if task_id is None:
                    out["_staging"] = []
                return out

        self.formal_rows = []
        self.center._query_workflow_views = fake_query

    def _create_candidate(self, kind: str = "rule", body: str = "候选初始正文") -> dict:
        created = self.store.create_authored_candidate(
            "裁决台测试候选",
            body,
            self.cfg.runtime_dir / "memory-outbox",
            author="test",
            experience_kind=kind,
        )
        return _admit_authored_candidate(self.store, created)

    def test_health_and_summary_never_expose_csrf_and_health_fails_closed_on_drift(self):
        c = self._create_candidate("rule")
        health = self.center.health_status()
        self.assertTrue(health["ok"])
        self.assertNotIn("csrf", health)
        self.assertEqual("v2.0-test", health["release"])
        self.assertEqual(self.center.config_sha256, health["config_sha256"])
        self.assertEqual(self.center.generation, health["process_generation"])

        summary = self.center.summary()
        self.assertTrue(summary["ok"])
        self.assertNotIn("csrf", summary)
        self.assertEqual(1, len(summary["items"]))
        self.assertEqual(c["task_id"], summary["items"][0]["task_id"])
        self.assertNotIn("body", summary["items"][0])
        self.assertNotIn("evidence_sha256", summary["items"][0])

        # Mutate config bytes -> health_status must fail closed (B09).
        original_bytes = self.config_path.read_bytes()
        self.config_path.write_bytes(original_bytes + b"\n")
        with self.assertRaisesRegex(RuntimeError, "B09"):
            self.center.health_status()
        self.config_path.write_bytes(original_bytes)
        self.assertTrue(self.center.health_status()["ok"])

        # Replace DB file with a new inode -> health_status must fail closed.
        replacement = self.root / "replacement.sqlite3"
        sqlite3.connect(replacement).close()
        self.center.db.replace(self.root / "moved-original.sqlite3")
        replacement.replace(self.center.db)
        with self.assertRaisesRegex(RuntimeError, "运行数据库已被替换"):
            self.center.health_status()

    def test_detail_invokes_workflow_views_only_once_for_normal_and_formal_items(self):
        c = self._create_candidate("rule")
        self.query_calls.clear()
        detail = self.center.detail(c["task_id"])
        self.assertEqual(c["task_id"], detail["task_id"])
        self.assertEqual([c["task_id"]], self.query_calls)

        formal_id = "22222222-3333-4444-5555-666666666666"
        self.formal_rows = [
            {
                "entry_type": "reuse_change",
                "task_id": formal_id,
                "title": "正式经验修订",
                "stage": "final",
                "status": "pending",
                "status_label": "待终审",
                "allowed_decisions": ["approve", "reject"],
                "expected": {"status": "pending", "updated_at": 1, "evidence_sha256": "a" * 64},
                "hash_matches": True,
                "body": "修订草案正文",
                "reviews": [],
            }
        ]
        self.query_calls.clear()
        formal_detail = self.center.detail(formal_id)
        self.assertEqual("reuse_change", formal_detail["entry_type"])
        self.assertEqual([formal_id], self.query_calls)

    def test_views_cache_invalidates_on_candidate_bytes_constraint_holds_db_and_manifest_changes(self):
        c = self._create_candidate("method", body="版本一正文")
        self.store.review_memory(c["task_id"], "delivery", "approve", "TEST 初审通过", c["evidence_sha256"])

        self.query_calls.clear()
        s1 = self.center.state()
        self.assertEqual(1, len(self.query_calls))
        s2 = self.center.state()
        self.assertEqual(1, len(self.query_calls))  # Cache hit when unchanged!
        self.assertEqual(s1["revision"], s2["revision"])

        # 1) Candidate staged file content changes on disk -> immediate cache invalidation.
        staged = Path(c["staged_path"])
        staged.write_text("版本一正文（磁盘字节已变化）", encoding="utf-8")
        self.center.state()
        self.assertEqual(2, len(self.query_calls))

        # 2) constraint_holds row inserted & status transitions -> immediate cache invalidation.
        with self.store.connect() as conn:
            conn.execute(
                "INSERT INTO constraint_holds (task_id, result, status, details_json, created_at) "
                "VALUES (?, 'TEST hold', 'pending', '{}', 1.0)",
                (c["task_id"],),
            )
        s_hold = self.center.state()
        self.assertEqual(1, s_hold["holds"])
        self.assertEqual(3, len(self.query_calls))

        with self.store.connect() as conn:
            conn.execute("UPDATE constraint_holds SET status='released', released_at=2.0 WHERE task_id=?", (c["task_id"],))
        s_released = self.center.state()
        self.assertEqual(0, s_released["holds"])
        self.assertEqual(4, len(self.query_calls))

        # 3) DB event append, interior event UPDATE, and memory_reviews note UPDATE -> immediate invalidation.
        self.store.append_event(None, "doctor.checked", {"probe": "cache-invalidation"})
        self.center.state()
        self.assertEqual(5, len(self.query_calls))

        with self.store.connect() as conn:
            conn.execute("UPDATE events SET payload_json='{\"probe\":\"edited\"}' WHERE sequence=1")
        self.center.state()
        self.assertEqual(6, len(self.query_calls))

        with self.store.connect() as conn:
            conn.execute("UPDATE memory_reviews SET note='TEST note updated' WHERE task_id=?", (c["task_id"],))
        self.center.state()
        self.assertEqual(7, len(self.query_calls))

        # 4) Release index or runtime SOURCE_MANIFEST changes -> immediate cache invalidation.
        self.index_path.write_text(json.dumps({"current_release": "v2.0-next"}), encoding="utf-8")
        self.center.state()
        self.assertEqual(8, len(self.query_calls))

        (self.root / "SOURCE_MANIFEST.json").write_text(
            '{"algorithm":"sha256","files":{"README.md":"' + "0" * 64 + '"}}\n',
            encoding="utf-8",
        )
        self.center.state()
        self.assertEqual(9, len(self.query_calls))

    def test_mid_query_concurrent_mutation_never_populates_stale_cache_under_newer_signature(self):
        c = self._create_candidate("rule")
        mutated = False
        orig_query = self.center._query_workflow_views

        def mutating_query(task_id=None):
            nonlocal mutated
            res = orig_query(task_id)
            if not mutated:
                mutated = True
                # Simulate a concurrent writer committing AFTER workflow_query read the DB, BEFORE post_sig!
                self.store.append_event(None, "doctor.checked", {"race": "mid-query-commit"})
            return res

        self.center._query_workflow_views = mutating_query
        self.query_calls.clear()
        self.center.state()
        self.assertEqual(1, len(self.query_calls))
        # Because pre_sig != post_sig, _views_cache must NOT cache stale items under post_sig!
        self.assertIsNone(self.center._views_cache)
        # Next read must re-query fresh items, then populate cache cleanly since no further mutation occurred.
        self.center.state()
        self.assertEqual(2, len(self.query_calls))
        self.assertIsNotNone(self.center._views_cache)
        self.center.state()
        self.assertEqual(2, len(self.query_calls))

    def test_concurrent_identical_state_reads_coalesce_and_isolate_return_mutations(self):
        c = self._create_candidate("rule")
        entered = threading.Event()
        release = threading.Event()
        underlying_runs = 0

        def slow_query(task_id=None):
            nonlocal underlying_runs
            underlying_runs += 1
            entered.set()
            release.wait(5)
            return {c["task_id"]: {"state": "not_required", "ready": True, "required": False}, "_formal": [], "_staging": []}

        self.center._query_workflow_views = slow_query
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(self.center.state) for _ in range(6)]
            self.assertTrue(entered.wait(3))
            time.sleep(0.05)
            release.set()
            results = [f.result(timeout=5) for f in futures]

        self.assertEqual(1, underlying_runs)
        results[0]["items"][0]["title"] = "局部修改不污染其他并发调用方"
        self.assertNotEqual(results[0]["items"][0]["title"], results[1]["items"][0]["title"])

    def test_center_derives_root_from_config_project_dir_with_spaces(self):
        spaced_root = Path(self.tmp.name).resolve() / "小八AgentOS 2.0"
        spaced_runtime = spaced_root / ".runtime"
        spaced_outbox = spaced_runtime / "memory-outbox"
        spaced_outbox.mkdir(parents=True, exist_ok=True)
        spaced_cfg_path = spaced_runtime / "model-overrides" / "agentos.json"
        spaced_cfg_path.parent.mkdir(parents=True, exist_ok=True)
        spaced_cfg = {
            "schema_version": 1,
            "project_dir": str(spaced_root),
            "runtime_dir": str(spaced_runtime),
            "release": {"index_path": str(self.index_path), "expected_version": "v2.0.1"},
            "memory": {
                "obsidian_vault": str(self.root / "vault"),
                "knowlp_vault": str(self.root / "vault"),
                "knowlp_graph_dir": str(self.root / "graph"),
            },
            "agents": [{"name": "mock", "kind": "mock", "enabled": True}],
        }
        spaced_cfg_path.write_text(json.dumps(spaced_cfg, ensure_ascii=False, indent=2), encoding="utf-8")

        spaced_store = EventStore(spaced_runtime / "agentos.sqlite3")
        spaced_store.initialize()
        body = "# 带空格根目录候选正文\n"
        created = spaced_store.create_authored_candidate(
            "带空格根目录候选读取回归",
            body,
            spaced_outbox,
            author="test",
            experience_kind="rule",
        )
        cand = _admit_authored_candidate(spaced_store, created)

        # Instantiate Center without explicit root= argument (mirroring production main())
        spaced_center = self.server_mod.Center(port=18798, config_path=spaced_cfg_path)
        self.assertEqual(spaced_root.resolve(), spaced_center.root.resolve())
        spaced_center.binding = {
            "ok": True,
            "current_release": "v2.0.1",
            "release_dir": str(self.root),
            "files_manifest_sha256": "f" * 64,
        }
        spaced_center._query_workflow_views = lambda tid=None: {
            cand["task_id"]: {"state": "not_required", "ready": True, "required": False},
            "_formal": [],
            "_staging": [],
        }
        detail = spaced_center.detail(cand["task_id"])
        self.assertTrue(detail["hash_matches"])
        self.assertIn(body, detail["body"])
        self.assertEqual(Path(cand["staged_path"]).read_text(encoding="utf-8"), detail["body"])


if __name__ == "__main__":
    unittest.main()
