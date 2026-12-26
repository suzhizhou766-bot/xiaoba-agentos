"""Protect v1.6.35 history and predecessor identity while v1.6.36 is prepared."""
import hashlib
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Release1636Test(unittest.TestCase):
    def test_prior_records_unchanged_and_new_entry_is_unapproved(self):
        records = json.loads((ROOT / 'docs/HISTORY_VERSIONS.json').read_text())['records']
        index = next(i for i, item in enumerate(records) if item['version'] == 'v1.6.36')
        previous = json.dumps(records[:index], ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        self.assertEqual('296f68b31bf767ac01264345104d9102a872e3355b089d3c7343779fc8d2da6f', hashlib.sha256(previous.encode()).hexdigest())
        self.assertEqual('v1.6.35', records[index - 1]['version'])
        self.assertEqual('candidate', records[index]['status'])
        self.assertIn('前驱 v1.6.35', records[index]['file_disposition'])
        self.assertNotIn('result', records[index]['tests'])

    def test_previous_ui_listing_is_independent_from_candidate(self):
        fixture = (ROOT / 'tests/fixtures/review-ui-v1.6.35.json').read_bytes()
        self.assertEqual('b6ccc97863ab9388cec4199ac3773982f92ff56bb756085c469e52b01d61ec85',
                         hashlib.sha256(fixture).hexdigest())
        self.assertEqual(20, len(json.loads(fixture)['files']))


    def test_only_the_three_display_assets_change(self):
        def assets(path):
            return {r['asset']:r for r in json.loads((ROOT / path).read_text())['files']}
        old = assets('tests/fixtures/review-ui-v1.6.35.json')
        new = assets('tests/fixtures/review-ui-v1.6.36.json')
        self.assertEqual(old.keys(), new.keys())
        for name, row in new.items():
            self.assertEqual(old[name]['after_sha256'], row['before_sha256'])
            self.assertEqual(old[name]['relative'], row['relative'])
            self.assertEqual(old[name]['base'], row['base'])
        changed = {k for k, row in new.items() if row['before_sha256'] != row['after_sha256']}
        self.assertEqual({'xiaoba-monitor.html', 'monitor-keypool.js', 'monitor-review-center.js'}, changed)


if __name__ == '__main__':
    unittest.main()
