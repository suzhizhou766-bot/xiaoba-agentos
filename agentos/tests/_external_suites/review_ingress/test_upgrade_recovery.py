"""Use the synthetic integration fixtures only. Never run a reviewer."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_review as fixtures
import test_manual_channel as channels
from monitor_core.modules.review import FrozenModule
from xiaoba_review.node_runtime import readiness, spec, digest


class MaintenanceTest(fixtures.FixtureMixin, unittest.TestCase):
    def cycle(self):
        self.store.reconcile_for_delivery()
        self.store.deliver(self.inbox)

    def idle(self):
        with patch.object(self.store, 'transaction', side_effect=AssertionError('idle write')), \
             patch.object(type(self.native), 'verify_event_chain_tx', wraps=self.native.verify_event_chain_tx) as verify:
            self.cycle()
            self.assertEqual(verify.call_count, 1)

    def test_ack_then_binding_change_then_stale_idle(self):
        self.complete(self.request())
        self.cycle()
        self.idle()
        Path(self.candidate['staged_path']).write_text('synthetic change')
        self.cycle()
        with self.native.read_only() as db:
            self.assertEqual(db.execute('SELECT state FROM ri_requests').fetchone()[0], 'stale')
            self.assertEqual(db.execute('SELECT current FROM ri_inbox').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT status FROM ri_outbox').fetchone()[0], 'stale')
        self.idle()

    def test_settled_v2_ack_does_not_reassess(self):
        candidate = self.make_method_candidate(approve=False)
        self.idle()
        self.assertEqual(self.native.get_memory_candidate(candidate['task_id'])['status'], 'pending_delivery_review')
        self.assertEqual(self.count('ri_receipts'), 2)

    def test_retry_once_without_new_receipts(self):
        self.complete(self.request())
        self.inbox.online = False
        self.cycle()
        self.assertEqual(self.count('ri_inbox'), 0)
        self.inbox.online = True
        self.cycle()
        self.idle()
        self.assertEqual(self.count('ri_inbox'), 1)
        self.assertEqual(self.count('ri_receipts'), 2)

    def test_changed_receipt_revokes_current_packet(self):
        self.complete(self.request())
        self.cycle()
        with self.native.connect() as db:
            db.execute("UPDATE ri_receipts SET status='invalid' WHERE rowid=1")
        self.cycle()
        with self.native.read_only() as db:
            self.assertEqual(db.execute('SELECT state FROM ri_requests').fetchone()[0], 'waiting_receipts')
            self.assertEqual(db.execute('SELECT current FROM ri_inbox').fetchone()[0], 0)

    def test_corrupt_chain_always_blocks_timer(self):
        self.complete(self.request())
        with self.native.connect() as db:
            db.execute("UPDATE events SET event_hash='bad' WHERE sequence=1")
        with self.assertRaisesRegex(ValueError, '审计事件链损坏'):
            self.cycle()
        with self.native.read_only() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM ri_inbox").fetchone()[0], 0)

    def test_test_required_reason_and_evidence_gate(self):
        node = dict(version=1, revision=1, enabled=True, removed=False, name='X',
                    model='fixture', entry='fixture', interface='cli')
        source = dict(reviewer_id='fixture',source_ref='fixture',kind='review',node=node)
        adapter = SimpleNamespace(supports_resource_plan=True, resource_identity=lambda: {'v':1})
        with self.native.read_only() as db:
            def check():
                result = readiness(db, source, lambda _: adapter)
                self.assertFalse(result['ready'])
                return result
            self.assertEqual(check(), {'ready':False, 'reason':'test_required'})
            node['test'] = dict(status='passed', spec_digest=digest(spec(source)), runner_digest='old')
            self.assertEqual(check()['retest_reason'], 'runner_changed')
            node['model'] = 'fixture2'
            self.assertEqual(check()['retest_reason'], 'spec_changed')
            node['model'] = 'fixture'
            node['test']['runner_digest'] = digest({'v':1})
            self.assertEqual(check()['reason'], 'test_evidence_invalid')
            node['test'].update(status='failed', reason='cli_not_logged_in')
            self.assertEqual(check()['retest_reason'], 'login_check_required')
            node['test']['runner_digest'] = 'obsolete'
            self.assertNotIn('retest_reason', check())

    def test_monitor_does_not_guess_legacy_or_misaligned_gates(self):
        task = dict(id='fixture', freeze_json='{"failures":[{"agent":"A"},{"agent":"B"}]}')
        for gates in (None, [False], [1, 'false']):
            rows = FrozenModule._item(dict(task, failure_health_required=gates), {})['failures']
            self.assertFalse(any('healthRequired' in f for f in rows))
        rows = FrozenModule._item(dict(task, failure_health_required=[False,True]), {})['failures']
        self.assertEqual([f['healthRequired'] for f in rows], [False, True])

    def invalidate_then_restore_body(self, req):
        path = Path(self.candidate['staged_path'])
        body = path.read_bytes()
        path.write_bytes(b'changed fixture body')
        self.cycle()
        self.assertEqual(self.store.get(req['id'])['state'], 'stale')
        path.write_bytes(body)
        for _ in range(3):
            self.idle()

    def test_old_receipt_and_old_card_stay_invalid_after_restart(self):
        req = self.request()
        self.invalidate_then_restore_body(req)
        self.store = fixtures.ReviewStore(self.native, self.root / 'memory-outbox')
        self.assertEqual(self.store.get(req['id'])['state'], 'stale')
        for seat in req['assignments']:
            received = self.store.receive(self.receipt(seat))
            self.assertEqual(received['status'], 'invalid')
            with self.assertRaises(ValueError):
                self.store.attest(received['id'], received['digest'], 'synthetic late arrival')
        self.assertEqual(self.count('ri_inbox'), 0)
        new = self.request()
        self.assertNotEqual(new['id'], req['id'])
        self.complete(new)
        self.cycle()
        self.assertEqual(self.store.get(new['id'])['state'], 'submitted')
        self.assertEqual(self.store.get(req['id'])['state'], 'stale')
        self.assertEqual(self.count('ri_inbox'), 1)
        self.assertEqual(self.count('memory_reviews'), 1)

    def test_acknowledged_packet_does_not_get_a_second_ack_on_restore(self):
        req = self.request()
        self.complete(req)
        self.cycle()
        self.invalidate_then_restore_body(req)
        self.assertEqual(self.store.get(req['id'])['state'], 'stale')
        self.assertFalse(self.store.state()['decision_packets'][0]['current'])
        self.idle()
        with self.native.read_only() as db:
            self.assertEqual(db.execute(
                "SELECT count(*) FROM events WHERE event_type='open_review.center_acknowledged'"
            ).fetchone()[0], 1)

    def test_historical_pending_projection_cannot_override_invalidation_event(self):
        req = self.request()
        self.complete(req)
        self.inbox.online = False
        self.cycle()
        self.invalidate_then_restore_body(req)
        self.inbox.online = True
        # Recreate the state left by the earlier timer after a temporary file change.
        with self.native.connect() as db:
            db.execute("UPDATE ri_requests SET state='pending_center' WHERE id=?", (req['id'],))
        self.cycle()
        with self.native.read_only() as db:
            self.assertEqual(db.execute('SELECT state FROM ri_requests').fetchone()[0], 'stale')
            self.assertEqual(db.execute('SELECT status FROM ri_outbox').fetchone()[0], 'stale')
            self.assertEqual(db.execute(
                "SELECT count(*) FROM events WHERE event_type='open_review.binding_invalidated'"
            ).fetchone()[0], 1)
        self.assertEqual(self.count('ri_inbox'), 0)

    def test_parallel_timer_delivery_is_idempotent(self):
        from concurrent.futures import ThreadPoolExecutor
        req = self.request()
        self.complete(req)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: self.cycle(), range(12)))
        self.idle()
        self.assertEqual(self.count('ri_inbox'), 1)
        self.assertEqual(self.count('ri_receipts'), 2)
        with self.native.read_only() as db:
            self.assertEqual(db.execute(
                "SELECT count(*) FROM events WHERE event_type='open_review.center_acknowledged'"
            ).fetchone()[0], 1)
        self.assertTrue(self.native.verify_event_chain()['ok'])

    def test_stale_value_dispatch_is_blocked_before_either_executor(self):
        from hashlib import sha256
        from unittest.mock import Mock
        from xiaoba_agentos.value_queue import (
            defer_tx, value_dispatch_request_id, _run_value_review_request,
        )
        task = self.native.submit('synthetic pending score', 2, snapshot={
            'experience_policy': {'version':1,'kind':'method','problem_key':'synthetic-score'},
        })
        self.native.complete_manually(task, 'synthetic complete')
        path = self.root / 'memory-outbox' / (task+'.md')
        body = b'synthetic pending only'
        path.write_bytes(body)
        checksum = sha256(body).hexdigest()
        rid = value_dispatch_request_id(task, checksum)
        with self.native.connect() as db:
            defer_tx(db, task, dict(version=1, staged_path=str(path), candidate_sha256=checksum,
                                    source_task_ids=[], reason='no_scoring_source'))
        pool = fixtures.AgentPool(self.store, fixtures.BackendRegistry(self.store))
        for name in ('synthetic-left','synthetic-right'):
            src = pool.add(dict(node_id=name, name=name, agent=name, kind='review',
                                interface='cli', entry=str(self.root/name), model=name, agent_type='other'))
            pool.change(name, src['node']['revision'], 'toggle', True)
        self.store.create(task, 'synthetic-left','synthetic-right','synthetic admission',
                          [{'ref':str(path),'sha256':checksum}], request_id=rid,
                          review_type='new_experience',value_review=True)
        path.write_bytes(b'fixture version changed')
        self.cycle()
        path.write_bytes(body)
        item = self.native.value_review_queue()[0]
        backends = Mock()
        backends.execute.side_effect = AssertionError('stale dispatch reached an executor')
        result = _run_value_review_request(self.native,self.store,backends,pool,item,rid,inbox=self.inbox)
        self.assertEqual(result['status'], 'blocked')
        module = fixtures.OpenReviewModule.__new__(fixtures.OpenReviewModule)
        module.store, module.inbox, module.backends = self.store, self.inbox, backends
        status, reply = module.value_review_dispatch(SimpleNamespace(
            json=lambda: {'candidate_id':task,'candidate_sha256':checksum}))
        self.assertEqual(status, 200)
        self.assertEqual(reply['result']['route'], 'blocked')
        self.assertEqual(self.native.value_review_queue()[0]['dispatch']['status'], 'blocked')
        backends.execute.assert_not_called()
        self.assertEqual(self.count('ri_receipts'), 0)
        self.assertEqual(self.count('memory_reviews'), 1)


class StaleHandoffTest(channels.ManualFixture, unittest.TestCase):
    def test_restore_does_not_enable_manual_delivery_of_an_invalidated_card(self):
        request = self.request()
        aid = self.assignment(request, 'peer')['id']
        self.store.manual_prepare(aid, 'paste')
        path = Path(self.candidate['staged_path'])
        body = path.read_bytes()
        path.write_bytes(b'fixture changed')
        self.store.reconcile_for_delivery()
        path.write_bytes(body)
        restored = self.store.get(request['id'])
        self.assertEqual(restored['state'], 'stale')
        self.assertFalse(any(a.get('manual') for a in restored['assignments']))
        with self.assertRaisesRegex(ValueError, '失效'):
            self.store.manual_prepare(aid, 'paste')
        with self.assertRaisesRegex(ValueError, '失效'):
            self.store.manual_mark_sent(aid)
        self.assertEqual(self.count('ri_receipts'), 0)
