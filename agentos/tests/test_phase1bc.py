"""Only isolated fixtures. Do not bind a production port or invoke an actual CLI."""
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from xiaoba_agentos.pool_faults import adapter_fault, cooldown, classify_pool, TASK_SCOPE_FAILURES, TRANSIENT
from xiaoba_agentos.memory import MemoryBridge
from xiaoba_agentos.recovery import classify_failure
from xiaoba_agentos.adapters import PoolCliAdapter, PermanentAdapterError
from xiaoba_agentos.store import EventStore
from xiaoba_review.cli_identity import cli_failure
from xiaoba_review.resource_agy import InteractiveError
from test_switch_release import Fixture, switch, write
from test_pool_dispatch import _config, _source, _seed


class Faults(unittest.TestCase):
    def test_long_event_is_never_a_diagnostic(self):
        from xiaoba_review.cli_identity import error_tail, non_event_lines
        self.assertEqual(non_event_lines('prefix\nplain',5), 'plain')
        self.assertEqual(non_event_lines('prefix\nplain',4), '')
        self.assertEqual(non_event_lines('{"output":"HTTP 401'), '')
        for content in ('HTTP 401 plus HTTP 429', 'unknown option --m', 'HTTP 429',
                        'quota exhausted', 'permission denied', 'connection reset'):
            for prefix in ('x' * 6500, '正文' * 1900 + '\u2028'):
                with self.subTest(content=content, length=len(prefix)):
                    record=json.dumps({'type':'tool_result','output':prefix+' '+content},
                                      ensure_ascii=False)+'\n'
                    self.assertEqual(non_event_lines(record), '')
                    self.assertEqual(error_tail(record, ''), '')
                    self.assertEqual(non_event_lines(record+'plain notice\n'), 'plain notice')
                    problem=cli_failure('dsh','DSH','fixture',1,record,'')
                    self.assertEqual(classify_pool(problem), 'external_cli_failed')
                    self.assertFalse(adapter_fault(problem,safe_review=True).transient)

    def test_dsh_terminal_server_error_with_large_material(self):
        from xiaoba_review.cli_identity import error_tail
        server={'code':'SERVER','message':'500: {"type":"error","error":{"code":"internal_error"}}'}
        end=json.dumps({'type':'final','sessionId':'fixture',
                        'reason':{'kind':'error','error':server},'text':'HTTP 403'})+'\n'
        record=json.dumps({'type':'tool_result','output':'z'*6000+' HTTP 401 plus HTTP 429'})+'\n'
        for out,err in ((end,''),(end,'dsh: SERVER: 500: internal_error'),
                        (record+end,''),(record,'dsh: SERVER: 500: internal_error'),
                        (record+end,'dsh: SERVER: 500: internal_error')):
            with self.subTest(size=len(out), stderr=bool(err)):
                problem=cli_failure('dsh','DSH','fixture',1,out,err)
                self.assertEqual(classify_pool(problem),'external_upstream')
                self.assertEqual(problem.exit_code,1)
                for safe in (True,False):
                    fault=adapter_fault(problem,safe_review=safe)
                    self.assertEqual(classify_failure(fault).name,'external_upstream')
                    self.assertFalse(fault.transient)
                    self.assertNotIn('internal_error',str(fault))
                self.assertEqual(error_tail(out,''),'')

    def test_dsh_terminal_evidence_is_narrow_and_cannot_override_hard_stops(self):
        server={'kind':'error','error':{'code':'SERVER','message':'500: internal_error'}}
        end=dict(type='final',sessionId='fixture',reason=server,text='')
        for invalid in (dict(end,type='tool_result'),dict(end,reason={'kind':'success'}),
                        dict(end,reason=None),dict(end,reason={'kind':'error','error':[]}),
                        dict(end,reason={'kind':'error','error':{'code':'OTHER','message':'500'}}),
                        dict(end,reason={'kind':'error','error':{'code':'SERVER','message':'waited 500 seconds'}})):
            failure=cli_failure('dsh','DSH','fixture',1,json.dumps(invalid),'')
            self.assertEqual(classify_pool(failure),'external_cli_failed')
        noisy=json.dumps(end)+'\n'+json.dumps({'type':'text','text':'success'})
        self.assertEqual(classify_pool(cli_failure('dsh','DSH','fixture',1,noisy,'')),
                         'external_cli_failed')
        for stderr,code in [('HTTP 401','external_auth_failed'), ('HTTP 403','external_auth_failed'),
                            ('quota exhausted','external_quota_exhausted'),
                            ('permission denied','permission_denied'),
                            ('HTTP 429','external_upstream')]:
            failure=cli_failure('dsh','DSH','fixture',1,json.dumps(end),stderr)
            self.assertEqual(classify_pool(failure),code)
            self.assertFalse(adapter_fault(failure,safe_review=True).transient)
        self.assertEqual(classify_pool(cli_failure('codex','X','m',1,json.dumps(end),'')),
                         'external_cli_failed')

    def test_dsh_500_overrides_429_before_adapter_retry_decision(self):
        """F1: transient stderr alone differs from DSH's terminal SERVER 500."""
        from xiaoba_review.cli_identity import diagnostic_text
        from xiaoba_agentos.pool_faults import diagnostic_code
        end = dict(type='final', sessionId='fixture', text='',
                   reason=dict(kind='error', error=dict(code='SERVER', message='500: internal_error')))
        terminal = json.dumps(end)
        cases = (
            ('dsh', terminal, 'external_upstream', False),
            ('dsh', '', 'external_rate_limited', True),
            ('dsh', json.dumps(dict(end, type='tool_result')), 'external_rate_limited', True),
            ('codex', terminal, 'external_rate_limited', True),
        )
        for driver, stdout, expected, safe_retry in cases:
            with self.subTest(driver=driver, stdout=stdout):
                stderr = 'HTTP 429'
                self.assertEqual(diagnostic_code(diagnostic_text(stdout, stderr)), 'external_rate_limited')
                failure = cli_failure(driver, 'TEST', 'fixture', 1, stdout, stderr)
                self.assertEqual(failure.pool_failure_code, expected)
                self.assertEqual(classify_pool(failure), expected)
                self.assertIs(adapter_fault(failure, safe_review=True).transient, safe_retry)
                self.assertFalse(adapter_fault(failure, safe_review=False).transient)

    def test_500_is_not_a_retry_or_a_bare_number(self):
        from xiaoba_agentos.pool_faults import diagnostic_code
        for item in ('HTTP/2 500', 'HTTP 500', 'SERVER: 500: internal_error',
                     'HTTP 500 connection reset','HTTP 500 rate limit'):
            self.assertEqual(diagnostic_code(item),'external_upstream')
        for item in ('waited 500 seconds','step 500', 'HTTP 5000','500 files'):
            self.assertEqual(diagnostic_code(item),'')
        self.assertEqual(diagnostic_code('HTTP 500 HTTP 403'),'external_auth_failed')
        self.assertEqual(diagnostic_code('HTTP 500 quota exhausted'),'external_quota_exhausted')
        self.assertEqual(diagnostic_code('HTTP 503'),'external_rate_limited')

    def test_historical_shapes_and_policy(self):
        for code,count,expected in [('cli_failed',8,'external_cli_failed'),
                                    ('cli_no_progress',3,'external_idle_timeout'),
                                    ('worklog_non_answer',2,'receipt_policy_rejected')]:
            for number in range(count):
                with self.subTest(code=code,example=number):
                    problem = InteractiveError(code, 'TEST historical shape '+str(number))
                    error=adapter_fault(problem)
                    self.assertEqual(classify_failure(error).name,expected)
                    self.assertFalse(error.transient)
                    self.assertNotIn('historical',str(error))

    def test_retry_matrix_and_content_free(self):
        for message,code in [('HTTP 429','external_rate_limited'), ('HTTP/2 503','external_rate_limited'),
                             ('HTTP 401 plus HTTP 429','external_auth_failed'), ('status 403','external_auth_failed'),
                             ('connection reset','external_disconnect'), ('connection refused','external_offline'),
                             ('HTTP 429 insufficient_quota','external_quota_exhausted'),
                             ('process 4290','internal_unknown_candidate'),('timeout','external_idle_timeout')]:
            for read in (False,True):
                error=adapter_fault(RuntimeError(message+' private-diagnostic'),safe_review=read)
                self.assertEqual(error.failure_class,code)
                self.assertNotIn('private-diagnostic',str(error))
                self.assertEqual(error.transient,read and code in TRANSIENT)
        error=RuntimeError('unclassified')
        error.failure_class='external_upstream'
        self.assertEqual(classify_pool(error),'external_upstream')
        for code in ('cli_output_limit','worklog_receipt_invalid','permission_denied','cli_not_logged_in'):
            err=adapter_fault(InteractiveError(code,'HTTP 503'),safe_review=True)
            self.assertFalse(err.transient)
            self.assertEqual(bool(getattr(err,'output_limit_exhausted',False)),code=='cli_output_limit')

    def test_stops_override_transport_symptoms(self):
        for key,value in (('cli_no_progress','external_auth_failed'), ('cli_timeout','external_quota_exhausted')):
            problem=InteractiveError(key,'temporary')
            problem.failure_class=value
            fault=adapter_fault(problem,safe_review=True)
            self.assertFalse(fault.transient)
            self.assertEqual(fault.failure_class,value)
        self.assertFalse(adapter_fault(InteractiveError('cli_timeout','HTTP 401'),safe_review=True).transient)
        for problem in ('HTTP 429 billing hard limit reached','HTTP 429 account balance exhausted',
                        'HTTP 503 payment required','HTTP 429 authorization failed'):
            exc=cli_failure('codex','TEST','fixture',7,'',problem)
            self.assertFalse(adapter_fault(exc,safe_review=True).transient)

    def test_actual_cli_parser_and_adapter(self):
        for status,expected in [(429,'external_rate_limited'),(401,'external_auth_failed'),
                                (503,'external_rate_limited'),(500,'external_upstream'),(400,'external_cli_failed')]:
            with tempfile.TemporaryDirectory() as folder:
                failure=cli_failure('codex','TEST','fixture',7,'{"content":"HTTP 401"}','HTTP '+str(status))
                def run(*args,**kwargs):
                    raise failure
                raw=dict(pool_source={'reviewer_id':'synthetic'},workspace_root=folder,safe_review_retry=True)
                adapter=PoolCliAdapter(SimpleNamespace(name='TEST',raw=raw))
                with patch('xiaoba_agentos.adapters._pool_cli_factory',
                           return_value=lambda *_:SimpleNamespace(run_task=run)):
                    with self.assertRaises(RuntimeError) as outcome:
                        adapter.run('read','')
                self.assertEqual(classify_failure(outcome.exception).name,expected)
                self.assertEqual(outcome.exception.transient,status in (429,503))
        opaque=InteractiveError('cli_failed','message')
        opaque.exit_code=8
        self.assertIn('退出码=8',str(adapter_fault(opaque)))

    def test_sensitive_prefix_requires_real_shape(self):
        self.assertIsNone(MemoryBridge._sensitive_reason('authorization 是请求头字段，示例仅为说明。'))
        self.assertIsNone(MemoryBridge._sensitive_reason('hf_'+'a'*26))
        value=''.join(chr(i) for i in range(65,91))
        self.assertEqual(MemoryBridge._sensitive_reason('hf_'+value),'known_token_prefix')
        self.assertIsNone(MemoryBridge._sensitive_reason(value))


class Cooling(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store=EventStore(_config(Path(temp.name),[]).database_path)
        self.store.initialize()
        self.task=self.store.submit('test',5)
        _seed(self.store,[_source('a','cli:one','test')])
    def record_failure(self,agent='a'):
        rid=self.store.start_agent_run(self.task,agent)
        self.store.finish_agent_run(rid,'permanent_error',None,'safe',1,failure_class='external_cli_failed')
    def state(self,now=None):
        with self.store.read_only() as db:
            return cooldown(db,'a',now)
    def test_persist_and_retest(self):
        self.record_failure()
        self.record_failure('b')
        self.record_failure()
        self.assertIsNone(self.state())
        self.record_failure()
        active=self.state()
        self.assertEqual(active['failures'],3)
        self.assertEqual(active['failure_code'],'external_cli_failed')
        self.assertTrue(self.state(active['last_failure_at']+1799))
        self.assertIsNone(self.state(active['last_failure_at']+1800))
        with self.store.read_only() as db:
            original=db.execute('SELECT count(*) FROM agent_runs').fetchone()[0]
        with self.assertRaises(PermanentAdapterError):
            self.store.start_agent_run(self.task,'a',{'pool_source_ref':'test'})
        with self.store.read_only() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM agent_runs').fetchone()[0],original)
        self.store.append_event(None,'agent_pool.test_finished',{'node_id':'a','test':{'status':'failed'}})
        self.assertTrue(self.state())
        from xiaoba_review.node_runtime import readiness
        node = _source('a','cli:one','test')
        node['node']['test']={'status':'failed'}
        with self.store.read_only() as db:
            self.assertEqual(readiness(db,node,lambda _:None)['reason'],'cooldown')
        self.store.append_event(None,'agent_pool.test_finished',{'node_id':'a','test':{'status':'passed'}})
        self.assertIsNone(self.state())
        self.assertTrue(self.store.verify_event_chain()['ok'])
    def test_backwards_clock_uses_sequence_for_last_failure(self):
        for stamp in (300,200,100):
            with patch('time.time',return_value=stamp):
                self.record_failure()
        self.assertEqual(self.state(101)['last_failure_at'],100)
        self.assertEqual(self.state(1899)['cooldown_until'],1900)
        self.assertIsNone(self.state(1900))

    def test_clock_outlier_does_not_count_as_same_window(self):
        for stamp in (100,1100,200):
            with patch('time.time',return_value=stamp):
                self.record_failure()
        self.assertIsNone(self.state(201))

    def test_retest_with_older_timestamp_still_breaks_streak(self):
        for stamp in (4000,4100):
            with patch('time.time',return_value=stamp):
                self.record_failure()
        with patch('time.time',return_value=100):
            self.store.append_event(None,'agent_pool.test_finished',{'node_id':'a','test':{'status':'passed'}})
        with patch('time.time',return_value=4200):
            self.record_failure()
        self.assertIsNone(self.state(4201))

    def test_cooldown_uses_only_canonical_labels(self):
        from xiaoba_agentos.pool_faults import LABELS
        for code,label in LABELS.items():
            self.store.append_event(None,'agent_pool.test_finished',{'node_id':'a','test':{'status':'passed'}})
            for _ in range(3):
                self.store.append_event(self.task,'agent.finished',dict(
                    agent='a',status='permanent_error',pool_failure_code=code,error='private fixture'))
            state=self.state()
            if code == 'permission_denied' or code in TASK_SCOPE_FAILURES:
                self.assertIsNone(state)
            else:
                self.assertEqual(state['failure_label'],label)
                self.assertNotIn('private fixture',json.dumps(state))

    def test_late_inflight_does_not_shorten_cooldown(self):
        for stamp in (100,200,300,1500):
            with patch('time.time',return_value=stamp):
                self.record_failure()
        self.assertEqual(self.state(1501)['cooldown_until'],2100)
        self.assertIsNone(self.state(2100))

    def test_consecutive_and_window(self):
        with patch('time.time',return_value=time.time()-905):
            self.record_failure()
        self.record_failure()
        self.record_failure()
        self.assertIsNone(self.state())
        rid=self.store.start_agent_run(self.task,'a')
        self.store.finish_agent_run(rid,'completed','TEST',None,1)
        self.record_failure()
        self.assertIsNone(self.state())


class SwitchChecks(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.fx=Fixture(Path(temp.name))
        self.layout=replace(self.fx.layout,monitor_port=8799)
    def test_monitor_blocks_before_writes(self):
        with patch.object(switch,'monitor_blocker',return_value='busy'):
            for action in (lambda:switch.preflight(self.layout,self.fx.system),
                           lambda:switch.apply(self.layout,{},self.fx.system),
                           lambda:switch.resume(self.layout,self.fx.system)):
                result=action()
                self.assertFalse(result['ok'])
                self.assertEqual(result['writes_performed'],0)
                self.assertEqual(result['error'],'busy')
    def test_monitor_config_and_launcher_override_rechecked(self):
        root=self.layout.assistant/'工具/小八监看'
        layout=replace(self.layout,monitor_root=root,monitor_port=None)
        def probe(args,**kw):
            busy='-iTCP:18999' in args
            return subprocess.CompletedProcess(args,0 if busy else 1,b'22' if busy else b'',b'')
        with patch.dict('os.environ',{'XIAOBA_MONITOR_PORT':''}),patch('subprocess.run',side_effect=probe) as run:
            self.assertIsNone(switch.monitor_blocker(layout))
            self.assertIn('-iTCP:8799',run.call_args.args[0])
            write(root/'monitor.json','{"port":18999}')
            for action in (lambda:switch.preflight(layout,self.fx.system),
                           lambda:switch.apply(layout,{},self.fx.system),
                           lambda:switch.resume(layout,self.fx.system)):
                result=action()
                self.assertFalse(result['ok'])
                self.assertEqual(result['writes_performed'],0)
                self.assertIn('18999',result['error'])
            with patch.dict('os.environ',{'XIAOBA_MONITOR_PORT':'18888'}):
                self.assertIsNone(switch.monitor_blocker(layout))
                self.assertIn('-iTCP:18888',run.call_args.args[0])
            write(root/'monitor.json','{"port":8799}')
            with patch.dict('os.environ',{'XIAOBA_MONITOR_PORT':'18999'}):
                self.assertIn('18999',switch.monitor_blocker(layout))

    def test_monitor_invalid_settings_or_ownership_never_pass(self):
        root=self.layout.assistant/'工具/小八监看'
        layout=replace(self.layout,monitor_root=root,monitor_port=None)
        with patch.dict('os.environ',{'XIAOBA_MONITOR_PORT':''}),patch('subprocess.run') as run:
            for value in ('[]','{','{"port":false}','{"port":"8799"}','{"port":0}','{"port":65536}'):
                write(root/'monitor.json',value)
                self.assertTrue(switch.monitor_blocker(layout))
            write(root/'monitor.json','{}')
            for value in ('-1','0','65536','n/a'):
                with patch.dict('os.environ',{'XIAOBA_MONITOR_PORT':value}):
                    self.assertTrue(switch.monitor_blocker(layout))
            write(root/'run/lifecycle.claim','synthetic ownership marker')
            self.assertTrue(switch.monitor_blocker(layout))
            run.assert_not_called()

    def test_indeterminate_never_passes(self):
        for rc,out,err,blocked in [(0,b'111',b'',True),(1,b'',b'',False),(1,b'',b'error',True),(2,b'',b'',True)]:
            with patch('subprocess.run',return_value=subprocess.CompletedProcess([],rc,out,err)):
                self.assertEqual(bool(switch.monitor_blocker(self.layout)),blocked)
        with patch('subprocess.run',side_effect=OSError):
            self.assertTrue(switch.monitor_blocker(self.layout))
    def test_vault_ephemeral_exclusions_are_narrow(self):
        def signature():
            return switch.snapshot(self.layout,{'steps':[]})
        old=signature()
        for name in ['.obsidian/workspace.json','.obsidian/workspace-mobile.json','.DS_Store']:
            write(self.layout.vault/name,'change')
            self.assertEqual(old,signature())
        for name in ['workspace.json','.obsidian/settings.json','.obsidian/other/workspace.json','user-content.md']:
            write(self.layout.vault/name,'real')
            self.assertNotEqual(old,signature())
            old=signature()
        write(self.layout.package/'.obsidian/workspace.json','forbidden package change')
        self.assertNotEqual(old,signature())
