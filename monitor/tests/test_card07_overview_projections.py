"""Card07 projections against the real EventStore, native settlement and revisions."""
import datetime
import json
import os
import sqlite3
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

MONITOR = Path(__file__).resolve().parents[1]
if MONITOR.name == "xiaoba_monitor_shared":
    core = MONITOR.parent.parent  # Packaged agentos/src/xiaoba_monitor_shared.
    module_roots = [core / "src", core / "tests", MONITOR]
else:
    development = MONITOR.parent / "development"
    core = development / "integrated-candidate"
    module_roots = [core / "src", core / "tests", development / "review-ingress", MONITOR]
if not all(path.is_dir() for path in module_roots):
    raise ImportError(f"Incomplete AgentOS test layout at {MONITOR}")
sys.path[:0] = [str(path) for path in module_roots]
import test_card51_scoring as fixtures
from xiaoba_agentos import task_scores
from xiaoba_review.store import ReviewStore
from xiaoba_review.task_scoring import TaskScoring
from monitor_core.modules import overview as ov


class OverviewProjectionTests(unittest.TestCase):
    setUp = fixtures.Card51ScoringTests.setUp
    run_node = fixtures.Card51ScoringTests.run_node
    settle = fixtures.Card51ScoringTests.settle
    rows = fixtures.Card51ScoringTests.rows

    def view(self, function, **kwargs):
        with self.store.read_only() as db:
            before = db.total_changes
            result = function(db, **kwargs)
            self.assertEqual(before, db.total_changes)
            return result

    def correct(self, task, outcome):
        row = next(v for v in self.rows() if v['task_id'] == task)
        scoring = TaskScoring(SimpleNamespace(store=ReviewStore(self.store, self.root/'outbox')))
        return scoring.assess('A', row['date'], task, 'review', outcome,
            ['TEST verified correction'], 1, 'TEST-correct-'+task, role='review',
            void_reason='TEST defect' if outcome == 'void' else None)

    def test_empty_store_and_absent_schema_are_distinct(self):
        self.assertEqual([], self.view(ov.weekly_agent_model_scores)['items'])
        self.assertTrue(self.view(ov.weekly_agent_model_scores)['available'])
        db = sqlite3.connect(':memory:'); db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        for function in (ov.today_ledger, ov.weekly_agent_model_scores,
                         ov.permanent_total_ranking, ov.b19_consecutive_failures, ov.dynamic_pool_nodes):
            self.assertFalse(function(db)['available'])

    def test_latest_revision_replaces_and_void_removes_both_outcomes(self):
        changed = self.settle()
        self.correct(changed, 'not_good')
        ranking = self.view(ov.weekly_agent_model_scores)['items']
        self.assertEqual((0, 1), (ranking[0]['points'], ranking[0]['tasks']))
        self.assertEqual(1, self.view(ov.b19_consecutive_failures)['items'][0]['consecutive'])
        for status in ('completed', 'permanent_error'):
            task = self.settle(status=status)
            self.correct(task, 'void')
        ranking = self.view(ov.weekly_agent_model_scores)['items']
        self.assertEqual((0, 1), (ranking[0]['points'], ranking[0]['tasks']))
        self.assertEqual(1, self.view(ov.b19_consecutive_failures)['items'][0]['total'])

    def test_b19_and_weekly_share_only_valid_latest_rows(self):
        for status in ('permanent_error','completed','permanent_error','permanent_error'):
            self.settle(status=status)
        result = self.view(ov.b19_consecutive_failures)['items'][0]
        self.assertEqual((2, 3, 4), (result['consecutive'], result['total_unqualified'], result['total']))
        self.assertEqual(1, self.view(ov.weekly_agent_model_scores)['items'][0]['points'])

    def test_broken_chain_disables_scores(self):
        self.settle()
        with self.store.connect() as db:
            db.execute("UPDATE events SET payload_json='{}' WHERE sequence=1")
        for function in (ov.weekly_agent_model_scores, ov.permanent_total_ranking, ov.b19_consecutive_failures):
            result = self.view(function)
            self.assertFalse(result['available']); self.assertEqual([], result['items'])
            self.assertTrue(result['problems'])

    def test_ledger_drift_isolates_only_dirty_sample(self):
        self.settle(); other = self.settle(status='permanent_error')
        with self.store.connect() as db:
            db.execute("UPDATE ri_task_assessments SET revision=99 WHERE json_extract(data,'$.task_id')=?", (other,))
        result = self.view(ov.weekly_agent_model_scores)
        self.assertEqual((1, 1), (result['items'][0]['points'], result['items'][0]['tasks']))
        self.assertTrue(result['available']); self.assertTrue(result['problems'])

    def test_malformed_event_and_invalid_points_never_reset_b19(self):
        self.settle(status='permanent_error')
        self.store.append_event(None, 'task_scoring.assessed', [])
        with self.store.connect() as db:
            # A syntactically valid, hash-bound event may still have bad semantics.
            value = dict(self.rows()[0], points=5, outcome='good', task_id='TEST-invalid')
            key='TEST-bad'; value.pop('id',None)
            task_scores.ensure_table(db)
            db.execute('INSERT INTO ri_task_assessments VALUES (?,?,?,?,?)',
                       (key, task_scores.canonical(value), 1, key, time.time()))
            self.store._append_event_tx(db, None, 'task_scoring.assessed',
                {'key':key,'revision':1,'assessment_id':key,'current':value,'previous':None,'delta':5})
        self.assertEqual(1, self.view(ov.b19_consecutive_failures)['items'][0]['consecutive'])
        self.assertTrue(self.view(ov.b19_consecutive_failures)['problems'])
        self.assertEqual(1, self.view(ov.weekly_agent_model_scores)['items'][0]['tasks'])

    def test_reuse_scores_require_task_used_at_and_scalar_objects(self):
        good={'source_task_id':'S1','real_task_id':'T1','score':1,'used_at':1.0}
        for value in (good, good, dict(good,real_task_id=''), dict(good,used_at='bad'),
                      dict(good,score=True), [], dict(good, real_task_id='T2', score=0)):
            self.store.append_event(None,'memory.reuse_scored',value)
        result=self.view(ov.permanent_total_ranking)
        self.assertEqual([{'source_task_id':'S1','score':1,'used':2}],result['items'])
        self.assertEqual(5,len(result['problems']))

    def test_today_ledger_uses_shanghai_even_with_utc_process(self):
        start=datetime.datetime(2026,11,17,tzinfo=ov.SHANGHAI_ZONE).timestamp()
        task=self.store.submit('TEST Shanghai boundary',2)
        outside=self.store.submit('TEST previous day',2)
        with self.store.connect() as db:
            db.execute('UPDATE tasks SET created_at=? WHERE id=?',(start,task))
            db.execute('UPDATE tasks SET created_at=? WHERE id=?',(start-1,outside))
        with patch.dict(os.environ, {'TZ':'UTC'}):
            if hasattr(time,'tzset'):time.tzset()
            try:
                result=self.view(ov.today_ledger,day='2026-11-17')
            finally:
                pass
        if hasattr(time,'tzset'):time.tzset()
        self.assertEqual([task[:8]],[v['task_id'] for v in result['items']])

    def test_dynamic_state_reads_real_agent_pool_node_structure(self):
        from xiaoba_review.agent_pool import AgentPool
        from xiaoba_review.backends import BackendRegistry
        rs=ReviewStore(self.store,self.root/'outbox');pool=AgentPool(rs,BackendRegistry(rs))
        source=pool.add({'node_id':'TEST-new','name':'TEST node','agent':'TEST agent','kind':'review',
                         'interface':'cli','entry':'/TEST/c07','model':'TEST model','agent_type':'other'})
        pool.change('TEST-new',1,'toggle',True)
        source=pool.change('TEST-new',2,'remove')
        with self.store.connect() as db:
            raw=json.loads(db.execute("SELECT data FROM ri_sources WHERE id='B'").fetchone()[0])
            raw['node']['test']={'status':'failed'}
            db.execute("UPDATE ri_sources SET data=? WHERE id='B'",(json.dumps(raw),))
            db.execute("INSERT INTO ri_sources VALUES ('TEST-bad','[]')")
        result=self.view(ov.dynamic_pool_nodes, readiness=lambda _, source: {
            "ready": source["node"].get("test",{}).get("status") == "passed", "reason":"tested"})
        self.assertFalse(result["available"])  # Damaged record prevents a confident total.
        self.assertEqual((3,2),(result['enabled'],result['healthy']))
        item=next(v for v in result['nodes'] if v['node_id']=='TEST-new')
        self.assertTrue(item['removed']);self.assertFalse(item['enabled'])
        self.assertTrue(result['problems'])

    def test_today_ledger_projects_real_outcome_executor_completion_time_and_attempts(self):
        day = '2026-12-10'
        base = datetime.datetime(2026, 12, 10, 9, 0, 0, tzinfo=ov.SHANGHAI_ZONE).timestamp()
        # 给动态池节点 A/B 赋予展示名，验证 agent_runs 节点 ID -> 人类可读执行者名映射
        with self.store.connect() as db:
            for nid, display in (('A', 'AGY-Flash'), ('B', 'DSH')):
                raw = json.loads(db.execute('SELECT data FROM ri_sources WHERE id=?', (nid,)).fetchone()[0])
                raw['node']['name'] = display
                db.execute('UPDATE ri_sources SET data=? WHERE id=?', (json.dumps(raw), nid))
        # 1) 生产双节点完成任务：真实结果已完成、执行者映射动态池名（含重复去重）、完成时间、尝试次数单列
        done_prod = self.store.submit('TEST prod done', 3)
        self.store.lease_next(60, task_id=done_prod)
        self.run_node(done_prod, 'A', status='completed')
        self.run_node(done_prod, 'B', status='completed')
        self.run_node(done_prod, 'A', status='completed')
        self.store.complete(done_prod, 'TEST done body', expected_attempt=1)
        # 2) host_authored 完成任务（attempts=0, max_attempts=1）：结果仍为已完成而非 0/1，执行者取 author
        authored = self.store.create_authored_candidate(
            'TEST host authored', 'TEST body', self.root / 'outbox', author='codex', experience_kind='method'
        )['task_id']
        # 3) 排队中无执行者任务：缺失执行者写“未记录执行者”，完成时间为空，尝试次数单列 0/2
        queued = self.store.submit('TEST queued no exec', 2)
        # 4) 真正失败任务：结果“失败”，无完成时间，保留失败尝试次数与真实执行者
        failed = self.store.submit('TEST failed task', 2)
        with self.store.connect() as db:
            db.execute("UPDATE tasks SET status='running', attempts=2, lease_until=? WHERE id=?", (time.time() + 60, failed))
        self.run_node(failed, 'A', status='permanent_error')
        self.store.fail(failed, 'TEST backend error', expected_attempt=2)
        # 5) 用户取消任务：状态虽落 failed 但事件为 task.cancelled -> 真实结果“已取消”，缺失执行者写“未记录执行者”
        cancelled = self.store.submit('TEST cancelled task', 2)
        self.store.cancel_task(cancelled)
        # 6) 冻结任务与用户放弃任务
        frozen = self.store.submit('TEST frozen task', 3)
        with self.store.connect() as db:
            db.execute("UPDATE tasks SET status='running', attempts=1, lease_until=? WHERE id=?", (time.time() + 60, frozen))
        self.run_node(frozen, 'A', status='completed')
        self.store.freeze_task(frozen, failure_class='external_upstream', failures=[{'agent': 'B', 'error': 'timeout'}])
        abandoned = self.store.submit('TEST abandoned task', 3)
        with self.store.connect() as db:
            db.execute("UPDATE tasks SET status='running', attempts=1, lease_until=? WHERE id=?", (time.time() + 60, abandoned))
        fr = self.store.freeze_task(abandoned, failure_class='external_upstream', failures=[{'agent': 'B', 'error': 'timeout'}])
        self.store.abandon_task(abandoned, fr['freeze_hash'])
        # 7) 约束暂挂任务：tasks.status='completed' 但 constraint_holds pending -> 真实结果“暂挂待核对”，无完成时间
        held = self.store.submit('TEST constraint hold', 2)
        with self.store.connect() as db:
            db.execute("UPDATE tasks SET status='running', attempts=1, lease_until=? WHERE id=?", (time.time() + 60, held))
        self.run_node(held, 'A', status='completed')
        self.store.hold_constraint_task(held, 'TEST held body', {'rule': 'demo'}, expected_attempt=1)
        # 统一把测试任务创建/完成时间落到目标上海日，并在 UTC 进程下检验时区格式化
        with self.store.connect() as db:
            for idx, tid in enumerate((done_prod, authored, queued, failed, cancelled, frozen, abandoned, held)):
                ts = base + idx * 60
                db.execute('UPDATE tasks SET created_at=?, updated_at=? WHERE id=?', (ts, ts + 25, tid))
                db.execute("UPDATE events SET created_at=? WHERE task_id=? AND event_type='task.completed'", (ts + 30, tid))
            db.execute("UPDATE tasks SET execution_snapshot_json='{}' WHERE id=?", (queued,))

        with patch.dict(os.environ, {'TZ': 'UTC'}):
            if hasattr(time, 'tzset'):
                time.tzset()
            result = self.view(ov.today_ledger, day=day)
        if hasattr(time, 'tzset'):
            time.tzset()

        self.assertTrue(result['available'])
        by_id = {it['task_id']: it for it in result['items']}

        prod_row = by_id[done_prod[:8]]
        self.assertEqual(('completed', '已完成'), (prod_row['result_status'], prod_row['result_label']))
        self.assertEqual(['AGY-Flash', 'DSH'], prod_row['executor'])
        self.assertEqual('AGY-Flash、DSH', prod_row['executor_text'])
        self.assertEqual('2026-12-10 09:00:30', prod_row['completed_at'])
        self.assertEqual((1, 3, '1/3'), (prod_row['attempts'], prod_row['max_attempts'], prod_row['attempts_text']))

        auth_row = by_id[authored[:8]]
        self.assertEqual(('completed', '已完成'), (auth_row['result_status'], auth_row['result_label']))
        self.assertEqual(['codex'], auth_row['executor'])
        self.assertEqual('codex', auth_row['executor_text'])
        self.assertEqual('2026-12-10 09:01:30', auth_row['completed_at'])
        self.assertEqual((0, 1, '0/1'), (auth_row['attempts'], auth_row['max_attempts'], auth_row['attempts_text']))
        self.assertNotEqual('0/1', auth_row['result_label'])

        q_row = by_id[queued[:8]]
        self.assertEqual(('pending', '排队中'), (q_row['result_status'], q_row['result_label']))
        self.assertEqual([], q_row['executor'])
        self.assertEqual('未记录执行者', q_row['executor_text'])
        self.assertIsNone(q_row['completed_at'])
        self.assertEqual((0, 2, '0/2'), (q_row['attempts'], q_row['max_attempts'], q_row['attempts_text']))

        f_row = by_id[failed[:8]]
        self.assertEqual(('failed', '失败'), (f_row['result_status'], f_row['result_label']))
        self.assertEqual(['AGY-Flash'], f_row['executor'])
        self.assertIsNone(f_row['completed_at'])
        self.assertEqual('2/2', f_row['attempts_text'])
        self.assertIn('TEST backend error', f_row['error'] or '')

        c_row = by_id[cancelled[:8]]
        self.assertEqual(('cancelled', '已取消'), (c_row['result_status'], c_row['result_label']))
        self.assertEqual('未记录执行者', c_row['executor_text'])
        self.assertIsNone(c_row['completed_at'])

        fz_row = by_id[frozen[:8]]
        self.assertEqual(('frozen_paused', '已冻结'), (fz_row['result_status'], fz_row['result_label']))
        self.assertEqual(['AGY-Flash'], fz_row['executor'])
        self.assertIsNone(fz_row['completed_at'])

        ab_row = by_id[abandoned[:8]]
        self.assertEqual(('abandoned', '已放弃'), (ab_row['result_status'], ab_row['result_label']))
        self.assertEqual('未记录执行者', ab_row['executor_text'])
        self.assertIsNone(ab_row['completed_at'])

        h_row = by_id[held[:8]]
        self.assertEqual(('constraint_hold', '暂挂待核对'), (h_row['result_status'], h_row['result_label']))
        self.assertIsNone(h_row['completed_at'])

        # 最小化表结构（含 updated_at 但无显式完成列且无 events）不得把 updated_at 误报为完成时间
        mini = sqlite3.connect(':memory:')
        mini.row_factory = sqlite3.Row
        self.addCleanup(mini.close)
        mini.execute("CREATE TABLE tasks(id TEXT, prompt TEXT, status TEXT, created_at REAL, updated_at REAL)")
        mini.execute("INSERT INTO tasks VALUES ('minitask1', 'minimal', 'completed', ?, ?)", (base, base + 7200))
        mini_res = ov.today_ledger(mini, day=day)
        self.assertTrue(mini_res['available'])
        self.assertEqual(1, len(mini_res['items']))
        self.assertEqual('未记录执行者', mini_res['items'][0]['executor_text'])
        self.assertEqual('—', mini_res['items'][0]['attempts_text'])
        self.assertIsNone(mini_res['items'][0]['completed_at'])
        self.assertEqual('未记录', mini_res['items'][0]['completed_at_text'])

    def test_today_ledger_never_misreports_updated_at_as_completed_at(self):
        day = '2026-12-10'
        base = datetime.datetime(2026, 12, 10, 9, 0, 0, tzinfo=ov.SHANGHAI_ZONE).timestamp()
        later = datetime.datetime(2026, 12, 10, 15, 45, 0, tzinfo=ov.SHANGHAI_ZONE).timestamp()

        # 反例 1：任务 09:00:30 完成后，15:45:00 发生后续元数据/价值弃用更新（如 store_memory.py:347/1488 改写 updated_at）
        post_updated = self.store.submit('TEST post-completion updated_at', 2)
        self.store.lease_next(60, task_id=post_updated)
        self.run_node(post_updated, 'A', status='completed')
        self.store.complete(post_updated, 'TEST done body', expected_attempt=1)

        # 反例 2：状态为 completed、updated_at 有值，但缺少 task.completed 完成事件证据 -> 必须报未记录，绝不回退 updated_at
        no_event = self.store.submit('TEST completed without event', 2)
        with self.store.connect() as db:
            db.execute("UPDATE tasks SET created_at=?, updated_at=?, provenance_json=? WHERE id=?",
                       (base, later, json.dumps({'memory_disposition': 'value_discarded'}), post_updated))
            db.execute("UPDATE events SET created_at=? WHERE task_id=? AND event_type='task.completed'",
                       (base + 30, post_updated))
            db.execute("UPDATE tasks SET status='completed', created_at=?, updated_at=? WHERE id=?",
                       (base + 60, later, no_event))

        result = self.view(ov.today_ledger, day=day)
        by_id = {it['task_id']: it for it in result['items']}

        self.assertEqual('2026-12-10 09:00:30', by_id[post_updated[:8]]['completed_at'])
        self.assertEqual('2026-12-10 09:00:30', by_id[post_updated[:8]]['completed_at_text'])
        self.assertIsNone(by_id[no_event[:8]]['completed_at'])
        self.assertEqual('未记录', by_id[no_event[:8]]['completed_at_text'])

    def test_today_ledger_distinguishes_author_from_executor_unless_business_event_proves_identity(self):
        from xiaoba_agentos.task_participants import record_participant

        day = '2026-12-10'
        base = datetime.datetime(2026, 12, 10, 10, 0, 0, tzinfo=ov.SHANGHAI_ZONE).timestamp()

        # 反例 1：普通生产任务快照里带 author（无 agent_runs、无执行事件）-> 作者不等同执行者
        prod_with_author = self.store.submit('TEST prod snapshot author only', 2, snapshot={'author': 'alice'})
        self.store.complete_manually(prod_with_author, 'TEST manual')

        # 反例 2：task.participant_recorded 仅记录 author / collaborator -> 绝不冒充执行者
        part_author_only = self.store.submit('TEST participant author only', 2)
        record_participant(self.store, part_author_only, 'bob', 'author')
        record_participant(self.store, part_author_only, 'carol', 'collaborator')
        self.store.complete_manually(part_author_only, 'TEST manual')

        # 正例 1：task.participant_recorded 显式记录 role='executor' -> 认可为执行者
        part_executor = self.store.submit('TEST participant executor', 2)
        record_participant(self.store, part_executor, 'exec-node', 'executor')
        self.store.complete_manually(part_executor, 'TEST manual')

        # 正例 2：真实 host_authored 直写候选，具备 session_model_direct + task.completed +
        # memory.candidate_authored(external_agents_called=False, body_sha256==result_sha256) -> 证明同一身份
        authored_proven = self.store.create_authored_candidate(
            'TEST authored proven identity', 'TEST proven body', self.root / 'outbox', author='codex', experience_kind='method'
        )['task_id']

        # 反例 3：host_authored 仅有快照 author，缺少 memory.candidate_authored 业务事件 -> 不得回退作者
        authored_no_event = self.store.submit('TEST authored missing event', 1, snapshot={'author': 'codex', 'kind': 'host_authored_candidate'})
        self.store.complete_manually(authored_no_event, 'TEST body')

        # 反例 4：host_authored 的 memory.candidate_authored 标记 external_agents_called=True -> 不能证明作者即唯一执行者
        authored_external = self.store.submit('TEST authored external called', 1, snapshot={'author': 'codex', 'kind': 'host_authored_candidate'})
        self.store.complete_manually(authored_external, 'TEST body')

        # 反例 5：host_authored 的 body_sha256 与 task.completed.result_sha256 不一致 -> 拒绝当作同一身份
        authored_sha_mismatch = self.store.submit('TEST authored sha mismatch', 1, snapshot={'author': 'codex', 'kind': 'host_authored_candidate'})
        self.store.complete_manually(authored_sha_mismatch, 'TEST body')

        with self.store.connect() as db:
            all_tids = (
                prod_with_author, part_author_only, part_executor,
                authored_proven, authored_no_event, authored_external, authored_sha_mismatch,
            )
            for idx, tid in enumerate(all_tids):
                ts = base + idx * 60
                db.execute('UPDATE tasks SET created_at=?, updated_at=? WHERE id=?', (ts, ts + 20, tid))
                db.execute("UPDATE events SET created_at=? WHERE task_id=? AND event_type='task.completed'", (ts + 10, tid))
            direct_prov = json.dumps({'kind': 'session_model_direct', 'status': 'completed'})
            for tid in (authored_no_event, authored_external, authored_sha_mismatch):
                db.execute("UPDATE tasks SET execution_mode='host_authored', provenance_json=? WHERE id=?", (direct_prov, tid))
            self.store._append_event_tx(db, authored_external, 'memory.candidate_authored', {
                'author': 'codex', 'external_agents_called': True, 'scope': 'candidate_only',
            })
            self.store._append_event_tx(db, authored_sha_mismatch, 'memory.candidate_authored', {
                'author': 'codex', 'external_agents_called': False, 'body_sha256': '0' * 64,
            })

        result = self.view(ov.today_ledger, day=day)
        by_id = {it['task_id']: it for it in result['items']}

        self.assertEqual(([], '未记录执行者'), (by_id[prod_with_author[:8]]['executor'], by_id[prod_with_author[:8]]['executor_text']))
        self.assertEqual(([], '未记录执行者'), (by_id[part_author_only[:8]]['executor'], by_id[part_author_only[:8]]['executor_text']))
        self.assertEqual((['exec-node'], 'exec-node'), (by_id[part_executor[:8]]['executor'], by_id[part_executor[:8]]['executor_text']))
        self.assertEqual((['codex'], 'codex'), (by_id[authored_proven[:8]]['executor'], by_id[authored_proven[:8]]['executor_text']))
        self.assertEqual(([], '未记录执行者'), (by_id[authored_no_event[:8]]['executor'], by_id[authored_no_event[:8]]['executor_text']))
        self.assertEqual(([], '未记录执行者'), (by_id[authored_external[:8]]['executor'], by_id[authored_external[:8]]['executor_text']))
        self.assertEqual(([], '未记录执行者'), (by_id[authored_sha_mismatch[:8]]['executor'], by_id[authored_sha_mismatch[:8]]['executor_text']))

    def test_permanent_total_ranking_distinguishes_empty_ok_degraded_and_error(self):
        # 1) 正常空态：events 存在、链正常、0 条复用事件
        empty = self.view(ov.permanent_total_ranking)
        self.assertTrue(empty['available'])
        self.assertEqual('empty', empty['state'])
        self.assertEqual([], empty['items'])
        self.assertEqual([], empty['problems'])

        # 2) 全部记录异常：只有脏事件被隔离，0 条可信项 -> 必须是 error 而非 empty
        self.store.append_event(None, 'memory.reuse_scored', {'source_task_id': 'BAD', 'real_task_id': '', 'score': 1, 'used_at': 1.0})
        all_dirty = self.view(ov.permanent_total_ranking)
        self.assertTrue(all_dirty['available'])
        self.assertEqual('error', all_dirty['state'])
        self.assertEqual([], all_dirty['items'])
        self.assertEqual(1, len(all_dirty['problems']))

        # 3) 部分异常（降级）：既有合法记录又有隔离脏记录 -> state='degraded'
        self.store.append_event(None, 'memory.reuse_scored', {'source_task_id': 'S-OK', 'real_task_id': 'T-1', 'score': 1, 'used_at': 2.0})
        degraded = self.view(ov.permanent_total_ranking)
        self.assertTrue(degraded['available'])
        self.assertEqual('degraded', degraded['state'])
        self.assertEqual([{'source_task_id': 'S-OK', 'score': 1, 'used': 1}], degraded['items'])
        self.assertEqual(1, len(degraded['problems']))

        # 4) 正常有排名：干净库中仅含合法记录 -> state='ok'
        clean = fixtures.EventStore(self.root / 'clean-ranking.sqlite3')
        clean.initialize()
        clean.append_event(None, 'memory.reuse_scored', {'source_task_id': 'S-CLEAN', 'real_task_id': 'T-1', 'score': 1, 'used_at': 3.0})
        with clean.read_only() as db:
            ok_res = ov.permanent_total_ranking(db)
        self.assertTrue(ok_res['available'])
        self.assertEqual('ok', ok_res['state'])
        self.assertEqual([{'source_task_id': 'S-CLEAN', 'score': 1, 'used': 1}], ok_res['items'])
        self.assertEqual([], ok_res['problems'])

        # 5) 硬异常：链损坏 / 缺表 / 快照异常 -> available=False, state='error', problems 非空
        with self.store.connect() as db:
            db.execute("UPDATE events SET payload_json='{}' WHERE sequence=1")
        broken = self.view(ov.permanent_total_ranking)
        self.assertFalse(broken['available'])
        self.assertEqual('error', broken['state'])
        self.assertEqual([], broken['items'])
        self.assertTrue(broken['problems'])

        with patch('xiaoba_agentos.reuse_scores.snapshot_tx', return_value={'available': False, 'items': [], 'problems': []}):
            with clean.read_only() as db:
                empty_prob_unavail = ov.permanent_total_ranking(db)
        self.assertFalse(empty_prob_unavail['available'])
        self.assertEqual('error', empty_prob_unavail['state'])
        self.assertTrue(empty_prob_unavail['problems'])


if __name__ == "__main__":
    unittest.main()
