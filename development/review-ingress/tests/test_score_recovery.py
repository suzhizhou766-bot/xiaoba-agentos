"""Synthetic value-review recovery and concurrency. Never start a real node."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace
import errno
import unittest
from unittest.mock import Mock, patch

import test_card51 as score
from xiaoba_agentos import value_queue as queue
from xiaoba_review.review_store import BindingUnavailable


class ScoreRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.c = c = score.Card51IngressTests()
        self.addCleanup(c.doCleanups)
        c.setUp()
        c.add_value_review_nodes()
        self.candidate = item = c.prepared_candidate()
        self.path = Path(item['staged_path'])
        self.task, self.sha = item['task_id'], item['evidence_sha256']
        self.rid = queue.value_dispatch_request_id(self.task, self.sha)
        self.request = c.store.create(
            self.task, 'TEST-value-review', 'TEST-value-both', 'synthetic',
            [{'ref': str(self.path), 'sha256': self.sha}], request_id=self.rid,
            review_type='new_experience', value_review=True,
            dsh_channel='backend_adapter', peer_channel='backend_adapter')
        self.module = c.value_dispatch_module()
        self.module.backends.execute = Mock(side_effect=AssertionError('unexpected execution'))
        self.req = SimpleNamespace(json=lambda: {'candidate_id': self.task, 'candidate_sha256': self.sha})

    def status(self):
        with self.c.native.read_only() as db:
            state = db.execute('SELECT state FROM ri_requests WHERE id=?', (self.rid,)).fetchone()[0]
            return (state, *[db.execute('SELECT count(*) FROM events WHERE task_id=? AND event_type=?',
                                        (self.task, kind)).fetchone()[0] for kind in (
                'open_review.binding_invalidated', 'memory.value_review_dispatch',
                'memory.value_assessed', 'open_review.center_acknowledged')])

    def fault(self, exc, method='read_bytes'):
        original = getattr(Path, method)

        def read(path, *args, **kwargs):
            if path == self.path:
                raise exc
            return original(path, *args, **kwargs)
        return patch.object(Path, method, read)

    def test_recovery_same_request_one_assessment_no_approval(self):
        for _ in range(3):
            with self.fault(OSError(errno.EIO, 'temporary')):
                self.assertEqual('binding_unavailable', self.c.store.get(self.rid)['state'])
            self.assertEqual('waiting_receipts', self.c.store.get(self.rid)['state'])
            self.assertEqual(('waiting_receipts', 0, 0, 0, 0), self.status())
        (code, data), calls = self.c.dispatch_prepared_value(self.module, self.candidate, [8, 8])
        self.assertEqual((200, 'completed', self.rid),
                         (code, data['result']['route'], data['result']['request_id']))
        self.assertEqual([1, 1], sorted(calls.values()))
        for _ in range(2):
            self.c.store.reconcile_for_delivery()
            self.c.store.deliver(self.c.inbox)
        self.assertEqual(('submitted', 0, 1, 1, 1), self.status())
        with self.c.native.read_only() as db:
            self.assertEqual(0, db.execute('SELECT count(*) FROM memory_reviews WHERE task_id=?',
                                           (self.task,)).fetchone()[0])
            self.assertEqual(2, db.execute("SELECT count(*) FROM ri_receipts WHERE status='valid'").fetchone()[0])

    def test_temporary_failures_prevent_execution_without_invalidation(self):
        for method, error in [('stat', PermissionError()), ('resolve', FileNotFoundError()),
                              ('read_bytes', OSError(errno.EIO, 'temporary'))]:
            with self.subTest(method=method), self.fault(error, method):
                self.assertEqual('binding_unavailable', self.c.store.get(self.rid)['state'])
                code, data = self.module.value_review_dispatch(self.req)
                self.assertEqual((200, 'binding_unavailable'), (code, data['result']['state']))
                self.assertEqual(0, self.status()[1])
        self.module.backends.execute.assert_not_called()
        self.assertEqual('waiting_receipts', self.c.store.get(self.rid)['state'])

    def test_pause_does_not_suppress_other_packets(self):
        other = self.c.request()
        self.c.complete(other)
        with self.fault(PermissionError()):
            self.c.store.reconcile_for_delivery()
            self.c.store.deliver(self.c.inbox)
            self.assertEqual('submitted', self.c.store.get(other['id'])['state'])
            self.assertEqual('binding_unavailable', self.c.store.get(self.rid)['state'])
        self.assertEqual(('waiting_receipts', 0, 0, 0, 0), self.status())

    def test_unverifiable_receipt_rolls_back(self):
        payload = self.c.receipt(self.request['assignments'][0], score=8)
        with self.fault(FileNotFoundError()), self.assertRaises(BindingUnavailable):
            self.c.store.receive(payload)
        self.assertEqual(0, self.c.count('ri_receipts'))
        self.assertEqual(('waiting_receipts', 0, 0, 0, 0), self.status())

    def test_confirmed_change_blocks_http_and_worker_without_events(self):
        original = self.path.read_bytes()
        self.path.write_bytes(original + b'changed')
        self.assertEqual('stale', self.c.store.get(self.rid)['state'])
        self.path.write_bytes(original)
        runner = Mock(side_effect=AssertionError('stale must never execute'))
        for _ in range(2):
            row = self.module.value_review_queue(None)[1]['items'][0]
            self.assertEqual(('blocked', 'binding_invalidated', []),
                             (row['dispatch']['status'], row['dispatch']['block_code'], row['allowed_actions']))
            self.assertEqual('blocked', self.module.value_review_dispatch(self.req)[1]['result']['route'])
            result = queue.dispatch_value_review_item(None, self.c.native, self.task, self.sha, runner=runner)
            self.assertEqual('blocked', result['status'])
            with self.assertRaisesRegex(ValueError, '失效'):
                self.c.store.record_value_dispatch(self.task, self.sha, self.rid, 'started')
        runner.assert_not_called()
        self.module.backends.execute.assert_not_called()
        self.assertEqual(('stale', 1, 0, 0, 0), self.status())

    def test_historical_invalidation_takes_precedence_over_restored_state(self):
        with self.c.store.transaction() as db:
            self.c.store.event(db, self.rid, 'binding_invalidated', {'reason': 'synthetic history'})
        self.assertEqual('waiting_receipts', self.status()[0])
        self.assertEqual([], self.module.value_review_queue(None)[1]['items'][0]['allowed_actions'])
        self.assertEqual('blocked', self.module.value_review_dispatch(self.req)[1]['result']['route'])
        self.assertEqual(('waiting_receipts', 1, 0, 0, 0), self.status())

    def test_overlapping_core_and_http_dispatch_then_retry(self):
        other = self.c.prepared_candidate()
        started, release = Event(), Event()

        def run(item, request_id):
            started.set()
            if not release.wait(8):
                raise TimeoutError()
            return {'status': 'waiting_receipts'}

        runner = Mock(side_effect=run)
        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(queue.dispatch_value_review_item, None, self.c.native,
                              self.task, self.sha, runner=runner)
            try:
                self.assertTrue(started.wait(4))
                rows = {i['task_id']: i for i in self.module.value_review_queue(None)[1]['items']}
                self.assertEqual([], rows[self.task]['allowed_actions'])
                self.assertTrue(rows[self.task]['in_progress'])
                self.assertEqual(['dispatch'], rows[other['task_id']]['allowed_actions'])
                self.assertEqual('in_progress', self.module.value_review_dispatch(self.req)[1]['result']['route'])
                second = queue.dispatch_value_review_item(None, self.c.native, self.task, self.sha, runner=runner)
                self.assertEqual('started', second['status'])
                self.assertEqual(1, self.status()[2])
            finally:
                release.set()
            self.assertEqual('waiting_receipts', job.result()['status'])
        self.assertEqual(1, runner.call_count)
        self.module.backends.execute.assert_not_called()
        self.assertFalse(queue.dispatch_in_progress(self.c.native, self.rid))
        self.assertEqual(2, self.status()[2])

    def test_guard_releases_on_failure(self):
        runner = Mock(side_effect=[RuntimeError('synthetic'), {'status': 'waiting_receipts'}])
        for status in ('failed', 'waiting_receipts'):
            result = queue.dispatch_value_review_item(None, self.c.native, self.task, self.sha, runner=runner)
            self.assertEqual(status, result['status'])
            self.assertFalse(queue.dispatch_in_progress(self.c.native, self.rid))
        self.assertEqual(2, runner.call_count)

    def test_previously_acknowledged_packet_is_masked_only_while_unreadable(self):
        (code, data), _ = self.c.dispatch_prepared_value(self.module, self.candidate, [8, 8])
        self.assertEqual((200, 'completed'), (code, data['result']['route']))
        before = self.status()
        with self.fault(PermissionError()):
            self.c.store.reconcile_for_delivery()
            transient = self.c.store.state()['decision_packets'][0]
            self.assertTrue(transient['binding_unavailable'])
            self.assertEqual(0, transient['current'])
            with self.c.native.read_only() as db:
                self.assertEqual(1, db.execute('SELECT current FROM ri_inbox').fetchone()[0])
        self.assertEqual(1, self.c.store.state()['decision_packets'][0]['current'])
        self.assertEqual(before, self.status())

    def test_first_read_failure_pauses_without_opening_a_request(self):
        fresh = self.c.prepared_candidate()
        module = self.c.value_dispatch_module()
        # The fixture also has legacy sources with no node. Use the two
        # registered synthetic CLI nodes on both attempts, never those aliases.
        module.pool.runtime.prepare = Mock(return_value={
            'route': 'run', 'selections': {'review': 'TEST-value-review', 'review_2': 'TEST-value-both'}})
        self.path = Path(fresh['staged_path'])
        with self.fault(FileNotFoundError()):
            (code, data), calls = self.c.dispatch_prepared_value(module, fresh, [8, 8])
        self.assertEqual((200, 'blocked', 'binding_unavailable', 0),
                         (code, data['result']['route'], data['result'].get('state'), len(calls)))
        with self.c.native.read_only() as db:
            self.assertFalse(db.execute('SELECT 1 FROM ri_requests WHERE candidate_id=?',
                                        (fresh['task_id'],)).fetchone())
        (code, data), calls = self.c.dispatch_prepared_value(module, fresh, [8, 8])
        self.assertEqual(('completed', [1, 1]), (data['result']['route'], sorted(calls.values())))

    def test_loss_of_independence_pauses_only_affected_packet(self):
        other = self.c.request()
        self.c.complete(other)
        with patch('xiaoba_review.agent_pool.independence', return_value=('same',)):
            self.c.store.reconcile_for_delivery()
            self.c.store.deliver(self.c.inbox)
            with self.c.native.read_only() as db:
                row = db.execute('SELECT status,error FROM ri_outbox WHERE request_id=?',
                                 (other['id'],)).fetchone()
                self.assertEqual('pending', row['status'])
                self.assertIn('不独立', row['error'])
                self.assertFalse(db.execute('SELECT 1 FROM ri_inbox WHERE request_id=?',
                                            (other['id'],)).fetchone())
        self.c.store.reconcile_for_delivery()
        self.c.store.deliver(self.c.inbox)
        self.assertEqual('submitted', self.c.store.get(other['id'])['state'])
        with patch('xiaoba_review.agent_pool.independence', return_value=('same',)):
            self.c.store.reconcile_for_delivery()
            with self.assertRaisesRegex(ValueError, '不独立'):
                self.c.store.get(other['id'])

    def test_live_assignment_in_another_dispatch_does_not_record_a_failure(self):
        import os
        aid = self.request['assignments'][0]['id']
        with self.c.store.transaction() as db:
            db.execute("UPDATE ri_assignments SET running='test-live' WHERE id=?", (aid,))
            self.c.store.event(db, self.rid, 'backend_started', {
                'assignment_id': aid, 'attempt': 'test-live', 'generation': 1, 'pid': os.getpid(),
            })
        before = self.status()
        code, data = self.module.value_review_dispatch(self.req)
        self.assertEqual((200, 'in_progress'), (code, data['result']['route']))
        self.assertEqual(before, self.status())
        self.module.backends.execute.assert_not_called()
