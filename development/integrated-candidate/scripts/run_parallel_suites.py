#!/usr/bin/env python3
"""Official parallel 4-suite baseline runner (Plan A2).

Runs core, ingress, architecture, and monitor concurrently with separate
working/temp directories and bounded suite time. This is test isolation,
not an OS sandbox; only use an isolated candidate and trusted test code.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import math
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

SUITES = ("core", "ingress", "architecture", "monitor")
DEFAULT_TIMEOUT_SECONDS = 900.0
_RESULT_PREFIX = "__XIAOBA_SUITE_JSON__="
_PREDECESSOR_ENV = "XIAOBA_TEST_PREDECESSOR"
_DEFAULT_RELEASES_ROOT = Path.home() / "Documents/小八AgentOS 2.0/.runtime/releases"

_CHILD_DRIVER = """
import json, os, sys, unittest
from pathlib import Path

assert 'PYTHONPATH' not in os.environ, 'STOP: PYTHONPATH in env'
assert sys.dont_write_bytecode, 'STOP: bytecode writing enabled'

source = Path(sys.argv[1]).resolve()
suite = sys.argv[2]
roots = {
    'core': source / 'development/integrated-candidate/tests',
    'ingress': source / 'development/review-ingress/tests',
    'architecture': source / 'development/architecture-center/tests',
    'monitor': source / 'monitor/tests',
}
root = roots[suite]
if not root.is_dir():
    raise FileNotFoundError(f'Test directory for suite {suite} missing at {root}')

sys.path[:0] = [
    str(source / 'development/integrated-candidate/src'),
    str(source / 'development/review-ingress'),
    str(root),
    str(root.parent),
]
interpreter = {'path': os.path.realpath(sys.executable), 'version': list(sys.version_info[:3])}
suite_obj = unittest.defaultTestLoader.discover(str(root))
discovered = suite_obj.countTestCases()
result = unittest.TextTestRunner(verbosity=1).run(suite_obj)
out = {
    'suite': suite,
    'interpreter': interpreter,
    'tests': result.testsRun,
    'discovered': discovered,
    'executed': result.testsRun - len(result.skipped),
    'skipped': len(result.skipped),
    'errors': len(result.errors),
    'failures': len(result.failures),
    'ok': (result.wasSuccessful() and discovered == result.testsRun
           and result.testsRun > len(result.skipped)),
}
print('__XIAOBA_SUITE_JSON__=' + json.dumps(out, ensure_ascii=False), flush=True)
sys.exit(0 if out['ok'] else 1)
"""


def _positive_timeout(seconds: float) -> float:
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("timeout_seconds must be finite and positive")
    return seconds


def _as_text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value or ""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_predecessor(
    source_tree: Path,
    *,
    releases_root: Path | None = None,
    environ: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Resolve the predecessor directory from the deployment manifest binding.

    An explicitly supplied environment variable wins unchanged. Auto-discovery
    compares the deployment binding to release SOURCE_MANIFEST.json bytes and
    returns a result without mutating the caller's environment.
    """
    env = os.environ if environ is None else environ
    supplied = env.get(_PREDECESSOR_ENV)
    if supplied:
        return {"path": supplied, "source": "env", "reason": None}
    deployment = source_tree / "development/integrated-candidate/docs/DEPLOYMENT.json"
    try:
        declared = json.loads(deployment.read_text(encoding="utf-8"))
        expected = declared["from_source_manifest_sha256"]
    except (OSError, KeyError, TypeError, ValueError) as exc:
        return {"path": None, "source": "auto", "reason": f"cannot read deployment binding: {exc}"}
    root = Path(releases_root) if releases_root is not None else _DEFAULT_RELEASES_ROOT
    candidates = []
    try:
        manifests = sorted(root.glob("*/agentos/SOURCE_MANIFEST.json"))
    except OSError as exc:
        return {"path": None, "source": "auto", "reason": f"cannot scan releases: {exc}"}
    for manifest in manifests:
        if manifest.is_symlink() or not manifest.is_file():
            continue
        try:
            if _sha256_file(manifest) == expected:
                candidates.append(manifest.parent)
        except OSError:
            continue
    if len(candidates) == 1:
        return {"path": str(candidates[0]), "source": "auto", "reason": None}
    if not candidates:
        reason = f"no release matches source manifest {expected}"
    else:
        reason = f"multiple releases match source manifest {expected}: {len(candidates)}"
    return {"path": None, "source": "auto", "reason": reason}


def _suite_metrics(stdout: str, suite: str, timed_out: bool) -> dict[str, Any]:
    metrics = {
        "suite": suite, "tests": 0, "discovered": 0, "executed": 0,
        "skipped": 0, "errors": 0, "failures": 0, "ok": False,
        "reason": "timed_out" if timed_out else "missing_suite_result",
    }
    if timed_out:
        return metrics
    for line in reversed(stdout.splitlines()):
        if not line.startswith(_RESULT_PREFIX):
            continue
        try:
            reported = json.loads(line[len(_RESULT_PREFIX):])
        except ValueError:
            return dict(metrics, reason="invalid_suite_result")
        fields = ("tests", "discovered", "executed", "skipped", "errors", "failures")
        if (not isinstance(reported, dict) or reported.get("suite") != suite
                or type(reported.get("ok")) is not bool
                or any(type(reported.get(key)) is not int or reported[key] < 0 for key in fields)):
            return dict(metrics, reason="invalid_suite_result")
        metrics.update({key: reported[key] for key in fields})
        metrics["interpreter"] = reported.get("interpreter")
        if metrics["tests"] != metrics["executed"] + metrics["skipped"]:
            metrics["reason"] = "invalid_suite_result"
        elif metrics["discovered"] != metrics["tests"]:
            metrics["reason"] = "discovery_mismatch"
        elif not metrics["tests"]:
            metrics["reason"] = "empty_suite"
        elif not metrics["executed"]:
            metrics["reason"] = "all_tests_skipped"
        elif not reported["ok"] or metrics["errors"] or metrics["failures"]:
            metrics["reason"] = "suite_failed"
        else:
            metrics.update(ok=True, reason=None)
        return metrics
    return metrics


def run_one_suite(
    python_exe: str,
    source_tree: Path,
    suite: str,
    log_dir: Path | None = None,
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    predecessor: dict[str, Any] | None = None,
) -> dict[str, Any]:
    timeout = _positive_timeout(timeout_seconds)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=f"xb-{suite[:3]}-") as sandbox:
        sandbox_path = Path(sandbox)
        cwd_dir = sandbox_path / "c"
        tmp_dir = sandbox_path / "t"
        cwd_dir.mkdir(mode=0o700)
        tmp_dir.mkdir(mode=0o700)
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["TMPDIR"] = str(tmp_dir)
        if predecessor and predecessor.get("source") == "auto" and predecessor.get("path"):
            env[_PREDECESSOR_ENV] = str(predecessor["path"])
        timed_out = False
        # The child owns this new process group. A timeout stops the suite
        # and in-group helpers, never the caller or the running AgentOS.
        with subprocess.Popen(
            [python_exe, "-B", "-c", _CHILD_DRIVER, str(source_tree), suite],
            cwd=str(cwd_dir),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        ) as proc:
            try:
                out, err = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired as expired:
                timed_out = True
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    out, err = proc.communicate(timeout=2.0)
                except subprocess.TimeoutExpired:
                    # A detached helper may still hold a pipe open. Close our
                    # descriptors instead of waiting for that unrelated group.
                    out, err = expired.output, expired.stderr
                    assert proc.stdout is not None and proc.stderr is not None
                    proc.stdout.close()
                    proc.stderr.close()
            exit_code = 124 if timed_out else proc.returncode
    elapsed = round(time.monotonic() - started, 3)
    out, err = _as_text(out), _as_text(err)
    combined_log = out + ("\n" if out and err else "") + err
    log_bytes = combined_log.encode("utf-8")
    log_sha = hashlib.sha256(log_bytes).hexdigest()
    log_file = None
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        target = log_dir / f"{suite}-baseline.log"
        target.write_bytes(log_bytes)
        log_file = str(target)
    return {
        "suite": suite,
        "exit_code": exit_code,
        "elapsed_seconds": elapsed,
        "timed_out": timed_out,
        "timeout_seconds": timeout,
        "metrics": _suite_metrics(out, suite, timed_out),
        "log_sha256": log_sha,
        "log_path": log_file,
    }


def run_suites_parallel(
    source_tree: Path,
    suites: tuple[str, ...] = SUITES,
    *,
    python_exe: str | None = None,
    log_dir: Path | None = None,
    max_workers: int = 4,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    releases_root: Path | None = None,
) -> dict[str, Any]:
    if not suites or len(set(suites)) != len(suites) or any(suite not in SUITES for suite in suites):
        raise ValueError("suites must be a nonempty sequence of distinct known suites")
    if max_workers < 1:
        raise ValueError("max_workers must be positive")
    timeout_seconds = _positive_timeout(timeout_seconds)
    exe = python_exe or sys.executable
    source = source_tree.resolve()
    predecessor = resolve_predecessor(source, releases_root=releases_root)
    wall_start = time.monotonic()
    results_by_name: dict[str, dict[str, Any]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(max_workers, len(suites))) as pool:
        futs = {
            pool.submit(run_one_suite, exe, source, name, log_dir,
                        timeout_seconds=timeout_seconds, predecessor=predecessor): name
            for name in suites
        }
        for fut in concurrent.futures.as_completed(futs):
            name = futs[fut]
            results_by_name[name] = fut.result()
    ordered = [results_by_name[name] for name in suites]
    wall_elapsed = round(time.monotonic() - wall_start, 3)
    serial_sum = round(sum(item["elapsed_seconds"] for item in ordered), 3)
    return {
        "ok": all(item["exit_code"] == 0 and item["metrics"].get("ok") for item in ordered),
        "source_tree": str(source),
        "wall_elapsed_seconds": wall_elapsed,
        "serial_sum_seconds": serial_sum,
        "tests_run": sum(item["metrics"]["tests"] for item in ordered),
        "discovered": sum(item["metrics"]["discovered"] for item in ordered),
        "executed": sum(item["metrics"]["executed"] for item in ordered),
        "timed_out": [item["suite"] for item in ordered if item["timed_out"]],
        "skipped": sum(int(item["metrics"].get("skipped", 0)) for item in ordered),
        "errors": sum(int(item["metrics"].get("errors", 0)) for item in ordered),
        "failures": sum(int(item["metrics"].get("failures", 0)) for item in ordered),
        "predecessor": predecessor,
        "suites": ordered,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("source_tree", type=Path)
    parser.add_argument("--suite", action="append", choices=SUITES, help="Specific suite(s); default runs all 4")
    parser.add_argument("--log-dir", type=Path, default=None)
    parser.add_argument("--max-workers", type=int, default=4)
    parser.add_argument("--timeout-seconds", type=float, default=DEFAULT_TIMEOUT_SECONDS,
                        help="Per-suite timeout, including test discovery (default: 900)")
    args = parser.parse_args()
    selected = tuple(args.suite) if args.suite else SUITES
    try:
        report = run_suites_parallel(
            args.source_tree,
            selected,
            python_exe=sys.executable,
            log_dir=args.log_dir,
            max_workers=args.max_workers,
            timeout_seconds=args.timeout_seconds,
        )
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
