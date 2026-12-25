"""Regression tests for v1.6.35 overview ledger & weekly model alias fixes (2026-12-19)."""
import datetime
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
CORE_SRC = ROOT.parent / 'development' / 'integrated-candidate' / 'src'
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(CORE_SRC))

from monitor_core.modules import overview as ov
from xiaoba_agentos.store import EventStore
from xiaoba_agentos import task_scores


class OverviewFixes1635Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / 'test.sqlite3'
        self.store = EventStore(self.db_path)
        self.store.initialize()

    def _ro(self):
        con = sqlite3.connect(self.db_path)
        con.row_factory = sqlite3.Row
        self.addCleanup(con.close)
        return con

    def test_today_ledger_projects_direct_completed_and_dedups_against_tasks(self):
        day = '2026-12-19'
        ts = datetime.datetime(2026, 12, 19, 20, 30, tzinfo=ov.SHANGHAI_ZONE).timestamp()
        # Only direct completion exists (zero rows in tasks table for this day).
        self.store.append_event(None, 'task.direct_completed', {
            'version': 1,
            'real_task': {
                'id': 'direct-task-001',
                'workspace': '/tmp',
                'authorization_ref': 'auth-1',
                'description': '直办任务测试',
            },
            'artifact': {'path': 'a.md', 'sha256': '0' * 64, 'size': 1, 'version': 'v1'},
            'result': {'path': 'r.md', 'sha256': '1' * 64, 'size': 1},
        })
        with self.store.connect() as db:
            db.execute("UPDATE events SET created_at=? WHERE event_type='task.direct_completed'", (ts,))
        res = ov.today_ledger(self._ro(), day=day)
        self.assertTrue(res['available'])
        self.assertEqual(1, len(res['items']))
        row = res['items'][0]
        self.assertEqual('direct_completed', row['result_status'])
        self.assertEqual('直办已完成', row['result_label'])
        self.assertEqual('宿主直办', row['executor_text'])
        self.assertEqual('直办任务测试', row['title'])

        # Duplicate task ID in tasks table must suppress duplicate direct event projection.
        tid = self.store.submit('队列同名任务', 1)
        with self.store.connect() as db:
            db.execute(
                "UPDATE tasks SET id=?, status='completed', created_at=?, updated_at=? WHERE id=?",
                ('direct-task-001', ts, ts, tid),
            )
        res2 = ov.today_ledger(self._ro(), day=day, limit=1)
        self.assertEqual(1, len(res2['items']))
        self.assertEqual('completed', res2['items'][0]['result_status'])

        # UTC ISO timestamp crossing Shanghai midnight must land on Shanghai date (2026-12-19 00:30+08:00).
        self.store.append_event(None, 'task.direct_completed', {
            'version': 1,
            'real_task': {
                'id': 'direct-utc-cross-midnight',
                'workspace': '/tmp',
                'authorization_ref': 'auth-2',
                'description': '跨日UTC直办',
            },
            'artifact': {'path': 'a.md', 'sha256': '0' * 64, 'size': 1, 'version': 'v1'},
            'result': {'path': 'r.md', 'sha256': '1' * 64, 'size': 1},
        })
        with self.store.connect() as db:
            db.execute(
                "UPDATE events SET created_at='2026-12-18T16:30:00Z' WHERE json_extract(payload_json,'$.real_task.id')='direct-utc-cross-midnight'"
            )
            # Corrupt payloads & unparseable timestamps must aggregate into a single problem line (pin by returned event ID, independent of the system date).
            bad_ids = []
            for _ in range(2):
                bad_ids.append(self.store._append_event_tx(db, None, 'task.direct_completed', {}))
            bad_ts_id = self.store._append_event_tx(db, None, 'task.direct_completed', {'version': 1})
            for eid in bad_ids:
                self.assertEqual(1, db.execute("UPDATE events SET created_at=? WHERE event_id=?", (ts, eid)).rowcount)
            self.assertEqual(1, db.execute("UPDATE events SET created_at='not-a-timestamp' WHERE event_id=?", (bad_ts_id,)).rowcount)
        res3 = ov.today_ledger(self._ro(), day=day)
        ids = {r['title'] for r in res3['items']}
        self.assertIn('跨日UTC直办', ids)
        self.assertNotIn('直办任务测试', ids)  # still deduped against tasks table!
        bad_msgs = [p for p in res3['problems'] if '直办完成事件结构无效' in p]
        self.assertEqual(1, len(bad_msgs))
        self.assertIn('3 条', bad_msgs[0])

    def test_weekly_scores_merge_verified_hydrogen_alias_and_keep_neon_separate(self):
        day = '2026-12-19'
        week_start = ov._week_start(day)
        with self.store.connect() as db:
            task_scores.ensure_table(db)
            samples = [
                ('t1', 'Gemini 4 Hydrogen (XHigh)', 'good', 1),
                ('t2', 'Gemini Hydrogen (XHigh)', 'good', 1),
                ('t3', 'Gemini 4 Neon (XHigh)', 'not_good', 0),
            ]
            for tid, model, outcome, pts in samples:
                key = f'key-{tid}'
                val = {
                    'task_id': tid,
                    'node_id': 'node-agy',
                    'source_ref': 'AGY-Flash',
                    'role': 'review',
                    'model': model,
                    'week_start': week_start,
                    'outcome': outcome,
                    'points': pts,
                    'scored_at': 1.0,
                }
                db.execute(
                    'INSERT INTO ri_task_assessments VALUES (?,?,?,?,?)',
                    (key, task_scores.canonical(val), 1, key, 1.0),
                )
                self.store._append_event_tx(db, None, 'task_scoring.assessed', {
                    'key': key, 'revision': 1, 'assessment_id': key,
                    'current': val, 'previous': None, 'delta': pts,
                })
        res = ov.weekly_agent_model_scores(self._ro(), day=day)
        self.assertTrue(res['available'])
        self.assertEqual(2, len(res['items']))
        by_model = {item['model']: item for item in res['items']}
        h = by_model['Gemini Hydrogen (XHigh)']
        self.assertEqual((2, 2, 1.0), (h['points'], h['tasks'], h['success_rate']))
        self.assertEqual(['Gemini 4 Hydrogen (XHigh)', 'Gemini Hydrogen (XHigh)'], h['raw_models'])
        n = by_model['Gemini 4 Neon (XHigh)']
        self.assertEqual((0, 1, 0.0), (n['points'], n['tasks'], n['success_rate']))


if __name__ == '__main__':
    unittest.main()
