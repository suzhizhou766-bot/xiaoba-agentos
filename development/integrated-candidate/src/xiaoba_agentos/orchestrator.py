from __future__ import annotations
from dataclasses import replace

import hashlib
import json
import math
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Tuple

from .fingerprints import sha256_file
from .adapters import AdapterError, AgentResult, PermanentAdapterError, build_adapter
from .adjudication import (
    asks_for_restatement,
    constraint_violations,
    detect_output_constraint_state,
    detect_output_constraints,
)
from .capabilities import CapabilityRegistry, capable_agents, web_capable_agents
from .config import AppConfig, file_identity
from .gateway import local_cli_readiness
from .routing import adjudicated_label
from .memory import MemoryBridge
from .output_hygiene import detect_reasoning_leak
from .pool_faults import TASK_SCOPE_FAILURES, WORKER_SEAT_STALE, stale_worker_seat
from .release import release_binding_status
from .receipts import ExecutionReceiptStore
from .recovery import classify_failure, sanitize_diagnostic_text
from .circuit_breaker import CircuitBreaker
from .task_context import render_context
from .store import EventStore, LeaseLostError
from .legacy_compat import (
    EXTERNAL_FAILURES,
    allow_legacy_standby_cover,
    coverable_health,
    health_evidence,
    read_prior_standby_substitution,
)
from .workflow import agent_prompt, contribution_records, validate_plan, verified_snapshot


# A running CLI calls progress_update every few seconds. Without pacing, one
# review writes a `task.lease_renewed` plus an `agent.progress` per call, so the
# event chain grows by hundreds of rows per task. These three thresholds trade
# resolution for size; none of them moves the no-progress clock, which lives in
# `adapters.run_cli`.
# Renew only once this fraction of the lease is left: 1800s renews ~every 15min.
LEASE_RENEW_REMAINING_RATIO = 0.5
# Shortest gap between two `agent.progress` events written for the same run.
PROGRESS_EVENT_MIN_INTERVAL_SECONDS = 30.0
# A flat run still gets one low-frequency "still here" event after this much quiet.
PROGRESS_EVENT_MAX_SILENCE_SECONDS = 60.0


def _tokens(text: str) -> set:
    lowered = text.lower()
    latin = set(re.findall(r"[a-z0-9_]+", lowered))
    chinese = re.findall(r"[\u4e00-\u9fff]", lowered)
    return latin | set(chinese) | {"".join(chinese[index:index + 2]) for index in range(len(chinese) - 1)}


_STRUCTURE_LINE = re.compile(
    r"^[ \t]*(?:"
    r"#{1,6}[ \t]+\S"
    r"|\d+[.、)）][ \t]*\S"
    r"|[（(]\d+[)）][ \t]*\S"
    r"|[-*•][ \t]+\S"
    r"|[一二三四五六七八九十]+[、.．][ \t]*\S"
    r"|\w{1,12}(?:：[ \t]*\S|:[ \t]+\S)"
    r")"
)


def _structure_density(text: str) -> float:
    """Fraction of lines that carry their own structure.

    The judge term this replaces counts five section words that `_full_prompt`
    appends to every task, so echoing the instruction back scores full marks; it
    saturated in 29 of the 48 baseline candidates and, being bound to that
    vocabulary, said nothing about the answer.  Pure density is vocabulary-free,
    length-neutral and measurably discriminating -- it saturates in 2 of 48 and
    halves the number of cases the judge cannot separate on score at all.  An
    earlier draft scaled this by two and capped it, which saturated at 28/48 and
    was no better than the term it replaced.
    """
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return 0.0
    return sum(1 for line in lines if _STRUCTURE_LINE.match(line)) / len(lines)


def _length_fit(length: int) -> float:
    """Flat across the normal range; only empty or runaway output is penalised.

    The `length_quality` term this is written for ramps to its cap at 300 characters,
    so a correct four-character answer scores 0.0007 against 0.05 for anything longer
    -- roughly a 70x penalty for being concise. Length is not evidence of quality, so
    it should be bounded at the two pathological ends rather than rewarded.
    """
    if length <= 0:
        return 0.0
    if length <= 4000:
        return 1.0
    return math.exp(-(length - 4000) / 4000.0)


class DeterministicJudge:
    """A reproducible fallback judge; it never pretends to be semantic consensus.

    Two measurements over the 24-case `judge` baseline shaped this.  Prompt overlap
    is evidence of quality only when the task asks for the prompt to be restated;
    otherwise it rewards paraphrasing the question, and the winner had higher
    coverage in 20 of 24 cases and lower in none.  And no weighting of soft terms can
    guarantee that an answer violating a rule stated in the prompt loses to one that
    obeys it, so compliance is a partition rather than a score.

    With exactly two candidates `consensus` is symmetric and therefore constant, so a
    two-agent task carrying no stated output rule leaves the judge with almost no
    correctness signal -- 6 of the 24 baseline cases tie on score outright.  That is a
    property of a deterministic bag-of-words judge, not something the weighting can
    hide, so `decision_basis` names the rule that actually decided instead of letting
    every verdict be read as a quality judgement.
    """

    TERM_WEIGHTS = {
        "coverage": 0.50,
        "relevance_density": 0.18,
        "consensus": 0.17,
        "structure": 0.10,
        "length_fit": 0.05,
    }
    ECHO_TERMS = ("coverage", "relevance_density")

    @classmethod
    def effective_weights(cls, restatement: bool) -> Dict[str, float]:
        """Renormalise the soft weights; both echo terms drop out together.

        Zeroing coverage alone leaves `relevance_density` deciding, and that is the
        same overlap measurement normalised by answer length -- the verbose echo still
        won the leak-free baseline control on it.  The freed weight is spread over the
        surviving terms in their original proportions rather than reassigned by hand.
        """
        if restatement:
            return dict(cls.TERM_WEIGHTS)
        kept = {
            name: value for name, value in cls.TERM_WEIGHTS.items() if name not in cls.ECHO_TERMS
        }
        total = sum(kept.values())
        return {name: value / total for name, value in kept.items()}

    @classmethod
    def explain(
        cls, prompt: str, results: List[AgentResult]
    ) -> Dict[str, Dict[str, Any]]:
        """Return every term, weight and violation behind each score."""
        constraints = detect_output_constraints(prompt)
        restatement = asks_for_restatement(prompt)
        effective = cls.effective_weights(restatement)
        prompt_tokens = _tokens(prompt)
        breakdown: Dict[str, Dict[str, Any]] = {}
        for result in results:
            output_tokens = _tokens(result.output)
            shared = len(prompt_tokens & output_tokens)
            peers = [_tokens(item.output) for item in results if item.agent != result.agent]
            length = len(result.output.strip())
            violations = constraint_violations(result.output, constraints)
            terms = {
                "coverage": shared / max(1, len(prompt_tokens)) if restatement else 0.0,
                "relevance_density": shared / max(1, len(output_tokens)) if restatement else 0.0,
                "consensus": sum(
                    len(output_tokens & peer) / max(1, len(output_tokens | peer)) for peer in peers
                ) / max(1, len(peers)),
                "structure": _structure_density(result.output),
                "length_fit": _length_fit(length),
            }
            entry: Dict[str, Any] = dict(terms)
            # A per-agent weight used to come from the retired strategy row.
            # Strategy evolution was retired on 2026-10-11, so every candidate
            # now carries the neutral weight the empty strategy produced; the
            # key stays in the payload so recorded `judge.breakdown` events keep
            # their shape.
            weight = 1.0
            entry["weight"] = weight
            entry["score"] = weight * sum(effective[name] * terms[name] for name in effective)
            entry["term_weights"] = dict(effective)
            entry["contributions"] = {
                name: weight * effective[name] * terms[name] for name in effective
            }
            entry["violations"] = violations
            entry["compliant"] = not violations
            entry["restatement_task"] = restatement
            entry["constraints"] = [
                {"kind": item.kind, "detail": item.detail} for item in constraints
            ]
            entry["shared_prompt_tokens"] = float(shared)
            entry["prompt_tokens"] = float(len(prompt_tokens))
            entry["output_tokens"] = float(len(output_tokens))
            entry["output_chars"] = float(length)
            entry["latency_ms"] = float(result.latency_ms or 0)
            entry["output_digest"] = hashlib.sha256(
                (result.output or "").encode("utf-8")
            ).hexdigest()
            breakdown[result.agent] = entry
        return breakdown

    @staticmethod
    def _rank(entry: Dict[str, Any], result: AgentResult) -> Tuple[int, float, int, str, str]:
        """Compliance first, then score, then speed, then content digest, then name.

        The tie-break this replaces was the agent's own name *alone*, so an exact
        score tie always went to the alphabetically later candidate: for the current
        pair that meant `dsh_review` could never lose a tie and `agy_review` could
        never win one.  Latency is a recorded operational fact and the digest favours
        no identity.  The name is reached only once the two answers are byte-identical
        -- there is then no difference left for it to favour, and without it the
        verdict would depend on the order the results were listed in.
        """
        return (
            1 if entry["compliant"] else 0,
            entry["score"],
            -int(result.latency_ms or 0),
            entry["output_digest"],
            result.agent,
        )

    @classmethod
    def choose(cls, prompt: str, results: List[AgentResult]) -> Tuple[AgentResult, Dict[str, float]]:
        breakdown = cls.explain(prompt, results)
        scores = {agent: entry["score"] for agent, entry in breakdown.items()}
        winner = max(results, key=lambda item: cls._rank(breakdown[item.agent], item))
        return winner, scores

    @classmethod
    def decision_basis(cls, breakdown: Dict[str, Dict[str, Any]], winner: AgentResult) -> str:
        """Name the first ranking component that actually separated the candidates."""
        if len(breakdown) < 2:
            return "sole_candidate"
        entries = list(breakdown.values())
        for name, key in (
            ("constraint_compliance", lambda entry: 1 if entry["compliant"] else 0),
            ("score", lambda entry: entry["score"]),
            ("latency_after_tie", lambda entry: -int(entry["latency_ms"])),
            ("content_digest_after_tie", lambda entry: entry["output_digest"]),
        ):
            best = max(key(entry) for entry in entries)
            if sum(1 for entry in entries if key(entry) == best) < len(entries):
                return name
        return "identical_content"


_DECISION_BASIS_LABEL = {
    "constraint_compliance": "题面明确的输出约束：违反约束的候选不得胜出",
    "score": "分项评分",
    "latency_after_tie": "评分完全相同，按耗时决胜，不代表质量判断",
    "content_digest_after_tie": "评分与耗时均相同，按内容摘要决胜，不代表质量判断",
    "identical_content": "各候选答案字节完全相同，按 Agent 名称固定选取，不代表质量判断",
    "sole_candidate": "仅有一个候选，无需比较",
}


_OUTPUT_BUDGET_SCOPE = "task_output_budget"


def _failure_record(
    agent: str, error: str, source: Any, failure: Any, failure_class: Optional[str] = None
) -> Dict[str, Any]:
    """Build one `failures` entry for the frozen payload.

    The task-level output-budget reason is taken only from the structured
    attribute the adapter sets on the exception. The error text is never parsed
    for it, so a message that merely mentions a limit cannot downgrade an
    environment fault and let the queue through.
    """
    record: Dict[str, Any] = {
        "agent": agent,
        "error": error,
        "failure_class": failure_class or failure.name,
        "repairable": failure.repairable,
        "external": failure.external,
    }
    if getattr(source, "output_limit_exhausted", False) is True:
        record["output_limit_exhausted"] = True
        record["failure_scope"] = _OUTPUT_BUDGET_SCOPE
    return record


def _is_output_budget(item: Dict[str, Any]) -> bool:
    """True only for a failure that carries the structured task-budget marker."""
    return item.get("output_limit_exhausted") is True


def _freeze_priority(failures: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Pick the failure that names the frozen task's `failure_class`.

    An environment fault outranks a task-level output budget, so a mixed failure
    is never reported as though the backend were fine.
    """
    environment = [item for item in failures if not _is_output_budget(item)]
    pool = environment or failures
    return next((item for item in pool if not item.get("external")), pool[0])


# Only a fault outside this codebase may be covered by the standby. An exhausted
# output budget carries `external_upstream` too, so it is ruled out separately by
# `_is_output_budget` rather than by this set.
_STANDBY_SUBSTITUTABLE_CLASSES = EXTERNAL_FAILURES


def _substitution_payload(
    replaced: str, standby_name: str, reason: str, failure_class: str, error: str
) -> Dict[str, Any]:
    """One `standby.substituted` payload; `model` is filled in once it is known."""
    return {
        "replaced": replaced,
        "standby": standby_name,
        "reason": reason,
        "failure_class": failure_class,
        "error": error,
        "model": "",
    }


def _reusable_run(
    run: Optional[Dict[str, Any]],
    task=None,
    is_pool: bool = True,
    *,
    host_review=False,
    receipt_meta: Optional[Dict[str, Any]] = None,
) -> bool:
    """A finished run whose answer may stand as this side's conclusion as-is.

    Reusing an answer that still carries model reasoning only gets it
    quarantined again; give the agent a fresh run instead (the invocation budget
    still bounds this). A side that already answered this way is a real
    conclusion, so it is also a side the standby must never be swapped in for.
    """
    from .value_scoring import settlement_value_receipt_problem
    from .skill_review_gate import evaluate_skill_receipt, is_managed_skill_review
    if not (run and run["status"] == "completed" and run.get("output") and not detect_reasoning_leak(run["output"])):
        return False
    if task and is_pool and settlement_value_receipt_problem(task, run["output"], host_review=host_review):
        return False
    if task and is_managed_skill_review(task):
        if not evaluate_skill_receipt(run["output"], receipt_meta=receipt_meta)["ok"]:
            return False
    return True


class Orchestrator:
    def __init__(self, config: AppConfig, store: EventStore):
        self.config = config
        self.store = store
        self.memory = MemoryBridge(config, store)
        self.circuit_breaker = CircuitBreaker(threshold=2)
        self.active_lease: Optional[Tuple[str, int]] = None
        self._expected_db_identity = file_identity(store.path)

    def _dual_agent_side_effect_gate(self) -> Optional[Dict[str, Any]]:
        """R3: Shared B09 + release + chain gate for all dual-agent Worker side effects."""
        from .health import runtime_identity_check
        identity = runtime_identity_check(
            self.config, self.store, expected_db_identity=self._expected_db_identity,
        )
        if not identity["ok"]:
            return {
                "status": "blocked_configuration",
                "error": "；".join(identity["problems"]),
                "runtime_identity": identity,
            }
        release_binding = release_binding_status(self.config)
        if not release_binding.get("ok", False):
            return {
                "status": "blocked_configuration",
                "error": "活动源码未绑定到已验证不可变发布；任务队列未被消费",
                "release_binding": release_binding,
            }
        event_chain = self.store.verify_event_chain()
        if not event_chain["ok"]:
            return {
                "status": "blocked_configuration",
                "error": "审计链校验失败；任务队列未被消费",
                "event_chain": event_chain,
            }
        return None

    def dispatch_pending_value_reviews(self, *, runner=None, limit: int = 1) -> Dict[str, Any]:
        """W2-H2: 旁路受控自动派发待价值评分项（开关可控、同哈希至多一次、异常不反噬主业务）。"""
        try:
            from .value_queue import auto_dispatch_pending_value_reviews
            return auto_dispatch_pending_value_reviews(self.config, self.store, runner=runner, limit=limit)
        except Exception as exc:
            return {
                "enabled": bool(self.config.worker.get("auto_dispatch_value_review", False)),
                "dispatched": [],
                "skipped": 0,
                "error": str(exc)[:240],
            }

    def _fail_task(
        self,
        task: Dict[str, Any],
        error: str,
        *,
        extra_events: Optional[List[Tuple[str, Dict[str, Any]]]] = None,
    ) -> str:
        return self.store.fail(
            task["id"],
            error,
            expected_attempt=int(task["attempts"]),
            require_live_lease=True,
            extra_events=extra_events,
        )

    def _material_files(self, task_id: str) -> list:
        """冻结的任务材料声明：submit --material 的 material_files，
        复用协作审查 --artifact 的 artifacts 清单（同为 [{path, sha256}]）。"""
        from .pool_dispatch import snapshot_of
        task = self.store.get_task(task_id)
        snapshot = snapshot_of(task) if task else {}
        files = [item for item in (snapshot.get("material_files") or []) if isinstance(item, dict)]
        workflow = snapshot.get("workflow") or {}
        if workflow.get("phase") == "review":
            files += [item for item in (workflow.get("artifacts") or []) if isinstance(item, dict)]
        return files

    def _review_votes(self, task_id: str) -> Dict[str, Dict[str, Any]]:
        """本任务的审查票，按节点取该节点最后一次审查用途运行。

        用途写在 `agent.started` 的 execution.purpose 里（页面协作运行写
        collaboration，Worker 审查运行写 review）。节点测试运行不是这一票，所以等宿主
        补票期间点一次“测试运行”不会让已跑完的审查票作废。
        """
        from .pool_dispatch import review_vote_runs
        with self.store.read_only() as db:
            return review_vote_runs(db, task_id)

    def _run_agent(self, task_id: str, agent_config: Any, prompt: str, context: str,
                   lease_attempt: Optional[int] = None, is_workflow_work: bool = False) -> AgentResult:
        from .experience_workflow import policy
        if agent_config.raw.get('pool_node') and not is_workflow_work and policy(self.store.get_task(task_id) or {})['kind'] in {'method','rule'}:
            context += ('\n\n新经验价值审查：请在回执正文单独写“评分：0–10的有限数”，'
                       '以及“重复经验：已有经验标识或无”。你只提供价值分与依据；'
                       '是否进入用户初审由评分中心判定，不替用户批准。')
        binding = None
        agent_model = str(agent_config.raw.get("model") or "")
        if is_workflow_work:
            cmd_text = prompt + "\n" + context
        else:
            cmd_text = f"agent:{agent_config.name}\nmodel:{agent_model}\n{prompt}\n{context}"
        cmd_hash = ExecutionReceiptStore.command_hash(cmd_text)
        if agent_config.raw.get("pool_node"):
            step = "WORK-01" if is_workflow_work else "REVIEW-01"
            raw = {**agent_config.raw, "task_id": task_id, "step_code": step}
            current = self.store.get_task(task_id) or {}
            # Only a server-bound, read-only release review may replay a failed read.
            # Every automatic retry has its own worklog. Resume IDs stay separate.
            from .pool_dispatch import snapshot_of
            snapshot = snapshot_of(current)
            planned = raw.get("seat_context")
            if planned is not None:
                try:
                    if current.get("execution_snapshot_hash") != planned["snapshot_sha256"]:
                        raise ValueError("dispatch snapshot drift")
                    verified_snapshot(current)
                    self.memory.verify_frozen_hits(planned["hits"])
                except (ValueError, KeyError, OSError, TypeError):
                    raise stale_worker_seat() from None
            raw["safe_review_retry"] = bool(not is_workflow_work and lease_attempt is not None
                and snapshot.get("release_review") and
                (snapshot.get("review_context") or {}).get("release_acceptance") is True)
            if raw["safe_review_retry"] and lease_attempt > 1:
                raw["step_code"] = step + "-retry" + str(lease_attempt)
            if int(current.get("resume_generation") or 0):
                raw["resume_generation"] = int(current["resume_generation"])
            material_files = self._material_files(task_id)
            if material_files:
                raw["material_files"] = material_files
            if planned is not None:
                from .pool_dispatch import program_identity
                from .store_common import _canonical
                if not raw.get("pool_source_sha256"):
                    raise stale_worker_seat()
                binding = {
                    "version": 1, "task_id": task_id, "node_id": agent_config.name,
                    "attempt": lease_attempt, "seat_index": planned["index"],
                    "phase": "work" if is_workflow_work else "review",
                    "snapshot_sha256": planned["snapshot_sha256"],
                    "pool_source_sha256": raw["pool_source_sha256"],
                    "program_identity": program_identity(raw["pool_source"].get("node") or {}),
                    "capabilities": raw["task_required_capabilities"],
                    "workspace_sha256": hashlib.sha256(raw["workspace_root"].encode()).hexdigest(),
                    "command_sha256": cmd_hash, "context_sha256": hashlib.sha256(context.encode()).hexdigest(),
                    "materials_sha256": hashlib.sha256(_canonical(material_files).encode()).hexdigest(),
                    "memory_sources": [
                        {key: hit.get(key) for key in ("path", "source_task_id", "source_sha256")}
                        for hit in planned["hits"]
                    ],
                }
                binding["sha256"] = hashlib.sha256(_canonical(binding).encode()).hexdigest()
            agent_config = replace(agent_config, raw=raw)
        run_id = self.store.start_agent_run(
            task_id,
            agent_config.name,
            {
                "driver": str(agent_config.raw.get("driver", agent_config.type)),
                "gateway_route": agent_config.raw.get("gateway_route"),
                "cli_route": agent_config.raw.get("cli_route"),
                # 这一行的用途：等宿主补票时按用途取那一票，节点测试运行不算审查票。
                "purpose": "work" if is_workflow_work else "review",
                **({"seat_binding": binding} if binding is not None else {}),
                **({'configured_model':agent_config.raw.get('model'),
                    'pool_source_ref':agent_config.raw['pool_source']['source_ref']}
                   if agent_config.raw.get('pool_source') else {}),
            },
            expected_attempt=lease_attempt,
        )
        receipt = ExecutionReceiptStore(self.config.runtime_dir / "receipts" / task_id / (str(run_id) + ".json"))
        receipt.record_call({"task_id": task_id, "step_id": "agent_run:" + agent_config.name,
                             "agent": agent_config.name, "model": agent_model, "tool": "agent_adapter",
                             "tool_call_id": str(run_id), "command_hash": cmd_hash})
        started = time.monotonic()
        lease_seconds = float(self.config.worker["lease_seconds"])
        # What the last `agent.progress` event said, so the next one only goes out
        # when something is actually different or the quiet got long enough. The
        # sentinel makes the first callback always qualify.
        pace = {"stage": None, "activity_events": 0, "written_at": float("-inf")}

        def progress_update(progress):
            if lease_attempt is not None:
                # Every callback still has to earn the right to keep running; a lost
                # lease stops the CLI and never triggers substitution.
                if not self.store.owns_lease(task_id, lease_attempt):
                    raise PermanentAdapterError("task lease lost; stop this CLI without substitution")
                lease_left = self.store.current_lease_until(task_id, lease_attempt)
                if lease_left is not None and lease_left - time.time() < lease_seconds * LEASE_RENEW_REMAINING_RATIO:
                    if not self.store.renew_lease(task_id, lease_attempt, lease_seconds):
                        raise PermanentAdapterError("task lease lost; stop this CLI without substitution")
            # The receipt is a file, not an event: it keeps updating on every callback.
            receipt.record_progress(str(run_id), progress)
            # Lease state is wall-clock (that is what the queue stores); pacing two
            # events is an interval, so it uses the monotonic clock.
            # `written_at` moves only when an event is written: a throttled
            # callback that moved it would keep the silence backstop from ever
            # firing. So the longest gap between events is the 60-second
            # backstop plus one callback interval (at most 5 seconds).
            now = time.monotonic()
            quiet_for = now - pace["written_at"]
            if not (
                progress["stage"] != pace["stage"]
                or (progress["activity_events"] > pace["activity_events"]
                    and quiet_for >= PROGRESS_EVENT_MIN_INTERVAL_SECONDS)
                or quiet_for >= PROGRESS_EVENT_MAX_SILENCE_SECONDS
            ):
                return
            pace["stage"] = progress["stage"]
            pace["activity_events"] = progress["activity_events"]
            pace["written_at"] = now
            self.store.append_event(task_id, "agent.progress", {
                "agent": agent_config.name, "run_id": run_id, **receipt.get(str(run_id))["progress"],
            })

        try:
            adapter = build_adapter(agent_config)
            if hasattr(adapter, "progress_callback"):
                adapter.progress_callback = progress_update
                adapter.progress_interval = min(5.0, max(0.01, float(self.config.worker["lease_seconds"]) / 3))
            result = adapter.run(prompt, context)
        except Exception as exc:
            if lease_attempt is not None and not self.store.owns_lease(task_id, lease_attempt):
                raise PermanentAdapterError("task lease lost; stop this CLI without substitution") from exc
            for attempt in getattr(exc, "route_attempts", []):
                self.store.append_event(task_id, "agent.provider_attempt", {"agent":agent_config.name, "run_id":run_id, **attempt})
            latency = int((time.monotonic() - started) * 1000)
            prior = [run for run in self.store.task_runs(task_id) if run["agent_name"] == agent_config.name and run["id"] != run_id]
            external_upstream = bool(
                isinstance(exc, AdapterError)
                and exc.transient
                and getattr(exc, "external_upstream", False)
            )
            step_id = "agent_run:" + agent_config.name
            breaker_state = self.circuit_breaker.record_step(
                task_id, step_id, tool_calls=1, tool_results=1,
                exit_code=1, error_signature=str(exc),
            )
            # The in-process breaker handles repeated failures during one
            # worker lifetime; the prior-run check preserves the same
            # fail-closed behavior across worker restarts.
            consecutive_failure = (
                (breaker_state.tripped or (bool(prior) and prior[-1].get("status") != "completed"))
                and not external_upstream
            )
            status = "permanent_error" if consecutive_failure or (isinstance(exc, AdapterError) and not exc.transient) else "transient_error"
            if consecutive_failure:
                self.store.append_event(task_id, "execution.circuit_breaker", {"agent": agent_config.name, "step_id": step_id, "reason": breaker_state.reason})
            elif external_upstream and prior:
                self.store.append_event(task_id, "execution.upstream_retry", {
                    "agent": agent_config.name,
                    "step_id": "agent_run:" + agent_config.name,
                    "reason": "third_party_transport_or_slow_response",
                    "prior_failures": len(prior),
                })
            receipt.associate_result(str(run_id), "adapter-result:" + str(run_id), exit_code=1)
            failure = classify_failure(exc)
            self.store.finish_agent_run(
                run_id, status, None, str(exc), latency, failure_class=failure.name,
                expected_attempt=lease_attempt,
            )
            raise
        if lease_attempt is not None and not self.store.owns_lease(task_id, lease_attempt):
            raise PermanentAdapterError("task lease lost; discard this CLI result without substitution")
        for attempt in getattr(result, "route_attempts", []):
            self.store.append_event(task_id, "agent.provider_attempt", {"agent":agent_config.name, "run_id":run_id, **attempt})
        resolved_model = getattr(result, "model", "") or agent_model
        associated = receipt.associate_result(str(run_id), "adapter-result:" + str(run_id), exit_code=0, model=resolved_model)
        self.circuit_breaker.record_step(
            task_id, "agent_run:" + agent_config.name,
            tool_calls=1, tool_results=1, exit_code=0,
        )
        run_status = "completed" if associated else "receipt_association_failed"
        self.store.finish_agent_run(
            run_id, run_status, result.output, None, result.latency_ms, expected_attempt=lease_attempt,
            receipt_meta=getattr(result, "receipt_meta", None),
        )
        result.run_id = run_id
        result.associated = associated
        result.command_hash = cmd_hash
        result.is_new_run = True
        if result.provider or result.model:
            previous_route = self.store.latest_route_resolved(result.agent)
            route_payload = {
                "agent": result.agent,
                "provider": result.provider,
                "model": result.model,
                "source": result.route_source or "static",
            }
            self.store.append_event(
                task_id,
                "agent.route_resolved",
                route_payload,
            )
            if previous_route and (
                previous_route.get("provider") != result.provider
                or previous_route.get("model") != result.model
            ):
                change = {
                    "agent": result.agent,
                    "from": {
                        "provider": previous_route.get("provider"),
                        "model": previous_route.get("model"),
                    },
                    "to": {
                        "provider": result.provider,
                        "model": result.model,
                    },
                }
                self.store.append_event(task_id, "agent.route_changed", change)
                self.store.create_notification("agent.route_changed", change, task_id=task_id)
        return result

    def _completion_committed(self, task_id: str) -> bool:
        current = self.store.get_task(task_id)
        from .experience_workflow import audit_committed
        if not current or current["status"] != "completed":
            return False
        if (self.store.get_memory_candidate(task_id)
                or json.loads(current.get('provenance_json') or '{}').get('memory_disposition') == 'value_discarded'
                or audit_committed(self.store, current)):
            return True
        # A committed preparation event owns the staged file even when the
        # candidate has not yet entered memory_candidates.
        with self.store.read_only() as conn:
            return bool(conn.execute(
                "SELECT 1 FROM events WHERE task_id=? AND event_type='memory.value_unscored' LIMIT 1",
                (task_id,),
            ).fetchone())

    def _prior_substitution(self, task_id: str) -> Optional[Dict[str, Any]]:
        """The substitution this task already made, read back from the chain.

        One substitution per task is the cap, and a frozen task resumes in a
        fresh process where the round that decided it is gone, so the event
        chain is the only record that survives. Reading it back is also what
        keeps a retried or resumed round from announcing the same cover twice.
        """
        with self.store.read_only() as conn:
            return read_prior_standby_substitution(conn, task_id)

    def _standby_substitution(
        self,
        *,
        standby: Any,
        standby_usable: bool,
        already_substituted: bool,
        workflow: Dict[str, Any],
        required_capabilities: List[str],
        needs_web: bool,
        primaries: List[Any],
        results: List[AgentResult],
        failures: List[Dict[str, Any]],
        leaked: List[str],
        budget_left: int,
    ) -> Optional[Tuple[Any, Dict[str, Any]]]:
        """The one primary the standby may cover this round, and its record.

        None for every combination where covering is forbidden. A primary that
        answered is never re-reviewed by somebody else, so only a side that
        produced no conclusion is eligible, and only when its fault came from
        outside: an internal fault, an exhausted output budget or a quarantined
        reasoning leak all keep the existing flow. Two failed primaries are not
        covered because one standby cannot pair with itself, and one
        substitution per task is the cap -- a retried or resumed round inherits
        it. A disabled or unhealthy standby has nothing to offer.

        Collaboration tasks are excluded because their roster and per-agent
        assignments are frozen by name and do not contain the standby. Tasks with
        a capability requirement are excluded because the standby runs with every
        tool switched off and cannot satisfy one.
        """
        if standby is None or not standby_usable or already_substituted:
            return None
        if workflow or required_capabilities or needs_web or leaked:
            return None
        primary_names = {agent.name for agent in primaries}
        # The standby only ever completes a pair of two distinct primaries; with
        # fewer than two enabled there is nobody for it to pair with.
        if len(primary_names) < 2:
            return None
        # Config keeps names unique and the standby out of the primaries; this
        # holds on its own so a standby can never stand in for, or pair with, a
        # primary of its own name (round-40 review).
        if str(standby.name) in primary_names:
            return None
        failed = [item for item in failures if str(item.get("agent")) in primary_names]
        if len(failed) != 1:
            return None
        failure = failed[0]
        if _is_output_budget(failure):
            return None
        if str(failure.get("failure_class")) not in _STANDBY_SUBSTITUTABLE_CLASSES:
            return None
        failed_name = str(failure.get("agent"))
        answered = [
            item
            for item in results
            if item.agent in primary_names and str(item.output or "").strip()
        ]
        # Callers put each agent in either results or failures, but this
        # function does not rely on that. If the failed side also left text it
        # counts as having answered, and an answered primary is never covered;
        # the one surviving conclusion must come from the *other* primary.
        if any(item.agent == failed_name for item in answered):
            return None
        if len(answered) != 1 or budget_left < 1:
            return None
        replaced = next(agent for agent in primaries if agent.name == str(failure.get("agent")))
        return replaced, _substitution_payload(
            replaced.name,
            standby.name,
            "external_failure",
            str(failure.get("failure_class")),
            str(failure.get("error") or ""),
        )

    def _record_substitution(
        self,
        task_id: str,
        payload: Dict[str, Any],
        *,
        model: str,
        delivered: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Write the substitution event and the user's notification, once.

        Both land before the task settles, so a settled result can never exist
        without its substitution record (B20). `delivered` stays None when the
        substitute has not been called yet, which is the case for a substitution
        decided from the health probe before dispatch; its `model` is then the
        one that probe actually used. A substitute that returned nothing reports
        no model, so the probed one is recorded and the gap stays visible in the
        failure record beside it.
        """
        record = dict(payload, model=str(model or ""))
        self.store.append_event(task_id, "standby.substituted", record)
        if record.get("reason") == "external_failure" and record.get("replaced"):
            self.store.record_agent_health(
                str(record["replaced"]),
                "external_blocked",
                failure_class=str(record.get("failure_class") or "unknown"),
                error=str(record.get("error") or "unknown"),
            )
        cause = (
            f"主后台 {record['replaced']} 本次不可用"
            f"（{record['reason']}，故障分类 {record['failure_class']}）"
        )
        if delivered is None:
            outcome = "这一侧在分派前改由备用后台补位"
        elif delivered:
            outcome = "这一侧已由备用后台补上，两份结论一起进入裁判"
        else:
            outcome = (
                "备用后台补位后也没有给出合格结论；只剩一份结论不够，"
                "任务照现有规则处理，不静默"
            )
        message = (
            f"{cause}，{outcome}"
            f"（备用后台 {record['standby']}，模型 {record['model'] or '未知'}）"
        )
        self.store.create_notification(
            "standby.substituted", {**record, "message": message}, task_id=task_id
        )
        return record

    def run_once(self, preflight_when_idle: bool = True) -> Dict[str, Any]:
        """Run one worker poll across 4 explicit lifecycle stages (W4-P2).

        1. ``_stage_preflight_and_claim``: idle refresh, release/chain gates, roster & lease.
        2. ``_stage_prepare_and_execute``: snapshot/capability gates, budget, parallel agent runs.
        3. ``_stage_cover_and_validate``: standby cover (mock-only), leak quarantine, receipt gates.
        4. ``_stage_judge_and_settle``: deterministic judge, constraint hold, atomic completion.
        """
        self.active_lease = None
        early, claim = self._stage_preflight_and_claim(preflight_when_idle)
        if early is not None:
            self.active_lease = None
            return early
        assert claim is not None
        prior_substitution = self._prior_substitution(claim["task"]["id"])
        state: Dict[str, Any] = {
            "substitution": None,
            "prior_substitution": prior_substitution,
        }

        def task_result(payload: Dict[str, Any]) -> Dict[str, Any]:
            """Every result this round returns goes through here, so every one
            names the task's cover (this attempt's, else an earlier one's)."""
            return {**payload, "standby_substitution": state["substitution"] or state["prior_substitution"]}

        try:
            early, exec_ctx = self._stage_prepare_and_execute(claim, state, task_result)
            if early is not None:
                self.active_lease = None
                return early
            assert exec_ctx is not None
            early = self._stage_cover_and_validate(claim, exec_ctx, state, task_result)
            if early is not None:
                self.active_lease = None
                return early
            outcome = self._stage_judge_and_settle(claim, exec_ctx, state, task_result)
            self.active_lease = None
            return outcome
        except LeaseLostError as exc:
            self.active_lease = None
            return task_result({
                "status": "lease_lost",
                "task_id": claim["task"]["id"],
                "error": str(exc),
            })

    def _stage_preflight_and_claim(
        self, preflight_when_idle: bool
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """Stage 1/4: Idle maintenance, release/chain verification, roster selection, and lease claim."""
        has_work = self.store.has_runnable_work()
        if not preflight_when_idle and not has_work:
            # Derived views only refresh on an already-idle, no-model cycle.
            try:
                from .workday_ledger import rebuild_view
                rebuild_view(self.store,config=self.config,only_if_dirty=True)
            except Exception:pass
            from .formal_review import check_inactivity
            try:
                check_inactivity(self.store)
            except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
                return ({"status": "idle", "formal_review_warning": str(exc)}), None
            if bool(self.config.worker.get("auto_dispatch_value_review", False)):
                blocked = self._dual_agent_side_effect_gate()
                if blocked is not None:
                    return blocked, None
                return ({
                    "status": "idle",
                    "value_review_auto_dispatch": self.dispatch_pending_value_reviews(),
                }), None
            return ({"status": "idle"}), None
        blocked = self._dual_agent_side_effect_gate()
        if blocked is not None:
            return blocked, None
        worker = self.config.worker
        self.store.recover_expired()
        # Dispatch comes from the Agent pool. Config agents are historical
        # route notes, except an all-mock roster kept for existing unit tests.
        # Standby substitution is retired: a node that already worked is simply
        # not selected, and nothing calls a fixed backend name to fill in.
        from .pool_dispatch import AWAITING_HOST, NO_INDEPENDENT, needs_review, runnable_tasks, snapshot_of, worker_roster
        pending = runnable_tasks(self.store)
        skipped = []
        roster = None
        nxt = None
        for candidate in pending:
            if not needs_review(candidate) and snapshot_of(candidate).get("workflow", {}).get("phase") != "work":
                hold = {"status": "awaiting_host", "task_id": candidate["id"], "host": True,
                        "review": "not_required", "error": AWAITING_HOST, "message": AWAITING_HOST}
            else:
                candidate_roster = worker_roster(self.config, self.store, task=candidate)
                mode = candidate_roster["mode"]
                if mode in {"pool", "mock"}:
                    # A pool vote awaiting its host is not rerun on each poll. The
                    # vote is looked up by this task's review run, so a test run of
                    # the same node (or any other purpose) cannot void it.
                    if candidate_roster.get("host") and all(
                        _reusable_run(self._review_votes(candidate["id"]).get(a.name), candidate,
                                      bool(a.raw.get("pool_node")), host_review=True)
                        for a in candidate_roster["agents"]
                    ):
                        hold = {"status": "awaiting_host", "task_id": candidate["id"], "host": True,
                                "label": candidate_roster.get("label"), "message": "等待宿主提交合格审查回执"}
                    else:
                        nxt, roster = candidate, candidate_roster
                        break
                else:
                    status = {"ask_user": "ask_user", "awaiting_host": "awaiting_host", "mock_disabled": "blocked_configuration"}.get(mode, "blocked_review_nodes")
                    message = candidate_roster.get("message") or candidate_roster.get("label") or NO_INDEPENDENT
                    if mode == "mock_disabled":message = "没有启用任何主后台 Agent；任务队列未被消费"
                    hold = {"status": status, "task_id": candidate["id"], "error": message,
                            "message": message, "host": mode == "awaiting_host", "calls": [],
                            "review_nodes": candidate_roster.get("report"), "label": candidate_roster.get("label")}
            self.store.mark_dispatch_wait(candidate["id"], hold["status"], hold.get("message") or hold.get("error") or "")
            skipped.append(hold)
        if nxt is None:
            if skipped:
                return ({**skipped[0], "skipped": skipped}), None
            roster = worker_roster(self.config, self.store)
            if roster["mode"] == "mock_disabled":
                return ({"status": "blocked_configuration", "error": "没有启用任何主后台 Agent；任务队列未被消费"}), None
            idle_result: Dict[str, Any] = {"status": "idle", "review_nodes": roster.get("report")}
            if bool(worker.get("auto_dispatch_value_review", False)):
                idle_result["value_review_auto_dispatch"] = self.dispatch_pending_value_reviews()
            return (idle_result), None
        enabled = list(roster["agents"])
        # Mock fixtures still exercise the old cover path. A real config never
        # reaches it: local CLI agents are not a dispatch list.
        if allow_legacy_standby_cover(roster["mode"]):
            standby_agents = [agent for agent in self.config.agents if agent.enabled and agent.standby]
            standby = standby_agents[0] if standby_agents else None
        else:
            standby = None
        primaries = enabled
        required = int(worker.get("minimum_successful_agents", 2))
        if roster["mode"] == "mock" and len(enabled) < required:
            return ({
                "status": "blocked_configuration",
                "error": f"启用的测试夹具只有 {len(enabled)} 个，少于 {required} 个；任务队列未被消费",
            }), None
        local_readiness = local_cli_readiness(self.config, enabled if roster["mode"] != "pool" else [])
        if not local_readiness["ok"]:
            return ({"status": "blocked_configuration", "error": "；".join(local_readiness["problems"]), "local_cli_routes": local_readiness}), None
        probed = list(enabled) + ([standby] if standby is not None else [])
        enabled_names = [agent.name for agent in probed]
        health_rows = {
            row["agent_name"]: row
            for row in self.store.agent_health(
                enabled_names=enabled_names,
                max_age_seconds=float(worker.get("health_max_age_seconds", 86400)),
            )
        }
        unhealthy = [
            {
                "agent": agent.name,
                "status": health_rows.get(agent.name, {}).get("status", "unprobed"),
                "failure_class": health_rows.get(agent.name, {}).get("failure_class"),
            }
            for agent in probed if health_rows.get(agent.name, {}).get("status") != "healthy"
        ]
        unhealthy_primaries = [
            item for item in unhealthy if standby is None or item["agent"] != standby.name
        ]
        standby_usable = standby is not None and len(unhealthy) == len(unhealthy_primaries)
        if roster["mode"] != "pool" and (health_rows or any(agent.type == "local_cli" for agent in probed)):
            # One unhealthy primary that a healthy standby can cover still yields
            # two independent conclusions; two never do, because a standby may not
            # pair with itself and the queue stays blocked instead.
            can_cover = (standby_usable and len(unhealthy_primaries) == 1
                         and coverable_health(health_rows.get(unhealthy_primaries[0]['agent'])))
            if len(unhealthy_primaries) > (1 if can_cover else 0):
                return ({
                    "status": "degraded_health",
                    "error": "后台 Agent 实际推理健康门禁未通过；任务队列未被消费",
                    "agents": unhealthy,
                }), None
        task = self.store.lease_next(int(worker["lease_seconds"]), task_id=nxt["id"])
        if not task:
            return ({"status": "idle"}), None
        self.active_lease = (str(task["id"]), int(task["attempts"]))
        return None, {
            "task": task,
            "roster": roster,
            "worker": worker,
            "enabled": enabled,
            "primaries": primaries,
            "standby": standby,
            "standby_usable": standby_usable,
            "health_rows": health_rows,
            "unhealthy_primaries": unhealthy_primaries,
            "skipped": skipped,
            "NO_INDEPENDENT": NO_INDEPENDENT,
        }

    def _stage_prepare_and_execute(
        self,
        claim: Dict[str, Any],
        state: Dict[str, Any],
        task_result: Any,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """Stage 2/4: Snapshot & capability gates, reusable-run check, budget, and parallel execution."""
        task = claim["task"]
        roster = claim["roster"]
        worker = claim["worker"]
        enabled = list(claim["enabled"])
        standby = claim["standby"]
        standby_usable = claim["standby_usable"]
        health_rows = claim["health_rows"]
        unhealthy_primaries = claim["unhealthy_primaries"]
        substitution = state["substitution"]
        prior_substitution = state["prior_substitution"]
        pool_mode = roster.get("mode") == "pool"
        try:
            _snap = verified_snapshot(task) if pool_mode else json.loads(task.get("execution_snapshot_json") or "{}")
            if pool_mode and (not isinstance(_snap, dict) or _snap.get("prompt", task["prompt"]) != task["prompt"]):
                raise ValueError("task prompt is not the frozen prompt")
        except (TypeError, ValueError, KeyError):
            if pool_mode:
                error = "冻结任务卡校验失败；请重新提交，不发送旧上下文"
                self._fail_task(task, error, extra_events=[("task.frozen_context_rejected", {"kind": "snapshot"})])
                return task_result({"status": "failed", "reason_code": "stale_frozen_context",
                                    "task_id": task["id"], "errors": [error]}), None
            _snap = {}
        try:
            validate_plan(self.config, self.store, task, _snap)
        except (ValueError, KeyError, OSError) as exc:
            self._fail_task(task, "invalid collaboration evidence: " + str(exc))
            return (task_result({"status": "failed", "task_id": task["id"], "errors": [str(exc)]})), None
        if roster.get("resume_selection"):
            self.store.append_event_for_attempt(
                task["id"],
                int(task["attempts"]),
                "task.resume_roster_selected",
                roster["resume_selection"],
            )
        workflow = _snap.get("workflow", {})
        host_review = bool(roster.get("host"))
        _req_caps = list(_snap.get("required_capabilities") or [])
        _needs_web = bool(_snap.get("needs_web")) or "native_web_search" in _req_caps
        _gate_agents = list(enabled)
        if _needs_web:
            _gate_agents, _gate_reason = web_capable_agents(_gate_agents, CapabilityRegistry(), needs_web=True)
            if not _gate_agents:
                self._fail_task(task, _gate_reason or "missing native_web_search")
                return (task_result({
                    "status": "blocked",
                    "reason": _gate_reason or "no web-capable agent",
                    "capability": "native_web_search",
                    "task_id": task["id"],
                })), None
        if _req_caps:
            _gate_agents, _missing = capable_agents(_gate_agents, CapabilityRegistry(), _req_caps)
            if not _gate_agents:
                _lacked = sorted({tok for _, toks in _missing for tok in toks})
                self._fail_task(task, "missing capability: " + ", ".join(_lacked))
                return (task_result({
                    "status": "blocked",
                    "reason": "missing capability: " + ", ".join(_lacked),
                    "capability": _lacked[0] if _lacked else "unknown",
                    "task_id": task["id"],
                })), None
        enabled = _gate_agents

        latest = self.store.latest_agent_runs(task["id"])
        runs_by_id = {str(r["id"]): r for r in self.store.task_runs(task["id"])}
        from .skill_review_gate import load_run_receipt_meta
        with self.store.read_only() as db:
            receipt_meta_by_run = load_run_receipt_meta(db, task["id"])
        try:
            frozen_record = json.loads(task.get("freeze_json") or "{}")
        except (TypeError, json.JSONDecodeError):
            frozen_record = {}
        resume_failed_agents = {
            str(item.get("agent") or item.get("node_id"))
            for item in frozen_record.get("failures", [])
            if item.get("agent") or item.get("node_id")
        }
        resumed_after_freeze = int(task.get("resume_generation") or 0) > int(
            frozen_record.get("resume_generation") or 0
        )
        if (
            standby_usable
            and len(unhealthy_primaries) == 1
            and not workflow
            and not _req_caps
            and not _needs_web
        ):
            replaced_name = str(unhealthy_primaries[0]["agent"])
            # A side that already answered this task holds a real conclusion, so
            # it is never swapped for the standby: covering a failed probe is not
            # a licence to have somebody else re-review an answer that exists.
            if (
                prior_substitution is not None
                and str(prior_substitution.get("replaced") or "") != replaced_name
            ):
                # One substitution per task: the standby already covered the
                # other primary here, and its record names that side. Covering
                # this one too would reuse a record about the wrong agent, so
                # the task freezes instead (STANDBY_POLICY: "已用过一次备用").
                return (self._freeze_for_recovery(
                    task,
                    [
                        AgentResult(agent.name, latest[agent.name]["output"],
                                    int(latest[agent.name].get("latency_ms") or 0))
                        for agent in enabled
                        if _reusable_run(latest.get(agent.name), task, bool(agent.raw.get("pool_node")),
                                         host_review=host_review)
                    ],
                    [{
                        "agent": replaced_name,
                        "error": "本任务已用过一次备用（替换 "
                        + str(prior_substitution.get("replaced") or "")
                        + "），这次不健康的是 " + replaced_name + "，不再补位",
                        "failure_class": str(unhealthy_primaries[0].get("failure_class") or "unprobed"),
                        "external": unhealthy_primaries[0].get("status") == "external_blocked",
                        # The probe already recorded this side's health; the
                        # freeze must not overwrite its error with this note.
                        "health_already_recorded": True,
                    }],
                    prior_substitution,
                )), None
            if not _reusable_run(latest.get(replaced_name), task, host_review=host_review):
                position = next(
                    index for index, agent in enumerate(enabled) if agent.name == replaced_name
                )
                enabled = enabled[:position] + [standby] + enabled[position + 1:]
                # The swap still happens on a later round -- an unhealthy primary
                # must not be dispatched -- but the cover was already announced
                # once for this task, so the earlier record is carried instead of
                # a duplicate event and notification.
                substitution = state['substitution'] = prior_substitution if prior_substitution is not None else (
                    self._record_substitution(
                        task["id"],
                        {**_substitution_payload(
                            replaced_name,
                            standby.name,
                            "health_probe_failed",
                            str(unhealthy_primaries[0].get("failure_class") or "unprobed"),
                            sanitize_diagnostic_text(
                                health_rows.get(replaced_name, {}).get("error") or "健康探针未通过"
                            ),
                        ), 'health_evidence': health_evidence(health_rows.get(replaced_name))},
                        model=str(health_rows.get(standby.name, {}).get("model") or ""),
                    )
                )
        results: List[AgentResult] = []
        errors: List[str] = []
        failures: List[Dict[str, Any]] = []
        candidates = []
        for agent in enabled:
            frozen_run_id = agent.raw.get("frozen_run_id")
            previous = runs_by_id.get(str(frozen_run_id)) if frozen_run_id else latest.get(agent.name)
            if previous is None:
                previous = latest.get(agent.name)
            prev_meta = receipt_meta_by_run.get(str(previous["id"])) if previous and previous.get("id") else None
            if _reusable_run(previous, task, bool(agent.raw.get("pool_node")), host_review=host_review, receipt_meta=prev_meta):
                reused = AgentResult(
                    agent.name, previous["output"], int(previous.get("latency_ms") or 0),
                    receipt_meta=prev_meta,
                )
                reused.run_id = previous["id"]
                reused.is_new_run = False
                results.append(reused)
            elif previous and previous["status"] == "permanent_error" and not (
                resumed_after_freeze and agent.name in resume_failed_agents
            ):
                safe_previous_error = sanitize_diagnostic_text(previous.get("error") or "unknown")
                errors.append(f"{agent.name}: 永久错误，不再重试：{safe_previous_error}")
                failure = classify_failure(previous.get("error") or "unknown")
                # The original exception is gone by now and only its text
                # survives, which is not evidence of a task-level output budget:
                # the entry stays unmarked so an environment gate is never
                # relaxed on a guess.
                failures.append(
                    _failure_record(
                        agent.name,
                        safe_previous_error,
                        None,
                        failure,
                        previous.get("failure_class"),
                    )
                )
            else:
                candidates.append(agent)

        minimum = len(workflow["agents"]) if workflow else int(worker["minimum_successful_agents"])
        if roster.get("host"):
            minimum = len(enabled)  # Pool execution target; host receipt is still required before settlement.
        if len(results) + len(candidates) < minimum:
            error = "; ".join(errors) or "可用 Agent 数不足，无法达到成功门槛"
            if results and failures:
                return (self._freeze_for_recovery(task, results, failures, substitution or prior_substitution)), None
            self._fail_task(task, error)
            return (task_result({"status": "failed", "task_id": task["id"], "errors": errors or [error]})), None

        default_budget = int(worker["max_attempts"]) * len(enabled)
        base_invocation_budget = int(worker.get("max_agent_invocations_per_task", default_budget))
        recovery_allowance = int(task.get("resume_generation") or 0) * max(
            1, len(resume_failed_agents)
        )
        invocation_budget = base_invocation_budget + recovery_allowance
        remaining_budget = max(0, invocation_budget - self.store.agent_invocation_count(task["id"]))
        needed = max(0, minimum - len(results))
        if remaining_budget < needed:
            error = f"Agent 调用预算不足：剩余 {remaining_budget}，至少需要 {needed}"
            self._fail_task(
                task,
                error,
                extra_events=[(
                    "execution.budget_exhausted",
                    {
                        "base_budget": base_invocation_budget,
                        "recovery_allowance": recovery_allowance,
                        "invocations": self.store.agent_invocation_count(task["id"]),
                        "needed": needed,
                    },
                )],
            )
            return (task_result({"status": "failed", "task_id": task["id"], "errors": [error]})), None
        candidates = candidates[:remaining_budget]

        task_context = ""
        snapshot_context = ""
        snapshot_skill_context = ""
        snapshot_agent_contexts: Dict[str, str] = {}
        memory_source_task_ids: List[str] = []
        seat_plan = {}
        pool_frozen_hits = []
        try:
            snapshot = _snap if pool_mode else json.loads(task.get("execution_snapshot_json") or "{}")
            if not isinstance(snapshot, dict):
                raise ValueError("snapshot must be an object")
            task_context = render_context(snapshot.get("task_context"))
            snapshot_context = snapshot.get("knowlp_context", "")
            snapshot_skill_context = snapshot.get("skill_context", "")
            snapshot_agent_contexts = snapshot.get("agent_memory_contexts", {})
            if not pool_mode:
                memory_source_task_ids = [
                    str(item.get("source_task_id"))
                    for item in snapshot.get("memory_hits", [])
                    if item.get("source_task_id")
                ]
        except (TypeError, ValueError) as exc:
            self._fail_task(task, "invalid frozen context: " + str(exc))
            return (task_result({"status": "failed", "task_id": task["id"], "errors": ["invalid frozen context"]})), None
        if pool_mode:
            from .experience_workflow import policy

            # The package gates ordinary historical context separately from
            # operator-provided task evidence. Audits/workflows never add old advice.
            ordinary = not workflow and policy(task)["kind"] != "audit"
            hits = snapshot.get("memory_hits", []) if ordinary else []
            try:
                if ordinary and not hits and (snapshot_context or snapshot_agent_contexts):
                    raise ValueError("旧知识上下文缺少可复核来源；请重新检索并提交")
                self.memory.verify_frozen_hits(hits)
            except (ValueError, TypeError) as exc:
                self._fail_task(task, str(exc), extra_events=[
                    ("task.frozen_context_rejected", {"kind": "memory", "rebuild_required": True}),
                ])
                return task_result({"status": "failed", "reason_code": "stale_frozen_context",
                                    "rebuild_required": True, "task_id": task["id"], "errors": [str(exc)]}), None
            pool_frozen_hits = hits
            seat_plan = {agent.name: (index, *self.memory.seat_hits(hits, index))
                         for index, agent in enumerate(enabled)}
            memory_source_task_ids = list(dict.fromkeys(
                hit["source_task_id"] for _, selected, _ in seat_plan.values()
                for hit in selected if hit.get("source_task_id")
            ))
            fallback_context = ""
        elif task.get("execution_snapshot_json"):
            fallback_context = "\n\n".join(value for value in (task_context, snapshot_skill_context, snapshot_context) if value)
        else:
            fallback_context = self.memory.retrieve(task["prompt"]) if candidates else ""
        parallelism = min(int(worker["parallelism"]), len(candidates))
        with ThreadPoolExecutor(max_workers=max(1, parallelism)) as pool:
            futures = {}
            for agent in candidates:
                raw = {**agent.raw, "task_required_capabilities":
                       sorted(set(_req_caps + (["native_web_search"] if _needs_web else [])))}
                if pool_mode:
                    index, selected, prefix = seat_plan[agent.name]
                    memory_context = (prefix + "\n" + self.memory.render_hits(selected)) if selected else ""
                    raw["seat_context"] = {"index": index, "hits": selected,
                                           "snapshot_sha256": task["execution_snapshot_hash"]}
                else:
                    memory_context = snapshot_agent_contexts.get(agent.name, snapshot_context)
                context = "\n\n".join(
                    value for value in (task_context, snapshot_skill_context, memory_context) if value
                ) or fallback_context
                effective = replace(agent, raw=raw)
                is_work = bool(workflow and workflow.get("phase") == "work")
                prompt = agent_prompt(task["prompt"], workflow, agent.name)
                from .value_scoring import value_receipt_instruction
                contract_instruction = (value_receipt_instruction(task, host_review=host_review)
                                        if agent.raw.get("pool_node") and not is_work else "")
                if contract_instruction:
                    prompt += "\n\n" + contract_instruction
                futures[pool.submit(self._run_agent, task["id"], effective, prompt, context,
                                    task["attempts"], is_work)] = agent.name
            for future in as_completed(futures):
                name = futures[future]
                try:
                    results.append(future.result())
                except Exception as exc:
                    safe_error = sanitize_diagnostic_text(exc)
                    errors.append(f"{name}: {safe_error}")
                    failures.append(_failure_record(name, safe_error, exc, classify_failure(exc)))

        if not self.store.owns_lease(task["id"], task["attempts"]):
            return (task_result({"status": "lease_lost", "task_id": task["id"],
                    "error": "Execution ownership lost; no substitution or settlement performed"})), None
        state["substitution"] = substitution
        return None, {
            "_snap": _snap,
            "workflow": workflow,
            "host_review": host_review,
            "_req_caps": _req_caps,
            "_needs_web": _needs_web,
            "enabled": enabled,
            "results": results,
            "errors": errors,
            "failures": failures,
            "minimum": minimum,
            "invocation_budget": invocation_budget,
            "task_context": task_context,
            "snapshot_context": snapshot_context,
            "snapshot_skill_context": snapshot_skill_context,
            "snapshot_agent_contexts": snapshot_agent_contexts,
            "memory_source_task_ids": memory_source_task_ids,
            "pool_frozen_hits": pool_frozen_hits,
            "fallback_context": fallback_context,
        }

    def _stage_cover_and_validate(
        self,
        claim: Dict[str, Any],
        exec_ctx: Dict[str, Any],
        state: Dict[str, Any],
        task_result: Any,
    ) -> Optional[Dict[str, Any]]:
        """Stage 3/4: Mid-round cover, reasoning-leak quarantine, retry/freeze, and receipt gates."""
        task = claim["task"]
        roster = claim["roster"]
        worker = claim["worker"]
        primaries = claim["primaries"]
        standby = claim["standby"]
        standby_usable = claim["standby_usable"]
        health_rows = claim["health_rows"]
        skipped = claim["skipped"]
        _snap = exec_ctx["_snap"]
        workflow = exec_ctx["workflow"]
        host_review = exec_ctx["host_review"]
        _req_caps = exec_ctx["_req_caps"]
        _needs_web = exec_ctx["_needs_web"]
        enabled = exec_ctx["enabled"]
        results = exec_ctx["results"]
        errors = exec_ctx["errors"]
        failures = exec_ctx["failures"]
        minimum = exec_ctx["minimum"]
        invocation_budget = exec_ctx["invocation_budget"]
        task_context = exec_ctx["task_context"]
        snapshot_context = exec_ctx["snapshot_context"]
        snapshot_skill_context = exec_ctx["snapshot_skill_context"]
        snapshot_agent_contexts = exec_ctx["snapshot_agent_contexts"]
        fallback_context = exec_ctx["fallback_context"]
        substitution = state["substitution"]
        prior_substitution = state["prior_substitution"]
        leaked = [item.agent for item in results if detect_reasoning_leak(item.output)]
        if len(results) < minimum:
            decision = self._standby_substitution(
                standby=standby,
                standby_usable=standby_usable,
                already_substituted=substitution is not None or prior_substitution is not None,
                workflow=workflow,
                required_capabilities=_req_caps,
                needs_web=_needs_web,
                primaries=primaries,
                results=results,
                failures=failures,
                leaked=leaked,
                budget_left=invocation_budget - self.store.agent_invocation_count(task["id"]),
            )
            if decision is not None:
                memory_context = snapshot_agent_contexts.get(standby.name, snapshot_context)
                context = "\n\n".join(
                    value for value in (task_context, snapshot_skill_context, memory_context) if value
                ) or fallback_context
                effective = replace(standby, raw={**standby.raw, "task_required_capabilities": list(set(_req_caps + (["native_web_search"] if _needs_web else [])))})
                standby_result: Optional[AgentResult] = None
                is_work = bool(workflow and workflow.get("phase") == "work")
                try:
                    standby_result = self._run_agent(
                        task["id"],
                        effective,
                        agent_prompt(task["prompt"], workflow, standby.name),
                        context,
                        task["attempts"],
                        is_work,
                    )
                except Exception as exc:
                    safe_error = sanitize_diagnostic_text(exc)
                    errors.append(f"{standby.name}: {safe_error}")
                    failures.append(
                        _failure_record(standby.name, safe_error, exc, classify_failure(exc))
                    )
                else:
                    results.append(standby_result)
                if not self.store.owns_lease(task["id"], task["attempts"]):
                    return task_result({"status": "lease_lost", "task_id": task["id"],
                            "error": "Execution ownership lost; no substitution or settlement performed"})
                substitution = state['substitution'] = self._record_substitution(
                    task["id"],
                    decision[1],
                    model=str(
                        (standby_result.model if standby_result is not None else "")
                        or health_rows.get(standby.name, {}).get("model")
                        or ""
                    ),
                    delivered=bool(
                        standby_result is not None and str(standby_result.output or "").strip()
                    ),
                )

        # Final scan, part 1: drop candidates whose answer still carries model
        # reasoning.  They are quarantined rather than retried because DSH picks
        # its model from a hash of the prompt, so a retry reproduces the
        # identical leak until the invocation budget burns out into a freeze.
        quarantined: List[Dict[str, Any]] = []
        clean_results: List[AgentResult] = []
        for result in results:
            signatures = detect_reasoning_leak(result.output)
            if signatures:
                quarantined.append(
                    {"agent": result.agent, "model": result.model, "signatures": signatures[:8]}
                )
            else:
                clean_results.append(result)
        if quarantined:
            results = exec_ctx['results'] = clean_results
            if len(results) < minimum:
                reason = (
                    "output_hygiene: 候选答案含未剥离的模型推理内容，已隔离且干净候选不足："
                    + ", ".join(item["agent"] for item in quarantined)
                )
                self._fail_task(
                    task,
                    reason,
                    extra_events=[("output_hygiene.quarantined", {"candidates": quarantined})],
                )
                return task_result({
                    "status": "failed",
                    "task_id": task["id"],
                    "errors": [reason],
                    "output_hygiene": quarantined,
                    "standby_substitution": substitution or prior_substitution,
                })
            self.store.append_event_for_attempt(
                task["id"], int(task["attempts"]), "output_hygiene.quarantined", {"candidates": quarantined}
            )

        if len(results) < minimum:
            if results and any(
                item.get("failure_class") == "internal_headroom" for item in failures
            ):
                return self._freeze_for_recovery(task, results, failures, substitution or prior_substitution)
            refreshed = self.store.latest_agent_runs(task["id"])
            stale_seats = {item["agent"] for item in failures if item.get("failure_class") == WORKER_SEAT_STALE}
            retryable = sum(
                1
                for agent in enabled
                if agent.name not in stale_seats
                and refreshed.get(agent.name, {}).get("status") not in {"completed", "permanent_error"}
            )
            budget_left = invocation_budget - self.store.agent_invocation_count(task["id"])
            if len(results) + retryable < minimum or budget_left < minimum - len(results):
                if results and failures:
                    return self._freeze_for_recovery(task, results, failures, substitution or prior_substitution)
                error = "; ".join(errors) or "无法达到 Agent 成功门槛"
                self._fail_task(task, error)
                return task_result({
                    "status": "failed",
                    "task_id": task["id"],
                    "errors": errors or [error],
                    "standby_substitution": substitution or prior_substitution,
                })
            base = int(worker["retry_base_seconds"])
            cap = int(worker["retry_max_seconds"])
            delay = min(cap, int(base * math.pow(2, max(0, task["attempts"] - 1))))
            if task["attempts"] >= task["max_attempts"] and results and failures:
                return self._freeze_for_recovery(task, results, failures, substitution or prior_substitution)
            status = self.store.retry_or_fail(task, "; ".join(errors) or "Agent 全部失败", delay)
            return task_result({"status": status, "task_id": task["id"], "retry_in": delay if status == "retry" else None, "errors": errors,
                    "standby_substitution": substitution or prior_substitution})

        if workflow:
            try:
                validate_plan(self.config, self.store, task, _snap)
            except (ValueError, KeyError, OSError) as exc:
                self._fail_task(task, "collaboration evidence changed during execution: " + str(exc))
                return task_result({"status": "failed", "task_id": task["id"], "errors": [str(exc)]})
        if workflow.get("phase") == "work":
            contributions = contribution_records(self.config, self.store, task["id"], workflow["agents"])
            bundle = {"phase": "work", "status": "awaiting_integration", "contributions": contributions,
                      "outputs": {item.agent: item.output for item in results}}
            payload = json.dumps(bundle, ensure_ascii=False, sort_keys=True)
            leak = detect_reasoning_leak(payload)
            if leak:
                reason = f"output_hygiene: 协作交付内容未通过最终扫描，命中特征 {leak[:5]}"
                self._fail_task(task, reason)
                return task_result({"status": "failed", "task_id": task["id"], "errors": [reason]})
            self.store.complete(
                task["id"],
                payload,
                provenance_kind="agentos_collaboration_work",
                expected_attempt=int(task["attempts"]),
                require_live_lease=True,
                extra_events=[("collaboration.work_completed", {"contributions": contributions})],
            )
            return task_result({**bundle, "status": "completed", "task_id": task["id"], "next_stage": "integration"})

        from .value_scoring import settlement_value_receipt_problem
        from .skill_review_gate import evaluate_skill_receipt, is_managed_skill_review
        pool_agents = {agent.name for agent in enabled if agent.raw.get("pool_node")}
        incomplete = [{"node_id": result.agent, "run_id": getattr(result, "run_id", None),
                       "error": problem, "verdict": "NEEDS_INFO"}
                      for result in results
                      if result.agent in pool_agents and (problem := settlement_value_receipt_problem(
                          task, result.output, host_review=host_review))]
        if not incomplete and is_managed_skill_review(task):
            # 池派工只在此处检查实际审查席。宿主补票另行核验，旧式非池任务仍逐席检查。
            for result in results:
                if roster.get("mode") == "pool" and result.agent not in pool_agents:
                    continue
                verdict = evaluate_skill_receipt(result.output, receipt_meta=getattr(result, "receipt_meta", None))
                if not verdict["ok"]:
                    incomplete.append({
                        "node_id": result.agent,
                        "run_id": getattr(result, "run_id", None),
                        "error": verdict["reason"],
                        "reason_code": verdict["reason_code"],
                        "verdict": verdict["verdict"] or "NEEDS_INFO",
                    })
        if incomplete:
            # A semantic receipt problem is repairable input, not a backend
            # outage. Freeze without changing node health or settling scores.
            frozen = self.store.freeze_task(
                task["id"],
                failure_class="needs_info",
                failures=incomplete,
                receipts=self._completed_receipt_hashes(task["id"], results),
                expected_attempt=int(task["attempts"]),
                on_frozen_events=lambda fh: [(
                    "review.needs_info",
                    {"verdict": "NEEDS_INFO", "receipts": incomplete, "freeze_hash": fh},
                )],
            )
            return task_result({"status": "needs_info", "verdict": "NEEDS_INFO",
                "task_id": task["id"], "task_status": "frozen_paused",
                "freeze_hash": frozen["freeze_hash"], "requires_explicit_resume": True,
                "receipts": incomplete})

        if roster.get("mode") == "pool":
            try:
                self.memory.verify_frozen_hits(exec_ctx["pool_frozen_hits"])
            except ValueError as exc:
                self._fail_task(task, str(exc), extra_events=[
                    ("task.frozen_context_rejected", {"kind": "memory", "rebuild_required": True}),
                ])
                return task_result({"status": "failed", "reason_code": "stale_frozen_context",
                                    "rebuild_required": True, "task_id": task["id"], "errors": [str(exc)]})
        receipt_gate_error = self._verify_settlement_receipts(task, results)
        if receipt_gate_error:
            self._fail_task(task, receipt_gate_error)
            return task_result({
                "status": "failed",
                "task_id": task["id"],
                "errors": [receipt_gate_error],
                "standby_substitution": substitution or prior_substitution,
            })

        if roster.get("host"):
            self.store.mark_dispatch_wait(task["id"], "awaiting_host", "等待宿主提交合格审查回执",
                                          expected_attempt=task["attempts"])
            return task_result({"status": "awaiting_host", "task_id": task["id"], "host": True,
                                "label": roster.get("label"), "skipped": skipped})
        state["substitution"] = substitution
        exec_ctx["results"] = results
        return None

    def _stage_judge_and_settle(
        self,
        claim: Dict[str, Any],
        exec_ctx: Dict[str, Any],
        state: Dict[str, Any],
        task_result: Any,
    ) -> Dict[str, Any]:
        """Stage 4/4: Deterministic adjudication, constraint hold, memory staging, and final settlement."""
        task = claim["task"]
        roster = claim["roster"]
        NO_INDEPENDENT = claim["NO_INDEPENDENT"]
        results = exec_ctx["results"]
        memory_source_task_ids = exec_ctx["memory_source_task_ids"]
        substitution = state["substitution"]
        prior_substitution = state["prior_substitution"]
        winner, scores = DeterministicJudge.choose(task["prompt"], results)
        breakdown = DeterministicJudge.explain(task["prompt"], results)
        detection = detect_output_constraint_state(task["prompt"])
        basis = DeterministicJudge.decision_basis(breakdown, winner)
        evidence = "\n".join(f"- {r.agent}: {scores[r.agent]:.3f}" for r in sorted(results, key=lambda item: item.agent))
        breaches = [
            f"  - {agent}: {text}"
            for agent, entry in sorted(breakdown.items())
            for text in entry["violations"]
        ]
        from .skill_review_gate import evaluate_skill_receipt, is_managed_skill_review
        from .value_scoring import receipt_verdict
        managed_skill_review = is_managed_skill_review(task)
        if managed_skill_review:
            seat_verdicts = {
                r.agent: evaluate_skill_receipt(r.output, receipt_meta=getattr(r, "receipt_meta", None))["verdict"]
                for r in sorted(results, key=lambda item: item.agent)
            }
            verdict_conflict = len(set(seat_verdicts.values())) > 1
        else:
            pool_agents = {agent.name for agent in exec_ctx["enabled"] if agent.raw.get("pool_node")}
            parsed_verdicts = {
                r.agent: receipt_verdict(r.output)
                for r in sorted(results, key=lambda item: item.agent)
                if r.agent in pool_agents
            }
            seat_verdicts = (
                parsed_verdicts
                if parsed_verdicts and all(v is not None for v in parsed_verdicts.values())
                else {}
            )
            verdict_conflict = len(set(seat_verdicts.values())) > 1
        basis_note = "；胜出只决定采用哪份正文，不代表审查结论" if (not managed_skill_review and verdict_conflict) else ""
        final = (
            f"{adjudicated_label(len(results))}\n\n"
            f"{winner.output}\n\n---\nAgentOS 裁判记录（确定性回退）\n{evidence}"
            f"\n- 判定依据：{basis}（{_DECISION_BASIS_LABEL[basis]}）{basis_note}"
            + ("\n- 违反题面输出约束：\n" + "\n".join(breaches) if breaches else "")
        )
        if managed_skill_review:
            if "FAIL" in seat_verdicts.values():
                summary_line = "、".join(f"{agent}={verdict}" for agent, verdict in seat_verdicts.items())
                final = (
                    f"【本轮双审存在有效否决（FAIL），禁止放行发布】各席结论：{summary_line}\n\n"
                    + final
                )
        elif verdict_conflict:
            summary_line = "、".join(f"{agent}={verdict}" for agent, verdict in sorted(seat_verdicts.items()))
            final = (
                f"【审查结论分歧，需要用户裁决】各席结论：{summary_line}\n\n"
                + final
            )
        if roster.get("label"):
            final = roster["label"] + "\n\n" + final
        judge_events: List[Tuple[str, Dict[str, Any]]] = [
            (
                "judge.breakdown",
                {
                    "breakdown": breakdown,
                    "constraint_detection": {
                        "status": detection.status,
                        "numeral_signal": detection.numeral_signal,
                        "no_extra_signal": detection.no_extra_signal,
                    },
                },
            ),
            (
                "judge.decided",
                {
                    "winner": winner.agent,
                    "scores": scores,
                    "successful_agents": len(results),
                    "strategy_version": 1,
                    "decision_basis": basis,
                    "restatement_task": breakdown[winner.agent]["restatement_task"],
                    "detected_constraints": breakdown[winner.agent]["constraints"],
                    "detected_constraints_by_agent": {
                        agent: entry["constraints"]
                        for agent, entry in sorted(breakdown.items())
                    },
                    "violations": {
                        agent: entry["violations"]
                        for agent, entry in sorted(breakdown.items())
                    },
                    "constraint_detection_status": detection.status,
                    "standby_substitution": substitution or prior_substitution,
                    "seat_verdicts": seat_verdicts,
                    "verdict_conflict": verdict_conflict,
                },
            ),
        ]
        # Final scan, part 2: nothing reaches tasks.result or memory staging
        # until the assembled answer is confirmed free of reasoning leakage.
        leak = detect_reasoning_leak(final)
        if leak:
            reason = f"output_hygiene: 裁判结果未通过最终扫描，命中特征 {leak[:5]}"
            self._fail_task(task, reason, extra_events=judge_events)
            return task_result({
                "status": "failed",
                "task_id": task["id"],
                "errors": [reason],
                "winner": winner.agent,
                "scores": scores,
            })
        if detection.status == "unresolved_partial":
            self.store.hold_constraint_task(
                task["id"],
                final,
                {
                    "status": detection.status,
                    "numeral_signal": detection.numeral_signal,
                    "no_extra_signal": detection.no_extra_signal,
                    "constraints": [
                        {"kind": item.kind, "detail": item.detail}
                        for item in detection.constraints
                    ],
                    "prompt_sha256": __import__("hashlib").sha256(
                        task["prompt"].encode("utf-8")
                    ).hexdigest(),
                },
                expected_attempt=int(task["attempts"]),
                extra_events=judge_events,
            )
            return task_result({
                "status": "constraint_hold",
                "task_id": task["id"],
                "winner": winner.agent,
                "scores": scores,
                "reason": "constraint_detection_miss",
                "standby_substitution": substitution or prior_substitution,
            })
        runs = self.store.task_runs(task["id"])
        evidence_sha256 = None
        audit_only = False
        try:
            from .experience_workflow import policy, complete_audit
            audit_only = policy(task)["kind"] == "audit"
            if audit_only:
                from .skill_review_gate import normalize_run_id
                selected_runs = [
                    {"agent": r.agent, "run_id": normalize_run_id(r.run_id)}
                    for r in sorted(results, key=lambda item: item.agent)
                    if normalize_run_id(getattr(r, "run_id", None))
                ]
                if is_managed_skill_review(task) and roster.get("mode") == "pool" and len(selected_runs) != len(results):
                    raise ValueError("受管技能审查缺少可绑定的运行号")
                complete_audit(
                    self.store,
                    task["id"],
                    final,
                    expected_attempt=int(task["attempts"]),
                    extra_events=judge_events,
                    selected_runs=selected_runs if len(selected_runs) == len(results) else None,
                )
            else:
                staged = self.memory.staged_path(task["id"])

                def stage_candidate():
                    nonlocal evidence_sha256
                    path = self.memory.stage_experience(
                        task["id"], task["prompt"], final, runs, skip_value_scoring=True,
                    )
                    evidence_sha256 = sha256_file(path)
                    return path

                self.store.complete_worker_with_memory_candidate(
                    task["id"], final, str(staged), stage_candidate, memory_source_task_ids,
                    expected_attempt=int(task["attempts"]),
                    extra_events=judge_events,
                )
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
            # An exception here does not say whether the transaction committed
            # (the store does maintenance after commit). Decide from the
            # database, never from the exception: a task that is completed with
            # its candidate queued must not be sent back to retry. If the state
            # cannot be read, this raises and the task stays leased.
            if not self._completion_committed(task["id"]):
                if isinstance(exc, LeaseLostError) or not self.store.owns_lease(task["id"], task["attempts"]):
                    return task_result({"status": "lease_lost", "task_id": task["id"],
                                        "error": "Execution ownership lost before settlement"})
                # The atomic Worker store call restores staged files under
                # its write lock when settlement fails.
                worker = self.config.worker
                delay = min(
                    int(worker["retry_max_seconds"]),
                    int(int(worker["retry_base_seconds"]) * math.pow(2, max(0, task["attempts"] - 1))),
                )
                error = "memory candidate staging failed: " + sanitize_diagnostic_text(str(exc))
                status = self.store.retry_or_fail(task, error, delay)
                # task_result (defined at the top of this method) adds
                # standby_substitution to every result, this one included.
                return task_result({
                    "status": status,
                    "task_id": task["id"],
                    "retry_in": delay if status == "retry" else None,
                    "errors": [error],
                })
        settled = self.store.get_task(task['id'])
        discarded = json.loads(settled.get('provenance_json') or '{}').get('memory_disposition') == 'value_discarded'
        candidate = self.store.get_memory_candidate(task['id'])
        value_status = self.store.value_candidate_status(task['id'], evidence_sha256) if evidence_sha256 else None
        review_status = ('discarded' if discarded else 'audit_only' if audit_only else
                         value_status or (candidate['status'] if candidate else 'awaiting_value_review'))
        if discarded and evidence_sha256:
            self.store.cleanup_discarded_candidate(task['id'], str(self.memory.outbox / f"{task['id']}.md"), evidence_sha256)
        return task_result({
            "status": "completed",
            "task_id": task["id"],
            "winner": winner.agent,
            "scores": scores,
            "result": settled['result'],
            "host": bool(roster.get("host")),
            "label": roster.get("label") or (NO_INDEPENDENT if roster.get("host") else None),
            "standby_substitution": substitution or prior_substitution,
            "delivery_review": {
                "status": review_status,
                "candidate_sha256": evidence_sha256 if evidence_sha256 is not None else (
                    candidate['evidence_sha256'] if candidate else None),
                "requires_explicit_user_decision": not audit_only,
            },
        })

    def _freeze_for_recovery(
        self,
        task: Dict[str, Any],
        results: List[AgentResult],
        failures: List[Dict[str, Any]],
        substitution: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Freeze the task, keep the successful side, and wait for the user.

        No peer repair job is queued and nothing is restarted. The task stays
        `frozen_paused` until an explicit `task-resume` carries this freeze hash.
        Health is recorded per failure reason, so a round that only ran out of
        output budget does not mark its whole backend unavailable -- while a real
        capacity, auth or network fault beside it still does.
        """
        priority = _freeze_priority(failures)
        frozen = self.store.freeze_task(
            task["id"],
            failure_class=str(priority.get("failure_class") or "unknown"),
            failures=failures,
            receipts=self._completed_receipt_hashes(task["id"], results),
            expected_attempt=int(task["attempts"]),
        )
        for item in failures:
            failed_agent = str(item.get("agent") or "")
            if (not failed_agent or _is_output_budget(item)
                    or item.get("failure_class") in TASK_SCOPE_FAILURES
                    or item.get("health_already_recorded") is True):
                # An exhausted output budget, refused material, or a reported
                # task block says nothing about node health on other tasks.
                continue
            self.store.record_agent_health(
                failed_agent,
                "external_blocked" if item.get("external") else "degraded",
                failure_class=str(item.get("failure_class") or "unknown"),
                error=str(item.get("error") or "unknown"),
            )
        budget_only = all(_is_output_budget(item) for item in failures)
        payload = {
            "task_id": task["id"],
            "freeze_hash": frozen["freeze_hash"],
            "failed_agent": str(priority.get("agent") or ""),
            "failure_class": priority.get("failure_class"),
            "peer_auto_repair": "retired",
        }
        if budget_only:
            payload["failure_scope"] = _OUTPUT_BUDGET_SCOPE
        self.store.create_notification("task.recovery_blocked", payload, task_id=task["id"])
        return {
            "status": "frozen_paused",
            "task_id": task["id"],
            "freeze_hash": frozen["freeze_hash"],
            "completed_agents": [result.agent for result in results],
            "failed_agents": [item.get("agent") for item in failures],
            "output_budget_exhausted": budget_only,
            "peer_auto_repair": "retired",
            "requires_explicit_resume": True,
            "standby_substitution": substitution,
        }

    def _completed_receipt_hashes(
        self, task_id: str, results: List[AgentResult]
    ) -> List[Dict[str, Any]]:
        completed_agents = {result.agent for result in results}
        latest = self.store.latest_agent_runs(task_id)
        receipts: List[Dict[str, Any]] = []
        root = self.config.runtime_dir / "receipts" / task_id
        for agent in sorted(completed_agents):
            run = latest.get(agent)
            if not run or run.get("status") != "completed":
                continue
            path = root / f"{run['id']}.json"
            if path.is_file():
                receipts.append(
                    {
                        "agent": agent,
                        "run_id": run["id"],
                        "name": path.name,
                        "sha256": sha256_file(path),
                    }
                )
        return receipts

    def _verify_settlement_receipts(
        self,
        task: Dict[str, Any],
        results: List[AgentResult],
    ) -> Optional[str]:
        if not results:
            return "receipt gate: no agent results present to verify receipts"
        task_id = str(task["id"])
        receipt_dir = self.config.runtime_dir / "receipts" / task_id
        latest_runs = self.store.latest_agent_runs(task_id)
        from .store_common import _canonical
        with self.store.read_only() as db:
            started = [json.loads(row[0]) for row in db.execute(
                "SELECT payload_json FROM events WHERE task_id=? AND event_type='agent.started'", (task_id,)
            )]
        bindings = {item.get("run_id"): item["execution"]["seat_binding"] for item in started
                    if isinstance(item, dict) and isinstance(item.get("execution"), dict)
                    and "seat_binding" in item["execution"]}

        records: List[Dict[str, Any]] = []
        for res in results:
            agent_name = res.agent
            is_new_run = getattr(res, "is_new_run", True)
            run_id = getattr(res, "run_id", None)
            if run_id is None:
                run = latest_runs.get(agent_name)
                if run:
                    run_id = run.get("id")
            if run_id is None:
                if not is_new_run:
                    continue
                return f"receipt gate: missing run_id for agent {agent_name}"

            binding = bindings.get(str(run_id))
            receipt_path = receipt_dir / f"{run_id}.json"
            if not receipt_path.is_file():
                if not is_new_run and binding is None:
                    # 没有收据的旧任务和旧数据不追溯，只管新结算
                    continue
                return f"receipt gate: receipt file missing for agent {agent_name} run {run_id}"

            try:
                receipt_store = ExecutionReceiptStore(receipt_path)
            except Exception as exc:
                return f"receipt gate: corrupt receipt file for agent {agent_name}: {exc}"

            try:
                success = receipt_store.is_success(str(run_id))
            except Exception as exc:
                return f"receipt gate: is_success check error for agent {agent_name}: {exc}"

            if not success:
                return f"receipt gate: execution receipt not successful (is_success=False) for agent {agent_name} run {run_id}"

            if not getattr(res, "associated", True):
                return f"receipt gate: associate_result failed for agent {agent_name}"

            record = receipt_store.get(str(run_id))
            if not record:
                return f"receipt gate: receipt record missing for tool_call_id {run_id}"

            if str(record.get("task_id")) != task_id:
                return f"receipt gate: task_id mismatch in receipt: {record.get('task_id')} != {task_id}"
            if str(record.get("agent")) != agent_name:
                return f"receipt gate: agent mismatch in receipt: {record.get('agent')} != {agent_name}"
            if str(record.get("tool_call_id")) != str(run_id):
                return f"receipt gate: tool_call_id mismatch in receipt: {record.get('tool_call_id')} != {run_id}"
            if not record.get("tool_result_id"):
                return f"receipt gate: missing tool_result_id in receipt for run {run_id}"
            if record.get("status") != "succeeded" or record.get("exit_code") != 0:
                return f"receipt gate: receipt status/exit_code invalid: status={record.get('status')}, exit_code={record.get('exit_code')}"

            expected_model = getattr(res, "model", "") or ""
            receipt_model = record.get("model", "")
            if expected_model and receipt_model and expected_model != receipt_model:
                return f"receipt gate: model mismatch in receipt: {receipt_model} != {expected_model}"

            if binding is not None:
                if (not isinstance(binding, dict) or binding.get("version") != 1
                        or binding.get("task_id") != task_id or binding.get("node_id") != agent_name
                        or binding.get("snapshot_sha256") != task.get("execution_snapshot_hash")
                        or binding.get("command_sha256") != record.get("command_hash")
                        or binding.get("sha256") != hashlib.sha256(_canonical({
                            key: value for key, value in binding.items() if key != "sha256"
                        }).encode()).hexdigest()):
                    return f"receipt gate: frozen seat binding mismatch for agent {agent_name}"
            expected_cmd_hash = getattr(res, "command_hash", None)
            if expected_cmd_hash and record.get("command_hash") != expected_cmd_hash:
                return f"receipt gate: command_hash mismatch in receipt for agent {agent_name}"

            # 旧收据的 command_hash 没带 Agent 和模型，同题同上下文时本来就相同；
            # 重用的旧数据不追溯，只比这次新跑的。
            if is_new_run:
                records.append(record)

        unique_agents = {r.get("agent") for r in records}
        if len(unique_agents) > 1:
            unique_hashes = {r.get("command_hash") for r in records}
            if len(unique_hashes) < len(unique_agents):
                return "receipt gate: receipts must be distinguishable across different agents"

        return None
