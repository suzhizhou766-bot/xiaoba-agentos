"""Synthetic material list extension. No service or live data required."""
import json
from pathlib import Path
import sys
import unittest
from test_review import FixtureMixin

_CORE_TESTS = Path(__file__).resolve().parents[3] / 'development' / 'integrated-candidate' / 'tests'
if _CORE_TESTS.is_dir() and str(_CORE_TESTS) not in sys.path:
    sys.path.append(str(_CORE_TESTS))

class ContextTests(FixtureMixin,unittest.TestCase):
    def revision_packet(self):
        # Only construct projection inputs in the fixture. No actual revision or publishing.
        from xiaoba_agentos import formal_review as formal
        c=self.make_method_candidate(approve=False)
        source=self.candidate
        rid=self.native.append_event(None,formal.REVISION,dict(source_task_id=source['task_id'],
            source_sha256=source['evidence_sha256'],real_task_id=c['task_id']))
        sha=c['evidence_sha256']
        self.native.append_event(None,formal.PREFIX+'draft_submitted',dict(request_id=rid,
            draft={'path':c['staged_path'],'sha256':sha}))
        with self.native.connect() as db:
            packet=json.loads(db.execute('select data from ri_inbox').fetchone()[0])
            packet['subject'].update(review_type='reuse_change',source_sha256=source['evidence_sha256'])
            db.execute("update ri_requests set candidate_id=?",(rid,))
            db.execute("update ri_inbox set data=?,digest=?",(json.dumps(packet),formal.digest(packet)))
        return rid,sha

    def test_revision_projected_states(self):
        from unittest.mock import patch
        from xiaoba_agentos import formal_review as formal
        rid,sha=self.revision_packet()
        with patch.object(formal,'_source',return_value={}):
            [row]=self.view()['materials']
            self.assertEqual((rid,sha,'pending','review'),tuple(row[k] for k in
                ('candidate_id','candidate_sha256','candidate_status','candidate_action')))
            with self.native.connect() as db:
                db.execute("update ri_inbox set current=0")
            [row]=self.view()['materials']
            self.assertEqual(('awaiting_review','view'),(row['candidate_status'],row['candidate_action']))
        with patch.object(formal,'_source',side_effect=ValueError('stale')):
            [row]=self.view()['materials']
            self.assertEqual(('stale','view'),(row['candidate_status'],row['candidate_action']))

    def test_revision_closed_only_binds_exact_reviewed_version(self):
        from xiaoba_agentos import formal_review as formal
        rid,sha=self.revision_packet()
        self.native.append_event(None,formal.PREFIX+'decided',dict(request_id=rid,decision='approve',
            reviewed_sha256=sha,decided_at=1,note='TEST'))
        [row]=self.view()['materials']
        self.assertEqual(('approved','view','approve'),
            (row['candidate_status'],row['candidate_action'],row['decisions'][0]['decision']))
        with self.native.connect() as db:
            db.execute("update ri_inbox set data=json_set(data,'$.subject.candidate_sha256',?)",('b'*64,))
        [old]=self.view()['materials']
        self.assertFalse(old['same_version'])
        self.assertIsNone(old['candidate_action'])
        self.assertEqual([],old['decisions'])

    def test_revision_missing_digest_is_never_a_match(self):
        from xiaoba_agentos import formal_review as formal
        rid,_=self.revision_packet()
        for version in (None,'','x','0'*63,'z'*64):
            with self.subTest(version=version):
                self.native.append_event(None,formal.PREFIX+'decided',dict(request_id=rid,
                    decision='reject',reviewed_sha256=version,decided_at=2))
                with self.native.connect() as db:
                    db.execute("update ri_inbox set data=json_set(data,'$.subject.candidate_sha256',?)",(version,))
                [row]=self.view()['materials']
                self.assertEqual([],row['decisions'])
                self.assertFalse(row['same_version'])
                self.assertIsNone(row['candidate_action'])

    def view(self):
        with self.native.read_only() as db:
            before = db.execute('select count(*) from events').fetchone()[0]
        result = self.store.decision_materials(with_context=True)
        with self.native.read_only() as db:
            self.assertEqual(before,db.execute('select count(*) from events').fetchone()[0])
        self.assertEqual(result['materials'],self.store.decision_materials())
        return result

    def test_malformed_candidate_hash_is_not_a_current_version(self):
        candidate=self.make_method_candidate(approve=False)
        with self.native.connect() as db:
            db.execute("UPDATE memory_candidates SET evidence_sha256=? WHERE task_id=?",
                       ('x'*64,candidate['task_id']))
            db.execute("UPDATE ri_inbox SET data=json_set(data,'$.subject.candidate_sha256',?)",('x'*64,))
        [p]=self.view()['materials']
        self.assertEqual((False,None,[]),(p['same_version'],p['candidate_action'],p['decisions']))

    def test_gap_without_packet(self):
        obj=self.view()
        self.assertEqual([],obj['materials'])
        [gap]=obj['without_materials']
        self.assertEqual(self.candidate['task_id'],gap['candidate_id'])
        self.assertNotIn('packet_id',gap)
        self.assertNotIn('candidate_action',gap)
        self.assertNotIn('staged_path',gap)

    def test_name_binding_and_minimization(self):
        c=self.make_method_candidate()
        data=self.view()
        [card]=data['materials']
        self.assertNotIn(c['task_id'],[x['candidate_id'] for x in data['without_materials']])
        first=card['verdicts'][0]
        self.assertTrue(first['reviewer_name'])
        self.assertFalse({'node','source_ref','entry','provenance'} & set(first))
        with self.native.connect() as db:
            db.execute("UPDATE ri_sources SET data=json_set(data,'$.source_ref','other') WHERE id=?",
                       (first['reviewer_id'],))
        self.assertNotIn('reviewer_name',self.view()['materials'][0]['verdicts'][0])

    def test_stale_packet_is_not_current_coverage(self):
        c=self.make_method_candidate()
        with self.native.connect() as db:
            db.execute("UPDATE memory_candidates SET evidence_sha256=? WHERE task_id=?",('d'*64,c['task_id']))
        v=self.view()
        self.assertFalse(v['materials'][0]['same_version'])
        self.assertIsNone(v['materials'][0]['candidate_action'])
        self.assertIn(c['task_id'],[x['candidate_id'] for x in v['without_materials']])

    def test_frozen_and_gap_coexist(self):
        with self.native.connect() as db:
            db.execute("UPDATE tasks SET status='frozen_paused' WHERE id=?",(self.candidate['task_id'],))
        data=self.view()
        self.assertEqual((1,1),(data['frozen_count'],len(data['without_materials'])))

    def test_same_content_superseded_is_view_only(self):
        c=self.make_method_candidate(approve=False)
        self.assertEqual('review',self.view()['materials'][0]['candidate_action'])
        with self.native.connect() as db:
            db.execute("UPDATE ri_inbox SET current=0")
            db.execute("UPDATE ri_requests SET state='stale'")
        overview=self.view()
        [row]=overview['materials']
        self.assertTrue(row['same_version'])
        self.assertFalse(row['current'])
        self.assertEqual('view',row['candidate_action'])
        self.assertEqual('stale',row['request_state'])
        self.assertNotIn(c['task_id'],[v['candidate_id'] for v in overview['without_materials']])

    def test_current_flag_alone_does_not_restore_a_request(self):
        self.make_method_candidate(approve=False)
        with self.native.connect() as db:
            db.execute("UPDATE ri_requests SET state='waiting_receipts'")
        [row]=self.view()['materials']
        self.assertTrue(row['current'])
        self.assertEqual('view',row['candidate_action'])

    def test_frozen_status_tuple_length(self):
        from unittest.mock import patch
        with self.native.connect() as db:
            db.execute("UPDATE tasks SET status='frozen_paused' WHERE id=?",(self.candidate['task_id'],))
        for states,n in [((),0),(('frozen_paused',),1),(('frozen_paused','resume_ready'),1),
                         (('frozen_paused','resume_ready','future'),1)]:
            with patch('xiaoba_agentos.store_tasks.FROZEN_TASK_STATUSES',states):
                self.assertEqual(n,self.view()['frozen_count'])

    def test_missing_name_invalid_or_rebound(self):
        self.make_method_candidate()
        with self.native.connect() as db:
            db.execute("UPDATE ri_sources SET data=json_set(data,'$.node.name',?)",('X'*80,))
        [row]=self.view()['materials']
        self.assertTrue(all(vote['reviewer_name']=='X'*80 for vote in row['verdicts']))
        for name in ('',None,'X'*81,'\t'):
            with self.native.connect() as db:
                db.execute("UPDATE ri_sources SET data=json_set(data,'$.node.name',?)",(name,))
            [row]=self.view()['materials']
            self.assertTrue(all('reviewer_name' not in vote for vote in row['verdicts']))

    def test_history_only_card_is_an_independent_read_only_projection(self):
        from fixtures_validation import native_trial
        candidate=self.make_method_candidate(approve=True)
        self.native.apply_validation_extension()
        native_trial(self.native,candidate,True,card={'problem_key':'TEST-review-ingress'},runtime=self.root)
        self.assertEqual([],self.view()['cards_with_history_only'])
        with self.native.connect() as db:
            db.execute("UPDATE ri_inbox SET current=0")
            db.execute("UPDATE ri_requests SET state='stale'")
        result=self.view()
        [original]=result['cards_with_history_only']
        self.assertEqual(candidate['task_id'],original['candidate_id'])
        self.assertEqual(candidate['evidence_sha256'],original['candidate_sha256'])
        self.assertTrue(original['validation']['ready'])
        self.assertEqual('ready_for_final',original['validation']['state'])
        self.assertEqual('view',result['materials'][0]['candidate_action'])
        self.assertFalse({'packet_id','request_id','candidate_action','verdicts','staged_path'} & original.keys())
        with self.native.connect() as db:
            db.execute('UPDATE memory_candidates SET evidence_sha256=? WHERE task_id=?',
                       ('f'*64,candidate['task_id']))
        changed=self.view()
        self.assertFalse(changed['materials'][0]['same_version'])
        self.assertEqual([],changed['cards_with_history_only'])
        self.assertIn(candidate['task_id'],[row['candidate_id'] for row in changed['without_materials']])

    def test_history_revalidation_is_read_only_and_closed_candidates_are_excluded(self):
        cid = self.make_method_candidate(approve=False)['task_id']
        with self.native.connect() as db:
            db.execute("UPDATE ri_inbox SET current=0")
            db.execute("UPDATE memory_candidates SET status='revalidation_required' WHERE task_id=?", (cid,))
        [record] = self.view()['cards_with_history_only']
        self.assertEqual((cid, 'revalidation_required'), (record['candidate_id'], record['candidate_status']))
        self.assertNotIn('candidate_action', record)
        with self.native.connect() as db:
            db.execute("UPDATE memory_candidates SET status='retired' WHERE task_id=?", (cid,))
        self.assertFalse(self.view()['cards_with_history_only'])

    def test_publication_failed_without_materials_remains_visible(self):
        cid = self.candidate['task_id']
        with self.native.connect() as db:
            db.execute("UPDATE memory_candidates SET status='publication_failed' WHERE task_id=?", (cid,))
        [item] = self.view()['without_materials']
        self.assertEqual((cid, 'publication_failed'), (item['candidate_id'], item['candidate_status']))
        self.assertNotIn('candidate_action', item)

    def test_publication_failed_with_old_request_has_one_current_reminder(self):
        cid = self.make_method_candidate(approve=False)['task_id']
        with self.native.connect() as db:
            db.execute("UPDATE memory_candidates SET status='publication_failed' WHERE task_id=?", (cid,))
        current = self.view()
        self.assertFalse(current['cards_with_history_only'])
        self.assertEqual('view',current['materials'][0]['candidate_action'])
        with self.native.connect() as db:
            db.execute("UPDATE ri_inbox SET current=0")
        prior = self.view()
        [hint] = prior['cards_with_history_only']
        self.assertEqual((cid, 'publication_failed'), (hint['candidate_id'], hint['candidate_status']))
        self.assertNotIn('candidate_action',hint)
        self.assertNotIn(cid,[g['candidate_id'] for g in prior['without_materials']])

    def test_missing_version_is_distinct_from_version_change(self):
        self.make_method_candidate(approve=False)
        with self.native.connect() as db:
            db.execute("UPDATE ri_inbox SET data=json_set(data,'$.subject.candidate_sha256',NULL)")
        [row] = self.view()['materials']
        self.assertIsNone(row['candidate_action'])
        self.assertFalse(row['same_version'])
        self.assertIn('无法核对', row['candidate_action_reason'])
        self.assertNotIn('版本不同', row['candidate_action_reason'])
