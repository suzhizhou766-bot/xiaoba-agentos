"""Transaction-scoped read-only snapshot cache for multi-item projections.

Safety rules:
- Scoped strictly to an active ``with read_tx_scope(conn):`` block on a single thread.
- Eagerly starts a read transaction (``BEGIN``) on scope entry if ``conn`` is not
  already in a transaction, pinning one consistent SQLite MVCC/WAL snapshot across
  every query in that projection, and rolls back that read-only transaction on exit
  (provided ``conn.total_changes`` has not advanced).
- Automatically invalidates if ``conn.in_transaction`` drops or ``conn.total_changes``
  advances (so write transactions and mutating helpers never read cached rows).
- Never persists across separate requests, connections, or transactions.
"""
from __future__ import annotations

from contextlib import contextmanager
import sqlite3
import threading
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Set


PRELOADED_TASK_EVENT_TYPES: frozenset[str] = frozenset({
    "memory.reviewed",
    "memory.application_recorded",
    "memory.delivery_attached",
    "memory.trial_linked",
    "memory.validation_basis_proposed",
    "memory.validation_basis_confirmed",
    "memory.validation_basis_revoked",
    "memory.value_assessed",
    "memory.validation_paused",
})

_sorted_preloaded_event_types = tuple(sorted(PRELOADED_TASK_EVENT_TYPES))
_LOCAL = threading.local()


class ReadSnapshot:
    """Bounded per-transaction read cache over one pinned SQLite read snapshot."""

    def __init__(self, conn: sqlite3.Connection, candidate_ids: Iterable[str] = ()) -> None:
        self.conn = conn
        self._active = True
        self._tx_ready = False
        self._started_tx = False
        self._initial_changes = conn.total_changes
        self._registered_ids: List[str] = []
        self._registered_set: Set[str] = set()

        self._chain_result: Optional[Dict[str, Any]] = None
        self._chain_exc: Optional[BaseException] = None
        self._tables: Optional[frozenset[str]] = None
        self._val_ext_ok: Optional[bool] = None

        self._tasks: Dict[str, Optional[Dict[str, Any]]] = {}
        self._loaded_tasks: Set[str] = set()

        self._reviews: Dict[str, List[Dict[str, Any]]] = {}
        self._loaded_reviews: Set[str] = set()

        self._task_events: Dict[str, List[Dict[str, Any]]] = {}
        self._loaded_events: Set[str] = set()

        self._lineages: Dict[str, Optional[Dict[str, Any]]] = {}
        self._val_records: Dict[str, List[Dict[str, Any]]] = {}
        self._loaded_validation: Set[str] = set()

        self._events_by_type: Dict[str, List[Dict[str, Any]]] = {}

        self.register_candidates(candidate_ids)

    def register_candidates(self, candidate_ids: Iterable[str]) -> None:
        for raw in candidate_ids:
            if raw is None:
                continue
            cid = str(raw)
            if cid and cid not in self._registered_set:
                self._registered_set.add(cid)
                self._registered_ids.append(cid)

    def _ensure_tx(self) -> bool:
        if not self._active:
            return False
        if not self._tx_ready:
            if not self.conn.in_transaction:
                self.conn.execute("BEGIN")
                self._started_tx = True
            self._initial_changes = self.conn.total_changes
            self._tx_ready = True
            return True
        if not self.conn.in_transaction or self.conn.total_changes != self._initial_changes:
            self._active = False
            return False
        return True

    def _batch_size(self, reserved_params: int = 16) -> int:
        try:
            limit = self.conn.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)
        except (AttributeError, sqlite3.Error):
            limit = 999
        return max(1, min(500, limit - reserved_params))

    def chain_status(self, compute_fn: Callable[[sqlite3.Connection], Dict[str, Any]]) -> Dict[str, Any]:
        if self._chain_result is None and self._chain_exc is None:
            try:
                self._chain_result = dict(compute_fn(self.conn))
            except BaseException as exc:
                self._chain_exc = exc
                raise
        if self._chain_exc is not None:
            raise self._chain_exc
        return dict(self._chain_result)  # type: ignore[arg-type]

    def tables(self) -> frozenset[str]:
        if self._tables is None:
            self._tables = frozenset(
                row[0] for row in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            )
        return self._tables

    def table_exists(self, table_name: str) -> bool:
        return table_name in self.tables()

    def validation_extension_installed(self, compute_fn: Callable[[sqlite3.Connection], bool]) -> bool:
        if self._val_ext_ok is None:
            required = {
                "experience_validation_meta",
                "experience_validation_lineages",
                "experience_validation_records",
            }
            if not required.issubset(self.tables()):
                self._val_ext_ok = False
            else:
                self._val_ext_ok = bool(compute_fn(self.conn))
        return self._val_ext_ok

    def _flush_tasks(self) -> None:
        pending = [cid for cid in self._registered_ids if cid not in self._loaded_tasks]
        if not pending:
            return
        if not self.table_exists("tasks"):
            self._loaded_tasks.update(pending)
            return
        step = self._batch_size()
        for start in range(0, len(pending), step):
            chunk = tuple(pending[start:start + step])
            for cid in chunk:
                self._tasks.setdefault(cid, None)
            marks = ",".join("?" for _ in chunk)
            for row in self.conn.execute(f"SELECT * FROM tasks WHERE id IN ({marks})", chunk):
                d = dict(row)
                self._tasks[str(d["id"])] = d
            self._loaded_tasks.update(chunk)

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        tid = str(task_id)
        self._flush_tasks()
        if tid not in self._loaded_tasks:
            if self.table_exists("tasks"):
                row = self.conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
                self._tasks[tid] = dict(row) if row is not None else None
            else:
                self._tasks[tid] = None
            self._loaded_tasks.add(tid)
        found = self._tasks.get(tid)
        return dict(found) if found is not None else None

    def _flush_reviews(self) -> None:
        pending = [cid for cid in self._registered_ids if cid not in self._loaded_reviews]
        if not pending:
            return
        if not self.table_exists("memory_reviews"):
            self._loaded_reviews.update(pending)
            return
        step = self._batch_size()
        for start in range(0, len(pending), step):
            chunk = tuple(pending[start:start + step])
            for cid in chunk:
                self._reviews.setdefault(cid, [])
            marks = ",".join("?" for _ in chunk)
            for row in self.conn.execute(
                f"SELECT * FROM memory_reviews WHERE task_id IN ({marks}) ORDER BY task_id ASC, created_at ASC, rowid ASC",
                chunk,
            ):
                d = dict(row)
                self._reviews.setdefault(str(d["task_id"]), []).append(d)
            self._loaded_reviews.update(chunk)

    def get_reviews(self, task_id: str) -> List[Dict[str, Any]]:
        tid = str(task_id)
        self._flush_reviews()
        if tid not in self._loaded_reviews:
            rows: List[Dict[str, Any]] = []
            if self.table_exists("memory_reviews"):
                rows = [
                    dict(r) for r in self.conn.execute(
                        "SELECT * FROM memory_reviews WHERE task_id=? ORDER BY created_at ASC, rowid ASC",
                        (tid,),
                    )
                ]
            self._reviews[tid] = rows
            self._loaded_reviews.add(tid)
        return [dict(r) for r in self._reviews.get(tid, ())]

    def latest_review(self, task_id: str, stage: str) -> Optional[Dict[str, Any]]:
        reviews = self.get_reviews(task_id)
        for row in reversed(reviews):
            if row.get("stage") == stage:
                return row
        return None

    def _flush_events(self) -> None:
        pending = [cid for cid in self._registered_ids if cid not in self._loaded_events]
        if not pending:
            return
        if not self.table_exists("events"):
            self._loaded_events.update(pending)
            return
        ev_types = _sorted_preloaded_event_types
        ev_marks = ",".join("?" for _ in ev_types)
        step = self._batch_size(reserved_params=len(ev_types) + 4)
        for start in range(0, len(pending), step):
            chunk = tuple(pending[start:start + step])
            for cid in chunk:
                self._task_events.setdefault(cid, [])
            id_marks = ",".join("?" for _ in chunk)
            for row in self.conn.execute(
                f"SELECT * FROM events WHERE task_id IN ({id_marks}) AND event_type IN ({ev_marks}) ORDER BY sequence ASC",
                (*chunk, *ev_types),
            ):
                d = dict(row)
                self._task_events.setdefault(str(d["task_id"]), []).append(d)
            self._loaded_events.update(chunk)

    def get_task_events(self, task_id: str, kinds: Sequence[str]) -> Optional[List[Dict[str, Any]]]:
        kind_set = set(kinds)
        if not kind_set <= PRELOADED_TASK_EVENT_TYPES:
            return None
        tid = str(task_id)
        self._flush_events()
        if tid not in self._loaded_events:
            rows: List[Dict[str, Any]] = []
            if self.table_exists("events"):
                ev_types = _sorted_preloaded_event_types
                ev_marks = ",".join("?" for _ in ev_types)
                rows = [
                    dict(r) for r in self.conn.execute(
                        f"SELECT * FROM events WHERE task_id=? AND event_type IN ({ev_marks}) ORDER BY sequence ASC",
                        (tid, *ev_types),
                    )
                ]
            self._task_events[tid] = rows
            self._loaded_events.add(tid)
        return [dict(r) for r in self._task_events.get(tid, ()) if r.get("event_type") in kind_set]

    def _flush_validation(self) -> None:
        pending = [cid for cid in self._registered_ids if cid not in self._loaded_validation]
        if not pending:
            return
        has_lin = self.table_exists("experience_validation_lineages")
        has_rec = self.table_exists("experience_validation_records")
        if not has_lin and not has_rec:
            self._loaded_validation.update(pending)
            return
        step = self._batch_size()
        for start in range(0, len(pending), step):
            chunk = tuple(pending[start:start + step])
            marks = ",".join("?" for _ in chunk)
            if has_lin:
                for cid in chunk:
                    self._lineages.setdefault(cid, None)
                for row in self.conn.execute(
                    f"SELECT * FROM experience_validation_lineages WHERE candidate_id IN ({marks})",
                    chunk,
                ):
                    d = dict(row)
                    self._lineages[str(d["candidate_id"])] = d
            if has_rec:
                for cid in chunk:
                    self._val_records.setdefault(cid, [])
                for row in self.conn.execute(
                    f"SELECT * FROM experience_validation_records WHERE candidate_id IN ({marks}) "
                    "ORDER BY candidate_id ASC, round ASC, rowid ASC",
                    chunk,
                ):
                    d = dict(row)
                    self._val_records.setdefault(str(d["candidate_id"]), []).append(d)
            self._loaded_validation.update(chunk)

    def get_lineage(self, candidate_id: str) -> Optional[Dict[str, Any]]:
        if not self.table_exists("experience_validation_lineages"):
            return None
        cid = str(candidate_id)
        self._flush_validation()
        if cid not in self._loaded_validation:
            row = self.conn.execute(
                "SELECT * FROM experience_validation_lineages WHERE candidate_id=?", (cid,)
            ).fetchone()
            self._lineages[cid] = dict(row) if row is not None else None
            if self.table_exists("experience_validation_records"):
                self._val_records[cid] = [
                    dict(r) for r in self.conn.execute(
                        "SELECT * FROM experience_validation_records WHERE candidate_id=? ORDER BY round ASC, rowid ASC",
                        (cid,),
                    )
                ]
            self._loaded_validation.add(cid)
        found = self._lineages.get(cid)
        return dict(found) if found is not None else None

    def get_validation_records(self, candidate_id: str) -> List[Dict[str, Any]]:
        if not self.table_exists("experience_validation_records"):
            return []
        cid = str(candidate_id)
        self._flush_validation()
        if cid not in self._loaded_validation:
            if self.table_exists("experience_validation_lineages"):
                lin = self.conn.execute(
                    "SELECT * FROM experience_validation_lineages WHERE candidate_id=?", (cid,)
                ).fetchone()
                self._lineages[cid] = dict(lin) if lin is not None else None
            self._val_records[cid] = [
                dict(r) for r in self.conn.execute(
                    "SELECT * FROM experience_validation_records WHERE candidate_id=? ORDER BY round ASC, rowid ASC",
                    (cid,),
                )
            ]
            self._loaded_validation.add(cid)
        return [dict(r) for r in self._val_records.get(cid, ())]

    def all_events_of_type(self, event_type: str) -> List[Dict[str, Any]]:
        if event_type not in self._events_by_type:
            if not self.table_exists("events"):
                self._events_by_type[event_type] = []
            else:
                self._events_by_type[event_type] = [
                    dict(r) for r in self.conn.execute(
                        "SELECT * FROM events WHERE event_type=? ORDER BY sequence ASC",
                        (event_type,),
                    )
                ]
        return [dict(r) for r in self._events_by_type[event_type]]


def get_snapshot(conn: Any) -> Optional[ReadSnapshot]:
    """Return the active ReadSnapshot for ``conn`` if still valid, else None."""
    if not isinstance(conn, sqlite3.Connection):
        return None
    mapping: Optional[Dict[int, ReadSnapshot]] = getattr(_LOCAL, "by_conn", None)
    if not mapping:
        return None
    snap = mapping.get(id(conn))
    if snap is None or snap.conn is not conn:
        return None
    if not snap._ensure_tx():
        mapping.pop(id(conn), None)
        return None
    return snap


@contextmanager
def read_tx_scope(conn: sqlite3.Connection, candidate_ids: Iterable[str] = ()) -> Iterator[Optional[ReadSnapshot]]:
    """Pin one read-only snapshot across multiple statements; expire on exit."""
    if not isinstance(conn, sqlite3.Connection):
        yield None
        return
    mapping: Optional[Dict[int, ReadSnapshot]] = getattr(_LOCAL, "by_conn", None)
    if mapping is None:
        mapping = {}
        _LOCAL.by_conn = mapping
    key = id(conn)
    existing = mapping.get(key)
    if existing is not None and existing.conn is conn and existing._active:
        existing.register_candidates(candidate_ids)
        yield existing
        return
    snap = ReadSnapshot(conn, candidate_ids)
    snap._ensure_tx()
    mapping[key] = snap
    try:
        yield snap
    finally:
        snap._active = False
        if mapping.get(key) is snap:
            mapping.pop(key, None)
        if snap._started_tx:
            try:
                if conn.in_transaction and conn.total_changes == snap._initial_changes:
                    conn.rollback()
            except sqlite3.Error:
                pass
