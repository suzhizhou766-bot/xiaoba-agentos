"""独立验收用例（第三项 · 后端）——双审材料投影：下一步依据、原卡操作授权、旧版本阻断。

本文件由独立验收方新建，只调用 ReviewStore.decision_materials() 只读投影，
不修改 review_store.py / native-center.js，也不改动他人测试。

验收口径（本次派单 + 主控复核口径）：
- 每条材料都要带出「下一步由谁处理」的权威依据（validation 投影取自 trial_summary）；
- candidate_action 是能否在原卡操作的唯一授权；旧版本（旧哈希）材料不得给出任何裁决入口；
- 候选状态为终审待完成但验证未完成时，不得投影成可终审。

运行：
  <pinned-python3.14> -B -m unittest test_indep_accept_item3_materials_backend -v
      （在 development/review-ingress/tests 目录）
  <pinned-python3.14> -B development/integrated-candidate/scripts/run_parallel_suites.py . --suite ingress
"""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path[:0] = [str(REPO / 'development/integrated-candidate/src'),
                str(REPO / 'monitor'),
                str(HERE.parents[1]),
                str(HERE)]
sys.dont_write_bytecode = True

from test_review import FixtureMixin  # noqa: E402
from xiaoba_agentos.experience_workflow import trial_summary  # noqa: E402


class MaterialsProjectionAcceptance(FixtureMixin, unittest.TestCase):

    def materials(self):
        return self.store.decision_materials()

    def only_material(self):
        materials = self.materials()
        self.assertEqual(1, len(materials), materials)
        return materials[0]

    def authoritative_summary(self, candidate_id):
        with self.native.read_only() as db:
            row = db.execute('SELECT * FROM memory_candidates WHERE task_id=?',
                             (candidate_id,)).fetchone()
            return trial_summary(db, row)

    # --- 下一步依据：验证状态取自权威 trial_summary，待关联/待启动如实投影 ---
    def test_awaiting_trial_material_projects_unlinked_validation(self):
        candidate = self.make_method_candidate(approve=True)
        material = self.only_material()
        expected = self.authoritative_summary(candidate['task_id'])
        view = material['validation']
        self.assertTrue(view['available'])
        self.assertEqual(expected['state'], view['state'])
        self.assertEqual('awaiting_trial', view['state'])
        self.assertEqual(0, view['rounds_used'])
        self.assertEqual(0, view['trial_count'])
        self.assertFalse(view['ready'])
        self.assertEqual(bool(expected['required']), view['required'])
        self.assertEqual(expected['kind'], view['kind'])
        self.assertEqual(list((expected.get('validation_basis') or {}).get('required_checks') or []),
                         view['checks'])

    # --- 原卡操作授权：待初审可裁决，已初审只可查看 ---
    def test_pending_initial_review_material_authorises_review_action(self):
        self.make_method_candidate(approve=False)
        material = self.only_material()
        self.assertEqual('pending_delivery_review', material['candidate_status'])
        self.assertTrue(material['same_version'])
        self.assertEqual('review', material['candidate_action'])
        self.assertTrue(material['candidate_action_reason'])

    def test_approved_material_is_view_only_and_same_version(self):
        self.make_method_candidate(approve=True)
        material = self.only_material()
        self.assertEqual('delivery_approved', material['candidate_status'])
        self.assertTrue(material['same_version'])
        self.assertEqual('view', material['candidate_action'])

    # --- 旧版本阻断：哈希与原卡当前版本不一致时不给任何操作 ---
    def test_old_hash_material_gets_no_action_at_all(self):
        candidate = self.make_method_candidate(approve=True)
        with self.native.connect() as db:
            db.execute('UPDATE memory_candidates SET evidence_sha256=? WHERE task_id=?',
                       ('f' * 64, candidate['task_id']))
        material = self.only_material()
        self.assertFalse(material['same_version'])
        self.assertIsNone(material['candidate_action'])
        self.assertIn('版本', material['candidate_action_reason'])
        self.assertEqual(candidate['evidence_sha256'], material['candidate_sha256'],
                         '材料保留送审当时的正文哈希；阻断来自它与原卡当前版本不一致')

    def test_material_without_original_card_gets_no_action(self):
        candidate = self.make_method_candidate(approve=True)
        with self.native.connect() as db:
            db.execute('DELETE FROM memory_candidates WHERE task_id=?', (candidate['task_id'],))
        material = self.only_material()
        self.assertIsNone(material['candidate_status'])
        self.assertIsNone(material['candidate_action'])
        self.assertIn('原卡', material['candidate_action_reason'])
        self.assertFalse(material['validation']['available'])

    # --- 不得把未完成的验证投影成可终审 ---
    def test_blocked_final_review_never_projects_ready(self):
        candidate = self.make_method_candidate(approve=True)
        with self.native.connect() as db:
            db.execute("UPDATE memory_candidates SET status='pending_final_review' WHERE task_id=?",
                       (candidate['task_id'],))
        material = self.only_material()
        self.assertEqual('pending_final_review', material['candidate_status'])
        view = material['validation']
        self.assertTrue(view['available'])
        self.assertFalse(view['ready'])
        self.assertNotEqual('ready_for_final', view['state'])


class ValidationStateSemanticsAcceptance(FixtureMixin, unittest.TestCase):
    """按后台语义独立验收各验证阶段：真正的待关联 / 验证中 / 已暂停及原因 / 可终审。

    期望值不取自前端实现的分类，而是取自后台事实：
      - 待关联：库里既没有验证轮次记录，也没有 memory.trial_linked 事件；
      - 验证中：已通过 reserve_validation_attempt 预约出在途轮次；
      - 已暂停：pause_validation_attempt 写入的暂停原因必须原样透出；
      - 可终审：只能来自后台 ready=True（规则类候选无需隔离验证）。
    """

    def setUp(self):
        super().setUp()
        self.native.apply_validation_extension()

    # --- 夹具辅助（只读后台事实） ---
    def summary(self, candidate_id):
        with self.native.read_only() as db:
            row = db.execute('SELECT * FROM memory_candidates WHERE task_id=?',
                             (candidate_id,)).fetchone()
            return trial_summary(db, dict(row))

    def materials(self, candidate_id):
        return [m for m in self.store.decision_materials() if m['candidate_id'] == candidate_id]

    def only_material(self, candidate_id):
        found = self.materials(candidate_id)
        self.assertEqual(1, len(found), found)
        return found[0]

    def assert_projection_matches_authority(self, candidate_id, material):
        expected = self.summary(candidate_id)
        view = material['validation']
        self.assertTrue(view['available'], view)
        self.assertEqual(expected['state'], view['state'])
        self.assertEqual(bool(expected['ready']), view['ready'])
        self.assertEqual(bool(expected['required']), view['required'])
        self.assertEqual(expected['kind'], view['kind'])
        self.assertEqual(expected.get('rounds_used', 0), view['rounds_used'])
        self.assertEqual(len(expected.get('trials') or []), view['trial_count'])
        self.assertEqual([str(r) for r in (expected.get('reasons') or [])[:3]], view['reasons'])

    def make_rule_candidate(self):
        """规则类候选：无需隔离验证，用于验证「可终审」只能来自后台 ready。"""
        import hashlib
        import time
        from xiaoba_agentos.value_queue import defer_tx
        from xiaoba_review.agent_pool import AgentPool
        from xiaoba_review.backends import BackendRegistry

        task_id = self.native.submit('TEST rule candidate for acceptance', 2, snapshot={
            'experience_policy': {'version': 1, 'kind': 'rule', 'problem_key': 'TEST-rule-accept'},
        })
        self.native.complete_manually(task_id, 'TEST completed source task')
        path = (self.root / 'memory-outbox' / f'{task_id}.md').resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('TEST rule candidate body for acceptance', encoding='utf-8')
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        with self.native.connect() as db:
            defer_tx(db, task_id, {'version': 1, 'staged_path': str(path), 'candidate_sha256': sha,
                                   'source_task_ids': [], 'reason': 'no_scoring_source'})
        suffix = task_id[:8]
        pool = AgentPool(self.store, BackendRegistry(self.store))
        reviewers = []
        for reviewer, kind in (('TEST-value-review-' + suffix, 'review'),
                               ('TEST-value-both-' + suffix, 'both')):
            source = pool.add({'node_id': reviewer, 'name': reviewer, 'agent': reviewer, 'kind': kind,
                               'interface': 'cli', 'entry': str((self.root / reviewer).resolve()),
                               'model': 'TEST ' + reviewer, 'agent_type': 'other'})
            pool.change(reviewer, source['node']['revision'], 'toggle', True)
            reviewers.append(reviewer)
        request = self.store.create(task_id, reviewers[0], reviewers[1], 'TEST value assessment',
                                    [{'ref': str(path), 'sha256': sha}],
                                    review_type='new_experience', value_review=True)
        for assignment in request['assignments']:
            card = assignment['card']
            receipt = {key: card[key] for key in (
                'review_request_id', 'assignment_id', 'reviewer_role', 'plan_revision',
                'reviewer_id', 'source_ref', 'candidate_sha256', 'input_digest', 'card_digest')}
            receipt.update({'receipt_id': 'TEST-value-' + assignment['id'], 'verdict': 'FAIL',
                            'findings': 'TEST synthetic value score only; no model call or user approval',
                            'evidence_refs': [str(path)], 'review_type': 'new_experience', 'score': 8,
                            'applicability': 'TEST fixture only',
                            'started_at': time.time() - 1, 'finished_at': time.time()})
            accepted = self.store.receive(receipt)
            self.store.attest(accepted['id'], accepted['digest'], 'TEST verified fixture source')
        self.store.deliver(self.inbox)
        self.native.review_memory(task_id, 'delivery', 'approve', 'TEST initial review', sha)
        return {'task_id': task_id, 'staged_path': str(path), 'evidence_sha256': sha}

    # --- 真正的待关联：既无轮次记录也无关联事件 ---
    def test_unlinked_candidate_is_awaiting_trial_not_running(self):
        candidate = self.make_method_candidate(approve=True)
        cid = candidate['task_id']
        with self.native.read_only() as db:
            records = db.execute(
                'SELECT count(*) FROM experience_validation_records WHERE candidate_id=?',
                (cid,)).fetchone()[0]
            linked = db.execute(
                "SELECT count(*) FROM events WHERE task_id=? AND event_type='memory.trial_linked'",
                (cid,)).fetchone()[0]
        self.assertEqual(0, records, '夹具必须没有任何验证轮次记录')
        self.assertEqual(0, linked, '夹具必须没有关联任何隔离验证任务')
        material = self.only_material(cid)
        self.assert_projection_matches_authority(cid, material)
        view = material['validation']
        self.assertEqual('awaiting_trial', view['state'])
        self.assertNotEqual('trial_running', view['state'])
        self.assertFalse(view['ready'])
        self.assertEqual(0, view['rounds_used'])
        self.assertEqual(0, view['trial_count'])
        self.assertTrue(any('尚未' in reason for reason in view['reasons']), view['reasons'])

    # --- 验证中：真实预约出在途轮次 ---
    def test_reserved_attempt_is_trial_running(self):
        from xiaoba_agentos.experience_workflow import reserve_validation_attempt
        candidate = self.make_method_candidate(approve=True)
        cid = candidate['task_id']
        reserve_validation_attempt(self.native, cid, {'problem_key': 'TEST-accept', 'steps': ['TEST']})
        material = self.only_material(cid)
        self.assert_projection_matches_authority(cid, material)
        view = material['validation']
        self.assertEqual('trial_running', view['state'])
        self.assertNotEqual('awaiting_trial', view['state'])
        self.assertFalse(view['ready'], '在途验证不得投影成可终审')
        self.assertEqual(1, view['trial_count'])

    # --- 已暂停及原因：暂停原因必须原样透出 ---
    def test_paused_attempt_projects_the_recorded_reason(self):
        from xiaoba_agentos.experience_workflow import (pause_validation_attempt,
                                                        reserve_validation_attempt)
        candidate = self.make_method_candidate(approve=True)
        cid = candidate['task_id']
        attempt = reserve_validation_attempt(self.native, cid,
                                             {'problem_key': 'TEST-accept', 'steps': ['TEST']})
        reason = 'TEST 隔离验证任务超时，等待重跑'
        pause_validation_attempt(self.native, cid, attempt, reason)
        material = self.only_material(cid)
        self.assert_projection_matches_authority(cid, material)
        view = material['validation']
        self.assertEqual('validation_paused', view['state'])
        self.assertFalse(view['ready'])
        self.assertEqual([reason], view['reasons'])

    # --- 可终审：只能来自后台 ready ---
    def test_rule_candidate_is_ready_without_isolated_validation(self):
        candidate = self.make_rule_candidate()
        cid = candidate['task_id']
        material = self.only_material(cid)
        self.assert_projection_matches_authority(cid, material)
        view = material['validation']
        self.assertEqual('not_required', view['state'])
        self.assertTrue(view['ready'])
        self.assertFalse(view['required'])
        self.assertEqual('rule', view['kind'])
        self.assertEqual('delivery_approved', material['candidate_status'])
        self.assertEqual('view', material['candidate_action'])

    # --- 跨版本不串卡：验证已就绪也不能给旧版材料任何授权 ---
    def test_ready_validation_never_authorises_a_stale_material(self):
        candidate = self.make_rule_candidate()
        cid = candidate['task_id']
        with self.native.connect() as db:
            db.execute('UPDATE memory_candidates SET evidence_sha256=? WHERE task_id=?',
                       ('f' * 64, cid))
        material = self.only_material(cid)
        self.assertTrue(material['validation']['ready'], '原卡当前版本仍然可终审')
        self.assertFalse(material['same_version'])
        self.assertIsNone(material['candidate_action'],
                          '旧版材料不得凭原卡当前验证状态获得任何操作授权')
        self.assertIn('版本', material['candidate_action_reason'])
        self.assertEqual(candidate['evidence_sha256'], material['candidate_sha256'])

    def test_only_the_current_version_material_keeps_its_action(self):
        """同一候选两份材料（旧哈希 + 当前哈希）：只有同版材料保留原卡操作授权。"""
        import hashlib
        cid = self.candidate['task_id']
        path = Path(self.candidate['staged_path'])
        original_sha = self.candidate['evidence_sha256']
        first = self.store.create(cid, 'fixture-dsh', 'fixture-peer', 'TEST 首次送审',
                                  [{'ref': str(path), 'sha256': original_sha}],
                                  review_type='new_experience')
        self.complete(first)
        self.store.deliver(self.inbox)
        # 原卡改版：正文与当前哈希一起更新，旧材料随之过期
        path.write_text('仅测试：改版后的候选正文。', encoding='utf-8')
        new_sha = hashlib.sha256(path.read_bytes()).hexdigest()
        with self.native.connect() as db:
            db.execute('UPDATE memory_candidates SET evidence_sha256=? WHERE task_id=?', (new_sha, cid))
        second = self.store.create(cid, 'fixture-dsh', 'fixture-peer', 'TEST 改版后重新送审',
                                   [{'ref': str(path), 'sha256': new_sha}],
                                   review_type='new_experience')
        self.complete(second)
        self.store.deliver(self.inbox)
        found = self.materials(cid)
        self.assertEqual(2, len(found), found)
        by_version = {m['same_version']: m for m in found}
        self.assertEqual({True, False}, set(by_version), found)
        current = by_version[True]
        stale = by_version[False]
        self.assertEqual(new_sha, current['candidate_sha256'])
        self.assertIn(current['candidate_action'], ('review', 'view'))
        self.assertEqual(original_sha, stale['candidate_sha256'])
        self.assertIsNone(stale['candidate_action'])
        for material in found:
            if not material['same_version']:
                self.assertIsNone(material['candidate_action'])
                self.assertIn('版本', material['candidate_action_reason'])


if __name__ == '__main__':
    unittest.main()
