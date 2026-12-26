"""Regression tests for v1.6.35 memory-formal-reuse-record bundle CLI (2026-12-19)."""
import hashlib
import json
import unittest
from pathlib import Path

import test_card52_reuse_scores as c52
import test_experience_loop as fixtures
from xiaoba_agentos.reuse_scores import record_formal_reuse_bundle


class FormalReuseBundle1635Test(unittest.TestCase):
    setUp = fixtures.ExperienceLoopTests.setUp
    file = fixtures.ExperienceLoopTests.file
    candidate = fixtures.ExperienceLoopTests.candidate
    application = fixtures.ExperienceLoopTests.application
    formal = c52.Card52ReuseTests.formal

    def _bundle_receipt(self, source, *, task_id='direct-reuse-001', with_sha=None):
        ws = self.root.resolve()
        artifact_path = ws / 'artifact-v1.md'
        artifact_path.write_text('# Delivered Output\n', encoding='utf-8')
        result_path = ws / 'result-v1.md'
        result_path.write_text(f'Applied formal experience {source["task_id"]}\n', encoding='utf-8')

        def ref(p):
            raw = p.read_bytes()
            return {'path': str(p), 'sha256': hashlib.sha256(raw).hexdigest(), 'size': len(raw)}

        payload = {
            'source_task_id': source['task_id'],
            'real_task': {
                'id': task_id,
                'workspace': str(ws),
                'problem_key': 'video/transparent-prores',
                'description': '复用已发布经验完成成品',
                'task_type': 'production',
                'authorization_ref': 'user-auth-20261219',
            },
            'artifact': dict(ref(artifact_path), version='v1'),
            'result': ref(result_path),
            'execution_evidence': [ref(result_path)],
            'application_location': 'artifact-v1.md',
            'steps_applied': '按照正式经验步骤执行并校验',
            'deviations': '无',
            'conditions_checked': {
                'applicability': '匹配当前任务场景',
                'exclusions': '不适用于非目标格式',
                'environment': 'macOS local test',
            },
            'reuse_assessment': {
                'outcome': 'unchanged',
                'changed': '',
                'added': '',
                'discarded': '',
            },
        }
        if with_sha is not None:
            payload['source_sha256'] = with_sha
        return payload

    def test_bundle_auto_computes_published_md_sha_and_never_self_accepts(self):
        source = self.formal(status='published')
        # Ensure DB evidence_sha256 differs from published Markdown SHA-256.
        self.assertNotEqual(source['evidence_sha256'], source['source_sha256'])
        res = record_formal_reuse_bundle(self.store, self._bundle_receipt(source))
        self.assertTrue(res['ok'])
        self.assertEqual(source['source_sha256'], res['source_sha256'])
        self.assertFalse(res['self_accepted'])
        self.assertEqual('http://127.0.0.1:8799/#review', res['review_url'])
        self.assertTrue(res['application']['formal_reuse'])
        with self.store.read_only() as db:
            kinds = [r[0] for r in db.execute('SELECT event_type FROM events ORDER BY sequence').fetchall()]
        self.assertIn('task.direct_completed', kinds)
        self.assertIn('memory.formal_called', kinds)
        self.assertIn('memory.application_recorded', kinds)
        self.assertNotIn('task.delivery_recorded', kinds)
        self.assertNotIn('memory.reuse_scored', kinds)

    def test_bundle_rejects_unpublished_mismatch_and_self_accept_flags(self):
        unpub = self.formal(status='delivery_approved')
        with self.assertRaisesRegex(ValueError, 'not currently published'):
            record_formal_reuse_bundle(self.store, self._bundle_receipt(unpub))

        source = self.formal(status='published')
        with self.assertRaisesRegex(ValueError, 'version changed'):
            record_formal_reuse_bundle(self.store, self._bundle_receipt(source, with_sha=source['evidence_sha256']))

        bad = self._bundle_receipt(source)
        bad['user_decision'] = True
        with self.assertRaisesRegex(ValueError, 'cannot self-accept'):
            record_formal_reuse_bundle(self.store, bad)

        bad_self = self._bundle_receipt(source)
        bad_self['self_accepted'] = True
        with self.assertRaisesRegex(ValueError, 'cannot self-accept'):
            record_formal_reuse_bundle(self.store, bad_self)

        bad_nested = self._bundle_receipt(source)
        bad_nested['reuse_assessment']['decision'] = 'accept'
        with self.assertRaisesRegex(ValueError, 'cannot self-accept'):
            record_formal_reuse_bundle(self.store, bad_nested)

        bad_extra = self._bundle_receipt(source)
        bad_extra['unexpected_flag'] = 123
        with self.assertRaisesRegex(ValueError, 'unsupported fields'):
            record_formal_reuse_bundle(self.store, bad_extra)

        # Non-Markdown published_path and symlink must be rejected with zero new events.
        with self.store.read_only() as db:
            before = db.execute('SELECT COUNT(*) FROM events').fetchone()[0]
        txt_file = self.root / 'formal-not-md.txt'
        txt_file.write_text('not markdown', encoding='utf-8')
        with self.store.connect() as db:
            db.execute('UPDATE memory_candidates SET published_path=? WHERE task_id=?',
                       (str(txt_file), source['task_id']))
        with self.assertRaisesRegex(ValueError, 'Markdown'):
            record_formal_reuse_bundle(self.store, self._bundle_receipt(source))
        sym_file = self.root / 'formal-sym.md'
        sym_file.symlink_to(txt_file)
        with self.store.connect() as db:
            db.execute('UPDATE memory_candidates SET published_path=? WHERE task_id=?',
                       (str(sym_file), source['task_id']))
        with self.assertRaisesRegex(ValueError, 'regular file'):
            record_formal_reuse_bundle(self.store, self._bundle_receipt(source))
        with self.store.read_only() as db:
            after = db.execute('SELECT COUNT(*) FROM events').fetchone()[0]
        self.assertEqual(before, after)


if __name__ == '__main__':
    unittest.main()
