"""Protect v1.6.36 history and predecessor identity while v1.6.37 is prepared."""
import hashlib
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Release1637Test(unittest.TestCase):
    def test_prior_records_unchanged_and_new_entry_is_unapproved(self):
        records = json.loads((ROOT / 'docs/HISTORY_VERSIONS.json').read_text())['records']
        index = next(i for i, item in enumerate(records) if item['version'] == 'v1.6.37')
        previous = json.dumps(records[:index], ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        self.assertEqual('69d4f3298c344788339467323aeaab9464e38d22865c4c0835c5cab2267c82cc', hashlib.sha256(previous.encode()).hexdigest())
        self.assertEqual('v1.6.36', records[index - 1]['version'])
        self.assertEqual('candidate', records[index]['status'])
        self.assertIn('前驱 v1.6.36', records[index]['file_disposition'])
        self.assertNotIn('result', records[index]['tests'])

    def test_previous_ui_listing_is_independent_from_candidate(self):
        fixture = (ROOT / 'tests/fixtures/review-ui-v1.6.36.json').read_bytes()
        self.assertEqual('aa84a91eea98951be3af190c896e7340baf378a920e3f14b08a4f2e72bf2afe7',
                         hashlib.sha256(fixture).hexdigest())
        self.assertEqual(20, len(json.loads(fixture)['files']))


    def test_only_the_monitor_homepage_and_overview_change(self):
        def assets(path):
            return {r['asset']:r for r in json.loads((ROOT / path).read_text())['files']}
        old = assets('tests/fixtures/review-ui-v1.6.36.json')
        new = assets('tests/fixtures/review-ui-v1.6.37.json')
        self.assertEqual(old.keys(), new.keys())
        for name, row in new.items():
            self.assertEqual(old[name]['after_sha256'], row['before_sha256'])
            self.assertEqual(old[name]['relative'], row['relative'])
            self.assertEqual(old[name]['base'], row['base'])
        changed = {k for k, row in new.items() if row['before_sha256'] != row['after_sha256']}
        self.assertEqual({'xiaoba-monitor.html', 'monitor_overview.py'}, changed)


if __name__ == '__main__':
    unittest.main()
