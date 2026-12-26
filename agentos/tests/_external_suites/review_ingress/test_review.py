import copy
import http.client
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

REPO = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(REPO / 'development/integrated-candidate/src'),
                str(REPO / 'monitor'), str(Path(__file__).resolve().parents[1])]
sys.dont_write_bytecode = True

from xiaoba_agentos.store import EventStore
from xiaoba_agentos.config import AppConfig
from xiaoba_agentos.experience_workflow import trial_summary
from monitor_core import config, logs
from monitor_core.web import App, Context
from xiaoba_review.agent_pool import AgentPool
from xiaoba_review.store import ReviewStore, DecisionInbox, Conflict
from xiaoba_review.backends import BackendRegistry, NativeDsh
from xiaoba_review.monitor import OpenReviewModule


class FixtureMixin:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.native = EventStore(self.root / 'agentos.sqlite3')
        self.native.initialize()
        self.store = ReviewStore(self.native, self.root / 'memory-outbox')
        self.inbox = DecisionInbox()
        task_id = self.native.submit('历史候选隔离夹具', 2)
        self.native.complete_manually(task_id, '仅测试：历史候选来源任务已完成')
        candidate_path = self.root / 'memory-outbox' / f'{task_id}.md'
        candidate_path.parent.mkdir(parents=True, exist_ok=True)
        candidate_path.write_text('隔离测试，非真实经验。', encoding='utf-8')
        candidate_hash = __import__('hashlib').sha256(candidate_path.read_bytes()).hexdigest()
        # Existing ingress tests exercise the legacy review contract, not new candidate admission.
        self.native.stage_memory_candidate(task_id, str(candidate_path), candidate_hash, [])
        self.candidate = {'task_id': task_id, 'staged_path': str(candidate_path),
                          'evidence_sha256': candidate_hash}
        self.native.review_memory(task_id, 'delivery', 'approve', '仅测试初审', candidate_hash)
        for reviewer, kind, ref in [('fixture-dsh', 'dsh', 'fixture-source-a'),
                                     ('fixture-peer', 'peer', 'fixture-source-b'),
                                     ('other-peer', 'peer', 'fixture-source-c')]:
            self.store.register_source({'reviewer_id': reviewer, 'kind': kind,
                'source_ref': ref, 'provenance': '隔离测试夹具，未调用真实后台'})

    def make_method_candidate(self, *, approve=True):
        """Create a method candidate through the J11b two-review value gate."""
        import hashlib
        from xiaoba_agentos.value_queue import defer_tx

        task_id = self.native.submit('TEST method candidate for trial workflow', 2, snapshot={
            'experience_policy': {'version': 1, 'kind': 'method', 'problem_key': 'TEST-review-ingress'},
        })
        self.native.complete_manually(task_id, 'TEST completed source task')
        path = (self.root.resolve() / 'memory-outbox' / f'{task_id}.md').resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('TEST candidate for isolated validation fixture', encoding='utf-8')
        candidate_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        with self.native.connect() as db:
            defer_tx(db, task_id, {
                'version': 1, 'staged_path': str(path), 'candidate_sha256': candidate_hash,
                'source_task_ids': [], 'reason': 'no_scoring_source',
            })

        suffix = task_id[:8]
        pool = AgentPool(self.store, BackendRegistry(self.store))
        reviewers = []
        for reviewer, kind in (
            ('TEST-value-review-' + suffix, 'review'),
            ('TEST-value-both-' + suffix, 'both'),
        ):
            source = pool.add({
                'node_id': reviewer, 'name': reviewer, 'agent': reviewer,
                'kind': kind, 'interface': 'cli', 'entry': str((self.root / reviewer).resolve()),
                'model': 'TEST ' + reviewer, 'agent_type': 'other',
            })
            pool.change(reviewer, source['node']['revision'], 'toggle', True)
            reviewers.append(reviewer)
        request = self.store.create(
            task_id, reviewers[0], reviewers[1], 'TEST value assessment before initial review',
            [{'ref': str(path), 'sha256': candidate_hash}],
            review_type='new_experience', value_review=True,
        )
        for assignment in request['assignments']:
            card = assignment['card']
            receipt = {key: card[key] for key in (
                'review_request_id', 'assignment_id', 'reviewer_role', 'plan_revision',
                'reviewer_id', 'source_ref', 'candidate_sha256', 'input_digest', 'card_digest',
            )}
            receipt.update({
                'receipt_id': 'TEST-value-' + assignment['id'], 'verdict': 'FAIL',
                'findings': 'TEST synthetic value score only; no model call or user approval',
                'evidence_refs': [str(path)], 'review_type': 'new_experience', 'score': 8,
                'applicability': 'TEST fixture only',
                'started_at': time.time() - 1, 'finished_at': time.time(),
            })
            accepted = self.store.receive(receipt)
            self.store.attest(accepted['id'], accepted['digest'], 'TEST verified fixture source')
        self.store.deliver(self.inbox)
        candidate = self.native.get_memory_candidate(task_id)
        self.assertEqual('pending_delivery_review', candidate['status'])
        if approve:
            self.native.review_memory(task_id, 'delivery', 'approve', 'TEST initial review', candidate_hash)
        return {'task_id': task_id, 'staged_path': str(path), 'evidence_sha256': candidate_hash}

    def request(self, **kwargs):
        return self.store.create(self.candidate['task_id'], 'fixture-dsh', 'fixture-peer',
                                  '核查夹具方法', [{'ref': 'fixture-execution', 'sha256': 'a'*64}], **kwargs)

    def receipt(self, assignment, verdict='PASS', **kwargs):
        card = assignment['card']
        contract = card.get('receipt_contract', {})
        version = contract.get('version', 1)
        payload = {key: card[key] for key in ('review_request_id', 'assignment_id', 'reviewer_role', 'plan_revision', 'reviewer_id',
                   'source_ref', 'candidate_sha256', 'input_digest', 'card_digest')}
        refs = [c['ref'] for c in card.get('evidence_refs', []) if isinstance(c, dict)] or ['fixture']
        payload.update(receipt_id='receipt-'+assignment['id'], verdict=verdict,
                       findings='仅测试夹具审查正文；未执行真实任务。', evidence_refs=refs,
                       started_at=time.time()-1, finished_at=time.time())
        if version >= 2:
            payload.update(review_type=card.get('review_type', 'new_experience'),
                           score=8, applicability='仅测试夹具适用条件说明')
        payload.update(kwargs)
        return payload

    def complete(self, request, verdict='PASS'):
        for assignment in request['assignments']:
            received = self.store.receive(self.receipt(assignment, verdict if assignment['role']=='peer' else 'PASS'))
            self.store.attest(received['id'], received['digest'], '测试操作者核对夹具来源')

    def count(self, table):
        with self.store.transaction() as db:
            return db.execute('SELECT count(*) FROM '+table).fetchone()[0]


class ReviewTest(FixtureMixin, unittest.TestCase):

    def test_two_receipts_deliver_once_to_original_card_without_approval(self):
        request = self.request()
        self.complete(request)
        for _ in range(3):
            self.store.deliver(self.inbox)
            self.store.get(request['id'])
        self.assertEqual(self.store.get(request['id'])['state'], 'submitted')
        self.assertEqual(self.count('ri_inbox'), 1)
        self.assertEqual(self.count('memory_candidates'), 1)
        self.assertEqual(self.count('memory_reviews'), 1)
        with self.native.read_only() as db:
            candidate = db.execute('SELECT * FROM memory_candidates WHERE task_id=?',
                                   (self.candidate['task_id'],)).fetchone()
            summary = trial_summary(db, candidate)
            self.assertEqual('legacy', summary['kind'])
            self.assertEqual([], summary['trials'])
        self.assertTrue(self.native.verify_event_chain()['ok'])

    def test_missing_dsh_or_peer_never_submits(self):
        for role in ['dsh', 'peer']:
            request = self.request()
            assignment = next(a for a in request['assignments'] if a['role']==role)
            receipt = self.store.receive(self.receipt(assignment))
            self.store.attest(receipt['id'], receipt['digest'], '核对夹具')
            self.store.deliver(self.inbox)
        self.assertEqual(self.count('ri_inbox'), 0)

    def test_self_claimed_identity_does_not_count(self):
        request = self.request()
        for assignment in request['assignments']:
            payload = self.receipt(assignment)
            payload['identity_verified'] = True
            self.assertEqual(self.store.receive(payload)['status'], 'identity_pending')
        self.store.deliver(self.inbox)
        self.assertEqual(self.count('ri_inbox'), 0)

    def test_alias_same_actual_source_and_non_dsh_fixed_rejected(self):
        self.store.register_source({'reviewer_id': 'alias', 'kind':'peer', 'source_ref':'fixture-source-a', 'provenance':'alias'})
        with self.assertRaises(ValueError):
            self.store.create(self.candidate['task_id'], 'fixture-dsh', 'alias', 'scope', ['fixture'])
        with self.assertRaises(ValueError):
            self.store.create(self.candidate['task_id'], 'fixture-peer', 'other-peer', 'scope', ['fixture'])
        self.assertEqual(self.count('ri_requests'), 0)

    def test_offline_retry_does_not_rerun_reviewers(self):
        request = self.request()
        self.complete(request)
        self.inbox.online = False
        self.store.deliver(self.inbox)
        self.assertEqual(self.store.get(request['id'])['state'], 'pending_center')
        self.assertEqual(self.count('ri_inbox'), 0)
        self.inbox.online = True
        self.store.deliver(self.inbox)
        self.store.deliver(self.inbox)
        self.assertEqual(self.count('ri_inbox'), 1)
        self.assertEqual(self.count('ri_receipts'), 2)

    def test_fail_and_needs_info_still_reach_center(self):
        for verdict in ['FAIL', 'NEEDS_INFO']:
            request = self.request()
            self.complete(request, verdict)
            self.store.deliver(self.inbox)
        packets = self.store.state()['decision_packets']
        self.assertEqual(len(packets), 2)
        self.assertTrue(all(not p['data']['all_pass'] for p in packets))
        self.assertEqual(self.count('memory_reviews'), 1)

    def test_content_drift_invalidates_old_inbox(self):
        request = self.request()
        self.complete(request)
        self.store.deliver(self.inbox)
        Path(self.candidate['staged_path']).write_text('changed fixture')
        self.assertEqual(self.store.get(request['id'])['state'], 'stale')
        self.assertFalse(self.store.state()['decision_packets'][0]['current'])

    def test_initial_review_change_invalidates_receipts(self):
        request = self.request()
        self.complete(request)
        self.native.review_memory(self.candidate['task_id'], 'delivery', 'approve', '重新测试初审', self.candidate['evidence_sha256'])
        self.store.deliver(self.inbox)
        self.assertEqual(self.store.get(request['id'])['state'], 'stale')
        self.assertEqual(self.count('ri_inbox'), 0)

    def test_repeat_and_parallel_receipts_are_idempotent_conflicts_preserved(self):
        assignment = self.request()['assignments'][0]
        payload = self.receipt(assignment)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.store.receive(payload), range(8)))
        self.assertTrue(all(r['digest']==results[0]['digest'] for r in results))
        self.assertEqual(self.count('ri_receipts'), 1)
        with self.assertRaises(Conflict):
            self.store.receive({**payload, 'findings':'different content'})

    def test_concurrent_dispatch_single_inbox_and_single_ack_event(self):
        request = self.request()
        self.complete(request)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: self.store.deliver(self.inbox), range(8)))
        self.assertEqual(self.count('ri_inbox'), 1)
        history = self.store.get(request['id'])['history']
        self.assertEqual(sum(h['event_type']=='open_review.center_acknowledged' for h in history), 1)

    def test_new_invalid_receipt_cannot_leave_old_success_current(self):
        request = self.request()
        self.complete(request)
        self.store.deliver(self.inbox)
        payload = self.receipt(request['assignments'][0])
        payload.update(receipt_id='new-invalid', input_digest='old-version')
        self.assertEqual(self.store.receive(payload)['status'], 'invalid')
        state = self.store.state()
        self.assertEqual(state['requests'][0]['state'], 'waiting_receipts')
        self.assertFalse(state['decision_packets'][0]['current'])

    def test_replace_peer_preserves_dsh_and_failure_history(self):
        request = self.request()
        self.complete(request, 'FAIL')
        replacement = self.store.replace_peer(request['id'], 'other-peer', '用户更换第二方')
        self.assertEqual(len(replacement['assignments']), 3)
        self.assertEqual(len(replacement['receipts']), 2)
        new = next(a for a in replacement['assignments'] if a['active'] and a['role']=='peer')
        received = self.store.receive(self.receipt(new))
        self.store.attest(received['id'], received['digest'], '核对新来源')
        self.store.deliver(self.inbox)
        self.assertEqual(self.count('ri_receipts'), 3)
        self.assertEqual(self.store.get(request['id'])['state'], 'submitted')
        packet = next(p for p in self.store.state()['decision_packets'] if p['current'])
        # C04-02: current seats both PASS → all_pass; historical FAIL stays in prior_failures only.
        self.assertTrue(packet['data']['all_pass'])
        self.assertEqual(len(packet['data']['prior_failures']), 1)
        stale = next(a for a in replacement['assignments'] if not a['active'])
        payload = self.receipt(stale)
        payload['receipt_id'] = 'late-replaced'
        self.assertEqual(self.store.receive(payload)['status'], 'invalid')

    def test_replacing_a_reviewer_with_itself_preserves_the_active_plan(self):
        request = self.request()
        self.complete(request)
        self.store.deliver(self.inbox)
        before = self.store.get(request['id'])
        current_peer = next(seat for seat in before['assignments'] if seat['role'] == 'peer')
        with self.assertRaisesRegex(ValueError, '替换前后实际来源相同'):
            self.store.replace_reviewer(request['id'], current_peer['source_id'], 'TEST replacement',
                                        assignment_id=current_peer['id'])
        self.assertEqual(before, self.store.get(request['id']))

    def test_b19_and_version_mismatch_retained_as_invalid(self):
        assignment = self.request()['assignments'][0]
        for i, changed in enumerate([{'findings':''}, {'findings':'<invoke tool="x"></invoke>'},
                                     {'card_digest':'wrong'}, {'evidence_refs':[]}, {'finished_at':0}]):
            payload = self.receipt(assignment)
            payload.update(changed, receipt_id='invalid-'+str(i))
            self.assertEqual(self.store.receive(payload)['status'], 'invalid')
        self.assertEqual(self.count('ri_receipts'), 5)

    def test_arbitrary_backend_registry_and_unknown_no_fallback(self):
        request = self.request(peer_channel='backend_adapter')
        peer = next(a for a in request['assignments'] if a['role']=='peer')
        registry = BackendRegistry(self.store)
        with self.assertRaisesRegex(ValueError, '未登记后台'):
            registry.execute(peer['id'])
        class AnyBackend:
            kind, source_ref = 'peer', 'fixture-source-b'
            def run(self, card):
                return {'verdict':'PASS', 'findings':'任意测试后台实际回调。', 'evidence_refs':['fixture-run']}
        registry.register('fixture-peer', AnyBackend())
        registry.execute(peer['id'])
        self.assertEqual(self.count('ri_receipts'), 1)
        with self.assertRaises(Conflict):
            registry.execute(peer['id'])

    def test_native_dsh_never_accepts_mock_or_unknown_agent(self):
        config = AppConfig(self.root/'config.json', {'agents':[{'name':'dsh', 'type':'mock', 'driver':'dsh'}]})
        with self.assertRaises(ValueError):
            NativeDsh(config, 'dsh', 'real-source')

    def test_broken_native_chain_stops_dual_review_writes(self):
        with sqlite3.connect(self.native.path) as db:
            db.execute("UPDATE events SET payload_json='{}' WHERE sequence=(SELECT max(sequence) FROM events)")
        self.assertFalse(self.native.verify_event_chain()['ok'])
        with self.assertRaisesRegex(ValueError, '事件链损坏'):
            self.request()

    def test_restart_preserves_sources_packets_and_ack(self):
        request = self.request()
        self.complete(request)
        self.store.deliver(self.inbox)
        restarted = ReviewStore(EventStore(self.native.path), self.root/'memory-outbox')
        restarted.deliver(DecisionInbox())
        self.assertEqual(restarted.get(request['id'])['state'], 'submitted')
        self.assertEqual(len(restarted.state()['decision_packets']), 1)

    def test_scores_are_preserved_without_inventing_thresholds(self):
        request = self.request()
        for assignment in request['assignments']:
            payload = self.receipt(assignment)
            if assignment['role']=='peer':
                payload['scores']={'scale_version':'fixture-only-v1','dimensions':[{'name':'适用性','value':3,'reason':'仅夹具结果'}]}
            received = self.store.receive(payload)
            self.store.attest(received['id'], received['digest'], '核对夹具')
        self.store.deliver(self.inbox)
        reviews = self.store.state()['decision_packets'][0]['data']['reviews']
        peer = next(r['receipt'] for r in reviews if r['receipt']['reviewer_id']=='fixture-peer')
        dsh = next(r['receipt'] for r in reviews if r['receipt']['reviewer_id']=='fixture-dsh')
        self.assertEqual(peer['scores']['dimensions'][0]['value'], 3)
        self.assertNotIn('scores', dsh)
        self.assertEqual(self.count('memory_reviews'), 1)

    def test_inbox_partial_write_failure_rolls_back_before_retry(self):
        request = self.request()
        self.complete(request)
        class FailsAfterWrite(DecisionInbox):
            def accept(self, db, row):
                super().accept(db, row)
                raise OSError('simulated receiver crash after write')
        self.store.deliver(FailsAfterWrite())
        self.assertEqual(self.count('ri_inbox'),0)
        self.assertEqual(self.store.get(request['id'])['state'],'pending_center')
        self.store.deliver(self.inbox)
        self.assertEqual(self.count('ri_inbox'),1)


class HttpTest(FixtureMixin, unittest.TestCase):
    def test_terminal_preview_is_guarded_and_rejects_input_or_commands(self):
        path='/api/agent-pool/preview'
        self.assertEqual(self.fetch(path,{'node_id':'fixture-peer'},False)[0],403)
        self.assertEqual(self.fetch(path)[0],404)
        for field in ('input','command','decision','path'):
            self.assertEqual(self.fetch(path,{'node_id':'fixture-peer',field:'TEST forbidden'})[0],400)
        self.assertEqual(self.fetch('/api/agent-pool/terminal-input',{'node_id':'fixture-peer','input':'TEST'})[0],404)

    def test_terminal_preview_does_not_deliver_outbox_change_tests_or_approve(self):
        before=self.native.path.read_bytes();events=self.count('events')
        code,value=self.fetch('/api/agent-pool/preview',{'node_id':'fixture-peer'})
        self.assertEqual(code,200,value);self.assertTrue(value['preview']['read_only'])
        self.assertFalse(value['preview']['supported'])
        self.assertEqual(self.native.path.read_bytes(),before)
        self.assertEqual(self.count('events'),events);self.assertEqual(self.count('memory_reviews'),1)

    def test_terminal_preview_rejects_other_origin_with_even_valid_page_token(self):
        conn=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=5)
        try:
            conn.request('POST','/api/agent-pool/preview',json.dumps({'node_id':'fixture-peer'}),
                {'Content-Type':'application/json','X-Xiaoba-Token':self.ctx.page_token,'Origin':'https://example.invalid'})
            response=conn.getresponse();self.assertEqual(response.status,403);response.read()
        finally:conn.close()

    def setUp(self):
        super().setUp()
        ctx = Context(config.load(self.root/'none.json', {'port':0}), logs.setup(None), 0)
        self.module = OpenReviewModule(ctx, self.store, self.inbox, BackendRegistry(self.store))
        self.app = App(ctx)
        self.app.register(self.module)
        self.server = self.app.server()
        port = self.server.server_port
        ctx.port = port
        ctx.hosts = {'127.0.0.1:'+str(port)}
        ctx.origins = {'http://127.0.0.1:'+str(port)}
        self.ctx = ctx
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def fetch(self, path, payload=None, authorized=True):
        conn=http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        headers={'Content-Type':'application/json','Origin':next(iter(self.ctx.origins))}
        if authorized:
            headers['X-Xiaoba-Token'] = self.ctx.page_token
        try:
            conn.request('POST' if payload is not None else 'GET', path,
                         json.dumps(payload) if payload is not None else None, headers)
            response = conn.getresponse()
            raw=response.read()
            return response.status, json.loads(raw) if 'application/json' in response.getheader('Content-Type','') else raw
        finally:
            conn.close()

    def test_http_operator_workflow_and_csrf(self):
        self.assertEqual(self.fetch('/open-review')[0], 200)
        self.assertEqual(self.fetch('/api/open-review/receipts', {}, False)[0], 403)
        request = self.request()
        for assignment in request['assignments']:
            code, result = self.fetch('/api/open-review/receipts', self.receipt(assignment))
            self.assertEqual(code, 200)
            self.assertEqual(self.fetch('/api/open-review/attest', {
                'receipt_id':result['result']['id'], 'expected_digest':result['result']['digest'], 'note':'HTTP 夹具来源核对'})[0],200)
        code,state = self.fetch('/api/open-review/state')
        self.assertEqual(code,200)
        self.assertEqual(state['requests'][0]['state'],'submitted')
        self.assertEqual(len(state['decision_packets']),1)
        self.assertEqual(self.count('memory_reviews'),1)

    def test_materials_link_same_version_to_initial_feedback_without_writes(self):
        candidate = self.make_method_candidate(approve=False)
        code, result = self.fetch('/api/open-review/materials')
        self.assertEqual(200, code)
        [pending] = result['materials']
        self.assertEqual('pending_delivery_review', pending['candidate_status'])
        self.assertEqual('review', pending['candidate_action'])
        self.assertEqual([], pending['decisions'])
        self.native.review_memory(candidate['task_id'], 'delivery', 'approve', 'TEST initial review',
                                  candidate['evidence_sha256'])
        before = self.native.path.read_bytes()
        code, result = self.fetch('/api/open-review/materials')
        self.assertEqual(200, code)
        [material] = result['materials']
        self.assertEqual(candidate['task_id'], material['candidate_id'])
        self.assertEqual(candidate['evidence_sha256'], material['candidate_sha256'])
        self.assertEqual('delivery_approved', material['candidate_status'])
        self.assertEqual('view', material['candidate_action'])
        self.assertTrue(material['same_version'])
        self.assertEqual(['FAIL', 'FAIL'], [vote['verdict'] for vote in material['verdicts']])
        [decision] = material['decisions']
        self.assertEqual(('delivery', 'approve', 'TEST initial review'),
                         (decision['stage'], decision['decision'], decision['note']))
        self.assertNotIn('subject', material)
        self.assertEqual(before, self.native.path.read_bytes())

        # Make the intake projection mark the old request stale through its own workflow.
        self.assertEqual('stale', self.store.get(material['request_id'])['state'])
        code, result = self.fetch('/api/open-review/materials')
        self.assertEqual(200, code)
        [historical] = result['materials']
        self.assertFalse(historical['current'])
        self.assertTrue(historical['same_version'])
        self.assertEqual([decision], historical['decisions'])
        self.assertEqual('view', historical['candidate_action'])

    def test_http_resume_and_diff_require_csrf(self):
        for endpoint in ('resume','diff'):
            self.assertEqual(self.fetch('/api/open-review/validation/'+endpoint,{},False)[0],403)

    def test_http_resume_preserves_round_two_without_execution(self):
        from xiaoba_agentos.experience_workflow import advance_validation_round, verify_final_qualification
        self.candidate = self.make_method_candidate()
        self.native.apply_validation_extension()
        sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'integrated-candidate'/'tests'))
        from fixtures_validation import native_trial
        native_trial(self.native,self.candidate,False,card={'problem_key':'TEST-review-ingress'},runtime=self.root)
        with self.native.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            advance_validation_round(self.native,db,self.candidate['task_id'],{'failure_class':'tool_unavailable'})
        code,out=self.fetch('/api/open-review/validation/resume',{'candidate_id':self.candidate['task_id']})
        self.assertEqual(code,200,out);self.assertEqual(out['result']['resumed_round'],2)
        self.assertEqual(self.native.get_validation_lineage(self.candidate['task_id'])['rounds_used'],1)
        self.assertEqual(self.fetch('/api/open-review/validation/resume',{'candidate_id':self.candidate['task_id']})[0],400)

    def test_http_bound_diff_is_idempotent_and_preserves_human_rejection(self):
        self.candidate = self.make_method_candidate()
        self.native.apply_validation_extension()
        sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'integrated-candidate'/'tests'))
        from fixtures_validation import native_trial,bound_diff
        from xiaoba_agentos.experience_workflow import verify_final_qualification
        native_trial(self.native,self.candidate,False,card={'problem_key':'TEST-review-ingress'},runtime=self.root)
        native_trial(self.native,self.candidate,card={'problem_key':'TEST-review-ingress'},runtime=self.root)
        materials=bound_diff(self.native,self.candidate['task_id'])
        payload={'candidate_id':self.candidate['task_id'],'materials':materials}
        for _ in range(2):
            code,out=self.fetch('/api/open-review/validation/diff',payload);self.assertEqual(code,200,out)
        self.assertEqual(self.native.get_validation_lineage(self.candidate['task_id'])['rounds_used'],2)
        with self.native.read_only() as db:self.assertTrue(verify_final_qualification(db,self.candidate['task_id'])['qualified'])
        self.native.review_memory(self.candidate['task_id'],'final','reject','TEST人工拒绝',self.candidate['evidence_sha256'])
        self.assertEqual(self.fetch('/api/open-review/validation/diff',payload)[0],400)
        self.assertEqual(self.fetch('/api/open-review/validation/resume',{'candidate_id':self.candidate['task_id']})[0],400)
        self.assertEqual(self.native.get_memory_candidate(self.candidate['task_id'])['status'],'final_rejected')

    def test_http_fabricated_diff_does_not_promote(self):
        self.native.apply_validation_extension()
        code,out=self.fetch('/api/open-review/validation/diff',{'candidate_id':self.candidate['task_id'],'materials':{'remediation':'关键词拼凑'}})
        self.assertEqual(code,400,out)
        self.assertEqual(self.native.get_memory_candidate(self.candidate['task_id'])['status'],'delivery_approved')

    # 第三项：审查材料只读投影 → 前端渲染的权威验证状态契约
    def _material_projection(self):
        code, result = self.fetch('/api/open-review/materials')
        self.assertEqual(200, code)
        return result['materials']

    def test_materials_validation_matches_authoritative_trial_summary(self):
        candidate = self.make_method_candidate(approve=True)
        [material] = self._material_projection()
        with self.native.read_only() as db:
            row = db.execute('SELECT * FROM memory_candidates WHERE task_id=?',
                             (candidate['task_id'],)).fetchone()
            expected = trial_summary(db, row)
            basis = expected.get('validation_basis') or {}
        view = material['validation']
        self.assertTrue(view['available'])
        self.assertEqual(expected['state'], view['state'])
        self.assertEqual(bool(expected['ready']), view['ready'])
        self.assertEqual(bool(expected['required']), view['required'])
        self.assertEqual(expected['kind'], view['kind'])
        self.assertEqual(basis.get('route'), view['route'])
        self.assertEqual(list(basis.get('required_checks') or []), view['checks'])

    def test_materials_validation_projects_ready_final_and_keeps_route(self):
        candidate = self.make_method_candidate(approve=True)
        self.native.apply_validation_extension()
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'integrated-candidate' / 'tests'))
        from fixtures_validation import native_trial
        native_trial(self.native, candidate, True,
                     card={'problem_key': 'TEST-review-ingress'}, runtime=self.root)
        [material] = self._material_projection()
        view = material['validation']
        self.assertTrue(view['available'])
        self.assertEqual('ready_for_final', view['state'])
        self.assertTrue(view['ready'])
        self.assertTrue(view['required'])
        self.assertTrue(material['same_version'])
        self.assertEqual('view', material['candidate_action'])

    def test_materials_validation_reports_awaiting_trial_as_unlinked(self):
        # Mirrors the reproduced card: awaiting_trial, rounds_used=0, trials=[].
        candidate = self.make_method_candidate(approve=True)
        [material] = self._material_projection()
        with self.native.read_only() as db:
            row = db.execute('SELECT * FROM memory_candidates WHERE task_id=?',
                             (candidate['task_id'],)).fetchone()
            expected = trial_summary(db, row)
        self.assertEqual('awaiting_trial', expected['state'])
        self.assertEqual(0, expected['rounds_used'])
        self.assertEqual([], expected['trials'])
        view = material['validation']
        self.assertTrue(view['available'])
        self.assertEqual('awaiting_trial', view['state'])
        self.assertEqual(expected['rounds_used'], view['rounds_used'])
        self.assertEqual(len(expected['trials']), view['trial_count'])
        self.assertFalse(view['ready'])

    def test_materials_validation_never_claims_ready_for_blocked_final(self):
        candidate = self.make_method_candidate(approve=True)
        # A blocked card can carry pending_final_review status while validation is unfinished.
        with self.native.connect() as db:
            db.execute("UPDATE memory_candidates SET status='pending_final_review' WHERE task_id=?",
                       (candidate['task_id'],))
        [material] = self._material_projection()
        self.assertEqual('pending_final_review', material['candidate_status'])
        view = material['validation']
        self.assertTrue(view['available'])
        self.assertFalse(view['ready'])
        self.assertNotEqual('ready_for_final', view['state'])


if __name__=='__main__':
    unittest.main()
