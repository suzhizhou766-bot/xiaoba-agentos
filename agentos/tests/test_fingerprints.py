"""Persisted bytes must stay compatible across store, evidence and review."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from xiaoba_agentos import (
    creative_track, experience_workflow, fingerprints, release, review_binding,
    review_flow, skills, store_common, task_scores, validation_basis,
    validation_evidence, value_queue, workday_ledger, workflow,
)
from xiaoba_review import agent_workspace, review_store


class FingerprintTests(unittest.TestCase):
    def test_stored_bytes_and_public_keywords(self):
        value = {"甲": [False, None, "测试\n"], "z": {"b": -0.0, "a": 1}}
        raw = '{"z":{"a":1,"b":-0.0},"甲":[false,null,"测试\\n"]}'
        expected = hashlib.sha256(raw.encode()).hexdigest()
        for encode in (store_common._canonical, workday_ledger.canonical, task_scores.canonical,
                       validation_basis._canonical, agent_workspace.canonical, review_store.canonical):
            self.assertEqual(encode(value=value), raw)
        self.assertEqual(value_queue._canonical(payload=value), raw)
        for digest in (creative_track.digest, review_binding.digest, experience_workflow.digest,
                       validation_evidence.checksum, task_scores.digest, validation_basis.digest,
                       review_store.digest):
            self.assertEqual(digest(value=value), expected)
        self.assertEqual(workflow.digest(value=raw), expected)
        task = {"execution_snapshot_json": json.dumps(value), "execution_snapshot_hash": expected}
        self.assertEqual(workflow.verified_snapshot(task), value)
        with self.assertRaisesRegex(ValueError, "integrity mismatch"):
            workflow.verified_snapshot(dict(task, execution_snapshot_json="{}"))

    def test_strict_receipts_and_legacy_records_remain_distinct(self):
        for n in (float("nan"), float("inf"), float("-inf")):
            value = {"data": [n]}
            for encode in (task_scores.canonical, task_scores.digest, validation_basis._canonical,
                           validation_basis.digest, value_queue._canonical, review_store.canonical,
                           review_store.digest):
                with self.assertRaises(ValueError):
                    encode(value)
            raw = json.dumps(value, separators=(",", ":"))
            self.assertEqual(store_common._canonical(value), raw)
            self.assertEqual(experience_workflow.digest(value), hashlib.sha256(raw.encode()).hexdigest())

    def test_binary_stream_and_published_fallback(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "测试.published"
            with self.assertRaises(FileNotFoundError):
                fingerprints.sha256_file(path)
            for data in (b"", b"\xff\x00" * 524289):
                path.write_bytes(data)
                expected = hashlib.sha256(data).hexdigest()
                for digest in (release._sha256, skills._sha256, fingerprints.sha256_file):
                    self.assertEqual(digest(path=path), expected)
                self.assertEqual(review_flow.candidate_sha256({"staged_path": path.with_suffix(".md")}), expected)
