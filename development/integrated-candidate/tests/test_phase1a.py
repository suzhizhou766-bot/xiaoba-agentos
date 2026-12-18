"""Phase 1A. Local only, with fake resources and temporary task databases."""
import difflib
import hashlib
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fixtures_review import _raw_config
from test_pool_dispatch import _source, _seed
from xiaoba_agentos import pool_dispatch as pd, review_binding as rb
from xiaoba_agentos.config import AppConfig
from xiaoba_agentos.store import EventStore
from xiaoba_agentos import cli
from xiaoba_agentos.user_rules import USER_RULES_TEXT

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'scripts'), str(ROOT.parent/'review-ingress')]
import review_round as rr
import release_preflight as pf
import submit_release_acceptance as submit
from xiaoba_review.workday import WorkdayReceipts, normalize_review_evidence_refs
from xiaoba_review.agent_workspace import WorkspaceError


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Cards(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        (self.root/'任务记录'/'rec').mkdir(parents=True)
        self.ws = SimpleNamespace(name='TEST', node_id='A', path=self.root,
                                  verify=lambda:None, ensure=lambda:self.root,
                                  _new=Path.write_bytes, _read=Path.read_bytes)
        self.work = WorkdayReceipts(self.ws)

    def make(self, **opts):
        return self.work.prepare('rec','task1','step','测试材料',{'challenge':'TEST'},**opts)

    def prepared(self):
        return self.work.prepare('rec','task1','REVIEW-01','合成任务',{},prime_review_log=True)

    def test_day_header_precedes_append_only_reviewer(self):
        t=self.prepared()
        expected=t['header'].encode()
        self.assertEqual(t['log'].read_bytes(),expected)
        self.assertEqual((t['prefix_size'],t['prefix_sha256']),(len(expected),sha(t['log'])))
        self.assertIn('只在末尾追加', t['card'].read_text())
        self.assertIsNone(self.work.read(t))
        with t['log'].open('a') as h:
            h.write('\n进度\n'+t['marker']+'\n任务ID: task1\n步骤码: REVIEW-01\n状态: completed\n---\nTEST independent response\n'+t['done'])
        self.assertEqual(self.work.read(t)['body'],'TEST independent response')
        before=t['log'].read_bytes()
        second=self.prepared()
        self.assertEqual(second['log'].read_bytes(),before)
        self.assertEqual(second['prefix_size'],len(before))
        self.assertIsNone(self.work.read(second))

    def test_day_header_is_not_created_for_health_or_unrelated_steps(self):
        probe=self.make(health_only=True)
        self.assertFalse(probe['log'].exists())
        self.assertFalse(self.make()['log'].exists())

    def test_day_header_cannot_be_injected_over_existing_invalid_log(self):
        path=self.make()['log']
        for value in (b'',b'previous progress without header'):
            path.write_bytes(value)
            with self.assertRaises(WorkspaceError) as err:self.prepared()
            self.assertEqual(err.exception.code,'worklog_owner_mismatch')
            self.assertEqual(path.read_bytes(),value)

    def test_day_header_creation_race_never_overwrites_other_writer(self):
        def race(path,raw):
            if path.name.endswith('-工作内容.md'):
                path.write_bytes(b'first writer')
                raise FileExistsError()
            path.write_bytes(raw)
        self.ws._new=race
        with self.assertRaises(WorkspaceError) as err:self.prepared()
        self.assertEqual(err.exception.code,'worklog_busy')
        self.assertEqual(next(self.root.glob('*工作内容.md')).read_bytes(),b'first writer')

    def test_replaced_header_refuses_even_an_apparent_pass(self):
        t=self.prepared()
        t['log'].write_text('\n进度\n'+'x'*200+'\n'+t['marker']+'\n任务ID: task1\n步骤码: REVIEW-01\n状态: completed\n---\nFINAL_ACCEPTANCE: PASS\n'+t['done'])
        with self.assertRaises(WorkspaceError) as err:self.work.read(t)
        self.assertEqual(err.exception.code,'worklog_history_changed')

    def test_log_integrity_is_not_an_upstream_error(self):
        from xiaoba_agentos.pool_faults import adapter_fault
        for code in ('worklog_owner_mismatch','worklog_history_changed','worklog_card_changed','worklog_busy'):
            fault=adapter_fault(WorkspaceError(code,'TEST http 503'),safe_review=True)
            self.assertFalse(fault.transient)
            self.assertEqual(fault.pool_failure_code,'receipt_log_integrity')
            self.assertNotIn('TEST',str(fault))

    def test_work_review_and_health(self):
        for opts in ({}, {'review':True}, {'health_only':True}):
            x = self.make(**opts)
            self.assertEqual(sha(x['card']), x['card_sha256'])
            header = x['card'].read_text().partition('## 工作要求')[0]
            self.assertEqual(USER_RULES_TEXT in header, not opts.get('health_only', False))

    def test_changed_card_before_and_after_delivery(self):
        t = self.make()
        t['card'].write_text('TEST edited')
        with self.assertRaises(WorkspaceError):
            self.work.read(t)
        self.ws._new = lambda p, data: p.write_bytes(data + b'!')
        with self.assertRaises(WorkspaceError):
            self.make()

    def test_receipt_annotation_and_unlisted_path(self):
        t = self.make(review=True)
        ref = str(self.root/'review.txt')
        body = (t['header']+t['marker']+'\n任务ID: task1\n步骤码: step\n状态: completed\n'
                '审查结论: PASS\n证据引用: '+ref+'（已核对）\n---\n已核对这项材料。\n'+t['done'])
        t['log'].write_text(body)
        refs = self.work.read(t)['evidence_refs']
        self.assertEqual(normalize_review_evidence_refs(refs, [{'ref':ref}]), ([ref],[],True))
        bad = refs[0]+' /other/unlisted.txt'
        self.assertTrue(normalize_review_evidence_refs([bad], [{'ref':ref}])[1])


class Dispatch(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name).resolve()
        self.cfg_file = self.root/'cfg.json'
        raw = _raw_config(self.root)
        raw['release'] = {'expected_version':'v1.2.3'}
        self.cfg_file.write_text(json.dumps(raw))
        self.cfg = AppConfig.load(self.cfg_file)
        self.store = EventStore(self.cfg.database_path)
        self.store.initialize()
        self.sources = [_source(i, sys.executable, 'm'+i) for i in 'ABC']
        _seed(self.store, self.sources)
        # Simulate only the external readiness verdict; use real exclusions,
        # selector, CLI parsers, submission transaction and Worker roster.
        def ready(src, store):
            ok = src['node']['test']['status']=='passed'
            return {'ready':ok,'reason':'tested' if ok else 'test_required'}
        p = patch.object(pd,'node_readiness',side_effect=ready)
        p.start()
        self.addCleanup(p.stop)
        self.project = self.root/'project'
        base = self.project/'.runtime/releases/v1.2.2/agentos'
        base.mkdir(parents=True)
        (base.parent.parent/'index.json').write_text(json.dumps(
            {'current_release':'v1.2.2','releases':[{'version':'v1.2.2','path':'v1.2.2'}]}))
        self.old = self.source(base,'old')
        self.current = self.source(self.root,'first')
        self.ledger = self.root/'deferred.json'
        self.ledger.write_text('{"items":[]}')
        self.report = dict(ok=True, issues=[], checks=dict(
            ui_lineage=dict(verified=True), ui_manifest=dict(reverse='ok'),
            deferred_items=dict(checked=True),source_manifest=dict(sha256=self.current)))
        self.argv = ['--config',str(self.cfg_file),'--preflight-round','1',
            '--preflight-reviewer','A','--preflight-reviewer','B',
            '--preflight-author','C','--preflight-no-executor',
            '--preflight-deferred-ledger',str(self.ledger),
            '--preflight-project-root',str(self.project),'--preflight-assistant-root',str(self.root),
            '--preflight-expected-version','1.2.3','--preflight-predecessor-sha256',self.old,
            'TEST review','--no-work-task']

    def source(self, root, content):
        (root/'code.py').write_text(content+'\n')
        m = root/'SOURCE_MANIFEST.json'
        m.write_text(json.dumps({'files':{'code.py':sha(root/'code.py')}})+'\n')
        return sha(m)

    def seats(self, ids='AB', **kwargs):
        with rb.read_database(self.store.path) as db:
            return rb.review_seats(db, list(ids), [], [], **kwargs)

    def test_unready_and_nonindependent(self):
        self.assertEqual(set(self.seats()['pool']),{'A','B'})
        self.sources[1]['node']['test']['status']='failed'
        _seed(self.store, self.sources)
        with self.assertRaises(ValueError): self.seats()
        self.sources[1] = _source('B', sys.executable, 'mA')
        _seed(self.store, self.sources)
        with self.assertRaises(ValueError): self.seats()
        with self.assertRaises(ValueError): self.seats('AA')

    def test_live_preflight_does_not_count_failed_or_excluded(self):
        for s in self.sources[1:]:
            s['node']['test']['status'] = 'failed'
        _seed(self.store,self.sources)
        report = pf._new_report()
        pf.check_pool_nodes_live(report, self.store.path)
        self.assertFalse(report['ok'])
        self.assertEqual(report['checks']['pool_nodes']['ready_review_count'],1)

    def test_collaboration_identity_excluded_even_when_disabled(self):
        # A collaborator may also have a second entry with the review role.
        alias = _source('writer', sys.executable, 'mA', kind='collaborate')
        work = self.store.submit('TEST alias',1,snapshot={'review_context':{'needs_review':False}})
        self.store.record_task_participant(work,'writer','collaborator')
        for enabled in (True, False):
            alias['node']['enabled'] = enabled
            _seed(self.store, [alias])
            with self.subTest(enabled=enabled):
                with self.assertRaises(ValueError):
                    self.seats('AB',work_id=work)
                self.assertEqual(self.seats('BC',work_id=work)['excluded'], ['A','writer'])
                report = pf._new_report()
                report['checks']['reviewer_conflict'] = dict(reviewers=['A','B'], authors=['writer'])
                pf.check_pool_nodes_live(report, self.store.path)
                self.assertFalse(report['ok'])

    def test_actual_contributors_and_host(self):
        h = dict(id='H',entry='cli:other',model='mh')
        with self.assertRaises(ValueError): self.seats('A',host=h)
        for s in self.sources[1:]: s['node']['test']['status']='failed'
        _seed(self.store,self.sources)
        self.assertEqual(self.seats('A',host=h)['host'],h)
        with self.assertRaises(ValueError): self.seats('A',host=dict(h,entry=sys.executable,model='mA'))
        for s in self.sources[1:]: s['node']['test']['status']='passed'
        _seed(self.store,self.sources)
        work = self.store.submit('TEST work',1,snapshot={'review_context':{'needs_review':False}})
        self.store.record_task_participant(work,'H','executor')
        self.store.record_task_participant(work,'A','collaborator')
        with self.assertRaises(ValueError): self.seats('B',work_id=work,host=h)
        with self.assertRaises(ValueError): self.seats(work_id=work)
        with self.assertRaises(ValueError): self.seats('B',host=dict(h,entry=sys.executable,model='mB'))
        self.assertEqual(self.seats('BC',work_id=work)['excluded'], ['A','H'])

    def invoke(self, argv):
        err = io.StringIO()
        binding = dict(ok=True,acceptance_mode=True,runtime_source_manifest_sha256=self.current)
        with patch.object(submit,'run_preflight',return_value=json.loads(json.dumps(self.report))), \
             patch('xiaoba_agentos.release.release_binding_status',return_value=binding), \
             redirect_stdout(io.StringIO()),redirect_stderr(err):
            rc = submit.main(argv)
        return rc, err.getvalue()

    def task(self):
        with self.store.read_only() as db:
            rows = db.execute('select * from tasks').fetchall()
        self.assertEqual(len(rows),1)
        return dict(rows[0])

    def test_entry_to_snapshot_and_actual_worker(self):
        rc, text = self.invoke(self.argv)
        self.assertEqual(rc,0,text)
        task = self.task()
        plan = pd.snapshot_of(task)['release_review']
        self.assertEqual(plan['scope'],['code.py'])
        self.assertEqual(plan['excluded'],['C'])
        self.assertIn('第 1 轮',task['prompt'])
        roster = pd.worker_roster(self.cfg,self.store,task)
        self.assertEqual(roster['mode'],'pool')
        self.assertEqual({a.name for a in roster['agents']},{'A','B'})
        rb.verify_votes(plan,['A','B'],None,roster['nodes'])
        with self.assertRaises(ValueError):
            rb.verify_votes(plan,['A','C'],None,roster['nodes'])
        self.sources[1]['node']['model']='changed'
        _seed(self.store,self.sources)
        self.assertEqual(pd.worker_roster(self.cfg,self.store,task)['mode'],'blocked')
        self.assertEqual(self.invoke(self.argv)[0],1)
        self.task()

    def test_late_participant_and_changed_material(self):
        f = self.root/'material.txt'
        f.write_text('TEST first')
        rc, text = self.invoke(self.argv+['--material',str(f)])
        self.assertEqual(rc,0,text)
        task = self.task()
        f.write_text('TEST changed')
        self.assertEqual(pd.worker_roster(self.cfg,self.store,task)['mode'],'blocked')
        f.write_text('TEST first')
        self.store.record_task_participant(task['id'],'A','author')
        self.assertEqual(pd.worker_roster(self.cfg,self.store,task)['mode'],'blocked')

    def test_missing_context_and_no_direct_bypass(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(['--config',str(self.cfg_file),'submit','TEST','--release-acceptance','--no-work-task']),1)
        for n in ('0','2','4'):
            argv = self.argv.copy()
            argv[argv.index('1')] = n
            self.assertEqual(self.invoke(argv)[0],1)
        with self.store.read_only() as db:
            self.assertEqual(db.execute('select count(*) from tasks').fetchone()[0],0)

    def test_second_round_requires_real_prior_task_and_exact_two_files(self):
        rc, text = self.invoke(self.argv)
        self.assertEqual(rc,0,text)
        first = self.task()
        tid = first['id']
        with self.assertRaises(ValueError): rr.prior_task(self.store.path,tid)
        # Local fixture only. No Worker and no model use.
        lease = self.store.lease_next(60, task_id=tid)
        for ident in ['A','B']:
            rid = self.store.start_agent_run(tid,ident)
            self.store.finish_agent_run(rid,'completed','TEST final review\nFINAL_ACCEPTANCE: FAIL',None,1)
        self.store.complete(tid, 'TEST synthetic audit',expected_attempt=lease['attempts'], require_live_lease=True)
        before = self.root/'previous'
        before.mkdir()
        self.assertEqual(self.source(before,'first'),self.current)
        self.current = self.source(self.root,'next')
        self.report['checks']['source_manifest']['sha256'] = self.current
        diff = self.root/'delta.diff'
        data = ''.join(''.join(difflib.unified_diff(
            (before/p).read_text().splitlines(True),(self.root/p).read_text().splitlines(True),
            fromfile='a/'+p,tofile='b/'+p)) for p in (rr.MANIFEST,'code.py'))
        table = self.root/'reviews.md'
        table.write_text('D1 验证问题修复并核对结果')
        args = self.argv.copy()
        args[args.index('1')] = '2'
        args += ['--preflight-previous-db',str(self.store.path),'--preflight-previous-task',tid,
                 '--preflight-previous-root',str(before),'--material',str(diff),'--material',str(table)]
        diff.write_text(data[:-1])
        self.assertEqual(self.invoke(args)[0],1)
        diff.write_text(data)
        self.assertEqual(self.invoke(args+['--material',str(table)])[0],1)
        self.assertEqual(self.invoke(args[:-2])[0],1)
        self.assertEqual(self.invoke(args+['--preflight-only'])[0],0)
        self.task()
        rc, text = self.invoke(args)
        self.assertEqual(rc,0,text)
        with self.store.read_only() as db:
            rows = db.execute('SELECT * FROM tasks ORDER BY created_at').fetchall()
        self.assertEqual(len(rows),2)
        second = pd.snapshot_of(dict(rows[1]))['release_review']
        self.assertEqual(second['round'],2)
        self.assertEqual(second['changed'],['code.py'])
        self.assertEqual(second['prior_task'],tid)
        self.assertEqual(len(second['materials']),2)
        self.assertNotIn('votes',second)

    def test_three_round_halt_and_bound_operator_continuation(self):
        rc, details = self.invoke(self.argv)
        self.assertEqual(rc,0,details)
        original = self.task()
        decision = None
        for number in (2,3,4,5):
            with self.store.read_only() as db:
                previous_task = dict(db.execute('SELECT * FROM tasks ORDER BY rowid DESC LIMIT 1').fetchone())
            tid = previous_task['id']
            lease = self.store.lease_next(60,task_id=tid)
            for who in ('A','B'):
                rid = self.store.start_agent_run(tid,who)
                self.store.finish_agent_run(rid,'completed','TEST local only\nFINAL_ACCEPTANCE: FAIL',None,2)
            self.store.complete(tid,'TEST local only',expected_attempt=lease['attempts'],require_live_lease=True)
            before = self.root/('r'+str(number-1))
            before.mkdir()
            old = self.source(before,(self.root/'code.py').read_text().strip())
            self.assertEqual(old,self.current)
            self.current = self.source(self.root,'revision-'+str(number))
            self.report['checks']['source_manifest']['sha256']=self.current
            diff = self.root/('r'+str(number)+'.diff')
            diff.write_text(''.join(''.join(difflib.unified_diff(
                (before/p).read_text().splitlines(True),(self.root/p).read_text().splitlines(True),
                fromfile='a/'+p,tofile='b/'+p)) for p in (rr.MANIFEST,'code.py')))
            table = self.root/('r'+str(number)+'.md')
            table.write_text('D1 核查结果 TEST')
            args = self.argv.copy()
            args[args.index('1')] = str(number)
            args += ['--preflight-previous-db',str(self.store.path),'--preflight-previous-task',tid,
                     '--preflight-previous-root',str(before),'--material',str(diff),'--material',str(table)]
            if number==4:
                self.assertEqual(self.invoke(args)[0],2)
                args.append('--preflight-confirm-continuation')
                self.assertEqual(self.invoke(args)[0],1)  # No interactive owner in a test.
                self.assertEqual(self.invoke(args+['--preflight-only'])[0],1)
                # This replaces only interactive input in a temporary test DB.
                def synthetic(context,scope,changed):
                    return dict(context,channel='terminal_explicit',confirmed_at='TEST',decision='continue_same_scope',max_round=5)
                with patch.object(rr,'confirm_on_terminal',side_effect=synthetic) as ask:
                    rc,details = self.invoke(args)
                    ask.assert_called_once()
            else:
                with patch.object(rr,'confirm_on_terminal',side_effect=AssertionError('unexpected prompt')):
                    rc,details = self.invoke(args)
            self.assertEqual(rc,0,details)
            with self.store.read_only() as db:
                task=dict(db.execute('SELECT * FROM tasks ORDER BY rowid DESC LIMIT 1').fetchone())
            plan=pd.snapshot_of(task)['release_review']
            self.assertEqual(plan['round'],number)
            self.assertEqual(plan['anchor'],pd.snapshot_of(original)['release_review']['source'])
            if number==4:
                decision=plan['continuation']
                self.assertEqual(decision['third_task'],tid)
            if number>3:
                self.assertEqual(decision,plan['continuation'])
                with self.assertRaisesRegex(ValueError,'上限'):
                    rb.check_continuation(dict(plan,round=6))
                rb.check_continuation(plan)
                for k,v in [('source','other'),('scope',['other']),('version','other'),
                            ('prior_task','other'),('changed',['other']),('materials',[])]:
                    with self.assertRaises(ValueError):rb.check_continuation(dict(plan,**{k:v}))

    def test_diff_and_circuit_breaker(self):
        m1,m2 = {'a':'old','b':'same'},{'a':'new','b':'same'}
        plan = rr.build_round(1,m1,{'b':'same','gone':'x'})
        self.assertEqual(plan['changed'],['a','gone'])
        p2 = rr.build_round(2,m2,{},last=plan,previous=m1,defects=[{'summary':'one'}])
        self.assertEqual(p2['changed'],['a'])
        p3 = rr.build_round(3,m1,{},last=p2,previous=m2,defects=[{'summary':'two'}])
        self.assertEqual(p3['round'],3)
        for invalid in (True, 'yes', {'decision': 'continue_same_scope'}):
            with self.assertRaises(ValueError):
                rr.build_round(4, m2, {}, last=p3, previous=m1, defects=[{'summary':'defect'}],
                               continuation=invalid)
        for n,cur in [(4,m2),(2,dict(m2,b='changed')),(2,m1)]:
            with self.assertRaises(ValueError):
                rr.build_round(n,cur,{},last=plan,previous=m1,defects=[{'summary':'defect'}])
