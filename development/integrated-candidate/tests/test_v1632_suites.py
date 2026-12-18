"""Release tooling only: no production state, services, or provider calls."""
from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("v1632_runner", CORE / "scripts/run_parallel_suites.py")
assert SPEC is not None and SPEC.loader is not None
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)
ARCH = Path("development/architecture-center/tests")


class SuiteGuardTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="xb-suite-guard-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.suite_dir = self.root / ARCH
        self.suite_dir.mkdir(parents=True)

    def run_report(self, test_source=None, **opts):
        if test_source is not None:
            (self.suite_dir / "test_fixture.py").write_text(test_source, encoding="utf-8")
        return runner.run_suites_parallel(self.root, ("architecture",), python_exe=sys.executable, **opts)

    def test_empty_suite_is_not_success(self):
        report = self.run_report()
        self.assertFalse(report["ok"])
        self.assertEqual(report["suites"][0]["metrics"]["reason"], "empty_suite")
        self.assertEqual((report["discovered"], report["tests_run"], report["executed"]), (0, 0, 0))

    def test_missing_directory_is_not_success(self):
        self.suite_dir.rmdir()
        report = self.run_report(log_dir=self.root / "logs")
        self.assertFalse(report["ok"])
        case = report["suites"][0]
        self.assertNotEqual(case["exit_code"], 0)
        self.assertIn("Test directory for suite architecture missing", Path(case["log_path"]).read_text())

    def test_all_skipped_is_not_success(self):
        report = self.run_report(
            "import unittest\nclass Fixture(unittest.TestCase):\n"
            "    @unittest.skip('synthetic')\n    def test_skip(self): pass\n"
        )
        self.assertFalse(report["ok"])
        self.assertEqual(report["suites"][0]["metrics"]["reason"], "all_tests_skipped")
        self.assertEqual((report["tests_run"], report["executed"], report["skipped"]), (1, 0, 1))

    def test_mixed_suite_preserves_existing_count_and_reports_skips(self):
        report = self.run_report(
            "import unittest\nclass Fixture(unittest.TestCase):\n"
            "    def test_one(self): pass\n"
            "    @unittest.skip('synthetic')\n    def test_skip(self): pass\n"
        )
        self.assertTrue(report["ok"], report)
        self.assertEqual((report["discovered"], report["tests_run"], report["executed"], report["skipped"]),
                         (2, 2, 1, 1))

    def test_suite_timeout_is_reported_and_other_suite_result_is_preserved(self):
        (self.suite_dir / "test_fixture.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
        monitor = self.root / "monitor/tests"
        monitor.mkdir(parents=True)
        (monitor / "test_ok.py").write_text(
            "import unittest\nclass Test(unittest.TestCase):\n    def test_ok(self): pass\n",
            encoding="utf-8",
        )
        report = runner.run_suites_parallel(self.root, ("architecture", "monitor"),
                                            python_exe=sys.executable, timeout_seconds=1.5)
        self.assertFalse(report["ok"])
        self.assertEqual(report["timed_out"], ["architecture"])
        self.assertEqual(report["suites"][0]["exit_code"], 124)
        self.assertEqual(report["suites"][0]["metrics"]["reason"], "timed_out")
        self.assertTrue(report["suites"][1]["metrics"]["ok"], report)
        self.assertLess(report["wall_elapsed_seconds"], 10)

    def test_empty_duplicate_unknown_or_invalid_limits_are_rejected(self):
        for suites in ((), ("core", "core"), ("other",)):
            with self.subTest(suites=suites), self.assertRaises(ValueError):
                runner.run_suites_parallel(self.root, suites)
        for bad_timeout in (0, -1, float("nan"), float("inf")):
            with self.subTest(timeout=bad_timeout), self.assertRaises(ValueError):
                self.run_report(timeout_seconds=bad_timeout)
        with self.assertRaises(ValueError):
            self.run_report(max_workers=0)

    def test_discovery_mismatch_and_malformed_result_are_not_success(self):
        sample = dict(suite="core", tests=2, discovered=3, executed=2, skipped=0, errors=0, failures=0, ok=True)
        self.assertEqual(runner._suite_metrics(runner._RESULT_PREFIX + json.dumps(sample),
                                               "core", False)["reason"], "discovery_mismatch")
        self.assertEqual(runner._suite_metrics(runner._RESULT_PREFIX + "{", "core", False)["reason"],
                         "invalid_suite_result")


class IngressLayoutTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable for ingress CJS parity")
    def test_all_material_contract_files_run_in_both_source_layouts(self):
        dev = CORE.parent
        if dev.name == "development" and CORE.name == "integrated-candidate":
            project = dev / "review-ingress"
            current_tests = project / "tests"
            current_review = project / "xiaoba_review"
        else:
            current_tests = CORE / "tests/_external_suites/review_ingress"
            current_review = CORE / "src/xiaoba_review"
        files = (
            "test_acceptance_item3_materials.cjs",
            "test_indep_accept_item3_materials.cjs",
            "test_materials_projection.cjs",
        )
        with tempfile.TemporaryDirectory(prefix="xb-ingress-layout-") as temporary:
            root = Path(temporary)
            layouts = (
                (root / "work/development/review-ingress/tests",
                 root / "work/development/review-ingress/xiaoba_review",
                 root / "work/development/integrated-candidate/src/xiaoba_agentos"),
                (root / "packaged/agentos/tests/_external_suites/review_ingress",
                 root / "packaged/agentos/src/xiaoba_review",
                 root / "packaged/agentos/src/xiaoba_agentos"),
            )
            for tests, review, core in layouts:
                with self.subTest(layout=str(tests.relative_to(root))):
                    for directory in (tests, review, core):
                        directory.mkdir(parents=True)
                    for name in ("_source_layout.cjs", *files):
                        shutil.copyfile(current_tests / name, tests / name)
                    shutil.copyfile(current_review / "native-center.js", review / "native-center.js")
                    for name in ("experience_workflow.py", "experience_loop.py"):
                        shutil.copyfile(CORE / "src/xiaoba_agentos" / name, core / name)
                    completed = subprocess.run(
                        [shutil.which("node"), "--test", "--test-reporter=tap", *(str(tests / name) for name in files)],
                        cwd=root, capture_output=True, text=True, timeout=30, check=False,
                    )
                    self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
                    self.assertRegex(completed.stdout, re.compile(r"^# fail 0$", re.MULTILINE))
                    result = re.search(r"^# pass (\d+)$", completed.stdout, re.MULTILINE)
                    self.assertIsNotNone(result, completed.stdout)
                    self.assertGreaterEqual(int(result.group(1)), len(files), completed.stdout)
