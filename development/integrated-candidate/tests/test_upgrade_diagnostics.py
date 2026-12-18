"""Offline synthetic checks. No command dispatch or live services."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xiaoba_agentos.cli_groups.maintenance_ops import _WorkerReports
from xiaoba_agentos.pool_faults import recovery_needs_health, TASK_SCOPE_FAILURES
from xiaoba_agentos.store import EventStore


class Diagnostics(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = EventStore(Path(tmp.name) / 'fixture.sqlite3')
        self.store.initialize()

    def test_unknown_and_contradictory_faults_fail_closed(self):
        self.assertEqual(len(TASK_SCOPE_FAILURES), 8)
        for code in TASK_SCOPE_FAILURES:
            with self.subTest(code=code):
                self.assertFalse(recovery_needs_health({'failure_class':code}))
                self.assertFalse(recovery_needs_health({'failure_class':code, 'external':False}))
                for external in (True, 'false', 0, None):
                    self.assertTrue(recovery_needs_health({'failure_class':code, 'external':external}))
        for item in (None, {}, {'failure_class':[]}, {'failure_class':'external_disconnect'},
                     {'failure_class':'material_missing_old'}):
            self.assertTrue(recovery_needs_health(item))

    def test_frozen_page_projects_decisions_without_altering_evidence(self):
        failures = [{'agent':'X', 'failure_class':code} for code in sorted(TASK_SCOPE_FAILURES)]
        failures += [{'agent':'X', 'failure_class':'material_limit', 'external':True},
                     {'agent':'Y', 'failure_class':'external_cli_failed'}]
        receipt = json.dumps({'failures':failures})
        with self.store.connect() as db:
            db.executemany("""INSERT INTO tasks(id,status,created_at,updated_at,prompt,max_attempts,
                 run_after,freeze_json,freeze_hash) VALUES(?,'frozen_paused',?,1,'fixture',3,1,?,?)""",
                 [('first', 2, receipt, 'a'*64), ('second', 1, 'invalid', 'b'*64)])
        page = self.store.frozen_task_page(limit=1)
        row = page['tasks'][0]
        self.assertEqual(row['freeze_json'], receipt)
        self.assertEqual(row['freeze_hash'], 'a'*64)
        self.assertEqual(row['failure_health_required'], [False]*8 + [True, True])
        self.assertEqual(page['total'], 2)
        tail = self.store.frozen_task_page(cursor=page['next_cursor'])
        self.assertNotIn('failure_health_required', tail['tasks'][0])

    def test_one_verified_snapshot_for_queue_and_reject_corruption(self):
        self.store.submit('synthetic queue', 2)
        with patch.object(EventStore, 'verify_event_chain_tx', wraps=EventStore.verify_event_chain_tx) as verify:
            self.assertEqual(self.store.value_review_queue(), [])
            self.assertEqual(verify.call_count, 1)
        with self.store.connect() as db:
            db.execute("UPDATE events SET event_hash='broken'")
        with self.assertRaisesRegex(ValueError,'审计事件链损坏'):
            self.store.value_review_queue()

    def test_matching_inspection_cadence_and_changes(self):
        reports = _WorkerReports()
        plain = {'status':'idle'}
        def ready(name):
            return dict(plain, review_nodes={'pool_ready_node_count':1,'pool_ready_nodes':[{'node_id':name}]})
        emitted = [i for i in range(121) if reports.due(ready('A') if i%60==0 else plain, i, 60)]
        self.assertEqual(emitted, [0,60,120])
        self.assertFalse(reports.due(plain, 121, 60))
        self.assertTrue(reports.due(ready('B'), 122, 60))
        self.assertTrue(reports.due(dict(plain, review_nodes={'pool_ready_node_count':0}), 123, 60))
        self.assertTrue(reports.due({'status':'error','error':'fixture'}, 124, 60))

    def test_all_task_scope_freezes_still_require_the_right_hash(self):
        for code in sorted(TASK_SCOPE_FAILURES):
            with self.subTest(code=code):
                task = self.store.submit('synthetic recovery only', 3)
                record = self.store.freeze_task(task, failure_class=code,
                    failures=[{'agent':'A','failure_class':code,'external':False}])
                def resume(value):
                    return self.store.resume_task(task, value, enabled_names=[], health_max_age_seconds=60)
                with self.assertRaisesRegex(ValueError, 'freeze hash mismatch'):
                    resume('0'*64)
                self.assertEqual(resume(record['freeze_hash'])['status'], 'retry')
                with self.assertRaisesRegex(ValueError, 'not frozen'):
                    resume(record['freeze_hash'])

    def test_idle_shortage_changes_force_reports_even_between_heartbeats(self):
        reports = _WorkerReports()
        sequence = [0, 0, 2, 2, 0]
        emitted = [i for i,n in enumerate(sequence) if reports.due({
            'status':'idle','review_nodes':{'pool_ready_node_count':n, 'selected_pool_vote_count':n,
                                            'shortage':n<2, 'route':'run' if n else 'ask_user'}}, i, 60)]
        self.assertEqual(emitted, [0,2,4])
