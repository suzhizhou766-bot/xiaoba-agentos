"""Protect v1.6.34 history and predecessor identity while v1.6.35 is prepared."""
import hashlib
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Release1635Test(unittest.TestCase):
    def test_prior_records_unchanged_and_new_entry_is_unapproved(self):
        records = json.loads((ROOT / 'docs/HISTORY_VERSIONS.json').read_text())['records']
        index = next(i for i, item in enumerate(records) if item['version'] == 'v1.6.35')
        previous = json.dumps(records[:index], ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        self.assertEqual('10fe69cf918c8c3a4d40d4f532191b21bf46a7515d8ab2a84832a862e4a1adc4', hashlib.sha256(previous.encode()).hexdigest())
        self.assertEqual('v1.6.34', records[index - 1]['version'])
        self.assertEqual('candidate', records[index]['status'])
        self.assertIn('前驱 v1.6.34', records[index]['file_disposition'])
        self.assertNotIn('result', records[index]['tests'])

    def test_previous_ui_listing_is_independent_from_candidate(self):
        fixture = (ROOT / 'tests/fixtures/review-ui-v1.6.34.json').read_bytes()
        self.assertEqual('1abeb2c099869ebf5d642c684fa6a6c53ca6574b2ed55ab686b19207fd3b1590',
                         hashlib.sha256(fixture).hexdigest())
        self.assertEqual(20, len(json.loads(fixture)['files']))


if __name__ == '__main__':
    unittest.main()
