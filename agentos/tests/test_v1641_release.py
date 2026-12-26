"""Protect v1.6.40 history and predecessor identity while v1.6.41 is prepared."""
import hashlib
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Release1641Test(unittest.TestCase):
    def test_prior_records_unchanged_and_new_entry_is_unapproved(self):
        records = json.loads((ROOT / 'docs/HISTORY_VERSIONS.json').read_text())['records']
        index = next(i for i, item in enumerate(records) if item['version'] == 'v1.6.41')
        previous = json.dumps(records[:index], ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        self.assertEqual('07f84d6481e993730992ee0b9639a9b2e043740b4319ec402f07af2ad8d9fe4e',
                         hashlib.sha256(previous.encode()).hexdigest())
        self.assertEqual('v1.6.40', records[index - 1]['version'])
        self.assertEqual('candidate', records[index]['status'])
        self.assertIn('前驱 v1.6.40', records[index]['file_disposition'])
        self.assertNotIn('result', records[index]['tests'])

    def test_previous_ui_listing_is_independent_from_candidate(self):
        fixture = (ROOT / 'tests/fixtures/review-ui-v1.6.40.json').read_bytes()
        self.assertEqual('05aded7afa5e9bd5ddc40848c6371ff881a4c3688f5ab2f3e722689206b94f5c',
                         hashlib.sha256(fixture).hexdigest())
        self.assertEqual(20, len(json.loads(fixture)['files']))

    def test_only_queue_and_glass_change_in_v1641(self):
        def assets(path):
            return {r['asset']: r for r in json.loads((ROOT / path).read_text())['files']}
        old = assets('tests/fixtures/review-ui-v1.6.40.json')
        # Preserve this release's expected transition after the next visual update.
        expected = {'xiaoba-monitor.html': 'f3b4ba8c9b0ff680c3b76990e8fdb5128fb3fb89332dd64fc480b9074c850e59', 'monitor-review-center.js': '1ce40547219898a6ff4bffdee42a59aea6d05280b6c56fff4444462edd85dd47'}
        new = {k: dict(r, before_sha256=r['after_sha256'],
                       after_sha256=expected.get(k, r['after_sha256'])) for k,r in old.items()}
        if json.loads((ROOT/'docs/HISTORY_VERSIONS.json').read_bytes())['records'][-1]['version']=='v1.6.41':
            self.assertEqual(new, assets('src/xiaoba_agentos/review_ui_assets/manifest.json'))
        self.assertEqual(old.keys(), new.keys())
        for name, row in new.items():
            self.assertEqual(old[name]['after_sha256'], row['before_sha256'])
            self.assertEqual(old[name]['relative'], row['relative'])
            self.assertEqual(old[name]['base'], row['base'])
        changed = {k for k, row in new.items() if row['before_sha256'] != row['after_sha256']}
        self.assertEqual({'xiaoba-monitor.html', 'monitor-review-center.js'}, changed)


if __name__ == '__main__':
    unittest.main()
