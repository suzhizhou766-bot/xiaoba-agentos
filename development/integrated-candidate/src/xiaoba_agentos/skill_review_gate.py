"""Single source of truth for managed skill-review receipts and verdict selection.

Scope (发版唯一十条第 1 条):
  Applies ONLY to managed skill reviews (explicit `skill_review_contract` in the
  frozen task snapshot or official skill-review audit prompts). Ordinary user
  tasks, experience value scoring, experience trials, release acceptance, and
  collaboration work tasks are untouched and stay on their existing paths.

Design (absorbing in-toto, Prow/Tide, CyberSlots, LangGraph, Temporal):
  1. Preserve structured receipt metadata (header verdict, body digest, worklog
     anchor, evidence refs) before `pool_receipt_output` merges header + body.
  2. Evaluate every managed skill-review receipt through ONE deterministic
     function shared by Worker pre-settlement, task scoring, recovery, and
     skill-publication verification.
  3. Distinguish invalid/missing/conflicting receipts (pause & fix seat, 0
     score) from valid FAIL verdicts (settle audit, preserve review contribution
     score, block publication, never allow a later run to overwrite valid FAIL).
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .output_hygiene import contains_non_answer_markers, detect_reasoning_leak

SKILL_REVIEW_CONTRACT_KIND = "managed_skill_review"
SKILL_REVIEW_PROMPT_PREFIX = "你是小八 AgentOS 的独立审查者之一，只读审查技能 "

_STRICT_VERDICT_LINE = re.compile(r"^[ \t]*FINAL_ACCEPTANCE: (PASS|FAIL)[ \t]*$")
_FENCE_OPEN = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")

_VERDICT_HEADER_KEYS = frozenset({"审查结论", "结论", "verdict", "final_acceptance"})
REVIEW_HEADER_FIELDS = (
    "审查结论", "结论", "verdict", "审查类型", "review_type", "评分", "score",
    "适用条件", "适用条件与限制", "applicability", "重复经验", "与已有经验重复", "duplicate_of",
)
_POOL_HEADER_KEYS = frozenset(REVIEW_HEADER_FIELDS) | _VERDICT_HEADER_KEYS | {"证据引用"}
_VALID_HEADER_VERDICTS = frozenset({"PASS", "FAIL", "NEEDS_INFO"})


def _parse_snapshot(task: Any) -> Dict[str, Any]:
    if not isinstance(task, Mapping):
        try:
            task = dict(task)
        except (TypeError, ValueError):
            return {}
    raw = task.get("execution_snapshot_json")
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def build_skill_review_contract(prompt: str) -> Dict[str, Any]:
    """Structured contract bound into the frozen snapshot at official submit."""
    return {
        "version": 1,
        "kind": SKILL_REVIEW_CONTRACT_KIND,
        "prompt_sha256": hashlib.sha256(str(prompt).encode("utf-8")).hexdigest(),
    }


def is_managed_skill_review(task: Any) -> bool:
    """True strictly for managed skill-review audit tasks; never ordinary tasks."""
    if task is None:
        return False
    if not isinstance(task, Mapping):
        try:
            task = dict(task)
        except (TypeError, ValueError):
            return False
    snapshot = _parse_snapshot(task)
    # Never capture release acceptance, experience trials, or collaboration work.
    if snapshot.get("experience_trial") is not None:
        return False
    review_ctx = snapshot.get("review_context")
    if isinstance(review_ctx, dict) and review_ctx.get("release_acceptance") is True:
        return False
    workflow = snapshot.get("workflow")
    if isinstance(workflow, dict) and workflow.get("phase") == "work":
        return False
    exp_policy = snapshot.get("experience_policy")
    policy_kind = exp_policy.get("kind") if isinstance(exp_policy, dict) else None
    if policy_kind in {"method", "rule"}:
        return False

    contract = snapshot.get("skill_review_contract")
    if isinstance(contract, dict) and contract.get("kind") == SKILL_REVIEW_CONTRACT_KIND:
        return True
    prompt = str(task.get("prompt") or "")
    return prompt.startswith(SKILL_REVIEW_PROMPT_PREFIX) and policy_kind in (None, "audit")


def _extract_header_verdicts_from_mapping(metadata: Mapping[str, Any]) -> Tuple[List[str], List[str]]:
    """Return (valid_verdicts, invalid_raw_values) from header metadata keys."""
    valid: List[str] = []
    invalid: List[str] = []
    for key, value in metadata.items():
        if str(key).strip().lower() not in _VERDICT_HEADER_KEYS:
            continue
        norm = str(value or "").strip().upper()
        if norm in _VALID_HEADER_VERDICTS:
            if norm not in valid:
                valid.append(norm)
        else:
            invalid.append(str(value))
    return valid, invalid


def build_receipt_meta(pool_result: Mapping[str, Any], cleaned_body: str) -> Dict[str, Any]:
    """Capture structured file-receipt metadata before header+body merging."""
    metadata = pool_result.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    header_verdicts, invalid_header_verdicts = _extract_header_verdicts_from_mapping(metadata)
    headers = {
        str(k): str(v)
        for k, v in metadata.items()
        if str(k).strip().lower() in _POOL_HEADER_KEYS
    }
    refs = pool_result.get("evidence_refs")
    evidence_refs = list(refs) if isinstance(refs, list) else []
    worklog_raw = pool_result.get("worklog")
    worklog: Dict[str, Any] = {}
    if isinstance(worklog_raw, Mapping):
        for field in (
            "path", "through_bytes", "prefix_sha256",
            "task_card", "task_card_sha256", "task_id", "step_code", "material_indexes",
        ):
            if field in worklog_raw:
                worklog[field] = worklog_raw[field]
    return {
        "version": 1,
        "header_verdicts": header_verdicts,
        "invalid_header_verdicts": invalid_header_verdicts,
        "headers": headers,
        "body_sha256": hashlib.sha256(str(cleaned_body).encode("utf-8")).hexdigest(),
        "evidence_refs": evidence_refs,
        "worklog": worklog,
    }


def split_pool_output(text: str) -> Tuple[List[str], List[str], str]:
    """Separate `pool_receipt_output` header lines from pure review body.

    Returns (header_verdicts, invalid_header_verdicts, body). If `text` does
    not begin with a well-formed pool header block before `\n---\n`, returns
    ([], [], text) without mutating the body.
    """
    if "\n---\n" not in text:
        return [], [], text
    head, body = text.split("\n---\n", 1)
    head_lines = [line for line in head.splitlines() if line.strip()]
    if not head_lines:
        return [], [], text
    parsed: Dict[str, str] = {}
    valid: List[str] = []
    invalid: List[str] = []
    for line in head_lines:
        key, sep, value = line.replace("：", ":", 1).partition(":")
        if not sep:
            return [], [], text
        norm_key = key.strip().lower()
        if norm_key not in _POOL_HEADER_KEYS:
            return [], [], text
        val_str = value.strip()
        if norm_key in _VERDICT_HEADER_KEYS:
            upper = val_str.upper()
            if upper in _VALID_HEADER_VERDICTS:
                if upper not in valid:
                    valid.append(upper)
            else:
                invalid.append(val_str)
        parsed[key.strip()] = val_str
    return valid, invalid, body


def _scan_body_lines(body: str) -> Tuple[List[Tuple[int, str]], Optional[int], bool, bool]:
    """Scan body outside fenced code blocks.

    Returns:
      - matches: list of (line_idx, verdict) matching exact standalone FINAL_ACCEPTANCE line
      - last_nonempty_idx: index of last non-empty line in body (or None)
      - unclosed_fence: True if a fenced code block was opened and never closed
      - has_other_findings: True if at least one non-empty line exists outside the verdict line
    """
    lines = body.splitlines()
    last_nonempty_idx: Optional[int] = None
    for idx in range(len(lines) - 1, -1, -1):
        if lines[idx].strip():
            last_nonempty_idx = idx
            break
    if last_nonempty_idx is None:
        return [], None, False, False

    fence_char = ""
    fence_len = 0
    matches: List[Tuple[int, str]] = []
    verdict_line_indices: set[int] = set()
    for idx, line in enumerate(lines):
        m_fence = _FENCE_OPEN.match(line)
        if not fence_char:
            if m_fence:
                marker = m_fence.group(1)
                rest = line[m_fence.end():]
                # Inline single-line backtick span like ```code``` is not a fenced block.
                if not (marker[0] == "`" and "`" in rest):
                    fence_char = marker[0]
                    fence_len = len(marker)
                    continue
            m_verdict = _STRICT_VERDICT_LINE.fullmatch(line)
            if m_verdict:
                matches.append((idx, m_verdict.group(1)))
                verdict_line_indices.add(idx)
        else:
            stripped = line.strip()
            if (
                len(stripped) >= fence_len
                and set(stripped) == {fence_char}
                and len(line) - len(line.lstrip(" ")) <= 3
            ):
                fence_char = ""
                fence_len = 0

    has_other_findings = any(
        idx not in verdict_line_indices and bool(line.strip())
        for idx, line in enumerate(lines)
    )
    return matches, last_nonempty_idx, bool(fence_char), has_other_findings


def evaluate_skill_receipt(
    output: Any,
    *,
    receipt_meta: Optional[Mapping[str, Any]] = None,
    strict_final_line: bool = True,
    require_findings: bool = True,
) -> Dict[str, Any]:
    """Unified deterministic verdict check for managed skill reviews.

    Both valid PASS and valid FAIL return `ok=True` (valid review contribution):
    settlement & scoring accept both, while publication requires PASS on both seats.
    """
    if not isinstance(output, str) or not output.strip():
        return {
            "ok": False, "verdict": None, "state": "invalid",
            "reason_code": "empty", "reason": "审查回执正文为空",
        }
    if contains_non_answer_markers(output) or detect_reasoning_leak(output):
        return {
            "ok": False, "verdict": None, "state": "invalid",
            "reason_code": "b19_violation", "reason": "审查回执违反 B19（含非答案标记或思考过程泄露）",
        }

    out_header_verdicts, out_invalid_headers, body = split_pool_output(output)
    header_verdicts: List[str] = list(out_header_verdicts)
    invalid_headers: List[str] = list(out_invalid_headers)

    if isinstance(receipt_meta, Mapping):
        for hv in receipt_meta.get("header_verdicts") or ():
            norm = str(hv).strip().upper()
            if norm in _VALID_HEADER_VERDICTS:
                if norm not in header_verdicts:
                    header_verdicts.append(norm)
            elif norm:
                invalid_headers.append(str(hv))
        for bad in receipt_meta.get("invalid_header_verdicts") or ():
            invalid_headers.append(str(bad))

    if invalid_headers:
        return {
            "ok": False, "verdict": None, "state": "needs_info",
            "reason_code": "invalid_header_verdict",
            "reason": f"回执页眉审查结论值无效：{invalid_headers[0]}",
        }
    if "NEEDS_INFO" in header_verdicts:
        return {
            "ok": False, "verdict": "NEEDS_INFO", "state": "needs_info",
            "reason_code": "needs_info",
            "reason": "审查员在页眉中请求补充材料（NEEDS_INFO），暂停结算",
        }
    if len(set(header_verdicts)) > 1:
        return {
            "ok": False, "verdict": None, "state": "needs_info",
            "reason_code": "header_body_conflict",
            "reason": "回执页眉出现互相冲突的审查结论",
        }

    matches, last_nonempty_idx, unclosed_fence, has_other_findings = _scan_body_lines(body)
    if unclosed_fence:
        return {
            "ok": False, "verdict": None, "state": "needs_info",
            "reason_code": "unclosed_code_block",
            "reason": "审查回执存在未闭合代码块，无法确认正式结论标记",
        }
    if not matches:
        return {
            "ok": False, "verdict": None, "state": "needs_info",
            "reason_code": "missing_verdict",
            "reason": "缺少独占一行的正式结论标记 FINAL_ACCEPTANCE: PASS 或 FINAL_ACCEPTANCE: FAIL",
        }
    if len(matches) > 1:
        return {
            "ok": False, "verdict": None, "state": "needs_info",
            "reason_code": "repeated_verdict",
            "reason": f"正文出现 {len(matches)} 个 FINAL_ACCEPTANCE 结论标记，必须唯一",
        }

    match_idx, verdict = matches[0]
    if strict_final_line and match_idx != last_nonempty_idx:
        return {
            "ok": False, "verdict": None, "state": "needs_info",
            "reason_code": "not_final_line",
            "reason": "FINAL_ACCEPTANCE 结论标记必须位于正文最后一个非空行",
        }
    if header_verdicts and any(hv != verdict for hv in header_verdicts):
        return {
            "ok": False, "verdict": None, "state": "needs_info",
            "reason_code": "header_body_conflict",
            "reason": f"回执页眉结论（{header_verdicts[0]}）与正文末行结论（{verdict}）冲突",
        }
    if require_findings and not has_other_findings:
        return {
            "ok": False, "verdict": None, "state": "needs_info",
            "reason_code": "missing_findings",
            "reason": "审查回执仅有结论标记，缺少具体发现与依据",
        }

    return {
        "ok": True,
        "verdict": verdict,
        "state": "valid",
        "reason_code": "ok",
        "reason": "",
    }


def normalize_run_id(value: Any) -> str:
    """SQLite stores TEXT ids. Preserve spelling, including leading zeros, across event projections."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    return str(value).strip()


def load_run_receipt_meta(db: Any, task_id: str) -> Dict[str, Dict[str, Any]]:
    """Load structured `receipt_meta` recorded on `agent.finished` events, if any."""
    has_events = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'"
    ).fetchone()
    if not has_events:
        return {}
    meta_by_run: Dict[str, Dict[str, Any]] = {}
    for (raw_payload,) in db.execute(
        "SELECT payload_json FROM events WHERE task_id=? AND event_type='agent.finished' ORDER BY sequence",
        (task_id,),
    ).fetchall():
        try:
            payload = json.loads(str(raw_payload))
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        run_id = normalize_run_id(payload.get("run_id"))
        meta = payload.get("receipt_meta")
        if run_id and isinstance(meta, dict):
            meta_by_run[run_id] = meta
    return meta_by_run


def load_selected_runs(db: Any, task_id: str) -> Optional[List[Dict[str, str]]]:
    """Load the explicitly bound settlement `selected_runs` from task.completed / audit.settled."""
    has_events = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'"
    ).fetchone()
    if not has_events:
        return None
    for event_type in ("task.completed", "audit.settled"):
        row = db.execute(
            "SELECT payload_json FROM events WHERE task_id=? AND event_type=? ORDER BY sequence DESC LIMIT 1",
            (task_id, event_type),
        ).fetchone()
        if not row:
            continue
        try:
            payload = json.loads(str(row[0]))
        except (TypeError, ValueError):
            continue
        if isinstance(payload, dict) and "selected_runs" in payload:
            return normalize_selected_runs(payload["selected_runs"])
    return None


def normalize_selected_runs(selected: Any) -> List[Dict[str, str]]:
    """Return [] for a malformed explicit selection. None is reserved for unbound legacy events."""
    if not isinstance(selected, list) or not selected:
        return []
    normalized: List[Dict[str, str]] = []
    seats, runs = set(), set()
    for item in selected:
        if not isinstance(item, dict):
            return []
        agent = item.get("agent")
        run_id = normalize_run_id(item.get("run_id"))
        if (not isinstance(agent, str) or not agent.strip() or agent != agent.strip()
                or not run_id or agent in seats or run_id in runs):
            return []
        seats.add(agent)
        runs.add(run_id)
        normalized.append({"agent": agent, "run_id": run_id})
    return normalized


def select_agent_skill_vote(
    runs: Sequence[Mapping[str, Any]],
    *,
    receipt_meta_by_run: Optional[Mapping[str, Mapping[str, Any]]] = None,
    strict_final_line: bool = True,
) -> Optional[Dict[str, Any]]:
    """Select the effective vote run for one seat on a managed skill review.

    Invariant (LangGraph + CyberSlots):
      - Once a seat has submitted a VALID FAIL verdict on this frozen task, a
        later run on the same task can NEVER silently overwrite that FAIL.
      - An earlier invalid/missing-verdict run CAN be superseded by a later
        completed run (e.g., after explicit user resume).
    """
    meta_map = receipt_meta_by_run or {}
    chosen: Optional[Dict[str, Any]] = None
    locked_fail: Optional[Dict[str, Any]] = None
    for run in runs:
        run_dict = dict(run)
        if run_dict.get("status") == "completed":
            rid = normalize_run_id(run_dict.get("id"))
            verdict = evaluate_skill_receipt(
                run_dict.get("output"),
                receipt_meta=meta_map.get(rid),
                strict_final_line=strict_final_line,
            )
            if verdict["ok"] and verdict["verdict"] == "FAIL":
                if locked_fail is None:
                    locked_fail = run_dict
        chosen = run_dict
    return locked_fail if locked_fail is not None else chosen
