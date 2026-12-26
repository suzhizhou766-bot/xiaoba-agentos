"""Protect v1.6.38 history and predecessor identity while v1.6.39 is prepared."""
import hashlib
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Release1639Test(unittest.TestCase):
    def test_prior_records_unchanged_and_new_entry_is_unapproved(self):
        records = json.loads((ROOT / 'docs/HISTORY_VERSIONS.json').read_text())['records']
        index = next(i for i, item in enumerate(records) if item['version'] == 'v1.6.39')
        previous = json.dumps(records[:index], ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        self.assertEqual('60360df22d8f8e40bf3c88f0d6e353fec7309f931466654b435f477f6d57531b',
                         hashlib.sha256(previous.encode()).hexdigest())
        self.assertEqual('v1.6.38', records[index - 1]['version'])
        self.assertEqual('candidate', records[index]['status'])
        self.assertIn('前驱 v1.6.38', records[index]['file_disposition'])
        self.assertNotIn('result', records[index]['tests'])

    def test_previous_ui_listing_is_independent_from_candidate(self):
        fixture = (ROOT / 'tests/fixtures/review-ui-v1.6.38.json').read_bytes()
        self.assertEqual('c9d8c58aea482f0a3584c892f0408713235877d6611a6e3ad70f868504471ac7',
                         hashlib.sha256(fixture).hexdigest())
        self.assertEqual(20, len(json.loads(fixture)['files']))

    def test_no_monitor_ui_assets_change_in_v1639(self):
        def assets(path):
            return {r['asset']: r for r in json.loads((ROOT / path).read_text())['files']}
        old = assets('tests/fixtures/review-ui-v1.6.38.json')
        new = assets('tests/fixtures/review-ui-v1.6.39.json')
        self.assertEqual(old.keys(), new.keys())
        for name, row in new.items():
            self.assertEqual(old[name]['after_sha256'], row['before_sha256'])
            self.assertEqual(old[name]['relative'], row['relative'])
            self.assertEqual(old[name]['base'], row['base'])
        changed = {k for k, row in new.items() if row['before_sha256'] != row['after_sha256']}
        self.assertEqual(set(), changed)


if __name__ == '__main__':
    unittest.main()
