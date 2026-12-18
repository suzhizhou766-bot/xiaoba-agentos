"""Protect v1.6.33 history and predecessor identity while v1.6.34 is prepared."""
import hashlib
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Release1634Test(unittest.TestCase):
    def test_prior_records_unchanged_and_new_entry_is_unapproved(self):
        records = json.loads((ROOT / 'docs/HISTORY_VERSIONS.json').read_text())['records']
        index = next(i for i, item in enumerate(records) if item['version'] == 'v1.6.34')
        previous = json.dumps(records[:index], ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        self.assertEqual('d68cdcc832d780a30ca1ab8e1f852f75167fef997957b3bb836abaa321f453d5', hashlib.sha256(previous.encode()).hexdigest())
        self.assertEqual('v1.6.33', records[index - 1]['version'])
        self.assertEqual('candidate', records[index]['status'])
        self.assertIn('前驱 v1.6.33', records[index]['file_disposition'])
        self.assertNotIn('result', records[index]['tests'])

    def test_previous_ui_listing_is_independent_from_candidate(self):
        fixture = (ROOT / 'tests/fixtures/review-ui-v1.6.33.json').read_bytes()
        self.assertEqual('1b36f3b7fce7fedce74afdd263639b3f88751659858ae8d464e7b71b17050a73',
                         hashlib.sha256(fixture).hexdigest())
        self.assertEqual(20, len(json.loads(fixture)['files']))


class PreflightLayoutTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        from importlib.util import module_from_spec, spec_from_file_location

        spec = spec_from_file_location('preflight_1634', ROOT / 'scripts/release_preflight.py')
        module = module_from_spec(spec)
        spec.loader.exec_module(module)
        self.roots = module._preflight_import_roots
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dev = Path(tmp.name) / 'development'
        self.core = self.dev / 'integrated-candidate'
        self.ingress = self.dev / 'review-ingress'
        self.module = self.ingress / 'xiaoba_review'
        self.module.mkdir(parents=True)
        for filename in ['node_runtime.py', 'resource_stdio.py']:
            (self.module / filename).touch()

    def test_source_can_find_review_readiness_without_external_pythonpath(self):
        self.assertEqual([self.core / 'src', self.core / 'scripts', self.ingress],
                         self.roots(self.core))

    def test_packaged_preflight_does_not_import_sibling_code(self):
        packaged = self.dev / 'agentos'
        self.assertNotIn(self.ingress, self.roots(packaged))
        (self.core / 'src/xiaoba_review').mkdir(parents=True)
        self.assertNotIn(self.ingress, self.roots(self.core))

    def test_symlink_ingress_is_never_added_to_the_search_path(self):
        alternate = self.dev.parent / 'alternate/development'
        alternate.mkdir(parents=True)
        link = alternate / 'review-ingress'
        link.symlink_to(self.ingress, target_is_directory=True)
        self.assertNotIn(link, self.roots(alternate / 'integrated-candidate'))
