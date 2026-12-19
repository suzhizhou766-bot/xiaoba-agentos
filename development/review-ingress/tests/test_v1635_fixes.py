"""Regression tests for v1.6.35 review-ingress and agent-pool fixes (2026-12-19)."""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import test_review as fixtures
from xiaoba_review.agent_pool import AgentPool, Conflict
from xiaoba_review.backends import BackendRegistry
from xiaoba_review.resource_agy import InteractiveError
from xiaoba_review.resource_agy_cli import AgyCliResource


class FakeProcess:
    def __init__(self, returncode):
        self.returncode = returncode


class FakeThread:
    def join(self, timeout=None):
        return None


class PoolAndAgyFixesTest(fixtures.FixtureMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.entry = self.root / 'agy'
        self.entry.write_text('#!/bin/sh\nexit 0\n')
        self.entry.chmod(0o755)
        self.backends = BackendRegistry(self.store)
        self.addCleanup(self.backends.close)
        self.pool = AgentPool(self.store, self.backends)

    def _add_node(self, node_id, name, model='Gemini Hydrogen (XHigh)', agent_type='agy'):
        entry = self.root / agent_type
        if not entry.exists():
            entry.write_text('#!/bin/sh\nexit 0\n')
            entry.chmod(0o755)
        self.pool.add({
            'node_id': node_id,
            'name': name,
            'kind': 'review',
            'agent': agent_type.upper(),
            'agent_type': agent_type,
            'interface': 'cli',
            'entry': str(entry),
            'model': model,
        })
        return node_id

    def _mark_ready(self, node_id):
        with self.store.transaction() as db:
            source = self.store.source(db, node_id)
            source['node']['enabled'] = True
            source['node']['test'] = {'status': 'passed', 'test_id': 't-' + node_id}
            db.execute('UPDATE ri_sources SET data=? WHERE id=?', (json.dumps(source, ensure_ascii=False), node_id))

    def _create_req(self, req_id, n1, n2, channel='external_handoff'):
        return self.store.create(
            self.candidate['task_id'],
            n1,
            n2,
            'v1635 regression test',
            [{'ref': 'x', 'sha256': '0' * 64}],
            request_id=req_id,
            dsh_channel=channel,
            peer_channel=channel,
            review_type='new_experience',
        )

    def test_edit_conflict_includes_request_id_and_open_review_link(self):
        n1 = self._add_node('node-1', 'AGY-1', agent_type='agy')
        n2 = self._add_node('node-2', 'DSH-2', agent_type='dsh')
        n3 = self._add_node('node-3', 'Codex-3', agent_type='codex')
        self._mark_ready(n1)
        self._mark_ready(n2)
        self._mark_ready(n3)
        request = self._create_req('req-v1635-conflict', n1, n2)
        with self.assertRaises(Conflict) as ctx:
            self.pool.edit({'node_id': n1, 'expected_revision': 1, 'model': 'Gemini Hydrogen (High)'})
        msg = str(ctx.exception)
        self.assertIn(request['id'], msg)
        self.assertIn('/open-review?request=' + request['id'], msg)
        # Replacing seat 1 frees node-1 so editing succeeds afterward.
        a1 = next(a for a in request['assignments'] if a['source_id'] == n1)
        self.store.replace_reviewer(request['id'], n3, 'switch seat 1', assignment_id=a1['id'])
        updated = self.pool.edit({'node_id': n1, 'expected_revision': 1, 'model': 'Gemini Hydrogen (High)'})
        self.assertEqual('Gemini Hydrogen (High)', updated['node']['model'])

    def _make_agy_resource(self, stdout='', stderr='', returncode=1, model='Gemini Hydrogen (XHigh)'):
        res = object.__new__(AgyCliResource)
        res.model = model
        res._process = FakeProcess(returncode)
        res._stdout = bytearray(stdout.encode('utf-8'))
        res._stderr_text = lambda: stderr
        res._drain = lambda: None
        res._stderr_thread = FakeThread()
        return res

    def test_pre_prompt_eof_preserves_node_health_and_stays_transient(self):
        stderr = 'Eligibility check failed: Post "https://example/loadCodeAssist": EOF\n'
        res = self._make_agy_resource(stderr=stderr, returncode=1)
        with self.assertRaises(InteractiveError) as ctx:
            res._settle_exit()
        err = ctx.exception
        self.assertEqual('pre_prompt_eof', err.code)
        self.assertEqual('transient', err.failure_class)
        self.assertEqual('external_disconnect', err.pool_failure_code)
        self.assertTrue(getattr(err, 'preserve_node_health', False))
        self.assertIn('127.0.0.1:7890', err.user_message)

    def test_hard_model_and_permission_errors_not_masked_as_eof(self):
        res_model = self._make_agy_resource(
            stderr='Invalid model selection: not recognized\nEligibility check failed loadCodeAssist: EOF\n'
        )
        with self.assertRaises(InteractiveError) as ctx_model:
            res_model._settle_exit()
        self.assertEqual('model_not_recognized', ctx_model.exception.code)
        self.assertEqual('permanent', ctx_model.exception.failure_class)
        self.assertFalse(getattr(ctx_model.exception, 'preserve_node_health', False))

        res_perm = self._make_agy_resource(
            stderr='permission check failed while reading file\nEligibility check failed loadCodeAssist: EOF\n'
        )
        with self.assertRaises(InteractiveError) as ctx_perm:
            res_perm._settle_exit()
        self.assertEqual('permission_denied', ctx_perm.exception.code)

        # Success status with stale EOF warning on the SAME line must still raise receipt_missing (order proof).
        res_ok = self._make_agy_resource(
            stdout='{"status":"SUCCESS"}\n',
            stderr='warn: eligibility check failed loadCodeAssist: EOF\n',
            returncode=0,
        )
        with self.assertRaises(InteractiveError) as ctx_ok:
            res_ok._settle_exit()
        self.assertEqual('receipt_missing', ctx_ok.exception.code)

        # Markers split across separate lines must NOT match pre_prompt_eof.
        res_split = self._make_agy_resource(
            stderr='Eligibility check failed earlier\nsomething about loadCodeAssist\nunrelated EOF\n',
            returncode=1,
        )
        with self.assertRaises(InteractiveError) as ctx_split:
            res_split._settle_exit()
        self.assertNotEqual('pre_prompt_eof', ctx_split.exception.code)

    def test_backend_failed_preserves_error_summary_and_health_flag(self):
        n1 = self._add_node('bf-1', 'AGY-BF1', agent_type='agy')
        n2 = self._add_node('bf-2', 'DSH-BF2', agent_type='dsh')
        self._mark_ready(n1)
        self._mark_ready(n2)
        req = self._create_req('req-v1635-bf', n1, n2, channel='backend_adapter')
        a1 = next(a for a in req['assignments'] if a['source_id'] == n1)
        a2 = next(a for a in req['assignments'] if a['source_id'] == n2)

        class TransientEofAdapter:
            supports_resource_plan = True
            kind = 'agy'
            def resource_identity(self): return {'adapter': 'fake-agy', 'v': 1}
            def resource_plan(self, source):
                from xiaoba_review.node_runtime import spec
                return spec(source)
            def run(self, card):
                exc = InteractiveError('pre_prompt_eof', '预检连接断开（loadCodeAssist: EOF），已保留节点健康资格 token=sk-secret-1234567890')
                exc.failure_class = 'arbitrary-free-text-class'
                exc.pool_failure_code = 'bad-free-text-code'
                exc.preserve_node_health = True
                exc.exit_code = 1
                exc.error_tail = 'Eligibility check failed: loadCodeAssist: EOF api_key=sk-secret-1234567890'
                raise exc

        class HardFailAdapter:
            supports_resource_plan = True
            kind = 'dsh'
            def resource_identity(self): return {'adapter': 'fake-dsh', 'v': 1}
            def resource_plan(self, source):
                from xiaoba_review.node_runtime import spec
                return spec(source)
            def run(self, card):
                exc = InteractiveError('model_not_recognized', 'AGY不认模型名“BadModel”')
                exc.failure_class = 'permanent'
                exc.pool_failure_code = 'external_disconnect'
                exc.exit_code = 2
                exc.error_tail = '中' * 1200 + 'x\nAvailable models:\nfoo\n'
                raise exc

        adapters = {n1: TransientEofAdapter(), n2: HardFailAdapter()}
        orig_adapter_for = self.backends.adapter_for
        self.backends.adapter_for = lambda source: adapters[source['reviewer_id']]
        self.addCleanup(setattr, self.backends, 'adapter_for', orig_adapter_for)
        from xiaoba_review.node_runtime import digest, spec
        with self.store.transaction() as db:
            for nid in (n1, n2):
                src = self.store.source(db, nid)
                plan = spec(src)
                ad = adapters[nid]
                evidence = {'ok': True, 'node': nid}
                test_rec = {
                    'status': 'passed',
                    'test_id': 't-' + nid,
                    'spec_digest': digest(plan),
                    'runner_digest': digest(ad.resource_identity()),
                    'execution_evidence': evidence,
                    'evidence_digest': digest(evidence),
                }
                event_id = self.store.native._append_event_tx(
                    db, None, 'agent_pool.test_finished', {'node_id': nid, 'test': test_rec}
                )
                src['node']['test'] = dict(test_rec, event_id=event_id)
                db.execute('UPDATE ri_sources SET data=? WHERE id=?', (json.dumps(src, ensure_ascii=False), nid))
        with self.assertRaises(ValueError) as ctx1:
            self.backends.execute(a1['id'], require_test=True)
        self.assertIn('已保留节点健康资格', str(ctx1.exception))
        with self.store.transaction() as db:
            s1 = self.store.source(db, n1)
            self.assertEqual('passed', s1['node']['test']['status'])

        with self.assertRaises(ValueError) as ctx2:
            self.backends.execute(a2['id'], require_test=True)
        self.assertIn('BadModel', str(ctx2.exception))
        with self.store.transaction() as db:
            s2 = self.store.source(db, n2)
            self.assertEqual('failed', s2['node']['test']['status'])
            self.assertEqual('permanent', s2['node']['test']['failure_class'])
            self.assertEqual(2, s2['node']['test']['exit_code'])
            self.assertIn('Available models:', s2['node']['test']['error_tail'])
            events = [json.loads(r[0]) for r in db.execute(
                "SELECT payload_json FROM events WHERE event_type='open_review.backend_failed' AND json_extract(payload_json, '$.request_id')=? ORDER BY sequence",
                (req['id'],),
            ).fetchall()]
        self.assertEqual(2, len(events))
        self.assertTrue(events[0].get('preserve_node_health'))
        self.assertEqual('unknown', events[0].get('failure_class'))
        self.assertEqual('internal_unknown_candidate', events[0].get('pool_failure_code'))
        self.assertNotIn('sk-secret-1234567890', json.dumps(events[0], ensure_ascii=False))
        self.assertNotIn('sk-secret-1234567890', str(ctx1.exception))
        self.assertEqual('permanent', events[1].get('failure_class'))
        self.assertEqual('external_disconnect', events[1].get('pool_failure_code'))
        self.assertEqual(2, events[1].get('exit_code'))
        self.assertEqual('AGY不认模型名“BadModel”', s2['node']['test'].get('first_line'))
        self.assertLessEqual(len(events[1]['error_tail'].encode('utf-8')), 2000)
        self.assertLessEqual(len(s2['node']['test']['error_tail'].encode('utf-8')), 2000)
        self.assertIn('Available models:', events[1]['error_tail'])
        self.assertIn('Available models:', s2['node']['test']['error_tail'])
        self.assertTrue(events[1]['error_tail'].startswith('中'))
        self.assertNotIn('\ufffd', events[1]['error_tail'])
        self.assertNotIn('\ufffd', s2['node']['test']['error_tail'])


if __name__ == '__main__':
    unittest.main()
