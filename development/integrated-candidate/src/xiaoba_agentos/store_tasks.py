"""W4-P3: EventStore task submission, lease lifecycle, agent runs, health, and freeze/resume methods."""
from __future__ import annotations

import base64
import binascii
import fcntl
import hashlib
import json
import math
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional
from zoneinfo import ZoneInfo

from .output_hygiene import detect_non_answer_markers, detect_reasoning_leak
from .task_context import validate_task_input
from .store_common import (
    LeaseLostError,
    _canonical,
    _DERIVED_SNAPSHOT_KEYS,
    _submitted_content,
    TASK_SETTLEMENT_SOURCE_STATES,
    REVIEW_STAGE_ALIASES,
    normalize_review_stage,
    REUSE_METRIC_GLOSSARY,
    _PROTECTED_PUBLIC_EVENTS,
    b19_write_boundary_reason,
    MEMORY_CANDIDATE_STATES,
    MEMORY_ACTIVE_RETRIEVAL_STATES,
    MEMORY_TERMINAL_STATES,
    terminal_reregistration_error,
    MEMORY_CANDIDATE_TRANSITIONS,
    MEMORY_PUBLICATION_READY_STATES,
    MEMORY_PUBLICATION_GATE_STATES,
    MEMORY_REVIEW_STATUS_MAP,
    LEGACY_DELIVERY_REJECTED,
    validate_memory_transition,
    CandidatePublication,
    _view_file_sha256,
)


# A single status policy shared by the read projection and the transactional
# resume/abandon gates. Historical auto-repair uses the second value.
FROZEN_TASK_STATUSES = ("frozen_paused", "resume_ready")
FROZEN_TASK_PAGE_LIMIT = 100
_FROZEN_CURSOR_MAX = 768
_FROZEN_DETAILS_LIMIT = 64 * 1024


def _frozen_task_id(value: str) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 128 and all(ord(ch) >= 32 and ch != "\x7f" for ch in value)


def _frozen_page_cursor(created_at: float, task_id: str) -> str:
    token = json.dumps([1, created_at, task_id], separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(token).decode("ascii").rstrip("=")


def _decode_frozen_page_cursor(cursor: str) -> tuple[float, str]:
    try:
        if not isinstance(cursor, str) or not 0 < len(cursor) <= _FROZEN_CURSOR_MAX:
            raise ValueError
        raw = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
        token = json.loads(raw)
        if not isinstance(token, list) or len(token) != 3 or type(token[0]) is not int or token[0] != 1:
            raise ValueError
        _, created, task_id = token
        if type(created) not in (int, float) or not math.isfinite(created) or not _frozen_task_id(task_id):
            raise ValueError
        if _frozen_page_cursor(created, task_id) != cursor:
            raise ValueError
        return float(created), task_id
    except (ValueError, TypeError, UnicodeError, OverflowError, binascii.Error):
        raise ValueError("冻结任务分页游标无效，请回到第一页。") from None


class TaskStoreMixin:
    def submit(
        self,
        prompt: str,
        max_attempts: int,
        priority: int = 0,
        snapshot: Optional[Dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
        session_id: Optional[str] = None,
        route_decision_id: Optional[str] = None,
        provenance: Optional[Dict[str, Any]] = None,
    ) -> str:
        snapshot = snapshot or {"prompt": prompt}
        # New-task backstop for SDK callers as well as the CLI. Limit this
        # policy to the raw prompt and explicitly supplied context, never to
        # historical snapshots or unrelated derived evidence/metadata.
        context = snapshot.get("task_context")
        if isinstance(context, dict):
            context = context.get("text")
        validate_task_input(prompt, context=context if isinstance(context, str) else "")
        snapshot_prompt = snapshot.get("prompt")
        if isinstance(snapshot_prompt, str) and snapshot_prompt != prompt:
            validate_task_input(snapshot_prompt)
        snapshot_json = _canonical(snapshot)
        snapshot_hash = hashlib.sha256(snapshot_json.encode("utf-8")).hexdigest()
        with self.connect() as conn:
            # Serialize the idempotency lookup with the insert.  A deferred
            # transaction lets two submitters both observe an absent key and
            # makes one of them fail on the unique index instead of replaying
            # the first task.
            conn.execute("BEGIN IMMEDIATE")
            if idempotency_key:
                existing = conn.execute(
                    "SELECT id,prompt,execution_snapshot_json FROM tasks WHERE idempotency_key=?",
                    (idempotency_key,),
                ).fetchone()
                if existing:
                    # MD2-09: a retry of the same submission gets the first task
                    # back.  A key reused for different content is a caller bug,
                    # not a retry, and must never be answered with a task that
                    # froze different input.
                    ordinary_intake_replay = idempotency_key.startswith("intake:")
                    if (
                        existing["prompt"] != prompt
                        or _submitted_content(json.loads(existing["execution_snapshot_json"] or "{}"),
                                              ordinary_intake_replay=ordinary_intake_replay)
                        != _submitted_content(snapshot, ordinary_intake_replay=ordinary_intake_replay)
                    ):
                        raise ValueError(
                            f"idempotency key {idempotency_key!r} is already used by a task "
                            "with different content; use a new key"
                        )
                    return str(existing["id"])
            now = time.time()
            if 'release_review' in snapshot:
                from .review_binding import review_seats, require, verify_snapshot
                plan = snapshot['release_review']
                verify_snapshot(plan, snapshot, prompt)
                current = review_seats(conn, list(plan['pool']), plan['authors'],
                                       plan['executors'], plan['work_task_id'], plan['host'])
                require(all(plan[k] == v for k, v in current.items()), '入队时审查资格发生变化')
            task_id = str(uuid.uuid4())
            # `strategy_version` is kept on the row as history only. Strategy
            # evolution was retired on 2026-10-11, so every new task records the
            # same value the column default already carries.
            strategy_version = 1
            conn.execute(
                "INSERT INTO tasks(id,prompt,status,priority,max_attempts,run_after,strategy_version,execution_snapshot_json,execution_snapshot_hash,execution_mode,idempotency_key,session_id,route_decision_id,provenance_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    task_id, prompt, "pending", priority, max_attempts, now, strategy_version,
                    snapshot_json, snapshot_hash, "production", idempotency_key, session_id,
                    route_decision_id, _canonical(provenance or {
                        "kind": "agentos_multi_adjudicated",
                        "status": "pending",
                    }), now, now,
                ),
            )
            self._append_event_tx(
                conn,
                task_id,
                "task.submitted",
                {
                    "priority": priority,
                    "strategy_version": strategy_version,
                    "execution_snapshot_hash": snapshot_hash,
                    "session_id": session_id,
                    "route_decision_id": route_decision_id,
                },
            )
            if snapshot.get("experience_trial"):
                from .experience_workflow import link_trial_tx
                link_trial_tx(self, conn, snapshot["experience_trial"]["source_task_id"], task_id)
        return task_id

    def recover_expired(self) -> int:
        """Recover real task leases only.

        Legacy `repair_jobs` rows are deliberately left exactly as they are: peer
        auto-repair is retired, so nothing may rewrite their status, lease or
        events. They stay readable as history.
        """
        now = time.time()
        recovered = 0
        with self.connect() as conn:
            rows = conn.execute("SELECT id FROM tasks WHERE status='running' AND lease_until IS NOT NULL AND lease_until<?", (now,)).fetchall()
            for row in rows:
                # The same expiry condition again, in the UPDATE itself: another
                # worker may have recovered this task and leased it anew since
                # the SELECT, and that live lease must not be thrown back to
                # retry (round-29 review; v1.6.4 had the same gap).
                moved = conn.execute(
                    "UPDATE tasks SET status='retry',run_after=?,lease_until=NULL,updated_at=?,last_error=? "
                    "WHERE id=? AND status='running' AND lease_until IS NOT NULL AND lease_until<?",
                    (now, now, "worker lease expired; automatically recovered", row["id"], now),
                ).rowcount
                if not moved:
                    continue
                interrupted = conn.execute("UPDATE agent_runs SET status='interrupted',error=?,finished_at=? WHERE task_id=? AND status='running'", ("worker lease expired; run outcome is unknown", now, row["id"])).rowcount
                task = conn.execute("SELECT * FROM tasks WHERE id=?", (row["id"],)).fetchone()
                exhausted = task["attempts"] >= task["max_attempts"]
                self._append_event_tx(conn, row["id"], "task.lease_recovered", {
                    "interrupted_runs": interrupted, "attempt": task["attempts"],
                    "max_attempts": task["max_attempts"],
                    "next_status": "frozen_paused" if exhausted else "retry",
                })
                if exhausted:
                    # The UPDATE above acquired the write lock and fenced stale recovery.
                    # Nothing can observe the intermediate retry row before it is frozen.
                    self._freeze_exhausted_lease_tx(conn, task, now)
                recovered += 1
            return recovered

    def expire_running_leases(self) -> int:
        """Make every leased task recoverable on the next poll (manual/test helper).

        Long-running Workers MUST use release_task_lease(task_id, attempt) instead
        so one Worker's fault never expires another concurrent run's live lease.
        """
        now = time.time()
        with self.connect() as conn:
            return conn.execute(
                "UPDATE tasks SET lease_until=? WHERE status='running' AND (lease_until IS NULL OR lease_until>?)",
                (now - 1, now - 1),
            ).rowcount

    def release_task_lease(self, task_id: str, expected_attempt: int) -> int:
        """R10: Expire ONLY the lease held by this exact (task_id, attempt)."""
        now = time.time()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            return conn.execute(
                "UPDATE tasks SET lease_until=? "
                "WHERE id=? AND status='running' AND attempts=? "
                "AND (lease_until IS NULL OR lease_until>?)",
                (now - 1, task_id, int(expected_attempt), now - 1),
            ).rowcount

    def append_event_for_attempt(
        self,
        task_id: str,
        expected_attempt: int,
        event_type: str,
        payload: Dict[str, Any],
    ) -> str:
        """R1: Append a task event only while (task_id, expected_attempt) still holds a live lease."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not self._lease_live_tx(conn, task_id, int(expected_attempt)):
                raise LeaseLostError(f"task {task_id!r} lease lost before recording {event_type}")
            return self._append_event_tx(conn, task_id, event_type, payload)

    def has_runnable_work(self) -> bool:
        """Cheap read-only check: is there anything a worker poll could act on?

        Covers runnable tasks and expired task leases that need recovery.
        `repair_jobs` is excluded on purpose -- peer auto-repair is retired, so a
        legacy row still marked pending or running is history, not work, and must
        not keep a worker reporting busy forever. Frozen tasks are excluded too:
        only an explicit `task-resume` makes them runnable again.
        """
        now = time.time()
        with self.read_only() as conn:
            return bool(conn.execute(
                "SELECT 1 FROM tasks WHERE (status IN ('pending','retry') AND run_after<=?) "
                "OR (status='running' AND lease_until IS NOT NULL AND lease_until<?) LIMIT 1",
                (now, now),
            ).fetchone())

    def owns_lease(self, task_id: str, attempt: int) -> bool:
        with self.read_only() as conn:
            return self._lease_live_tx(conn, task_id, attempt)

    def current_lease_until(self, task_id: str, attempt: int) -> Optional[float]:
        """Read-only lease expiry for this attempt, so pacing can ask "how much is left"
        without writing a `task.lease_renewed` event the way renew_lease does."""
        with self.read_only() as conn:
            row = conn.execute(
                "SELECT lease_until FROM tasks WHERE id=? AND status='running' AND attempts=?",
                (task_id, attempt),
            ).fetchone()
        return None if row is None else row["lease_until"]

    def renew_lease(self, task_id: str, attempt: int, lease_seconds: float) -> bool:
        """Only the current, unexpired attempt may extend its own lease."""
        with self.connect() as conn:
            # The clock is read after the write lock is held: a time taken before
            # waiting on another writer could still call an already expired lease
            # unexpired and renew it (round-40 review).
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            changed = conn.execute(
                "UPDATE tasks SET lease_until=?,updated_at=? WHERE id=? AND status='running' "
                "AND attempts=? AND lease_until>?",
                (now + lease_seconds, now, task_id, attempt, now),
            ).rowcount
            if changed:
                self._append_event_tx(conn, task_id, "task.lease_renewed", {"attempt": attempt})
            return bool(changed)

    def record_task_participant(self, task_id: str, actor_id: str, role: str) -> None:
        from .task_participants import record_participant
        record_participant(self, task_id, actor_id, role)

    def mark_dispatch_wait(self, task_id: str, status: str, reason: str, expected_attempt=None) -> None:
        """A visible hold without consuming a retry; release only our own lease.

        Unchanged waiting status/reason is a no-op: avoid write-lock churn while
        Worker polls awaiting_host / ask_user / blocked_review_nodes.
        """
        message = status + ': ' + reason
        with self.read_only() as conn:
            peek = conn.execute(
                'SELECT status,last_error,lease_until FROM tasks WHERE id=?', (task_id,)
            ).fetchone()
            if (peek and peek['status'] == 'pending' and peek['last_error'] == message
                    and peek['lease_until'] is None):
                return
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT status,attempts,last_error,lease_until FROM tasks WHERE id=?', (task_id,)).fetchone()
            if not row or row['status'] not in {'pending','retry','running'}:raise ValueError('任务不在可等待状态')
            if row['status']=='running' and (expected_attempt != row['attempts'] or not self._lease_live_tx(conn, task_id, expected_attempt)):
                raise LeaseLostError('执行权已失效')
            if row['status'] == 'pending' and row['last_error'] == message and row['lease_until'] is None:
                return
            conn.execute("UPDATE tasks SET status='pending',lease_until=NULL,last_error=?,updated_at=? WHERE id=?", (message,time.time(),task_id))
            if row['last_error'] != message:
                self._append_event_tx(conn, task_id, 'task.dispatch_wait', {'status': status, 'reason': reason})

    def _lease_live_tx(self, conn, task_id, attempt):
        return bool(conn.execute(
            "SELECT 1 FROM tasks WHERE id=? AND status='running' AND attempts=? AND lease_until>?",
            (task_id, attempt, time.time()),
        ).fetchone())

    def lease_next(self, lease_seconds: int, task_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            # Read the clock only after waiting for the writer lock.  A clock
            # value captured before the wait can produce a lease that is
            # already expired by the time this method returns.
            now = time.time()
            sql = (
                "SELECT * FROM tasks WHERE status IN ('pending','retry') AND run_after<=?"
                + (" AND id=?" if task_id else "")
                + " ORDER BY priority DESC, created_at ASC LIMIT 1"
            )
            while True:
                row = conn.execute(sql, (now, task_id) if task_id else (now,)).fetchone()
                if not row:
                    return None
                if row["attempts"] < row["max_attempts"]:
                    break
                # An older release may have left an exhausted row queued. Only
                # normalize it when selected for a new lease; leave ordinary
                # dispatch waits (e.g. host backfill) to the scheduler.
                self._freeze_exhausted_lease_tx(conn, row, now)
            attempts = row["attempts"] + 1
            lease_until = now + lease_seconds
            conn.execute("UPDATE tasks SET status='running',attempts=?,lease_until=?,updated_at=? WHERE id=?", (attempts, lease_until, now, row["id"]))
            self._append_event_tx(conn, row["id"], "task.leased", {"attempt": attempts})
            result = dict(row)
            result.update({"attempts": attempts, "status": "running", "lease_until": lease_until, "updated_at": now})
            return result

    def start_agent_run(self, task_id: str, agent_name: str, metadata: Optional[Dict[str, Any]] = None,
                        *, expected_attempt: Optional[int] = None) -> str:
        run_id = str(uuid.uuid4())
        with self.connect() as conn:
            if expected_attempt is not None:
                conn.execute("BEGIN IMMEDIATE")
                if not self._lease_live_tx(conn, task_id, expected_attempt):
                    raise LeaseLostError("task lease lost before agent run")
                binding = (metadata or {}).get("seat_binding")
                if binding is not None:
                    from .pool_dispatch import pool_source_fingerprint
                    from .pool_faults import stale_worker_seat

                    row = conn.execute(
                        "SELECT execution_snapshot_hash, execution_snapshot_json FROM tasks WHERE id=?", (task_id,)
                    ).fetchone()
                    source_row = conn.execute("SELECT data FROM ri_sources WHERE id=?", (agent_name,)).fetchone()
                    root_row = conn.execute(
                        "SELECT payload_json FROM events WHERE event_type='agent_pool.workspace_bound' ORDER BY rowid DESC LIMIT 1"
                    ).fetchone()
                    try:
                        source = json.loads(source_row[0]) if source_row else {}
                        node = source.get("node") or {}
                        root = json.loads(root_row[0])["root"] if root_row else self.path.parent / "agent-workspaces"
                        exact = {key: value for key, value in binding.items() if key != "sha256"}
                        if (binding["version"] != 1 or binding["task_id"] != task_id or binding["node_id"] != agent_name
                                or binding["attempt"] != expected_attempt or binding["snapshot_sha256"] != row[0]
                                or hashlib.sha256(row[1].encode()).hexdigest() != row[0]
                                or binding["sha256"] != hashlib.sha256(_canonical(exact).encode()).hexdigest()
                                or not node.get("enabled") or node.get("removed")
                                or node.get("test_running") or node.get("interface") != "cli"
                                or binding["workspace_sha256"] != hashlib.sha256(str(root).encode()).hexdigest()
                                or binding["pool_source_sha256"] != pool_source_fingerprint(source)):
                            raise ValueError("stale binding")
                    except (KeyError, TypeError, ValueError, AttributeError, OSError, RuntimeError):
                        raise stale_worker_seat() from None
            conn.execute(
                "INSERT INTO agent_runs(id,task_id,agent_name,status,created_at) VALUES(?,?,?,?,?)",
                (run_id, task_id, agent_name, "running", time.time()),
            )
            payload = {"agent": agent_name, "run_id": run_id}
            if metadata and "pool_source_ref" in metadata:
                from .pool_faults import cooldown
                if cooldown(conn, agent_name):
                    from .adapters import PermanentAdapterError
                    raise PermanentAdapterError("节点冷却中，请在监看中心复核后测活")
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='ri_sources'").fetchone():
                source = conn.execute('SELECT data FROM ri_sources WHERE id=?',(agent_name,)).fetchone()
                if source:
                    node = json.loads(source[0]).get('node') or {}
                    payload['workday_identity'] = {'agent':node.get('agent') or agent_name,
                                                   'model':(metadata or {}).get('configured_model') or node.get('model') or '未记录'}
            if metadata:
                from .task_scores import capture_pool
                execution = dict(metadata)
                frozen = capture_pool(conn, agent_name, execution.get('purpose'))
                if frozen:
                    if 'configured_model' in execution:
                        frozen['model']=execution['configured_model']
                    if 'pool_source_ref' in execution:
                        # Keep the stable source reference aligned with caller
                        # bindings without replacing the executable identity.
                        frozen['source_ref']=execution['pool_source_ref']
                    execution['pool_score'] = frozen
                payload["execution"] = execution
            self._append_event_tx(conn, task_id, "agent.started", payload)
        return run_id

    def finish_agent_run(
        self,
        run_id: str,
        status: str,
        output: Optional[str],
        error: Optional[str],
        latency_ms: int,
        failure_class: Optional[str] = None,
        *,
        expected_attempt: Optional[int] = None,
    ) -> None:
        with self.connect() as conn:
            if expected_attempt is not None:
                conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT task_id,agent_name,status FROM agent_runs WHERE id=?", (run_id,)).fetchone()
            if not row:
                raise KeyError(run_id)
            if expected_attempt is not None and (
                row["status"] != "running" or not self._lease_live_tx(conn, row["task_id"], expected_attempt)
            ):
                raise LeaseLostError("task lease lost before agent run settlement")
            conn.execute(
                "UPDATE agent_runs SET status=?,output=?,error=?,failure_class=?,latency_ms=?,finished_at=? WHERE id=?",
                (status, output, error, failure_class, latency_ms, time.time(), run_id),
            )
            receipt_path = self.path.parent / 'receipts' / row['task_id'] / (run_id+'.json')
            receipt_reference = {}
            from .pool_faults import LABELS
            pool_detail = {"pool_failure_code": failure_class} if failure_class in LABELS else {}
            receipt_sha256 = _view_file_sha256(receipt_path)
            if receipt_sha256:
                receipt_reference = {'receipt_path':str(receipt_path), 'receipt_file_sha256':receipt_sha256}
            self._append_event_tx(
                conn,
                row["task_id"],
                "agent.finished",
                {"agent": row["agent_name"], "run_id": run_id, "status": status, "latency_ms": latency_ms, **receipt_reference, **pool_detail,
                 "receipt_sha256": hashlib.sha256(
                     json.dumps({'output':output,'status':status},ensure_ascii=False,sort_keys=True,
                                separators=(',',':'),allow_nan=False).encode()).hexdigest()},
            )

    def complete(self, task_id: str, result: str, provenance_kind: str = "agentos_multi_adjudicated",
                 expected_attempt: Optional[int] = None, *, require_live_lease: bool = False,
                 extra_events: Optional[Iterable[tuple[str, Dict[str, Any]]]] = None) -> None:
        if expected_attempt is None:
            raise TypeError("complete() 必须传入 expected_attempt；手动结算请用 complete_manually()")
        provenance = {
            "kind": provenance_kind,
            "status": "completed",
            "result_sha256": hashlib.sha256(result.encode()).hexdigest(),
        }
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute("SELECT status,attempts,lease_until FROM tasks WHERE id=?", (task_id,)).fetchone()
            if current is None:
                raise KeyError(task_id)
            now = time.time()
            if require_live_lease:
                if (current["status"] != "running" or int(current["attempts"]) != int(expected_attempt)
                        or current["lease_until"] is None or float(current["lease_until"]) <= now):
                    raise LeaseLostError(f"task {task_id!r} Worker attempt or live lease was lost before completion")
                changed = conn.execute(
                    "UPDATE tasks SET status='completed',result=?,provenance_json=?,last_error=NULL,lease_until=NULL,updated_at=? "
                    "WHERE id=? AND status='running' AND attempts=? AND lease_until>?",
                    (result, _canonical(provenance), now, task_id, int(expected_attempt), now),
                ).rowcount
                if changed != 1:
                    raise LeaseLostError(f"task {task_id!r} Worker attempt or live lease was lost before completion")
            else:
                if int(current["attempts"]) != int(expected_attempt):
                    raise LeaseLostError(f"task {task_id!r} 旧尝试不能结算任务")
                if current["status"] not in TASK_SETTLEMENT_SOURCE_STATES:
                    raise ValueError(
                        f"task {task_id!r} cannot complete from status {current['status']!r}"
                    )
                changed = conn.execute(
                    "UPDATE tasks SET status='completed',result=?,provenance_json=?,last_error=NULL,lease_until=NULL,updated_at=? "
                    "WHERE id=? AND status IN ('pending','running')",
                    (result, _canonical(provenance), now, task_id),
                ).rowcount
                if changed != 1:
                    raise RuntimeError(f"task {task_id!r} completion update affected {changed} rows")
            for event_type, event_payload in (extra_events or ()):
                self._append_event_tx(conn, task_id, event_type, event_payload)
            self._append_event_tx(conn, task_id, "task.completed", {"result_sha256": hashlib.sha256(result.encode()).hexdigest()})

    def complete_manually(self, task_id: str, result: str, provenance_kind: str = "host_manual") -> None:
        """User or host settlement. Does not check expected_attempt."""
        provenance = {
            "kind": provenance_kind,
            "status": "completed",
            "result_sha256": hashlib.sha256(result.encode()).hexdigest(),
            "manual": True,
        }
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute("SELECT status,attempts,execution_snapshot_json FROM tasks WHERE id=?", (task_id,)).fetchone()
            if current is None:
                raise KeyError(task_id)
            if json.loads(current["execution_snapshot_json"] or "{}").get("review_context"):
                raise ValueError("本任务必须经 task-host-complete 提交绑定回执")
            if current["status"] not in TASK_SETTLEMENT_SOURCE_STATES:
                raise ValueError(
                    f"task {task_id!r} cannot complete from status {current['status']!r}"
                )
            now = time.time()
            changed = conn.execute(
                "UPDATE tasks SET status='completed',result=?,provenance_json=?,last_error=NULL,lease_until=NULL,updated_at=? "
                "WHERE id=? AND status IN ('pending','running')",
                (result, _canonical(provenance), now, task_id),
            ).rowcount
            if changed != 1:
                raise RuntimeError(f"task {task_id!r} completion update affected {changed} rows")
            self._append_event_tx(conn, task_id, "task.completed", {"result_sha256": hashlib.sha256(result.encode()).hexdigest(), "manual": True})

    def retry_or_fail(self, task: Dict[str, Any], error: str, delay_seconds: int) -> str:
        expected_attempt = task.get("attempts")
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute(
                "SELECT status,attempts,max_attempts,lease_until FROM tasks WHERE id=?",
                (task["id"],),
            ).fetchone()
            if current is None:
                raise KeyError(task["id"])
            if current["status"] != "running":
                raise LeaseLostError(
                    f"task {task['id']!r} cannot retry or fail from status {current['status']!r}"
                )
            if expected_attempt is not None and int(current["attempts"]) != int(expected_attempt):
                raise LeaseLostError(
                    f"task {task['id']!r} stale attempt {expected_attempt} cannot retry or fail active attempt {current['attempts']}"
                )
            now = time.time()
            if current["lease_until"] is None or float(current["lease_until"]) <= now:
                raise LeaseLostError(f"task {task['id']!r} lease is no longer valid")
            # The worker's task dictionary is a snapshot.  Exhaustion must use
            # the row locked above so an old attempts/max_attempts pair cannot
            # resurrect or prematurely fail a task.
            exhausted = int(current["attempts"]) >= int(current["max_attempts"])
            status = "failed" if exhausted else "retry"
            if expected_attempt is not None:
                changed = conn.execute(
                    "UPDATE tasks SET status=?,run_after=?,lease_until=NULL,last_error=?,updated_at=? "
                    "WHERE id=? AND status='running' AND attempts=? AND lease_until>?",
                    (status, now if exhausted else now + delay_seconds, error[:4000], now, task["id"], int(expected_attempt), now),
                ).rowcount
            else:
                changed = conn.execute(
                    "UPDATE tasks SET status=?,run_after=?,lease_until=NULL,last_error=?,updated_at=? "
                    "WHERE id=? AND status='running' AND lease_until>?",
                    (status, now if exhausted else now + delay_seconds, error[:4000], now, task["id"], now),
                ).rowcount
            if changed != 1:
                raise LeaseLostError(f"task {task['id']!r} retry update affected {changed} rows")
            self._append_event_tx(conn, task["id"], f"task.{status}", {"delay_seconds": 0 if exhausted else delay_seconds, "error": error[:500]})
        return status

    def fail(self, task_id: str, error: str, expected_attempt: Optional[int] = None, *,
             require_live_lease: bool = False,
             extra_events: Optional[Iterable[tuple[str, Dict[str, Any]]]] = None) -> str:
        if expected_attempt is None:
            raise TypeError("fail() 必须传入 expected_attempt；手动结算请用 fail_manually()")
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute("SELECT status,attempts,lease_until FROM tasks WHERE id=?", (task_id,)).fetchone()
            if current is None:
                raise KeyError(task_id)
            now = time.time()
            if require_live_lease:
                if (current["status"] != "running" or int(current["attempts"]) != int(expected_attempt)
                        or current["lease_until"] is None or float(current["lease_until"]) <= now):
                    raise LeaseLostError(f"task {task_id!r} Worker attempt or live lease was lost before failure settlement")
                changed = conn.execute(
                    "UPDATE tasks SET status='failed',run_after=?,lease_until=NULL,last_error=?,updated_at=? "
                    "WHERE id=? AND status='running' AND attempts=? AND lease_until>?",
                    (now, error[:4000], now, task_id, int(expected_attempt), now),
                ).rowcount
                if changed != 1:
                    raise LeaseLostError(f"task {task_id!r} Worker attempt or live lease was lost before failure settlement")
            else:
                if int(current["attempts"]) != int(expected_attempt):
                    raise LeaseLostError(f"task {task_id!r} 旧尝试不能结算任务")
                if current["status"] not in TASK_SETTLEMENT_SOURCE_STATES:
                    raise ValueError(
                        f"task {task_id!r} cannot fail from status {current['status']!r}"
                    )
                changed = conn.execute(
                    "UPDATE tasks SET status='failed',run_after=?,lease_until=NULL,last_error=?,updated_at=? "
                    "WHERE id=? AND status IN ('pending','running')",
                    (now, error[:4000], now, task_id),
                ).rowcount
                if changed != 1:
                    raise RuntimeError(f"task {task_id!r} failure update affected {changed} rows")
            for event_type, event_payload in (extra_events or ()):
                self._append_event_tx(conn, task_id, event_type, event_payload)
            self._append_event_tx(conn, task_id, "task.failed", {"delay_seconds": 0, "error": error[:500]})
        return "failed"

    def fail_manually(self, task_id: str, error: str) -> str:
        """User or host settlement. Does not check expected_attempt."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
            if current is None:
                raise KeyError(task_id)
            if current["status"] not in TASK_SETTLEMENT_SOURCE_STATES:
                raise ValueError(
                    f"task {task_id!r} cannot fail from status {current['status']!r}"
                )
            now = time.time()
            changed = conn.execute(
                "UPDATE tasks SET status='failed',run_after=?,lease_until=NULL,last_error=?,updated_at=? "
                "WHERE id=? AND status IN ('pending','running')",
                (now, error[:4000], now, task_id),
            ).rowcount
            if changed != 1:
                raise RuntimeError(f"task {task_id!r} failure update affected {changed} rows")
            self._append_event_tx(conn, task_id, "task.failed", {"delay_seconds": 0, "error": error[:500], "manual": True})
        return "failed"

    def record_agent_health(
        self,
        agent_name: str,
        status: str,
        *,
        failure_class: Optional[str] = None,
        error: Optional[str] = None,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if status not in {"unknown", "healthy", "degraded", "repairing", "external_blocked"}:
            raise ValueError("invalid agent health status")
        now = time.time()
        details_json = _canonical(details or {})
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO agent_health(
                       agent_name,status,failure_class,error,provider,model,details_json,last_probe_at,updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(agent_name) DO UPDATE SET
                       status=excluded.status,failure_class=excluded.failure_class,error=excluded.error,
                       provider=excluded.provider,model=excluded.model,details_json=excluded.details_json,
                       last_probe_at=excluded.last_probe_at,updated_at=excluded.updated_at""",
                (
                    agent_name, status, failure_class, (error or "")[:2000] or None,
                    provider, model, details_json, now, now,
                ),
            )
            self._append_event_tx(
                conn,
                None,
                "health.agent_probe",
                {
                    "agent": agent_name,
                    "status": status,
                    "failure_class": failure_class,
                    "provider": provider,
                    "model": model,
                },
            )
            return dict(conn.execute("SELECT * FROM agent_health WHERE agent_name=?", (agent_name,)).fetchone())

    def agent_health(
        self,
        *,
        enabled_names: Optional[Iterable[str]] = None,
        max_age_seconds: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        with self.read_only() as conn:
            rows = [dict(row) for row in conn.execute("SELECT * FROM agent_health ORDER BY agent_name")]
        if enabled_names is not None:
            allowed = set(enabled_names)
            rows = [row for row in rows if row.get("agent_name") in allowed]
        if max_age_seconds is not None:
            cutoff = time.time() - float(max_age_seconds)
            rows = [row for row in rows if float(row.get("last_probe_at") or 0) >= cutoff]
        return rows

    def freeze_task(
        self,
        task_id: str,
        *,
        failure_class: str,
        failures: List[Dict[str, Any]],
        receipts: Optional[List[Dict[str, Any]]] = None,
        expected_attempt: Optional[int] = None,
        extra_events: Optional[Iterable[tuple[str, Dict[str, Any]]]] = None,
        on_frozen_events: Optional[Any] = None,
    ) -> Dict[str, Any]:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            task = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not task:
                raise KeyError(task_id)
            if expected_attempt is not None:
                if (task["status"] != "running" or int(task["attempts"]) != int(expected_attempt)
                        or task["lease_until"] is None or float(task["lease_until"]) <= now):
                    raise LeaseLostError(f"task {task_id!r} Worker attempt or live lease was lost before freeze")
            if task["status"] in {"completed", "failed"}:
                raise ValueError("terminal task cannot be frozen")
            return self._freeze_task_tx(
                conn, task, now, failure_class=failure_class, failures=failures,
                receipts=receipts, expected_attempt=expected_attempt, extra_events=extra_events,
                on_frozen_events=on_frozen_events,
            )

    def _freeze_exhausted_lease_tx(self, conn, task, now: float) -> Dict[str, Any]:
        """Bound automatic attempts without discarding this task's evidence."""
        reason = (
            f"任务租约尝试次数已用完（{task['attempts']}/{task['max_attempts']}），"
            "已暂停；核对任务后可按冻结哈希显式恢复"
        )
        return self._freeze_task_tx(
            conn, task, now, failure_class="lease_attempt_budget_exhausted",
            # This is a Worker failure, not evidence that a node is unhealthy.
            failures=[{"error": reason}], capture_receipts=True,
            extra_events=[("task.lease_attempt_budget_exhausted", {
                "attempts": task["attempts"], "max_attempts": task["max_attempts"],
                "prior_status": task["status"],
            })],
        )

    def _recovery_receipt_hashes(self, task_id: str, completed: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        # Receipts are relative to runtime_dir, i.e. the parent of the DB.
        root = self.path.parent / "receipts"
        directory = root / task_id
        if Path(task_id).name != task_id or task_id in {".", ".."} or root.is_symlink() or directory.is_symlink():
            return []
        receipts = []
        for item in completed:
            run_id = str(item["run_id"])
            if Path(run_id).name != run_id or run_id in {".", ".."}:
                continue
            path = directory / f"{run_id}.json"
            try:
                if path.is_symlink() or not path.is_file():
                    continue  # Historical runs can have DB evidence only.
                digest = hashlib.sha256()
                with path.open("rb") as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(chunk)
            except OSError:
                # An inaccessible receipt must not leave the task endlessly
                # runnable. Keep its database output and normal receipt gates.
                continue
            receipts.append({"agent": item["agent"], "run_id": run_id,
                             "name": path.name, "sha256": digest.hexdigest()})
        return receipts

    def _freeze_task_tx(
        self, conn, task, now: float, *, failure_class, failures, receipts=None,
        expected_attempt=None, extra_events=None, on_frozen_events=None, capture_receipts=False,
    ) -> Dict[str, Any]:
        """Persist the freeze record on the caller's existing write transaction."""
        task_id = task["id"]
        runs = conn.execute(
            """SELECT id,agent_name,status,output,latency_ms,failure_class,error,finished_at
               FROM agent_runs WHERE task_id=? ORDER BY created_at""",
            (task_id,),
        ).fetchall()
        completed = [
            {
                "run_id": row["id"],
                "agent": row["agent_name"],
                "output_sha256": hashlib.sha256(str(row["output"] or "").encode()).hexdigest(),
                "latency_ms": row["latency_ms"],
                "finished_at": row["finished_at"],
            }
            for row in runs if row["status"] == "completed" and row["output"]
        ]
        if capture_receipts:
            receipts = self._recovery_receipt_hashes(task_id, completed)
        provider_events = [
            {
                "sequence": int(row["sequence"]),
                "event_id": row["event_id"],
                "event_hash": row["event_hash"],
            }
            for row in conn.execute(
                """SELECT sequence,event_id,event_hash FROM events
                   WHERE task_id=? AND event_type='agent.provider_attempt'
                   ORDER BY sequence""",
                (task_id,),
            )
        ]
        payload = {
            "version": 2,
            "task_id": task_id,
            "execution_snapshot_hash": task["execution_snapshot_hash"],
            "resume_generation": int(task["resume_generation"] or 0),
            "completed_runs": completed,
            "execution_receipts": receipts or [],
            "provider_attempt_events": provider_events,
            "failures": failures,
            "failure_class": failure_class,
            "frozen_at": now,
        }
        if capture_receipts:
            payload["lease_budget"] = {
                "attempts": task["attempts"], "max_attempts": task["max_attempts"],
            }
        payload_json = _canonical(payload)
        freeze_hash = hashlib.sha256(payload_json.encode()).hexdigest()
        error = "; ".join(
            f"{item.get('agent', 'unknown')}: {item.get('error', 'unknown')}" for item in failures
        )[:4000]
        if expected_attempt is not None:
            changed = conn.execute(
                """UPDATE tasks SET status='frozen_paused',freeze_json=?,freeze_hash=?,failure_class=?,
                       last_error=?,lease_until=NULL,updated_at=?
                   WHERE id=? AND status='running' AND attempts=? AND lease_until>?""",
                (payload_json, freeze_hash, failure_class, error, now, task_id, int(expected_attempt), now),
            ).rowcount
            if changed != 1:
                raise LeaseLostError(f"task {task_id!r} Worker attempt or live lease was lost before freeze")
        else:
            conn.execute(
                """UPDATE tasks SET status='frozen_paused',freeze_json=?,freeze_hash=?,failure_class=?,
                       last_error=?,lease_until=NULL,updated_at=? WHERE id=?""",
                (payload_json, freeze_hash, failure_class, error, now, task_id),
            )
        self._append_event_tx(
            conn,
            task_id,
            "task.frozen",
            {
                "freeze_hash": freeze_hash,
                "execution_snapshot_hash": task["execution_snapshot_hash"],
                "completed_agents": [item["agent"] for item in completed],
                "failure_class": failure_class,
            },
        )
        for event_type, event_payload in (extra_events or ()):
            self._append_event_tx(conn, task_id, event_type, event_payload)
        if on_frozen_events is not None:
            for event_type, event_payload in on_frozen_events(freeze_hash):
                self._append_event_tx(conn, task_id, event_type, event_payload)
        return {"task_id": task_id, "status": "frozen_paused", "freeze_hash": freeze_hash, **payload}

    @staticmethod
    def _verify_frozen_record_integrity(task: sqlite3.Row) -> Dict[str, Any]:
        """Parse and verify the immutable parts shared by resume and abandon."""
        try:
            frozen = json.loads(task["freeze_json"] or "{}")
        except json.JSONDecodeError as exc:
            raise ValueError("invalid frozen task record") from exc
        if not isinstance(frozen, dict):
            raise ValueError("invalid frozen task record")
        actual_snapshot_hash = hashlib.sha256(
            str(task["execution_snapshot_json"] or "").encode("utf-8")
        ).hexdigest()
        if (
            frozen.get("execution_snapshot_hash") != task["execution_snapshot_hash"]
            or actual_snapshot_hash != task["execution_snapshot_hash"]
        ):
            raise ValueError("execution snapshot changed while task was frozen")
        calculated_freeze_hash = hashlib.sha256(_canonical(frozen).encode()).hexdigest()
        if calculated_freeze_hash != task["freeze_hash"]:
            raise ValueError("frozen task record hash mismatch")
        return frozen

    def resume_task(
        self,
        task_id: str,
        expected_freeze_hash: Optional[str] = None,
        receipt_root: Optional[Path] = None,
        *,
        enabled_names: Iterable[str],
        health_max_age_seconds: float,
        retested_nodes: Optional[Dict[str, float]] = None,
        explicit_substitutes: Optional[Iterable[str]] = None,
    ) -> Dict[str, Any]:
        """Resume a frozen task on the user's explicit instruction, and only then.

        Accepts a newly frozen task (`frozen_paused`) as well as a legacy
        `resume_ready` row left behind by the retired auto-repair. Neither ever
        resumes itself, and neither resumes without the caller presenting the
        freeze hash. Every recorded hash is re-verified before anything moves, and
        a failed side with a node-scoped or unknown fault must hold a real
        `healthy` probe that is still enabled and inside the configured window.
        A known task-scoped block needs no new node test just because the task
        froze; the Worker still validates current seat and input bindings.
        `enabled_names` and `health_max_age_seconds` are required so callers
        cannot skip the health gate. When the gate applies to a pool node with
        no probe row, an attested test after the freeze can clear it.
        """
        now = time.time()
        allowed = {str(name) for name in enabled_names}
        cutoff = now - float(health_max_age_seconds)
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            task = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not task:
                raise KeyError(task_id)
            if task["status"] not in FROZEN_TASK_STATUSES:
                raise ValueError("task is not frozen")
            if not expected_freeze_hash:
                raise ValueError("explicit freeze hash is required")
            if task["freeze_hash"] != expected_freeze_hash:
                raise ValueError("freeze hash mismatch")
            frozen = self._verify_frozen_record_integrity(task)
            try:
                execution_snapshot = json.loads(str(task["execution_snapshot_json"] or "{}"))
            except json.JSONDecodeError as exc:
                raise ValueError("invalid frozen execution snapshot") from exc
            if not isinstance(execution_snapshot, dict):
                raise ValueError("invalid frozen execution snapshot")
            frozen_review_agents = None
            workflow = execution_snapshot.get("workflow")
            if isinstance(workflow, dict) and workflow.get("phase") == "review":
                workflow_agents = workflow.get("agents")
                if isinstance(workflow_agents, list) and workflow_agents:
                    frozen_review_agents = {
                        name for name in workflow_agents if isinstance(name, str) and name
                    }
            completed = {str(item.get("run_id")): item for item in frozen.get("completed_runs", [])}
            for run_id, item in completed.items():
                run = conn.execute(
                    "SELECT status,output FROM agent_runs WHERE id=? AND task_id=?", (run_id, task_id)
                ).fetchone()
                if not run or run["status"] != "completed":
                    raise ValueError("frozen completed Agent run is missing")
                output_hash = hashlib.sha256(str(run["output"] or "").encode()).hexdigest()
                if output_hash != item.get("output_sha256"):
                    raise ValueError("frozen Agent output hash mismatch")
            for item in frozen.get("provider_attempt_events", []):
                event = conn.execute(
                    "SELECT * FROM events WHERE sequence=? AND task_id=?",
                    (item.get("sequence"), task_id),
                ).fetchone()
                if (
                    not event
                    or event["event_id"] != item.get("event_id")
                    or event["event_hash"] != item.get("event_hash")
                ):
                    raise ValueError("frozen Provider attempt event hash mismatch")
                material = (
                    f"{event['prev_hash']}|{event['event_id']}|{event['task_id'] or ''}|"
                    f"{event['event_type']}|{event['payload_json']}|{event['created_at']:.6f}"
                )
                if (
                    event["event_type"] != "agent.provider_attempt"
                    or hashlib.sha256(material.encode("utf-8")).hexdigest() != event["event_hash"]
                ):
                    raise ValueError("frozen Provider attempt event content hash mismatch")
            if frozen.get("execution_receipts") and receipt_root is None:
                raise ValueError("receipt root is required to verify frozen execution receipts")
            if receipt_root is not None:
                for item in frozen.get("execution_receipts", []):
                    name = str(item.get("name") or "")
                    if not name or Path(name).name != name:
                        raise ValueError("invalid frozen receipt name")
                    path = receipt_root / task_id / name
                    if not path.is_file():
                        raise ValueError("frozen execution receipt is missing")
                    if hashlib.sha256(path.read_bytes()).hexdigest() != item.get("sha256"):
                        raise ValueError("frozen execution receipt hash mismatch")
            frozen_failures = [
                item for item in frozen.get("failures", []) if isinstance(item, dict)
            ]
            failed_agents = {
                str(item.get("agent")) for item in frozen_failures if item.get("agent")
            }
            current = {
                str(row["agent_name"]): str(row["status"])
                for row in conn.execute(
                    "SELECT agent_name,status FROM agent_health "
                    "WHERE last_probe_at>=? AND agent_name IN (%s)" % ",".join("?" * len(allowed)),
                    (cutoff, *sorted(allowed)),
                )
            } if allowed else {}
            frozen_at = float(task["updated_at"])
            retested = {str(name) for name, at in (retested_nodes or {}).items()
                        if float(at) >= max(frozen_at, cutoff)}
            from .pool_faults import recovery_needs_health
            # Evaluate every failure, not the aggregate freeze reason. A
            # task-level block is not node health evidence, but a separate
            # provider fault (even at the same seat) keeps its original gate.
            # Unknown and contradictory legacy records stay conservative.
            health_required = {
                str(item["agent"]) for item in frozen_failures if item.get("agent")
                and recovery_needs_health(item)
            }
            # Allow a healthy third-node substitute to cover a still-unhealthy
            # failed seat; do not require the original failed node itself to heal.
            uncovered = {
                name for name in health_required
                if current.get(name) != "healthy" and name not in retested
            }
            completed_agents = {str(item.get("agent")) for item in completed.values()}
            substitutes = list(dict.fromkeys(
                str(name).strip() for name in (explicit_substitutes or ()) if str(name).strip()
            ))
            # For explicit substitutes, also allow ready pool nodes tested BEFORE freeze
            # (an already-healthy third node does not need an artificial retest when the
            # user explicitly authorizes swapping it in for a failed seat).
            pool_retested_all = {str(name) for name in (retested_nodes or {})}
            if substitutes:
                for sub in substitutes:
                    if sub in completed_agents:
                        raise ValueError(f"显式替补节点 {sub} 已完成本任务审查，不能重复担任第二席")
                    if frozen_review_agents is not None and sub not in frozen_review_agents:
                        raise ValueError(f"显式替补节点 {sub} 不在冻结审查名单中")
                    if current.get(sub) != "healthy" and sub not in pool_retested_all:
                        raise ValueError(f"显式替补节点 {sub} 当前未启用或未通过测试运行")
            healthy_substitutes = ({
                name for name, status in current.items()
                if status == "healthy" and name not in failed_agents
            } | (retested - failed_agents) | (set(substitutes) - failed_agents)) - completed_agents
            if frozen_review_agents is not None:
                healthy_substitutes &= frozen_review_agents
            if uncovered and len(healthy_substitutes) < len(uncovered):
                guidance = (
                    "或启用健康的第3审查节点替补" if frozen_review_agents is None
                    else "；替补必须属于冻结审查名单且该席位尚未完成"
                )
                raise ValueError(
                    "failed Agent has no current healthy probe; 请先在 Agent 池重新测试失败的节点"
                    + guidance
                )
            generation = int(task["resume_generation"] or 0) + 1
            max_attempts = max(int(task["max_attempts"]), int(task["attempts"]) + 1)
            resumed_from = str(task["status"])
            conn.execute(
                """UPDATE tasks SET status='retry',run_after=?,lease_until=NULL,last_error=NULL,
                       resume_generation=?,max_attempts=?,updated_at=? WHERE id=?""",
                (now, generation, max_attempts, now, task_id),
            )
            resumed_payload: Dict[str, Any] = {
                "freeze_hash": task["freeze_hash"],
                "resume_generation": generation,
                "resumed_from": resumed_from,
                "resumed_by": "explicit_user_command",
            }
            if substitutes:
                resumed_payload["explicit_substitutes"] = substitutes
            self._append_event_tx(
                conn,
                task_id,
                "task.resumed",
                resumed_payload,
            )
            result = {
                "task_id": task_id,
                "status": "retry",
                "freeze_hash": task["freeze_hash"],
                "resume_generation": generation,
                "resumed_from": resumed_from,
            }
            if substitutes:
                result["explicit_substitutes"] = substitutes
            budget_agents = sorted({
                str(item.get("agent"))
                for item in frozen_failures
                if item.get("output_limit_exhausted") is True and item.get("agent")
            })
            if budget_agents:
                result["output_budget_exhausted"] = True
                result["warning"] = (
                    "输出预算耗尽说明任务过大，不是后台损坏。原样恢复会把同一个超大任务再发一次，"
                    "很可能再次超限；建议先拆小任务。涉及 Agent：" + "、".join(budget_agents)
                )
            return result

    def abandon_task(self, task_id: str, expected_freeze_hash: Optional[str]) -> Dict[str, Any]:
        """用户放弃一个冻结任务：结束为 failed，冻结记录和已有结论原样保留，不再运行。"""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            task = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not task:
                raise KeyError(task_id)
            if task["status"] not in FROZEN_TASK_STATUSES:
                raise ValueError("task is not frozen")
            if not expected_freeze_hash:
                raise ValueError("explicit freeze hash is required")
            if task["freeze_hash"] != expected_freeze_hash:
                raise ValueError("freeze hash mismatch")
            self._verify_frozen_record_integrity(task)
            now = time.time()
            released = []
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )}
            if "experience_validation_records" in tables:
                attempts = conn.execute(
                    "SELECT * FROM experience_validation_records WHERE task_id=? AND status='running'",
                    (task_id,),
                ).fetchall()
                for attempt in attempts:
                    link = conn.execute(
                        "SELECT 1 FROM events WHERE task_id=? AND event_type='memory.trial_linked' "
                        "AND json_extract(payload_json,'$.task_id')=? "
                        "AND json_extract(payload_json,'$.attempt_id')=? LIMIT 1",
                        (attempt["candidate_id"], task_id, attempt["id"]),
                    ).fetchone()
                    lineage = conn.execute(
                        "SELECT * FROM experience_validation_lineages WHERE candidate_id=?",
                        (attempt["candidate_id"],),
                    ).fetchone() if "experience_validation_lineages" in tables else None
                    if not link or not lineage or lineage["current_round"] != attempt["round"]:
                        raise ValueError("frozen trial task has no matching validation attempt binding")
                    conn.execute(
                        "UPDATE experience_validation_records SET status='pending',task_id=NULL,plan_digest=NULL,"
                        "execution_digest=NULL,pause_reason=NULL,failure_class=NULL,dsh_receipt_id=NULL,"
                        "peer_receipt_id=NULL,dsh_verdict=NULL,peer_verdict=NULL,updated_at=? WHERE id=?",
                        (now, attempt["id"]),
                    )
                    next_state = f"pending_round_{attempt['round']}"
                    conn.execute(
                        "UPDATE experience_validation_lineages SET lineage_status=?,updated_at=? WHERE candidate_id=?",
                        (next_state, now, attempt["candidate_id"]),
                    )
                    released.append({"candidate_id": attempt["candidate_id"], "attempt_id": attempt["id"],
                                     "round": attempt["round"], "lineage_status": next_state})
            conn.execute(
                "UPDATE tasks SET status='failed',lease_until=NULL,last_error=?,updated_at=? WHERE id=?",
                ("用户放弃：冻结后不再恢复", now, task_id),
            )
            self._append_event_tx(conn, task_id, "task.abandoned", {
                "freeze_hash": task["freeze_hash"], "abandoned_from": str(task["status"]),
                "abandoned_by": "explicit_user_command",
            })
            for item in released:
                self._append_event_tx(conn, item["candidate_id"], "memory.validation_attempt_released", {
                    "attempt_id": item["attempt_id"], "round": item["round"],
                    "abandoned_task_id": task_id, "freeze_hash": task["freeze_hash"],
                    "rounds_used": conn.execute(
                        "SELECT rounds_used FROM experience_validation_lineages WHERE candidate_id=?",
                        (item["candidate_id"],),
                    ).fetchone()[0],
                })
            return {"task_id": task_id, "status": "failed", "abandoned": True,
                    "freeze_hash": task["freeze_hash"], "abandoned_from": str(task["status"]),
                    "validation_attempts_released": released}

    def cancel_task(self, task_id: str) -> Dict[str, Any]:
        """用户取消一个还在排队、没有开始的任务；正在跑的不取消。"""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            task = conn.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not task:
                raise KeyError(task_id)
            if task["status"] not in {"pending", "retry"}:
                raise ValueError("only a queued task can be cancelled; this one is " + str(task["status"]))
            now = time.time()
            conn.execute(
                "UPDATE tasks SET status='failed',lease_until=NULL,last_error=?,updated_at=? WHERE id=?",
                ("用户取消：排队中，没有开始", now, task_id),
            )
            self._append_event_tx(conn, task_id, "task.cancelled", {
                "cancelled_from": str(task["status"]), "cancelled_by": "explicit_user_command"})
            return {"task_id": task_id, "status": "failed", "cancelled": True, "cancelled_from": str(task["status"])}

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            return dict(row) if row else None

    def list_tasks(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self.read_only() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,))]

    def frozen_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        """Exact, read-only preflight; the mutating command still rechecks under its transaction."""
        if not _frozen_task_id(task_id):
            raise ValueError("冻结任务编号无效。")
        with self.read_only() as conn:
            row = conn.execute(
                "SELECT id,status,freeze_hash FROM tasks WHERE id=? AND status IN (?,?)",
                (task_id, *FROZEN_TASK_STATUSES),
            ).fetchone()
            return dict(row) if row else None

    def frozen_task_page(self, limit: int = 25, cursor: Optional[str] = None) -> Dict[str, Any]:
        """Current-state keyset page. Count and rows share a read-only snapshot."""
        if type(limit) is not int or not 1 <= limit <= FROZEN_TASK_PAGE_LIMIT:
            raise ValueError(f"冻结任务每页数量必须在 1 到 {FROZEN_TASK_PAGE_LIMIT} 之间。")
        after = _decode_frozen_page_cursor(cursor) if cursor is not None else None
        # Both SELECTs use the status prefix of idx_tasks_ready. LIMIT applies to
        # the eligible states, never to the history of unrelated tasks. Refuse a
        # pathological query instead of returning a partial list as a true zero.
        with self.read_only() as conn:
            deadline = time.monotonic() + 4
            conn.set_progress_handler(lambda: int(time.monotonic() >= deadline), 10000)
            conn.execute("BEGIN")
            total = conn.execute("SELECT COUNT(*) FROM tasks WHERE status IN (?,?)",
                                 FROZEN_TASK_STATUSES).fetchone()[0]
            keyset = " AND (created_at,id) < (?,?)" if after else ""
            rows = conn.execute(
                """SELECT id,status,created_at,updated_at,substr(prompt,1,512) AS prompt,
                          freeze_hash,failure_class,resume_generation,
                          CASE WHEN length(CAST(freeze_json AS BLOB))<=? THEN freeze_json END AS freeze_json,
                          length(CAST(freeze_json AS BLOB))>? AS details_limited
                   FROM tasks WHERE status IN (?,?)""" + keyset +
                " ORDER BY created_at DESC,id DESC LIMIT ?",
                (_FROZEN_DETAILS_LIMIT, _FROZEN_DETAILS_LIMIT, *FROZEN_TASK_STATUSES, *(after or ()), limit + 1),
            ).fetchall()
        more = len(rows) > limit
        rows = rows[:limit]
        next_cursor = _frozen_page_cursor(rows[-1]["created_at"], rows[-1]["id"]) if more else None
        from .pool_faults import recovery_needs_health
        tasks = [dict(row) for row in rows]
        for task in tasks:
            try:
                record = json.loads(task.get("freeze_json") or "{}")
            except (TypeError, ValueError, RecursionError):
                continue
            failures = record.get("failures") if isinstance(record, dict) else None
            if isinstance(failures, list):
                task["failure_health_required"] = [recovery_needs_health(f) for f in failures]
        return {"tasks": tasks, "total": total, "next_cursor": next_cursor,
                "complete": len(rows) == total}

    def task_runs(self, task_id: str) -> List[Dict[str, Any]]:
        with self.read_only() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM agent_runs WHERE task_id=? ORDER BY created_at", (task_id,))]

    def latest_agent_runs(self, task_id: str) -> Dict[str, Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """SELECT ar.* FROM agent_runs ar
                   JOIN (SELECT agent_name, MAX(created_at) AS latest
                         FROM agent_runs WHERE task_id=? GROUP BY agent_name) picked
                     ON picked.agent_name=ar.agent_name AND picked.latest=ar.created_at
                   WHERE ar.task_id=?""",
                (task_id, task_id),
            ).fetchall()
            return {str(row["agent_name"]): dict(row) for row in rows}

    def agent_invocation_count(self, task_id: str) -> int:
        with self.connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM agent_runs WHERE task_id=?", (task_id,)).fetchone()[0])
