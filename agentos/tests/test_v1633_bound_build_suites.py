"""The verified non-patch builder derives test evidence from a fresh four-suite run."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_build_boundary import Fixture, build_release, write
from run_parallel_suites import SUITES, run_suites_parallel


_ONE_TEST = """import unittest
class LocalFixture(unittest.TestCase):
    def test_one(self): self.assertEqual(2 + 2, 4)
"""


class BoundBuildSuiteGateTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="xb-bind-suites-")
        self.addCleanup(temporary.cleanup)
        self.repository = Path(temporary.name).resolve()
        self.fixture = Fixture(self.repository)
        self.source = self.repository / "development/integrated-candidate"
        self.source.parent.mkdir()
        self.fixture.source.rename(self.source)
        self.fixture.source = self.source
        self.test_dirs = (
            self.source / "tests",
            self.repository / "development/review-ingress/tests",
            self.repository / "development/architecture-center/tests",
            self.repository / "monitor/tests",
        )
        for test_dir in self.test_dirs:
            write(test_dir / "test_fixture.py", _ONE_TEST)
        write(self.repository / "development/review-ingress/xiaoba_review/__init__.py", "")
        write(self.source / "src/xiaoba_agentos/interpreter.py",
              "from pathlib import Path\nPINNED_PYTHON = Path(" + repr(build_release.CORE_PYTHON) + ")\n")
        for entry in ("xiaoba", "verify-release"):
            stub = 'from pathlib import Path\nDEFAULT_CONFIG = Path("/fixture/config.json")\n'
            write(self.fixture.stable / entry, stub)
            write(self.source / ".agents/skills/xiaoba-agentos/scripts" / entry, stub)
        self.seal()
        self.review = {"source_manifest_sha256": build_release.sha256(self.source / "SOURCE_MANIFEST.json")}

    def seal(self):
        manifest = {"algorithm": "sha256", "files": build_release.collect_entries(self.source)}
        write(self.source / "SOURCE_MANIFEST.json", json.dumps(manifest, sort_keys=True))

    def evidence(self, count=4, result="passed"):
        return build_release.run_bound_release_tests(self.source, declared_count=count, result=result)

    def test_real_execution_produces_four_individual_receipts_for_this_manifest_and_interpreter(self):
        evidence = self.evidence()
        self.assertEqual(evidence["source_manifest_sha256"], self.review["source_manifest_sha256"])
        self.assertEqual(evidence["interpreter"]["sha256"], build_release.sha256(Path(build_release.CORE_PYTHON)))
        self.assertEqual(evidence["count"], 4)
        self.assertEqual(evidence["executed"], 4)
        self.assertEqual(tuple(row["suite"] for row in evidence["suites"]), SUITES)
        for row in evidence["suites"]:
            self.assertEqual((row["tests"], row["discovered"], row["executed"], row["skipped"]), (1, 1, 1, 0))
            self.assertRegex(row["log_sha256"], r"^[a-f0-9]{64}$")

    def test_shuffled_or_wrong_aggregates_interpreter_counts_and_tampered_logs_refuse(self):
        with tempfile.TemporaryDirectory() as logs:
            log_dir = Path(logs)
            report = run_suites_parallel(self.repository, log_dir=log_dir)
            identity = report["suites"][0]["metrics"]["interpreter"]
            check = build_release._checked_four_suite_rows
            self.assertEqual(len(check(report, self.repository, log_dir, SUITES, identity)), 4)
            fake = copy.deepcopy(report)
            fake["suites"][3] = fake["suites"][2]
            with self.assertRaisesRegex(RuntimeError, "exactly the required suites"):
                check(fake, self.repository, log_dir, SUITES, identity)
            fake = copy.deepcopy(report)
            fake["suites"][0]["metrics"]["executed"] = 0
            with self.assertRaisesRegex(RuntimeError, "incomplete"):
                check(fake, self.repository, log_dir, SUITES, identity)
            fake = copy.deepcopy(report)
            fake["suites"][0]["metrics"]["interpreter"]["version"] = [0, 0, 0]
            with self.assertRaisesRegex(RuntimeError, "interpreter mismatch"):
                check(fake, self.repository, log_dir, SUITES, identity)
            fake = copy.deepcopy(report)
            fake["tests_run"] += 100
            with self.assertRaisesRegex(RuntimeError, "aggregate"):
                check(fake, self.repository, log_dir, SUITES, identity)
            write(log_dir / "ingress-baseline.log", "not the real test log")
            with self.assertRaisesRegex(RuntimeError, "log hash mismatch"):
                check(report, self.repository, log_dir, SUITES, identity)

    def test_a_positive_manual_result_never_masks_failed_suite_count_or_no_tests(self):
        with self.assertRaisesRegex(RuntimeError, r"declared test count 99.*actual"):
            self.evidence(count=99)
        with self.assertRaisesRegex(RuntimeError, "requires declared passing tests"):
            self.evidence(result="not_run")
        test = self.test_dirs[1] / "test_fixture.py"
        test.unlink()
        self.seal()
        with self.assertRaisesRegex(RuntimeError, r"failed: ingress \(empty_suite\)"):
            self.evidence(count=3)

    def test_rejects_unbound_projection_or_source_drift_during_test(self):
        test = self.test_dirs[1] / "test_fixture.py"
        write(test, _ONE_TEST + "\n# working tree is not sealed")
        with self.assertRaisesRegex(RuntimeError, "does not match SOURCE_MANIFEST"):
            self.evidence()
        self.seal()
        def drift(*args, **kwargs):
            report = run_suites_parallel(*args, **kwargs)
            write(test, _ONE_TEST + "\n# changed after discovery")
            self.seal()
            return report
        with patch("run_parallel_suites.run_suites_parallel", side_effect=drift):
            with self.assertRaisesRegex(RuntimeError, "source changed during testing"):
                self.evidence()
        write(self.source / "tests/_external_suites/review_ingress/embedded.py", "# foreign projection")
        self.seal()
        with self.assertRaisesRegex(RuntimeError, "canonical paths"):
            self.evidence()

    def test_build_rejects_unrelated_review_or_staged_manifest_and_retains_receipt_on_success(self):
        args = self.fixture.args(acceptance_complete=True, test_count=4, test_result="passed",
                                 acceptance_database=self.repository / "acceptance.sqlite3",
                                 acceptance_task_id="fixture-review")
        with patch.object(build_release, "release_tier_record", return_value={"tier": "regular"}), \
                patch.object(build_release, "validate_acceptance_database",
                             return_value={"source_manifest_sha256": "0" * 64}), \
                patch.object(build_release, "run_verify"):
            with self.assertRaisesRegex(RuntimeError, "bound to different source"):
                build_release.build(args)
            self.assertFalse(args.target.exists())
        def bad_staged_projection(source, target):
            real_copy_review(source, target)
            manifest = target / "SOURCE_MANIFEST.json"
            manifest.write_bytes(manifest.read_bytes() + b"\n")
        real_copy_review = build_release.copy_review
        with patch.object(build_release, "release_tier_record", return_value={"tier": "regular"}), \
                patch.object(build_release, "validate_acceptance_database", return_value=self.review), \
                patch.object(build_release, "run_verify"), \
                patch.object(build_release, "copy_review", side_effect=bad_staged_projection):
            with self.assertRaisesRegex(RuntimeError, "does not match the assembled release"):
                build_release.build(args)
            self.assertFalse(args.target.exists())
        with patch.object(build_release, "release_tier_record", return_value={"tier": "regular"}), \
                patch.object(build_release, "validate_acceptance_database", return_value=self.review) as dual, \
                patch.object(build_release, "run_verify"):
            result = build_release.build(args)
            dual.assert_called_once_with(args.acceptance_database, args.acceptance_task_id, self.source)
        self.assertTrue(result["ok"])
        metadata = self.fixture.release()
        self.assertEqual(metadata["status"], "verified_immutable_release")
        self.assertEqual(metadata["tests"]["count"], 4)
        receipt = metadata["tests"]["four_suite_receipt"]
        self.assertEqual(len(receipt["suites"]), 4)
        self.assertEqual(receipt["source_manifest_sha256"], metadata["agentos_source_manifest_sha256"])
        self.assertEqual(receipt["source_manifest_sha256"],
                         build_release.sha256(args.target / "agentos/SOURCE_MANIFEST.json"))
        self.assertNotIn("baseline.log", json.dumps(receipt))

    def test_unverified_candidate_keeps_legacy_behavior(self):
        with patch.object(build_release, "run_bound_release_tests") as gate, patch.object(build_release, "run_verify"):
            self.assertTrue(build_release.build(self.fixture.args())["ok"])
        gate.assert_not_called()
        metadata = self.fixture.release()
        self.assertEqual(metadata["status"], "release_candidate")
        self.assertEqual(metadata["tests"], {"count": 1, "result": "not_run"})


if __name__ == "__main__":
    unittest.main()
