#!/usr/bin/env python3
"""Build a complete immutable-release candidate without touching the active release."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable, Optional

# Verification and the full test run use the interpreter this build runs on.
# main() refuses to build unless that is the core's pinned Python declared in
# the source being built (src/xiaoba_agentos/interpreter.py).
CORE_PYTHON = sys.executable


def pinned_core_python(source_root: Path) -> Path:
    import ast
    tree = ast.parse((source_root / "src/xiaoba_agentos/interpreter.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "PINNED_PYTHON"):
            value = ast.literal_eval(node.value.args[0]) if isinstance(node.value, ast.Call) and len(node.value.args) == 1 else None
            if isinstance(value, str) and Path(value).is_absolute():
                return Path(value)
    raise RuntimeError("source does not declare a pinned core interpreter")


def require_core_python(source_root: Path, running: Optional[str] = None) -> None:
    pinned = pinned_core_python(source_root)
    actual = os.path.realpath(running or sys.executable)
    if not pinned.is_file() or actual != os.path.realpath(pinned):
        raise RuntimeError(f"build must run on the pinned core interpreter {pinned}, not {actual}")

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from xiaoba_agentos.standby_health import EXTERNAL_FAILURES, coverable_health

from create_manifest import collect_entries, projected_files, projected_sources, review_source
from agentos_version import software_version
from release_tier import TierError, compute_tier
# C11-01: one shared cleaner for pool-receipt persistence and vote judgement.
from xiaoba_agentos.output_hygiene import strip_reasoning_markup


SOURCE_DIRECTORIES = (
    ".agents",
    "bin",
    "config",
    "docs",
    "knowledge",
    "launchd",
    "macos",
    "scripts",
    "skills",
    "src",
    "tests",
    "artifacts",
)
SOURCE_ROOT_FILES = (".gitignore", "README.md", "SOURCE_MANIFEST.json", "pyproject.toml", "CAPABILITY.json")

NON_ANSWER_MARKERS = (
    "<invoke ",
    "</invoke>",
    "<parameter ",
    "</parameter>",
    "<｜dsml｜",
    "<|dsml|",
    "tool-call serialization",
    "tool call serialization",
)


def contains_non_answer_markers(text: str) -> bool:
    if not text:
        return False
    lowered = text.lower()
    return any(marker in lowered for marker in NON_ANSWER_MARKERS)


_ENTRYPOINT_DEFAULT_CONFIG = re.compile(r'^DEFAULT_CONFIG = Path\("[^"\n]+"\)$', re.MULTILINE)


def _normalized_entrypoint_script(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise RuntimeError(f"entrypoint script cannot be decoded as UTF-8: {path}: {exc}") from exc
    matches = _ENTRYPOINT_DEFAULT_CONFIG.findall(text)
    if len(matches) != 1:
        raise RuntimeError(f"entrypoint script must declare a single DEFAULT_CONFIG Path line: {path}")
    return _ENTRYPOINT_DEFAULT_CONFIG.sub('DEFAULT_CONFIG = Path("<bound>")', text)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def files(root: Path) -> Iterable[Path]:
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise RuntimeError(f"release input contains symlink: {path}")
        if path.is_file() and "__pycache__" not in path.parts and path.name != ".DS_Store":
            yield path


def manifest(root: Path) -> str:
    return "".join(
        f"{sha256(path)}  ./{path.relative_to(root).as_posix()}\n" for path in files(root)
    )


def symlinks_under(root: Path) -> list[str]:
    """包内出现软链就等于把包外内容带进不可变发布，所以任何层级都要报出来。"""
    linked: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in (*dirnames, *filenames):
            candidate = Path(dirpath) / name
            if candidate.is_symlink():
                linked.append(str(candidate))
    return sorted(linked)


def copy_tree(source: Path, target: Path) -> None:
    if source.is_symlink() or not source.is_dir():
        raise RuntimeError(f"release source directory unavailable: {source}")
    linked = symlinks_under(source)
    if linked:
        raise RuntimeError("release input contains symlink: " + ", ".join(linked))
    shutil.copytree(
        source,
        target,
        ignore=shutil.ignore_patterns("__pycache__", ".DS_Store", "*.pyc"),
    )


def present_source_directories(source_root: Path) -> list[str]:
    """受管目录清单是上限：技能和价值文件索引已出包，对应目录不再存在。其余目录缺失仍是错误。

    artifacts/ 是 install-service 现算现写的输出目录（launchd 模板渲染结果），被 .gitignore
    忽略，源码树里没有；运行时校验 release.py 的受管集合本来也不含它。所以同样按"存在才复制"。
    """
    optional = ("skills", "knowledge", "artifacts")
    return [name for name in SOURCE_DIRECTORIES if name not in optional or (source_root / name).exists()]


def copy_review(source_root: Path, target: Path) -> None:
    for source, dst_rel in projected_sources(source_root):
        dst = target / dst_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        copy_tree(source, dst)
    for src_file, dst_rel in projected_files(source_root):
        dst = target / dst_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, dst)


def code_fingerprint(source_root: Path) -> str:
    records = [
        [path.relative_to(source_root).as_posix(), sha256(path)]
        for path in files(source_root / "src" / "xiaoba_agentos")
        if path.suffix == ".py"
    ]
    return hashlib.sha256(
        json.dumps(records, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def packaged_database_schema_version(agentos_root: Path) -> int:
    """数据库结构版本只从这棵树自己声明的常量读，不写死；读不到可用整数就拒绝构包。"""
    import ast
    pkg_dir = agentos_root / "src" / "xiaoba_agentos"
    primary = pkg_dir / "store.py"
    if primary.is_symlink() or not primary.is_file():
        raise RuntimeError(f"database schema source is unavailable: {primary}")
    for source in (primary, pkg_dir / "store_events.py", pkg_dir / "store_common.py"):
        if source != primary and (source.is_symlink() or not source.is_file()):
            continue
        try:
            tree = ast.parse(source.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError) as exc:
            raise RuntimeError(f"database schema source cannot be parsed: {source}: {exc}") from exc
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name)
                    and node.targets[0].id == "DATABASE_SCHEMA_VERSION"):
                continue
            try:
                value = ast.literal_eval(node.value)
            except (SyntaxError, TypeError, ValueError):
                value = None
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                return value
    raise RuntimeError(f"source does not declare a usable database schema version: {primary}")


def run_verify(command: list[str], cwd: Path) -> None:
    completed = subprocess.run(
        command,
        cwd=str(cwd),
        text=True,
        capture_output=True,
        timeout=120,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout)[-4000:])


HOST_REVIEW_TYPES = ("new_experience", "revalidation", "reuse_change")


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def host_vote_conclusion(
    settlement: dict[str, Any], task: dict[str, Any], snapshot: dict[str, Any], frozen_prompt: str,
    effective_manifest_sha256: Optional[str] = None,
) -> dict[str, Any]:
    """宿主补的这一票只认 `complete_host` 留下的结算记录，手写结论进不来。

    回执哈希、host_id、结论从记录里取，模型取自回执绑定的冻结快照；FAIL、NEEDS_INFO 照实保留，不当成通过。
    """
    receipt = settlement.get("receipt")
    event_sha = str(settlement.get("receipt_sha256") or "")
    if not isinstance(receipt, dict):
        raise RuntimeError("宿主结算记录里没有回执正文，拒绝没有记录的宿主票")
    if hashlib.sha256(_canonical(receipt).encode("utf-8")).hexdigest() != event_sha:
        raise RuntimeError("宿主回执哈希和结算记录对不上，拒绝手写的宿主票")
    provenance = settlement.get("provenance") if isinstance(settlement.get("provenance"), dict) else {}
    if provenance.get("kind") != "host_review":
        raise RuntimeError("宿主票不是从宿主审查结算记录来的")
    verdict = str(provenance.get("verdict") or "")
    if verdict not in ("PASS", "FAIL", "NEEDS_INFO"):
        raise RuntimeError("宿主结算记录里没有审查结论")
    host_id = str(provenance.get("host_id") or "")
    if not host_id or str(receipt.get("reviewer_id") or "") != host_id:
        raise RuntimeError("宿主回执的审查人和结算记录不一致")
    if str(receipt.get("task_id") or "") != str(task.get("id") or ""):
        raise RuntimeError("宿主回执不是这个验收任务的")
    snapshot_sha = str(task.get("execution_snapshot_hash")
                       or hashlib.sha256(_canonical(snapshot).encode("utf-8")).hexdigest())
    if str(receipt.get("snapshot_sha256") or "") != snapshot_sha:
        raise RuntimeError("宿主回执没有绑定同一份冻结题面与源码清单")
    if str(receipt.get("verdict") or "") != verdict:
        raise RuntimeError("宿主回执的结论和结算记录不一致")
    findings = receipt.get("findings")
    findings = strip_reasoning_markup(findings) if isinstance(findings, str) else findings
    if not isinstance(findings, str) or not findings.strip() or contains_non_answer_markers(findings):
        raise RuntimeError("宿主回执没有合格的审查正文")
    refs = receipt.get("evidence_refs")
    if not isinstance(refs, list) or not refs or any(not isinstance(ref, str) or not ref.strip() for ref in refs):
        raise RuntimeError("宿主回执没有证据引用")
    if receipt.get("review_type") not in HOST_REVIEW_TYPES:
        raise RuntimeError("宿主回执没有审查类型")
    score = receipt.get("score")
    if type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 10:
        raise RuntimeError("宿主回执的评分无效")
    applicability = receipt.get("applicability")
    if not isinstance(applicability, str) or not applicability.strip():
        raise RuntimeError("宿主回执没有适用条件与限制")
    for key in ("started_at", "finished_at"):
        value = receipt.get(key)
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise RuntimeError("宿主回执的执行时间无效")
    if float(receipt["started_at"]) > float(receipt["finished_at"]):
        raise RuntimeError("宿主回执的执行时间无效")
    if verdict != "PASS":
        raise RuntimeError(f"宿主结论是 {verdict}，不能算通过，构包拒收")
    result = str(task.get("result") or "")
    if not result.startswith("宿主审查结论：PASS"):
        raise RuntimeError("宿主结算结果没有标出 PASS 结论")
    if str(provenance.get("result_sha256") or "") != hashlib.sha256(result.encode()).hexdigest():
        raise RuntimeError("宿主结算结果和任务结果对不上")
    context = snapshot.get("review_context") if isinstance(snapshot.get("review_context"), dict) else {}
    identity = context.get("host") if isinstance(context.get("host"), dict) else {}
    model = str(identity.get("model") or "")
    if not model:
        raise RuntimeError("宿主身份没有记录模型，不能算一票")
    snap_manifest = str(snapshot.get("source_manifest_sha256") or "")
    return {"source": "host", "host_id": host_id, "model": model, "passed": True,
            "receipt_sha256": event_sha, "prompt_sha256": frozen_prompt,
            "manifest_sha256": effective_manifest_sha256 if (effective_manifest_sha256 and snap_manifest) else snap_manifest}


def pool_vote_conclusions(
    runs: Iterable[dict[str, Any]], frozen_prompt: str, manifest_sha256: str
) -> list[dict[str, Any]]:
    """池节点这几票按 run_id 记下来源，测试运行不在里面。

    passed 照正文里的 FINAL_ACCEPTANCE 算，不默认成通过（卡 49 第二轮 CodeBuddy 指出）。
    """
    return [
        {"source": "pool", "node_id": str(item.get("agent_name")),
         "passed": _passed_verdict(str(item.get("output") or "")),
         "prompt_sha256": frozen_prompt, "manifest_sha256": manifest_sha256,
         "run_id": str(item.get("id") or "")}
        for item in runs
    ]


def _passed_verdict(text: str) -> bool:
    """这一票必须是恰好一处 FINAL_ACCEPTANCE: PASS，别处不能出现 FAIL 或 NEEDS_INFO。

    C11-01: judge only the hygiene-cleaned body.  ``<think>`` and unexecuted
    tool markup are stripped by the same function used at pool-receipt
    persistence; a normal technical body (including a legitimate
    ``FINAL_ACCEPTANCE: FAIL`` or prose that mentions tools/FAIL) is untouched.
    """
    text = strip_reasoning_markup(text)
    from xiaoba_agentos.pool_dispatch import review_vote_problem
    verdicts = re.findall(r"^\s*FINAL_ACCEPTANCE: (PASS|FAIL)\s*$", text, re.MULTILINE)
    return (not review_vote_problem(text) and verdicts == ["PASS"] and not re.search(r"FINAL_ACCEPTANCE:\s*(?:FAIL|NEEDS_INFO)", text)
            and not contains_non_answer_markers(text))


def _acceptance_candidate_binding(
    payload: dict[str, Any], task: dict[str, Any], snapshot: dict[str, Any],
    provenance: dict[str, Any],
) -> tuple[bool, str]:
    """候选绑定与审计结算绑定；池节点路径和宿主补票路径用同一套判定。"""
    audit_only = snapshot.get("experience_policy", {}).get("kind") == "audit"
    if audit_only:
        result_sha = hashlib.sha256(str(task.get("result") or "").encode()).hexdigest()
        snapshot_sha = hashlib.sha256(_canonical(snapshot).encode()).hexdigest()
        settlement = payload.get("audit_settlement") or {}
        if (payload.get("memory_candidate") is not None
                or provenance.get("memory_disposition") != "audit_only"
                or provenance.get("result_sha256") != result_sha
                or settlement.get("result_sha256") != result_sha
                or snapshot.get("experience_policy", {}).get("version") != 1
                or task.get("execution_snapshot_hash") != snapshot_sha):
            raise RuntimeError("acceptance audit settlement is missing or not bound to the frozen task/result")
        return True, "audit_only"
    candidate = payload.get("memory_candidate")
    if not isinstance(candidate, dict) or candidate.get("status") != "pending_delivery_review":
        raise RuntimeError("acceptance task did not stage a delivery-review candidate")
    return False, str(candidate.get("status"))


def _validate_host_acceptance(
    payload: dict[str, Any], source_root: Path, task: dict[str, Any], snapshot: dict[str, Any],
    runs: list[dict[str, Any]], settlement: dict[str, Any], source_manifest_sha256: str,
    runtime_match: bool = False,
) -> dict[str, Any]:
    """1 个池节点 PASS ＋ 1 个宿主 PASS（用户 2026-11-02 裁决）。

    宿主那一票只从 `complete_host` 的结算记录取；池节点那一票按 run_id 取，测试运行不参与。
    """
    from xiaoba_agentos.pool_dispatch import LEGACY_AGENT_NAMES, gate_node, release_acceptance
    config = json.loads((source_root / "config" / "agentos.json").read_text(encoding="utf-8"))
    if int(config.get("worker", {}).get("minimum_successful_agents", 0)) < 2:
        raise RuntimeError("acceptance provenance does not match the release policy")
    provenance = settlement.get("provenance") if isinstance(settlement.get("provenance"), dict) else {}
    if not provenance:
        # 从库里读时 provenance 就在任务行上；只给结算记录时也能核对。
        try:
            parsed = json.loads(str(task.get("provenance_json") or "{}"))
        except json.JSONDecodeError:
            parsed = {}
        provenance = parsed if isinstance(parsed, dict) else {}
    frozen_prompt = hashlib.sha256(str(task.get("prompt") or task.get("id") or "").encode()).hexdigest()
    snap_manifest_valid = bool(re.fullmatch(r"[0-9a-f]{64}", str(snapshot.get("source_manifest_sha256") or "")))
    host_conclusion = host_vote_conclusion(
        settlement, task, snapshot, frozen_prompt,
        effective_manifest_sha256=source_manifest_sha256 if (runtime_match and snap_manifest_valid) else None,
    )
    pool_run_ids = [str(value) for value in
                    (settlement.get("pool_run_ids") or provenance.get("pool_run_ids") or [])]
    if not pool_run_ids:
        raise RuntimeError("宿主补票至少要有一份池节点结论，构包拒收")
    by_id = {str(item.get("id")): item for item in runs if isinstance(item, dict) and item.get("id")}
    votes: list[dict[str, Any]] = []
    for run_id in pool_run_ids:
        run = by_id.get(run_id)
        if run is None or run.get("status") != "completed" or not str(run.get("output") or "").strip():
            raise RuntimeError(f"池节点结论 {run_id} 不在这个任务的运行记录里，或没有完成")
        if str(run.get("agent_name")) in LEGACY_AGENT_NAMES:
            raise RuntimeError("验收不再接受固定后台名字或备用补位")
        from xiaoba_agentos.pool_dispatch import review_vote_problem
        problem = review_vote_problem(run.get("output"))
        # 和两个池节点的路径同一条规则：这一票必须恰好一处 FINAL_ACCEPTANCE: PASS。
        if not _passed_verdict(str(run.get("output") or "")):
            raise RuntimeError(
                f"池节点结论 {run_id}（{run.get('agent_name')}）不是 FINAL_ACCEPTANCE: PASS，"
                "宿主补票不能替它算通过，构包拒收" + ("：" + problem if problem else ""))
        votes.append(run)
    pool_nodes = ([gate_node(node) for node in payload.get("pool_nodes", []) if isinstance(node, dict)]
                  if isinstance(payload.get("pool_nodes"), list) else [])
    known = {str(node.get("node_id")) for node in pool_nodes}
    for run in votes:
        if str(run.get("agent_name")) not in known:
            raise RuntimeError("池节点不在 Agent 池记录里，不能计票")
    conclusions = pool_vote_conclusions(votes, frozen_prompt, source_manifest_sha256) + [host_conclusion]
    raw_execution = payload.get("execution") if isinstance(payload.get("execution"), dict) else {}
    authors = [str(value) for value in raw_execution.get("author_ids") or []]
    executors = [str(value) for value in raw_execution.get("executor_ids") or []]
    host_id = host_conclusion["host_id"]
    # 宿主“没干活”要对着任务记录核对过，不是一个自述字段。
    checked_idle = [] if host_id in authors or host_id in executors else [host_id]
    execution = {"author_ids": authors, "executor_ids": executors, "checked_idle_ids": checked_idle}
    gate_payload = {**payload, "frozen_prompt_sha256": frozen_prompt,
                    "source_manifest_sha256": source_manifest_sha256,
                    "conclusions": conclusions, "pool_nodes": pool_nodes, "execution": execution}
    accepted, reason = release_acceptance(gate_payload, pool_nodes)
    if not accepted:
        raise RuntimeError(reason or "acceptance evidence has insufficient independent successful Agents")
    audit_only, candidate_status = _acceptance_candidate_binding(payload, task, snapshot, provenance)
    return {
        "task_id": str(task.get("id")),
        "successful_agents": sorted({str(item.get("agent_name")) for item in votes}),
        "minimum_successful_agents": int(config.get("worker", {}).get("minimum_successful_agents", 0)),
        "candidate_status": "audit_only" if audit_only else candidate_status,
        "candidate_sha256": "" if audit_only else str((payload.get("memory_candidate") or {}).get("evidence_sha256") or ""),
        "source_manifest_sha256": source_manifest_sha256,
        "standby_substituted": False,
        "replaced": None,
        "reason": None,
        "conclusions": conclusions,
        "pool_nodes": pool_nodes,
        "execution": execution,
        "frozen_prompt_sha256": frozen_prompt,
        "host_vote": {"host_id": host_id, "model": host_conclusion["model"],
                      "receipt_sha256": host_conclusion["receipt_sha256"],
                      "pool_run_ids": [str(item.get("id")) for item in votes]},
    }


def _validate_acceptance_payload(payload: dict[str, Any], source_root: Path) -> dict[str, Any]:
    task = payload.get("task") if isinstance(payload, dict) else None
    runs = payload.get("runs") if isinstance(payload, dict) else None
    candidate = payload.get("memory_candidate") if isinstance(payload, dict) else None
    judge = payload.get("judge") if isinstance(payload, dict) else None
    if not isinstance(task, dict) or task.get("status") != "completed":
        raise RuntimeError("acceptance task is not completed")
    if task.get("execution_mode") != "production":
        raise RuntimeError("acceptance task did not use the production loop")
    try:
        provenance = json.loads(str(task.get("provenance_json") or "{}"))
    except json.JSONDecodeError as exc:
        raise RuntimeError("acceptance provenance is invalid") from exc
    try:
        snapshot = json.loads(str(task.get("execution_snapshot_json") or "{}"))
    except json.JSONDecodeError as exc:
        raise RuntimeError("acceptance execution snapshot is invalid") from exc
    from create_manifest import runtime_manifest_sha256_from_file
    source_manifest_sha256 = sha256(source_root / "SOURCE_MANIFEST.json")
    current_runtime_sha256 = runtime_manifest_sha256_from_file(source_root / "SOURCE_MANIFEST.json")
    snap_source_sha = snapshot.get("source_manifest_sha256")
    snap_runtime_sha = snapshot.get("runtime_manifest_sha256")
    runtime_match = (
        isinstance(snap_runtime_sha, str)
        and bool(re.fullmatch(r"[0-9a-f]{64}", snap_runtime_sha))
        and bool(current_runtime_sha256)
        and snap_runtime_sha == current_runtime_sha256
    )
    if snap_source_sha != source_manifest_sha256 and not runtime_match:
        raise RuntimeError("acceptance task is not bound to the current source manifest")
    # 发布验收要从来源工作任务读出作者和执行者，所以任务必须声明来源（或明确写明没有）。
    from xiaoba_agentos.pool_dispatch import declared_work_tasks
    declared_ids, explicit_none = declared_work_tasks(snapshot if isinstance(snapshot, dict) else {})
    if not declared_ids and not explicit_none:
        raise RuntimeError(
            "验收任务没有声明来源工作任务，构包不能核对作者和执行者；"
            "提交时用 --work-task 链上工作任务，或明确声明 --no-work-task")
    # 卡 59 复查：验收任务必须在快照里显式声明发布验收，题面标记不算。
    review_context = snapshot.get("review_context") if isinstance(snapshot.get("review_context"), dict) else {}
    if review_context.get("release_acceptance") is not True:
        raise RuntimeError(
            "验收任务没有显式声明发布验收（review_context.release_acceptance 不是 true）；"
            "请通过 scripts/submit_release_acceptance.py 声明轮次和延期台账并完成独立选席预检")
    if 'release_review' in snapshot:
        from xiaoba_agentos.review_binding import verify_snapshot, verify_votes, digest
        plan = snapshot['release_review']
        try:
            if plan['source'] != source_manifest_sha256 or digest(snapshot) != task.get('execution_snapshot_hash'):
                raise ValueError("审查快照或实际审查稿不一致")
            verify_snapshot(plan, snapshot, task['prompt'])
            completed = {item['agent_name'] for item in runs or [] if item['status'] == 'completed'}
            settlement = payload.get('host_settlement') or {}
            host_id = (settlement.get('receipt') or {}).get('reviewer_id')
            verify_votes(plan, completed, host_id, payload.get('pool_nodes', []))
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("发版审查身份或材料绑定不符") from exc
    if isinstance(payload.get("host_settlement"), dict):
        return _validate_host_acceptance(payload, source_root, task, snapshot, list(runs or []),
                                         payload["host_settlement"], source_manifest_sha256,
                                         runtime_match=runtime_match)
    result = str(task.get("result") or "")
    if not re.match(r"^本回答：小八 AgentOS (?:双|三|多) Agent 裁判(?:\n|$)", result):
        raise RuntimeError("acceptance result has no adjudicated provenance label")
    if contains_non_answer_markers(strip_reasoning_markup(result)):
        raise RuntimeError("acceptance result contains unexecuted tool-call markup")
    config = json.loads((source_root / "config" / "agentos.json").read_text(encoding="utf-8"))
    enabled_agents = {
        str(item.get("name"))
        for item in config.get("agents", [])
        if isinstance(item, dict) and item.get("enabled")
    }
    primary_agents = {
        str(item.get("name"))
        for item in config.get("agents", [])
        if isinstance(item, dict) and item.get("enabled") and item.get("standby") is not True
    }
    standby_agents = {
        str(item.get("name"))
        for item in config.get("agents", [])
        if isinstance(item, dict) and item.get("enabled") and item.get("standby") is True
    }
    minimum = int(config.get("worker", {}).get("minimum_successful_agents", 0))
    completed_agents = {
        str(item.get("agent_name"))
        for item in runs or []
        if isinstance(item, dict) and item.get("status") == "completed" and item.get("output")
    }
    if provenance.get("kind") != "agentos_multi_adjudicated" or minimum < 2:
        raise RuntimeError("acceptance provenance does not match the release policy")
    if isinstance(judge, dict):
        if int(judge.get("successful_agents", 0)) < minimum:
            raise RuntimeError("acceptance judge did not record the required success threshold")
        if str(judge.get("winner", "")) not in completed_agents:
            raise RuntimeError("acceptance judge winner is not a successful Agent")
    elif int(provenance.get("minimum_successful_agents", 0)) != minimum:
        raise RuntimeError("acceptance success threshold does not match the release policy")
    if len(completed_agents) < minimum:
        raise RuntimeError("acceptance evidence has insufficient independent successful Agents")

    completed_standby = completed_agents.intersection(standby_agents)
    completed_primary = completed_agents.intersection(primary_agents)

    if len(completed_standby) > 1:
        raise RuntimeError("acceptance evidence cannot contain multiple standby agents")
    if completed_standby and len(completed_primary) == 0:
        raise RuntimeError("acceptance evidence cannot consist of standby agents alone")

    sub_data = None
    if completed_standby and payload.get("from_acceptance_database") and not isinstance(payload.get("standby_event"), dict):
        # The acceptance database always holds the substitution event when a
        # standby ran (the orchestrator writes it before the standby is called);
        # the judge/task fallbacks below exist only for payload-level callers and
        # must not let the database path skip the replaced-side check (R4).
        raise RuntimeError("acceptance task with standby agent has no standby.substituted event in the database")
    if completed_standby:
        if isinstance(payload.get("standby_event"), dict):
            sub_data = payload["standby_event"]
        elif isinstance(payload.get("events"), list):
            for ev in payload["events"]:
                if isinstance(ev, dict) and ev.get("event_type") == "standby.substituted":
                    p = ev.get("payload_json")
                    sub_data = p if isinstance(p, dict) else json.loads(str(p or "{}"))
                    break
        if not sub_data and isinstance(judge, dict) and judge.get("standby_substitution"):
            sub_data = judge["standby_substitution"]
        if not sub_data and isinstance(task, dict) and task.get("standby_substitution"):
            sub_data = task["standby_substitution"]

        if not isinstance(sub_data, dict):
            raise RuntimeError("acceptance task with standby agent is missing standby substitution evidence")

        replaced = str(sub_data.get("replaced") or "")
        standby_name = str(sub_data.get("standby") or "")
        reason = str(sub_data.get("reason") or "")
        failure_class = str(sub_data.get("failure_class") or "")

        if not replaced or replaced not in primary_agents:
            raise RuntimeError(f"standby substitution replaced non-primary agent: {replaced}")
        if standby_name not in completed_standby:
            raise RuntimeError(f"standby substitution agent mismatch: {standby_name}")
        if reason not in {"health_probe_failed", "external_failure"}:
            raise RuntimeError(f"invalid standby substitution reason: {reason}")
        if reason == "external_failure" and failure_class not in EXTERNAL_FAILURES:
            raise RuntimeError(f"standby substitution must follow an external failure, not: {failure_class or 'unknown'}")
        if reason == 'health_probe_failed':
            health_source = sub_data.get('health_evidence')
            if (not coverable_health(health_source)
                    or str(health_source.get('failure_class') or '') != failure_class):
                raise RuntimeError('standby substitution has unverified health source; task degradation is not a failed probe')
        if replaced in completed_agents:
            raise RuntimeError(f"replaced agent {replaced} cannot also be a successful agent")
        # User 2026-10-21: the gate must confirm the replaced side really failed,
        # from records other than the substitution event itself.
        if payload.get("from_acceptance_database"):
            recorded = payload.get("replaced_health")
            if reason == "health_probe_failed":
                if (not isinstance(recorded, dict) or recorded.get("status") not in ("degraded", "external_blocked")
                        or str(recorded.get("failure_class") or "") != failure_class):
                    raise RuntimeError(f"replaced agent {replaced} has no recorded failed health before the substitution")
            if reason == "external_failure":
                # The failed run must carry the same external class the
                # substitution claims; any failed run is not enough (round 32).
                failed_runs = [item for item in runs or [] if isinstance(item, dict)
                               and item.get("agent_name") == replaced and item.get("status") != "completed"]
                if not failed_runs:
                    raise RuntimeError(f"replaced agent {replaced} has no failed run in this task")
                if not any(str(item.get("failure_class") or "") == failure_class for item in failed_runs):
                    raise RuntimeError(
                        f"replaced agent {replaced} has no failed run of class {failure_class} in this task")

    for item in runs or []:
        if not isinstance(item, dict) or item.get("status") != "completed":
            continue
        output = str(item.get("output") or "")
        cleaned_output = strip_reasoning_markup(output)
        from xiaoba_agentos.pool_dispatch import review_vote_problem
        problem = review_vote_problem(cleaned_output)
        verdicts = re.findall(r"^\s*FINAL_ACCEPTANCE: (PASS|FAIL)\s*$", cleaned_output, re.MULTILINE)
        if verdicts != ["PASS"] or re.search(r"FINAL_ACCEPTANCE:\s*FAIL", cleaned_output):
            raise RuntimeError("every successful acceptance Agent must explicitly return one FINAL_ACCEPTANCE: PASS")
        if contains_non_answer_markers(cleaned_output):
            raise RuntimeError("acceptance Agent output contains unexecuted tool-call markup")
        if problem:
            raise RuntimeError("池节点这一票不能当审查回执：" + problem)
    audit_only, candidate_status = _acceptance_candidate_binding(payload, task, snapshot, provenance)
    from xiaoba_agentos.pool_dispatch import LEGACY_AGENT_NAMES, gate_node, release_acceptance
    if completed_agents & LEGACY_AGENT_NAMES:
        raise RuntimeError("验收不再接受固定后台名字或备用补位")
    pool_nodes = [gate_node(n) for n in payload.get("pool_nodes", []) if isinstance(n, dict)] if isinstance(payload.get("pool_nodes"), list) else []
    pool_ids = {
        str(item.get("node_id"))
        for item in pool_nodes
        if isinstance(item, dict) and item.get("node_id")
    }
    allowed_agents = enabled_agents | pool_ids
    if len(completed_agents) < minimum or not completed_agents.issubset(allowed_agents):
        raise RuntimeError("acceptance evidence has insufficient independent successful Agents")
    frozen_prompt = hashlib.sha256(str(task.get("prompt") or task.get("id") or "").encode()).hexdigest()
    conclusions = payload.get("conclusions") if isinstance(payload.get("conclusions"), list) else [
        {
            "source": "pool",
            "node_id": str(item.get("agent_name")),
            "passed": True,
            "prompt_sha256": frozen_prompt,
            "manifest_sha256": source_manifest_sha256,
        }
        for item in runs or []
        if isinstance(item, dict) and item.get("status") == "completed" and item.get("output")
    ]
    # Reviewers of this acceptance task are not authors/executors of the work
    # being released. Missing execution is an empty record, not "everyone who ran".
    execution = payload.get("execution") if isinstance(payload.get("execution"), dict) else {
        "author_ids": [],
        "executor_ids": [],
        "checked_idle_ids": [],
    }
    gate_payload = {
        **payload,
        "frozen_prompt_sha256": frozen_prompt,
        "source_manifest_sha256": source_manifest_sha256,
        "conclusions": conclusions,
        "pool_nodes": pool_nodes,
        "execution": execution,
    }
    accepted, reason = release_acceptance(gate_payload, pool_nodes)
    if not accepted:
        raise RuntimeError(reason or "acceptance evidence has insufficient independent successful Agents")
    return {
        "task_id": str(task.get("id")),
        "successful_agents": sorted(completed_agents),
        "minimum_successful_agents": minimum,
        "candidate_status": "audit_only" if audit_only else str(candidate.get("status")),
        "candidate_sha256": "" if audit_only else str(candidate.get("evidence_sha256") or ""),
        "source_manifest_sha256": source_manifest_sha256,
        "standby_substituted": bool(completed_standby),
        "replaced": str(sub_data.get("replaced")) if completed_standby else None,
        "reason": str(sub_data.get("reason")) if completed_standby else None,
        "conclusions": conclusions,
        "pool_nodes": pool_nodes,
        "execution": execution,
        "frozen_prompt_sha256": frozen_prompt,
    }


def validate_acceptance_evidence(path: Path, source_root: Path) -> dict[str, Any]:
    """Validate exported `show` output; retained for offline verification tests."""
    evidence_path = path.resolve()
    if evidence_path.is_symlink() or not evidence_path.is_file():
        raise RuntimeError("acceptance evidence file is unavailable")
    try:
        payload = json.loads(evidence_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"acceptance evidence is invalid: {exc}") from exc
    result = _validate_acceptance_payload(payload, source_root)
    result["evidence_file_sha256"] = sha256(evidence_path)
    return result


def validate_acceptance_database(
    database_path: Path, task_id: str, source_root: Path
) -> dict[str, Any]:
    """Read the immutable task facts directly from the acceptance SQLite database."""
    database = database_path.resolve()
    if database.is_symlink() or not database.is_file():
        raise RuntimeError("acceptance database is unavailable")
    try:
        connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=2)
        connection.row_factory = sqlite3.Row
        source_rows = []
        try:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(tasks)")}
            snapshot_hash_column = ",execution_snapshot_hash " if "execution_snapshot_hash" in columns else ",NULL AS execution_snapshot_hash "
            prompt_column = ",prompt " if "prompt" in columns else ",NULL AS prompt "
            task_row = connection.execute(
                "SELECT id,status,execution_mode,result,provenance_json,execution_snapshot_json" + snapshot_hash_column + prompt_column +
                "FROM tasks WHERE id=?",
                (task_id,),
            ).fetchone()
            run_columns = {row[1] for row in connection.execute("PRAGMA table_info(agent_runs)")}
            run_id_column = "id" if "id" in run_columns else "NULL AS id"
            run_rows = connection.execute(
                "SELECT " + run_id_column + ",agent_name,status,output,failure_class FROM agent_runs WHERE task_id=? ORDER BY created_at",
                (task_id,),
            ).fetchall()
            candidate_row = connection.execute(
                "SELECT task_id,status,evidence_sha256 FROM memory_candidates WHERE task_id=?",
                (task_id,),
            ).fetchone()
            judge_row = connection.execute(
                "SELECT payload_json FROM events WHERE task_id=? AND event_type='judge.decided' ORDER BY sequence DESC LIMIT 1",
                (task_id,),
            ).fetchone()
            audit_row = connection.execute("SELECT payload_json FROM events WHERE task_id=? AND event_type='audit.settled' ORDER BY sequence DESC LIMIT 1", (task_id,)).fetchone()
            host_row = connection.execute("SELECT payload_json FROM events WHERE task_id=? AND event_type='host.receipt_accepted' ORDER BY sequence DESC LIMIT 1", (task_id,)).fetchone()
            sub_row = connection.execute("SELECT sequence,payload_json FROM events WHERE task_id=? AND event_type='standby.substituted' ORDER BY sequence DESC LIMIT 1", (task_id,)).fetchone()
            # The replaced side's own health history, read independently of the
            # substitution event: the last health record written before it.
            replaced_health = None
            if sub_row:
                try:
                    replaced_name = str(json.loads(str(sub_row["payload_json"])).get("replaced") or "")
                except (TypeError, ValueError, AttributeError):
                    replaced_name = ""
                if replaced_name:
                    replaced_health = connection.execute(
                        "SELECT payload_json FROM events WHERE event_type='health.agent_probe' AND sequence<? "
                        "AND json_extract(payload_json,'$.agent')=? ORDER BY sequence DESC LIMIT 1",
                        (sub_row["sequence"], replaced_name),
                    ).fetchone()
            # 节点资格看 Agent 池的测试记录，干过活的节点由任务记录排除。
            from xiaoba_agentos.task_participants import execution_context
            execution = {"author_ids": [], "executor_ids": [], "checked_idle_ids": []}
            if task_row:
                context = execution_context(None, dict(task_row), connection)
                execution = {"author_ids": context["author_ids"],
                             "executor_ids": sorted(set(context["executor_ids"]) | set(context["collaborator_ids"])),
                             "checked_idle_ids": []}
            source_rows = []
            found_sources = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ri_sources'"
            ).fetchone()
            if found_sources:
                source_rows = connection.execute("SELECT data FROM ri_sources ORDER BY rowid").fetchall()
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise RuntimeError(f"cannot read acceptance database: {exc}") from exc
    # 宿主补票（用户 2026-11-02 裁决）：结算记录存在就按宿主票取证，
    # 记录本身要能核对回执哈希、结论与池节点 run_id，不能只凭“有这条事件”放行。
    host_event = None
    if host_row:
        try:
            host_event = json.loads(str(host_row["payload_json"]))
        except (TypeError, ValueError) as exc:
            raise RuntimeError("宿主结算记录无效") from exc
        if not isinstance(host_event, dict) or not isinstance(host_event.get("receipt"), dict):
            raise RuntimeError("宿主结算记录里没有回执正文")
    if not host_row and not judge_row:
        raise RuntimeError("acceptance database has no judge decision")
    judge = None
    if judge_row:
        try:
            judge = json.loads(str(judge_row["payload_json"]))
        except (TypeError, ValueError) as exc:
            raise RuntimeError("acceptance judge decision is invalid") from exc
        if not isinstance(judge, dict):
            raise RuntimeError("acceptance judge decision must be an object")
    task_provenance = {}
    if task_row:
        try:
            task_provenance = json.loads(str(task_row["provenance_json"] or "{}"))
        except (TypeError, ValueError):
            task_provenance = {}
    from xiaoba_agentos.pool_dispatch import _loads_source, node_view, gate_node
    pool_nodes = []
    for row in source_rows:
        try:
            pool_nodes.append(gate_node(node_view(_loads_source(row))))
        except (TypeError, ValueError, KeyError):
            continue
    payload = {
        "from_acceptance_database": True,
        "replaced_health": None,
        "task": dict(task_row) if task_row else None,
        "runs": [dict(row) for row in run_rows],
        "memory_candidate": dict(candidate_row) if candidate_row else None,
        "judge": judge,
        "audit_settlement": json.loads(audit_row["payload_json"]) if audit_row else None,
        "pool_nodes": pool_nodes,
        "execution": execution,
    }
    if host_event is not None:
        # 宿主那一票的证据只从结算记录取：回执正文、哈希、结论、池节点 run_id。
        payload["host_settlement"] = {
            "receipt_sha256": str(host_event.get("receipt_sha256") or ""),
            "receipt": host_event["receipt"],
            "pool_run_ids": [str(value) for value in host_event.get("pool_run_ids") or []],
            "provenance": task_provenance,
            "user_chose_host": bool(host_event.get("user_chose_host")),
        }
    if sub_row:
        try:
            payload["standby_event"] = json.loads(str(sub_row["payload_json"]))
        except (TypeError, ValueError):
            payload["standby_event"] = None
        try:
            payload["replaced_health"] = json.loads(str(replaced_health["payload_json"])) if replaced_health else None
        except (TypeError, ValueError):
            payload["replaced_health"] = None
    result = _validate_acceptance_payload(payload, source_root)
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    result["database_record_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return result


def release_tier_record(previous_release: Optional[Path], source_root: Path) -> Optional[dict[str, Any]]:
    """Tier of this build, computed by the previous verified release's own tool; None when no baseline is given."""
    if previous_release is None:
        return None
    previous = previous_release.resolve()
    try:
        declared = json.loads((previous / "RELEASE.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"previous release declaration is unavailable: {exc}") from exc
    if not isinstance(declared, dict) or declared.get("status") != "verified_immutable_release":
        raise RuntimeError("previous release is not a verified immutable release")
    if declared.get("agentos_source_manifest_sha256") != sha256(previous / "agentos" / "SOURCE_MANIFEST.json"):
        raise RuntimeError("previous release source binding mismatch")
    # 档位必须对“将要进包的那棵树”算：源码根目录里可以有不进包的东西（接口夹具等），
    # 切换预检是拿包里的 agentos 重算的，两边对象不同就会对不上。
    with tempfile.TemporaryDirectory(prefix="xiaoba-tier-") as temporary:
        staged = Path(temporary) / "agentos"
        staged.mkdir()
        for name in present_source_directories(source_root):
            copy_tree(source_root / name, staged / name)
        copy_review(source_root, staged)
        for name in SOURCE_ROOT_FILES:
            shutil.copy2(source_root / name, staged / name)
        try:
            record = compute_tier(previous / "agentos", staged)
        except TierError as exc:
            raise RuntimeError(f"release tier cannot be computed: {exc}") from exc
    record["baseline_version"] = str(declared.get("version"))
    return record


def run_full_tests(source_root: Path, *, parallel_suites: bool = False) -> int:
    """Patch tier has no reviewers: the build itself runs the whole suite on the manifest-verified source."""
    run_verify([CORE_PYTHON, "-B", "scripts/create_manifest.py", "--verify"], source_root)
    repo_root = source_root.parents[1] if len(source_root.parents) >= 2 else None
    if (
        parallel_suites
        and repo_root is not None
        and (repo_root / "development/review-ingress/tests").is_dir()
        and (repo_root / "development/architecture-center/tests").is_dir()
        and (repo_root / "monitor/tests").is_dir()
    ):
        from run_parallel_suites import run_suites_parallel
        report = run_suites_parallel(repo_root, python_exe=CORE_PYTHON)
        if not report.get("ok"):
            raise RuntimeError(
                f"parallel 4-suite run failed: failures={report.get('failures')} errors={report.get('errors')}"
            )
        return int(report["tests_run"])
    env = dict(os.environ, PYTHONPATH="src:tests", PYTHONDONTWRITEBYTECODE="1")
    completed = subprocess.run(
        [CORE_PYTHON, "-m", "unittest", "discover", "-s", "tests", "-t", "tests", "-p", "test_*.py"],
        cwd=source_root, env=env, text=True, capture_output=True, check=False,
    )
    lines = completed.stderr.strip().splitlines()
    ran = re.search(r"^Ran (\d+) tests? in ", completed.stderr, re.MULTILINE)
    if completed.returncode != 0 or not ran or not lines or lines[-1] != "OK":
        raise RuntimeError("patch-tier build requires the full test suite to pass: " + (lines[-1] if lines else "no output"))
    return int(ran.group(1))


_FOUR_SUITE_COUNTERS = ("tests", "discovered", "executed", "skipped", "errors", "failures")


def _verified_test_manifest(source_root: Path) -> str:
    manifest_path = source_root / "SOURCE_MANIFEST.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise RuntimeError("four-suite gate requires a regular SOURCE_MANIFEST.json")
    recorded = manifest_path.read_bytes()
    actual = {"algorithm": "sha256", "files": collect_entries(source_root)}
    if json.loads(recorded) != actual or manifest_path.read_bytes() != recorded:
        raise RuntimeError("four-suite gate source does not match SOURCE_MANIFEST.json")
    return hashlib.sha256(recorded).hexdigest()


def _four_suite_repository(source_root: Path) -> Path:
    """Match the runner's actual inputs to the files projected into the release."""
    if source_root.name != "integrated-candidate" or source_root.parent.name != "development":
        raise RuntimeError("four-suite gate requires the canonical development/integrated-candidate tree")
    repo_root = source_root.parents[1]
    expected = {
        "src/xiaoba_review": repo_root / "development/review-ingress/xiaoba_review",
        "tests/_external_suites/review_ingress": repo_root / "development/review-ingress/tests",
        "src/xiaoba_architecture_center": repo_root / "development/architecture-center",
        "src/xiaoba_monitor_shared": repo_root / "monitor",
    }
    projected = {target: path for path, target in projected_sources(source_root)}
    if any(projected.get(target) != path for target, path in expected.items()):
        raise RuntimeError("four-suite gate cannot bind canonical paths to all four suite projections")
    return repo_root


def _checked_four_suite_rows(report: dict[str, Any], repository: Path, log_dir: Path,
                             expected_suites: tuple[str, ...], interpreter: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(report, dict) or report.get("source_tree") != str(repository):
        raise RuntimeError("four-suite result belongs to a different source tree")
    rows = report.get("suites")
    if (not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows)
            or tuple(row.get("suite") for row in rows) != expected_suites):
        raise RuntimeError("four-suite result does not contain exactly the required suites")
    evidence = []
    for row in rows:
        name = row["suite"]
        metrics = row.get("metrics")
        if (type(row.get("exit_code")) is not int or row["exit_code"] != 0
                or row.get("timed_out") is not False or not isinstance(metrics, dict)
                or metrics.get("ok") is not True or metrics.get("suite") != name):
            reason = metrics.get("reason") if isinstance(metrics, dict) else None
            raise RuntimeError(f"four-suite gate failed: {name} ({reason or 'invalid result'})")
        if any(type(metrics.get(key)) is not int or metrics[key] < 0 for key in _FOUR_SUITE_COUNTERS):
            raise RuntimeError(f"four-suite gate rejects invalid counts: {name}")
        if (metrics["tests"] != metrics["discovered"] or metrics["executed"] < 1
                or metrics["tests"] != metrics["executed"] + metrics["skipped"]
                or metrics["errors"] or metrics["failures"]):
            raise RuntimeError(f"four-suite gate rejects incomplete or failed execution: {name}")
        if metrics.get("interpreter") != interpreter:
            raise RuntimeError(f"four-suite gate interpreter mismatch: {name}")
        log = log_dir / f"{name}-baseline.log"
        if (row.get("log_path") != str(log) or log.is_symlink() or not log.is_file()
                or log.stat().st_size == 0 or sha256(log) != row.get("log_sha256")):
            raise RuntimeError(f"four-suite gate output log hash mismatch: {name}")
        evidence.append({"suite": name, **{key: metrics[key] for key in _FOUR_SUITE_COUNTERS},
                         "log_sha256": row["log_sha256"]})
    counters = ("tests_run", *_FOUR_SUITE_COUNTERS[1:])
    if (report.get("ok") is not True or report.get("timed_out") != []
            or any(type(report.get(aggregate)) is not int
                   or report[aggregate] != sum(row[key] for row in evidence)
                   for aggregate, key in zip(counters, _FOUR_SUITE_COUNTERS))):
        raise RuntimeError("four-suite aggregate does not match verified per-suite results")
    return evidence


def run_bound_release_tests(source_root: Path, *, declared_count: int, result: str) -> dict[str, Any]:
    """Verified non-patch builds run a fresh, manifest-bound four-suite regression.

    A caller's test count is a cross-check, not the evidence. Logs are written
    only in this invocation's temporary directory; the package keeps just the
    verified per-suite counts and log hashes. Accepted optional skips are
    visible separately and never count as executed tests.
    """
    from run_parallel_suites import SUITES, run_suites_parallel

    if result != "passed" or type(declared_count) is not int or declared_count < 1:
        raise RuntimeError("verified non-patch build requires declared passing tests with a positive count")
    source_root = source_root.resolve()
    repository = _four_suite_repository(source_root)
    require_core_python(source_root)
    python_path = Path(CORE_PYTHON).resolve(strict=True)
    if python_path != Path(sys.executable).resolve(strict=True):
        raise RuntimeError("four-suite gate must run with the builder's pinned interpreter")
    identity = {"path": str(python_path), "version": list(sys.version_info[:3])}
    python_sha = sha256(python_path)
    source_sha = _verified_test_manifest(source_root)
    with tempfile.TemporaryDirectory(prefix="xb-release-suites-") as temporary:
        log_dir = Path(temporary)
        report = run_suites_parallel(repository, SUITES, python_exe=str(python_path), log_dir=log_dir)
        suites = _checked_four_suite_rows(report, repository, log_dir, SUITES, identity)
    if _verified_test_manifest(source_root) != source_sha or _four_suite_repository(source_root) != repository:
        raise RuntimeError("four-suite gate source changed during testing")
    if sha256(python_path) != python_sha:
        raise RuntimeError("four-suite gate interpreter changed during testing")
    count = sum(row["tests"] for row in suites)
    if count != declared_count:
        raise RuntimeError(f"verified non-patch build: declared test count {declared_count} "
                           f"differs from the actual full run ({count})")
    return {"schema_version": 1, "source_manifest_sha256": source_sha,
            "interpreter": {**identity, "sha256": python_sha},
            "suites": suites, "count": count, "executed": sum(row["executed"] for row in suites)}


def _release_provider_names(acceptance_evidence: Optional[dict[str, Any]]) -> list[str]:
    """W2-I2: derive actual pool/host reviewer identities from acceptance evidence instead of legacy hardcoded names."""
    if isinstance(acceptance_evidence, dict):
        pool_labels: dict[str, str] = {}
        for node in acceptance_evidence.get("pool_nodes") or []:
            if not isinstance(node, dict):
                continue
            nid = str(node.get("node_id") or "").strip()
            indep = node.get("independence")
            if nid and isinstance(indep, list) and indep:
                pool_labels[nid] = " / ".join(str(x).strip() for x in indep if str(x).strip())
        names: list[str] = []
        for item in acceptance_evidence.get("conclusions") or []:
            if not isinstance(item, dict):
                continue
            nid = str(item.get("node_id") or "").strip()
            label = (
                str(item.get("model") or "").strip()
                or pool_labels.get(nid, "")
                or nid
                or str(item.get("host_id") or "").strip()
            )
            if label and label not in names:
                names.append(label)
        if names:
            return names
    return ["AgentPool"]


def stamp_release_docs(
    source_root: Path,
    *,
    version: str,
    verified_date: str,
    review_nodes: Iterable[str] = (),
) -> list[str]:
    """W2-I2: update release status & pool node names in RELEASE_V*.md / README.md before manifest freeze."""
    ver_tag = version if version.startswith("v") else f"v{version}"
    nodes_text = " + ".join(n for n in review_nodes if n) or "Agent 池独立审查节点"
    touched: list[str] = []
    replacements = (
        ("候选未发布", f"已正式发布（{verified_date}）"),
        ("尚未正式发布", f"已正式发布（{verified_date}）"),
        ("AGY+DSH双后台", f"插件化 Agent 池（{nodes_text}）"),
    )
    candidates = [
        source_root / "README.md",
        source_root / "docs" / f"RELEASE_{ver_tag.upper()}.md",
    ]
    for path in candidates:
        if not path.is_file() or path.is_symlink():
            continue
        original = path.read_text(encoding="utf-8")
        updated = original
        for old, new in replacements:
            updated = updated.replace(old, new)
        if updated != original:
            path.write_text(updated, encoding="utf-8")
            touched.append(str(path.relative_to(source_root)))
    return touched


def _assemble_package(
    args: argparse.Namespace,
    source_root: Path,
    staging: Path,
    tier_record: Optional[dict[str, Any]],
    patch_tier: bool,
    acceptance_evidence: Optional[dict[str, Any]],
    test_receipt: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """把整包写进 staging，返回将要落盘的 RELEASE.json 内容。不碰目标位置。"""
    agentos_target = staging / "agentos"
    agentos_target.mkdir()
    for name in present_source_directories(source_root):
        copy_tree(source_root / name, agentos_target / name)
    for name in SOURCE_ROOT_FILES:
        source = source_root / name
        if source.is_symlink() or not source.is_file():
            raise RuntimeError(f"release source file unavailable: {source}")
        shutil.copy2(source, agentos_target / name)

    copy_review(source_root, agentos_target)
    declared_version = software_version(agentos_target)
    if args.version != declared_version and not args.version.startswith(declared_version + "-"):
        raise RuntimeError(
            f"release version {args.version} does not match the declared software version "
            f"{declared_version} in {agentos_target / 'pyproject.toml'}"
        )
    if args.acceptance_complete and args.version != declared_version:
        raise RuntimeError(
            "only a build whose version equals the declared software version "
            f"{declared_version} may be marked verified_immutable_release, got {args.version}"
        )

    interface_card = args.interface
    if interface_card.is_symlink():
        raise RuntimeError(f"release interface card unavailable: {interface_card} is a symlink")
    if not interface_card.is_file():
        raise RuntimeError(
            f"release interface card unavailable: expected a regular file at {interface_card}; "
            "pass --interface to point at the real interface card"
        )
    interface_target = staging / "interface"
    (interface_target / "scripts").mkdir(parents=True)
    frozen_interface = agentos_target / "src" / "xiaoba_interface_card" / "SKILL.md"
    if args.acceptance_complete and frozen_interface.is_file():
        if sha256(interface_card.resolve()) != sha256(frozen_interface):
            raise RuntimeError("release interface card differs from the frozen interface card in SOURCE_MANIFEST.json")
    shutil.copy2(interface_card.resolve(), interface_target / "SKILL.md")
    shutil.copy2(interface_card.resolve(), staging / "SKILL.md")
    stable_scripts = args.stable_scripts.resolve()
    for name in ("xiaoba", "verify-release"):
        source = stable_scripts / name
        if source.is_symlink() or not source.is_file():
            raise RuntimeError(f"stable interface script unavailable: {source}")
        if args.acceptance_complete:
            frozen_script = agentos_target / ".agents" / "skills" / "xiaoba-agentos" / "scripts" / name
            if frozen_script.is_symlink() or not frozen_script.is_file():
                raise RuntimeError(f"frozen reference script unavailable: {frozen_script}")
            if _normalized_entrypoint_script(source) != _normalized_entrypoint_script(frozen_script):
                raise RuntimeError(
                    f"stable interface script {name} differs from the frozen script in SOURCE_MANIFEST.json"
                )
        destination = interface_target / "scripts" / name
        shutil.copy2(source, destination)
        os.chmod(destination, 0o755)

    brain_target = staging / "second-brain"
    copy_tree(args.second_brain.resolve(), brain_target)

    run_verify([CORE_PYTHON, "-B", "scripts/create_manifest.py", "--verify"], agentos_target)
    run_verify(
        [
            CORE_PYTHON,
            "scripts/build_second_brain.py",
            "--agentos-root",
            str(agentos_target),
            "--published-agentos-root",
            str(args.published_agentos_root.resolve()),
            "--target",
            str(brain_target),
            "--verify",
        ],
        agentos_target,
    )

    # 结构版本要在清单校验通过之后，从真正进包的那棵树读；两边不一致说明进包的和源不是一棵树。
    schema_version = packaged_database_schema_version(agentos_target)
    source_schema_version = packaged_database_schema_version(source_root)
    if source_schema_version != schema_version:
        raise RuntimeError(
            f"packaged database schema version {schema_version} differs from the source "
            f"declaration {source_schema_version}"
        )

    interface_manifest = staging / "INTERFACE_MANIFEST.sha256"
    interface_manifest.write_text(manifest(interface_target), encoding="utf-8")
    brain_manifest = staging / "SECOND_BRAIN_MANIFEST.sha256"
    brain_manifest.write_text(manifest(brain_target), encoding="utf-8")

    source_manifest = json.loads(
        (agentos_target / "SOURCE_MANIFEST.json").read_text(encoding="utf-8")
    )
    release = {
        "product": "小八 AgentOS",
        "version": args.version,
        "status": "verified_immutable_release" if args.acceptance_complete else "release_candidate",
        "verified_date": args.verified_date,
        "release_origin": f"{declared_version}_agent_pool_current_only",
        "agentos_source_manifest_sha256": sha256(agentos_target / "SOURCE_MANIFEST.json"),
        "second_brain_manifest_sha256": sha256(brain_manifest),
        "interface_manifest_sha256": sha256(interface_manifest),
        "code_fingerprint": code_fingerprint(agentos_target),
        "database_schema_version": schema_version,
        "source_files": len(source_manifest["files"]),
        "second_brain_markdown_files": sum(1 for path in files(brain_target) if path.suffix == ".md"),
        "contents": {
            "agentos": "Complete AgentOS source for this release",
            "second_brain": f"Single-root {declared_version} current Agent-Pool Obsidian memory tree",
            "interface": "Current xiaoba-agentos entrypoint and release verifier",
            "runtime_data_included": False,
            "credentials_included": False,
            "generated_knowlp_index_included": False,
            "historical_memory_included": False,
            "media_assets_included": False,
        },
        "tests": {
            "count": args.test_count,
            "result": args.test_result,
        },
        "acceptance": {
            "provider_priority": _release_provider_names(acceptance_evidence),
            "skill_registry": "content_not_in_package",
            "knowledge_catalog": "content_not_in_package",
            "second_brain_tree": "passed",
            "knowlp_tree": "passed" if args.acceptance_complete else "not_run",
            "candidate_release_binding": "passed" if args.acceptance_complete else "pending",
            "end_to_end_multi_agent": (
                "not_required_patch_tier" if patch_tier else "passed"
            ) if args.acceptance_complete else "pending",
            "live_session_probe": (
                "not_required_patch_tier" if patch_tier else "passed_from_acceptance_database"
            ) if args.acceptance_complete else "pending",
            "frozen_task_recovery": f"covered_by_offline_{args.test_count}_suite_only" if args.acceptance_complete else "pending",
            "end_to_end_evidence": acceptance_evidence,
        },
        "final_publish_requires_human": True,
        "known_external_issues": list(args.known_external_issue),
    }
    if test_receipt is not None:
        if test_receipt["source_manifest_sha256"] != release["agentos_source_manifest_sha256"]:
            raise RuntimeError("four-suite receipt does not match the assembled release source")
        release["tests"]["four_suite_receipt"] = test_receipt
    if tier_record is not None:
        release["release_tier"] = tier_record
    (staging / "RELEASE.json").write_text(
        json.dumps(release, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (staging / "FILES.sha256").write_text(manifest(staging), encoding="utf-8")
    return release


def build(args: argparse.Namespace) -> dict:
    source_root = args.agentos_root.resolve()
    # W2-J1: deterministic syntax & bytecode preflight gate before packaging
    from release_preflight import check_syntax_and_bytecode, _new_report
    syntax_report = _new_report()
    check_syntax_and_bytecode(syntax_report, source_root)
    if not syntax_report["ok"]:
        raise RuntimeError(
            "release preflight failed: " + "; ".join(i["message"] for i in syntax_report["issues"])
        )
    acceptance_evidence = None
    test_receipt = None
    tier_record = release_tier_record(getattr(args, "previous_release", None), source_root)
    patch_tier = tier_record is not None and tier_record["tier"] == "patch"
    if args.acceptance_complete and patch_tier:
        parallel = bool(getattr(args, "parallel_suites", False))
        if any(f.startswith(("src/xiaoba_monitor_shared/", "src/xiaoba_agentos/review_ui_assets/",
                             "src/xiaoba_review/"))
               for f in tier_record.get("changed_paths", {}).get("patch", ())):
            # A visual patch cannot silently use the core-only fallback.
            repo = source_root.parents[1]
            if not all((repo / rel).is_dir() for rel in (
                    "development/review-ingress/tests", "development/architecture-center/tests", "monitor/tests")):
                raise RuntimeError("visual patch requires all four source suites")
            run_verify([CORE_PYTHON, "-B", "scripts/render_visual.py", "--check"], source_root)
            run_verify(["node", "-e",
                        "const m=require('./monitor/tools/inline-glass.cjs');"
                        "const h=require('node:fs').readFileSync('monitor/xiaoba-monitor.html','utf8');"
                        "if(m.inline(h)!==h)throw Error('glass sources diverged')"], repo)
            tests = sorted(str(p) for p in (repo / "monitor/tests").glob("test_*.cjs"))
            if not tests:
                raise RuntimeError("visual patch requires monitor frontend tests")
            run_verify(["node", "--test", *tests], repo)
            parallel = True
        old_base = os.environ.get("XIAOBA_TEST_PREDECESSOR")
        try:
            os.environ["XIAOBA_TEST_PREDECESSOR"] = str(Path(args.previous_release).resolve() / "agentos")
            if args.test_result != "passed" or run_full_tests(source_root, parallel_suites=parallel) != args.test_count:
                raise RuntimeError("patch-tier build: declared test count/result differs from the actual full run")
        finally:
            if old_base is None:
                os.environ.pop("XIAOBA_TEST_PREDECESSOR", None)
            else:
                os.environ["XIAOBA_TEST_PREDECESSOR"] = old_base
    elif args.acceptance_complete:
        if args.acceptance_database is None or not args.acceptance_task_id:
            raise RuntimeError(
                "--acceptance-complete requires --acceptance-database and --acceptance-task-id"
            )
        acceptance_evidence = validate_acceptance_database(
            args.acceptance_database, args.acceptance_task_id, source_root
        )
        if tier_record is None:
            raise RuntimeError("--acceptance-complete requires --previous-release")
        test_receipt = run_bound_release_tests(source_root, declared_count=args.test_count, result=args.test_result)
        review_source_sha = acceptance_evidence.get("source_manifest_sha256")
        if review_source_sha != test_receipt["source_manifest_sha256"]:
            raise RuntimeError("independent acceptance and four-suite results are bound to different source")
    target = args.target.resolve()
    if target.exists() and any(target.iterdir()):
        raise RuntimeError(f"target must be absent or empty: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)

    # 中断不留半包：整包先写同级临时目录，全部校验通过后才一次改名到目标位置。
    staging = Path(tempfile.mkdtemp(prefix=f".{target.name}.staging-", dir=target.parent))
    published = False
    try:
        release = _assemble_package(
            args, source_root, staging, tier_record, patch_tier, acceptance_evidence, test_receipt
        )
        os.chmod(staging, 0o755)
        os.replace(staging, target)
        published = True
    finally:
        if not published:
            shutil.rmtree(staging, ignore_errors=True)
    return {
        "ok": True,
        "target": str(target),
        "version": args.version,
        "source_files": release["source_files"],
        "release_files": sum(1 for _path in files(target)),
    }


def build_parser() -> argparse.ArgumentParser:
    """构包参数。技能与价值文件是内容，不进包，构包不再核验它们。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--agentos-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument(
        "--interface",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "interface" / "SKILL.md",
        help="Interface card packed as SKILL.md; defaults to the interface directory beside the source tree.",
    )
    parser.add_argument(
        "--stable-scripts",
        type=Path,
        default=Path.home() / ".agents" / "skills" / "xiaoba-agentos" / "scripts",
    )
    parser.add_argument(
        "--second-brain",
        type=Path,
        required=True,
        help="Directory holding the pre-generated second-brain tree to pack into the release.",
    )
    parser.add_argument(
        "--published-agentos-root",
        type=Path,
        required=True,
        help="Absolute directory of the agentos content the second brain skill cards must point at.",
    )
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--verified-date", required=True)
    parser.add_argument("--test-count", type=int, required=True)
    parser.add_argument("--test-result", choices=("passed", "failed", "not_run"), default="not_run")
    parser.add_argument("--acceptance-complete", action="store_true")
    parser.add_argument("--acceptance-evidence", type=Path)
    parser.add_argument("--acceptance-database", type=Path)
    parser.add_argument("--acceptance-task-id")
    parser.add_argument(
        "--previous-release",
        type=Path,
        help="Root of the previous verified immutable release package; its own tool decides this build's tier.",
    )
    parser.add_argument("--known-external-issue", action="append", default=[])
    parser.add_argument("--parallel-suites", action="store_true", help="W2-J2: run all 4 suites in parallel on patch-tier builds")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        require_core_python(args.agentos_root.resolve())
        result = build(args)
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
