"""Pick review and collaboration nodes from the Agent pool.

xiaoba_review already imports this package. This module does not import
xiaoba_review at load time, so the worker can read pool rows without a cycle.
Real CLI execution is a lazy import at the call site (json_stdio_factory).

Config ``agents`` (including the old standby flag) stay loadable as historical
route notes. They are not a dispatch list unless every enabled agent is a
``mock`` fixture used by unit tests.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .config import AgentConfig
from .skill_review_gate import REVIEW_HEADER_FIELDS, normalize_run_id
from .legacy_compat import (
    LEGACY_AGENT_NAMES,
    WORKBUDDY_RETIRED_CODE,
    WORKBUDDY_RETIRED_MESSAGE,
)
from .validation_evidence import independence_key

ROLE_REVIEW = "review"
ROLE_COLLABORATE = "collaborate"
ROLE_BOTH = "both"
_STORED_ROLE = {
    "dsh": ROLE_REVIEW,
    "peer": ROLE_REVIEW,
    "collaborator": ROLE_COLLABORATE,
    "review": ROLE_REVIEW,
    "collaborate": ROLE_COLLABORATE,
    "both": ROLE_BOTH,
}
SHORTAGE = "当前开启并通过测试的独立审查节点不足 2 个，这次不派审查"
SAME_ENTRY = "同一入口程序和同一模型不能算两份独立审查，这次不派审查"
ASK_HOST = "Agent 池审查员全部不可用。可以改由宿主审查，并标明“无独立审查”；不会回退到任何预设后台。"
HOST_WORKED = "宿主这次干过活或是作者，不能补这一票；请另选已开启并通过测试的审查节点。"
NO_INDEPENDENT = "无独立审查"
NO_COLLAB = "没有协作节点，这次不排队"
AWAITING_HOST = "这次没有需要审查的经验，留给宿主完成。"
DEFAULT_NO_PROGRESS_SECONDS = 300
_CLI_TYPES = ("agy", "dsh", "qoder", "workbuddy", "codebuddy", "codex", "claude", "other")
_ENTRY_TYPES = {
    "agy": "agy", "antigravity": "agy", "dsh": "dsh", "qoder": "qoder",
    "qodercli": "qoder",
    # 卡 45：入口名 codebuddy 判成 codebuddy（CLI），不再当 workbuddy 的别名；
    # 入口名 workbuddy 的旧内置引擎条目仍判 workbuddy 以识别旧节点。
    "codebuddy": "codebuddy", "workbuddy": "workbuddy",
    "codex": "codex", "codex.js": "codex", "claude": "claude",
}


def mapped_role(kind: str) -> str:
    """Read-time role. Stored text is left unchanged until the user edits it."""
    try:
        return _STORED_ROLE[kind]
    except KeyError as exc:
        raise ValueError("未知节点角色") from exc


def infer_agent_type(node: Dict[str, Any]) -> str:
    """Match xiaoba_review.cli_identity.agent_type; keep a core copy to avoid a cycle."""
    try:
        from xiaoba_review.cli_identity import agent_type as _agent_type
        return str(_agent_type(node))
    except ImportError:
        pass
    if node.get("agent_type") in _CLI_TYPES:
        return str(node["agent_type"])
    path = Path(node.get("entry") or "")
    if path.name == "bin.js" and path.parts[-4:-1] == ("apps", "cli", "lib"):
        return "dsh"
    return _ENTRY_TYPES.get(path.name.casefold(), "other")


def source_family(kind: str) -> str:
    try:
        from xiaoba_review.cli_identity import source_family as _source_family
        return str(_source_family(kind))
    except ImportError:
        return "codebuddy" if kind == "workbuddy" else kind


def entry_program(node: Dict[str, Any]) -> str:
    """Canonical review-source identity for one node.

    Identity only. The configured launcher stays untouched: this never rewrites
    ``entry``/``entry_program`` on disk, launch arguments, the real readiness
    gate (``_entry_present``/``node_readiness``) or the ticket threshold. An
    absolute CLI program or entry is verified *before* any family shortcut, so
    a cached pool row and the executable it really points at are one source:
    a plain alias of ``codex``/``dsh``/``workbuddy``/``codebuddy`` reports the
    same ``cli:<family>`` token as the family file itself.

    Three link outcomes stay different on purpose. A verified file resolves to
    its real path. An absent path (virtual or offline fixture) keeps its
    lexical path: absence is a readiness question, not a licence to mint a
    second identity. A dangling symlink keeps the *link's own* path, so it
    never adopts the identity of a target nobody can read, and the readiness
    gate still refuses it. A symlink loop cannot be verified at all and is
    refused with ``ValueError`` even when the link is named like a family;
    the caller treats that refusal as "no seat", never as "independent".
    """
    program = str(node.get("entry_program") or "")
    entry = str(node.get("entry") or "")
    if program and not Path(program).is_absolute():
        return program  # registered family token or fixture label, not a path alias
    if node.get("interface") != "cli":
        return program or entry  # non-CLI routes keep their configured identity
    raw = program or entry
    path = Path(raw)
    if not path.is_absolute():
        kind = infer_agent_type(node)
        return "cli:" + source_family(kind) if kind and kind != "other" else raw
    try:
        try:
            canonical = path.resolve(strict=True)
        except FileNotFoundError:
            if path.is_symlink():
                # Unreadable target: keep the link's own configured path.
                return os.path.abspath(raw)
            canonical = path.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise ValueError("无法核实审查入口的真实路径，拒绝计算来源身份") from exc
    probe = dict(node, entry=str(canonical))
    if probe.get("agent_type") in (None, "", "other"):
        probe.pop("agent_type", None)  # learn the family from the verified file
    kind = infer_agent_type(probe)
    if kind == "other":
        kind = infer_agent_type(node)  # configured launcher name, verified above
    if kind and kind != "other":
        return "cli:" + source_family(kind)
    return str(canonical)


def program_identity(node: Dict[str, Any]) -> Optional[Tuple[str, Optional[str]]]:
    """Verified real CLI program plus model, for duplicate-seat cross-checks.

    Only an absolute entry counts, and only when it resolves to an existing
    regular file: the file is never read or hashed. ``None`` therefore means
    "no verifiable program" (relative token, virtual fixture, missing or
    dangling entry, unverifiable link) and such a node keeps exactly its old
    behaviour. A ``None`` model means the comparison ignores the model: DSH by
    policy, or a blank model, as in ``independence_key``.
    """
    entry = str(node.get("entry") or node.get("entry_program") or "")
    path = Path(entry)
    if not path.is_absolute():
        return None
    try:
        program = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not program.is_file():
        return None
    from .validation_evidence import _is_dsh_identity

    kind = infer_agent_type(node)
    model = node.get("model")
    if (_is_dsh_identity(str(program), kind) or _is_dsh_identity(entry, kind)
            or not isinstance(model, str) or not model.strip()):
        return (str(program), None)
    return (str(program), " ".join(model.split()).casefold())


def program_conflict(one: Dict[str, Any], two: Dict[str, Any]) -> bool:
    """Same verified program and same model (DSH, or a blank model, ignores it).

    A family token and a bare file path can describe one executable, so the
    independence key alone cannot rule out a duplicate seat. This compares the
    resolved programs only; it never changes a stored key, a threshold or the
    readiness gate.
    """
    # Only restored Worker seats carry event-bound historical identity here.
    def identity(node):
        frozen = node.get("_receipt_program_identity")
        if isinstance(frozen, (tuple, list)) and len(frozen) == 2 and isinstance(frozen[0], str):
            return tuple(frozen)
        return program_identity(node)

    left, right = identity(one), identity(two)
    if not left or not right or left[0] != right[0]:
        return False
    return left[1] is None or right[1] is None or left[1] == right[1]


def independence_pair(node: Dict[str, Any]) -> Tuple[str, str]:
    """入口程序＋模型，走 independence_key。DSH 忽略节点里的模型名。"""
    from .validation_evidence import _is_dsh_identity

    program = entry_program(node)
    kind = infer_agent_type(node)
    model = node.get("model")
    entry = node.get("entry")
    # cli:dsh / 路径式 / 裸 dsh：任何 DSH 同源一律忽略模型，避免入口写法不对称。
    if _is_dsh_identity(program, kind) or _is_dsh_identity(entry, kind):
        model = None
    if not program:
        program = str(node.get("source_ref") or node.get("node_id") or node.get("entry") or "unknown")
    key = independence_key(program, model)
    if "|model:" in key:
        identity, _, labeled = key.partition("|model:")
        return (identity, labeled)
    return (key, "")



def no_progress_seconds(node: Dict[str, Any]) -> int:
    raw = node.get("no_progress_seconds", DEFAULT_NO_PROGRESS_SECONDS)
    if type(raw) is not int or raw < 1:
        return DEFAULT_NO_PROGRESS_SECONDS
    return raw


def _loads_source(row: Any) -> Dict[str, Any]:
    data = row["data"] if hasattr(row, "keys") else row[0]
    source = json.loads(data)
    if not isinstance(source, dict):
        raise ValueError("Agent节点记录不是对象")
    return source


def load_sources(store: Any) -> List[Dict[str, Any]]:
    """Pool rows from the native database. Missing table means an empty pool."""
    try:
        read = store.read_only
    except AttributeError:
        return []
    with read() as conn:
        found = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ri_sources'"
        ).fetchone()
        if not found:
            return []
        rows = conn.execute("SELECT data FROM ri_sources ORDER BY rowid").fetchall()
    return [_loads_source(row) for row in rows]


def _entry_present(entry: Any) -> bool:
    if not entry:
        return False
    path = Path(str(entry))
    if not path.is_absolute():
        return True
    return path.is_file() and os.access(path, os.X_OK)


def node_readiness(source: Dict[str, Any], store: Any) -> Dict[str, Any]:
    """The page and Worker use the same spec, runner, evidence and event gate."""
    try:
        from xiaoba_review.node_runtime import readiness
        from xiaoba_review.resource_stdio import json_stdio_factory
        root = bound_workspace_root(store)
        selected = []

        def adapter_for(src):
            adapter = json_stdio_factory(src, root)
            selected.append(adapter)
            return adapter

        with store.read_only() as db:
            qualified = readiness(db, source, adapter_for)
        if qualified.get("ready"):
            adapter = selected[0] if selected else None
            qualified = {**qualified, "worker_capable": callable(getattr(adapter, "run_task", None))}
        return qualified
    except (ImportError, OSError, ValueError, AttributeError, TypeError):
        return {"ready": False, "reason": "test_required"}


def node_view(source: Dict[str, Any], store: Any = None) -> Dict[str, Any]:
    node = source.get("node") if isinstance(source.get("node"), dict) else {}
    kind = str(source.get("kind") or "")
    role = mapped_role(kind) if kind in _STORED_ROLE else ""
    test = node.get("test") if isinstance(node.get("test"), dict) else {}
    enabled = bool(node.get("enabled")) and not bool(node.get("removed"))
    tested = test.get("status") == "passed"
    interface = node.get("interface")
    review_role = role in {ROLE_REVIEW, ROLE_BOTH} and interface != "tmux"
    collab_role = role in {ROLE_COLLABORATE, ROLE_BOTH}
    entry = node.get("entry")
    # Absolute entries must still exist and carry the same binding fields
    # readiness checks (spec/runner/evidence). Identity-style unit-test
    # entries such as "cli:codex" only need a passed test record.
    qualification = node_readiness(source, store) if Path(str(entry or "")).is_absolute() else {"ready": tested, "reason": "fixture"}
    bound = qualification["ready"]
    ready_review = bool(
        enabled and review_role and entry and _entry_present(entry) and bound
    )
    view = {
        "node_id": source.get("reviewer_id"),
        "kind": kind,
        "role": role,
        "name": node.get("name") or source.get("reviewer_id"),
        "entry": entry,
        "model": node.get("model"),
        "interface": interface,
        "agent_type": infer_agent_type(node),
        "source_ref": source.get("source_ref"),
        "entry_program": node.get("entry_program"),
        "enabled": enabled,
        "removed": bool(node.get("removed")),
        "test_passed": tested,
        "readiness": qualification,
        "ready_review": ready_review,
        # Resource-only JSON reviews and attended tmux work are still available
        # through their existing interfaces, never through the queue Worker.
        "worker_capable": interface == "cli" and bool(qualification.get("worker_capable", bound)),
        "ready_collab": bool(enabled and bound and collab_role and interface != "tmux") or bool(
            enabled and collab_role and interface == "tmux"
        ),
        "no_progress_seconds": no_progress_seconds(node),
        "_source": source,
    }
    view["independence"] = independence_pair(view)
    return view


def load_nodes(store: Any) -> List[Dict[str, Any]]:
    nodes = [node_view(source, store) for source in load_sources(store)]
    if nodes:
        from .task_scores import decorate_nodes
        with store.read_only() as db:
            decorate_nodes(db, nodes)
    return nodes


def retired_engine_warnings(nodes: Iterable[Dict[str, Any]]) -> List[str]:
    """卡 45：把已退役的内置 WorkBuddy 引擎节点写进现有警告格式。

    只读：不改节点数据，也不参与 doctor 的 ok 判定。没有退役节点时返回空列表。
    """
    retired = [view for view in nodes if view.get("agent_type") == "workbuddy"]
    if not retired:
        return []
    names = "、".join(str(view.get("name") or view.get("node_id")) for view in retired)
    return [
        "Agent 池里有 " + str(len(retired)) + " 个内置 WorkBuddy 引擎节点已退役，"
        "测试运行和派活都会被拒绝：" + names + "；" + WORKBUDDY_RETIRED_MESSAGE
    ]


def retested_nodes(store: Any) -> Dict[str, float]:
    """已开启、具备审查资格且测试通过的节点及其最近测试时间，供冻结任务恢复判断。

    collab-only 节点不可充当审查席替补，必须 ready_review。
    """
    found: Dict[str, float] = {}
    for source in load_sources(store):
        view = node_view(source, store)
        test = (source.get("node") or {}).get("test") or {}
        if view["enabled"] and view["test_passed"] and view.get("ready_review") and test.get("finished_at"):
            found[str(view["node_id"])] = float(test["finished_at"])
    return found



def seat_conflict(one: Dict[str, Any], two: Dict[str, Any]) -> bool:
    left, right = tuple(one.get("independence") or ()), tuple(two.get("independence") or ())
    return bool(left and left == right) or program_conflict(one, two)


def _distinct(nodes: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    chosen: List[Dict[str, Any]] = []
    for node in sorted(nodes, key=lambda item: str(item.get("node_id"))):
        if any(seat_conflict(node, other) for other in chosen):
            continue
        chosen.append(node)
    return chosen


def _review_role_nodes(nodes: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [
        node for node in nodes
        if node.get("role") in {ROLE_REVIEW, ROLE_BOTH} and node.get("interface") != "tmux"
    ]


def select_reviewers(
    nodes: Sequence[Dict[str, Any]],
    *,
    exclude_ids: Iterable[str] = (),
    host: Optional[Dict[str, Any]] = None,
    user_chose_host: bool = False,
) -> Dict[str, Any]:
    """Choose two independent reviewers, or say why this round is not dispatched.

    A node that collaborated, executed, or authored this task is excluded.
    The host fills a missing second vote only when this round's records show
    the host neither worked nor authored. When every pool reviewer is
    unavailable, dispatch waits for the user; a host fallback is marked
    无独立审查 and is never a silent return to a fixed backend name.
    """
    excluded = {str(item) for item in exclude_ids}
    review_nodes = _review_role_nodes(nodes)
    eligible = [
        node for node in review_nodes
        if node.get("ready_review") and str(node.get("node_id")) not in excluded
    ]
    from .task_scores import choose_pair
    distinct = choose_pair(eligible)
    if len(distinct) == 2 and seat_conflict(distinct[0], distinct[1]):
        # Keep the first seat. Drop only the rows backed by the same real
        # program, then hand the list *including the first seat* back to the
        # original rule once, so same-key exclusion and the low-sample
        # preference are the ones the product already uses.
        first = distinct[0]
        remaining = [node for node in eligible
                     if str(node.get("node_id")) == str(first.get("node_id"))
                     or not seat_conflict(first, node)]
        distinct = choose_pair(remaining)
    host_ok = bool(host) and not host.get("worked") and not host.get("author") and str(host.get("id") or "") not in excluded
    # One distinct pool reviewer + an independent host that neither worked nor
    # authored is a valid pair. Same-source duplicates collapse into that one
    # distinct reviewer, so they must not consume the host's second seat.
    host_can_fill = (len(distinct) == 1 and host_ok and not seat_conflict(distinct[0], host))
    # Two registered nodes that share an entry and a model are not a pair. Only
    # block on that when no independent host can take the second vote; otherwise
    # the SAME_ENTRY guard would turn a working backfill into a premature block.
    ready_ids = [node for node in review_nodes if node.get("ready_review")]
    if (not host_can_fill and len(ready_ids) >= 2
            and len(_distinct(ready_ids)) < 2 and len(distinct) < 2):
        return {"route": "blocked", "reviewers": distinct[:1], "host": False,
                "label": None, "message": SAME_ENTRY}
    if len(distinct) >= 2:
        return {"route": "run", "reviewers": distinct[:2], "host": False,
                "label": None, "message": ""}
    if host_can_fill:
        return {"route": "run", "reviewers": distinct, "host": True, "label": None, "message": ""}
    if host and (host.get("worked") or host.get("author")) and len(distinct) < 2:
        return {"route": "ask_user", "reviewers": distinct, "host": False,
                "label": None, "message": HOST_WORKED}
    if user_chose_host and host_ok and not distinct:
        return {"route": "host_fallback", "reviewers": [], "host": True,
                "label": NO_INDEPENDENT, "message": ""}
    if not review_nodes:
        return {"route": "blocked", "reviewers": [], "host": False, "label": None, "message": SHORTAGE}
    return {"route": "ask_user", "reviewers": distinct, "host": False,
            "label": None, "message": ASK_HOST}


def worker_nodes(nodes: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    # Keep identities available for exclusions; only change Worker eligibility.
    return [
        dict(node, ready_review=False, ready_collab=False)
        if node.get("worker_capable") is False or node.get("interface") == "tmux" else node
        for node in nodes
    ]


def collab_nodes(nodes: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [node for node in nodes if node.get("ready_collab")]


def load_nodes_from_database(path: Any) -> List[Dict[str, Any]]:
    """Read the pool without importing the review package or the event store."""
    if not path or not Path(str(path)).is_file():
        return []
    import sqlite3
    from contextlib import contextmanager

    class _Reader:
        @contextmanager
        def read_only(self):
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
            finally:
                conn.close()

    return load_nodes(_Reader())


def active_names(config: Any, store: Any = None, purpose: str = "review") -> List[str]:
    """Names selected for this task. An empty pool is empty; mock fixtures stay mock."""
    nodes = load_nodes(store) if store is not None else load_nodes_from_database(
        getattr(config, "database_path", None)
    )
    if nodes:
        nodes = worker_nodes(nodes)
        if purpose == "collab":
            return sorted(str(node["node_id"]) for node in collab_nodes(nodes))
        decision = select_reviewers(nodes)
        if decision["route"] == "run" and decision["reviewers"]:
            return sorted(str(node["node_id"]) for node in decision["reviewers"])
        return []
    mocks = _mock_agents(config)
    if mocks:
        return sorted(agent.name for agent in mocks)
    return []


def skill_publish_review_roster(
    config: Any, store: Any = None,
) -> Tuple[List[str], Optional[Dict[str, Tuple[str, str]]]]:
    """All currently ready review nodes and their independence keys for skill-publish.

    Unlike ``active_names(purpose="review")`` which picks only the next 2 seats via
    ``choose_pair``, ``skill-publish`` verifies an already-completed review task, so any
    currently enabled & ready review node in the pool is eligible as long as >=2 distinct
    independent sources exist.
    """
    nodes = load_nodes(store) if store is not None else load_nodes_from_database(
        getattr(config, "database_path", None)
    )
    if nodes:
        ready = [node for node in _review_role_nodes(nodes) if node.get("ready_review")]
        independence_map: Dict[str, Tuple[str, str]] = {
            str(node["node_id"]): tuple(node.get("independence") or (str(node["node_id"]), ""))
            for node in ready
        }
        return sorted(independence_map), independence_map
    mocks = _mock_agents(config)
    if mocks:
        return sorted(agent.name for agent in mocks), None
    return [], {}


def review_report(nodes: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    # Status/doctor reports usable automated seats, without changing node data.
    manual_or_resource = sorted(str(node["node_id"]) for node in nodes
                                if node.get("worker_capable") is False
                                and (node.get("ready_review") or node.get("ready_collab")))
    nodes = worker_nodes(nodes)
    decision = select_reviewers(nodes)
    selected_pool_vote_count = len(decision["reviewers"])
    pool_ready_nodes = sorted(
        (
            {"node_id": str(node["node_id"]), "name": node.get("name") or str(node["node_id"])}
            for node in _review_role_nodes(nodes)
            if node.get("ready_review")
        ),
        key=lambda node: node["node_id"],
    )
    enough = decision["route"] == "run" and selected_pool_vote_count + int(bool(decision["host"])) >= 2
    return {
        "ok": enough,
        "enough": enough,
        "shortage": not enough,
        "message": "" if enough else (decision["message"] or SHORTAGE),
        "count": selected_pool_vote_count,  # Historical alias used by existing clients.
        "selected_pool_vote_count": selected_pool_vote_count,
        "pool_ready_node_count": len(pool_ready_nodes),
        "pool_ready_nodes": pool_ready_nodes,
        **({"not_worker_nodes": manual_or_resource,
            "not_worker_hint": "这些节点仅支持独立资源审查或人工接力，不用于后台队列；节点配置未修改"}
           if manual_or_resource else {}),
        "route": decision["route"],
    }


def _mock_agents(config: Any) -> List[Any]:
    """Unit-test fixtures. The retired standby flag is not part of the roster."""
    enabled = [agent for agent in getattr(config, "agents", []) or [] if getattr(agent, "enabled", False)]
    if not enabled or not all(getattr(agent, "type", "") == "mock" for agent in enabled):
        return []
    return [
        agent for agent in enabled
        if not getattr(agent, "standby", False) and getattr(agent, "raw", {}).get("standby") is not True
    ]


def bound_workspace_root(store: Any) -> Optional[Path]:
    if store is None:
        return None
    with store.read_only() as db:
        row = db.execute("SELECT payload_json FROM events WHERE event_type='agent_pool.workspace_bound' ORDER BY rowid DESC LIMIT 1").fetchone()
    return Path(json.loads(row[0])["root"]) if row else None


def workspace_root(config: Any, store: Any = None) -> Path:
    # No new configuration field: run.py's existing host argument is bound in
    # the shared audit log, and all processes read that same binding.
    return bound_workspace_root(store) or Path(config.runtime_dir) / "agent-workspaces"


def pool_source_fingerprint(source: Dict[str, Any]) -> str:
    # Bind execution fields and its attested test, not display names or ranking.
    import hashlib
    from .store_common import _canonical

    node = source.get("node") or {}
    test = node.get("test") or {}
    entry = node.get("entry")
    executable = None
    if isinstance(entry, str) and Path(entry).is_absolute():
        path = Path(entry).resolve(strict=True)
        info = path.stat()
        executable = [str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]
    stable = {
        "source": [source.get(key) for key in ("reviewer_id", "source_ref", "kind")],
        "node": {key: node.get(key) for key in (
            "agent", "interface", "entry", "entry_program", "model", "agent_type", "provider",
            "reasoning_effort", "enabled", "removed", "no_progress_seconds", "test_running"
        )},
        "test": {key: test.get(key) for key in ("status", "test_id", "spec_digest", "runner_digest",
                                               "evidence_digest", "event_id")},
        "executable": executable,
    }
    return hashlib.sha256(_canonical(stable).encode()).hexdigest()


def _agent_from_node(config: Any, node: Dict[str, Any], store: Any = None) -> AgentConfig:
    source = node.get("_source") or {
        "reviewer_id": node["node_id"],
        "kind": node.get("kind") or "review",
        "source_ref": node.get("source_ref") or ("agent-entry:" + str(node["node_id"])),
        "node": {
            "name": node.get("name") or node["node_id"],
            "agent": node.get("name") or node["node_id"],
            "interface": node.get("interface") or "cli",
            "entry": node.get("entry"),
            "model": node.get("model"),
            "agent_type": node.get("agent_type"),
            "no_progress_seconds": node.get("no_progress_seconds") or DEFAULT_NO_PROGRESS_SECONDS,
        },
    }
    raw = {
        "name": node["node_id"],
        "type": "pool_cli",
        "model": node.get("model"),
        "entry": node.get("entry"),
        "driver": infer_agent_type(node),
        "no_progress_seconds": node.get("no_progress_seconds") or DEFAULT_NO_PROGRESS_SECONDS,
        "pool_node": True,
        "pool_source": source,
        "workspace_root": str(workspace_root(config, store)),
        "pool_source_sha256": None,
    }
    try:
        raw["pool_source_sha256"] = pool_source_fingerprint(source)
    except (OSError, TypeError, ValueError, RuntimeError):
        pass  # A now-stale seat cannot start; valid historic receipts may remain evidence.
    if node.get("_preserved_frozen"):
        raw["preserved_frozen"] = True
        if node.get("_frozen_run_id"):
            raw["frozen_run_id"] = node["_frozen_run_id"]
    return AgentConfig(
        name=str(node["node_id"]),
        type="pool_cli",
        enabled=True,
        role=str(node.get("role") or ""),
        timeout_seconds=int(node.get("no_progress_seconds") or DEFAULT_NO_PROGRESS_SECONDS),
        app_config=config,
        raw=raw,
    )


def _frozen_execution_meta(store: Any, task_id: str) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """Read agent_runs and agent.started execution identities for frozen-task resume (R5)."""
    runs_by_id: Dict[str, Dict[str, Any]] = {}
    started_by_run: Dict[str, Dict[str, Any]] = {}
    if store is None or not hasattr(store, "read_only"):
        return runs_by_id, started_by_run
    with store.read_only() as db:
        for row in db.execute("SELECT * FROM agent_runs WHERE task_id=? ORDER BY created_at", (task_id,)):
            item = dict(row)
            runs_by_id[str(item["id"])] = item
        for row in db.execute(
            "SELECT payload_json FROM events WHERE task_id=? AND event_type='agent.started' ORDER BY sequence",
            (task_id,),
        ):
            try:
                payload = json.loads(str(row[0]))
            except (TypeError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            run_id = normalize_run_id(payload.get("run_id"))
            if run_id:
                started_by_run[run_id] = payload
    return runs_by_id, started_by_run


def _latest_resume_substitutes(store: Any, task_id: str, resume_generation: int) -> List[str]:
    if store is None or not hasattr(store, "read_only"):
        return []
    with store.read_only() as db:
        rows = db.execute(
            "SELECT payload_json FROM events WHERE task_id=? AND event_type='task.resumed' ORDER BY sequence DESC",
            (task_id,),
        ).fetchall()
    for row in rows:
        try:
            payload = json.loads(str(row[0]))
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        if int(payload.get("resume_generation") or 0) == int(resume_generation):
            subs = payload.get("explicit_substitutes") or []
            return [str(s) for s in subs if isinstance(s, str) and s.strip()]
    return []


def select_resume_reviewers(
    store: Any,
    task: Dict[str, Any],
    nodes: Sequence[Dict[str, Any]],
    *,
    exclude_ids: Iterable[str] = (),
    host: Optional[Dict[str, Any]] = None,
    user_chose_host: bool = False,
    frozen_workflow_agents: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """R5: Decoupled seat selection for resumed frozen tasks.

    Unlike initial dispatch (`select_reviewers` -> `choose_pair`), resuming a frozen
    task preserves valid completed seats by their frozen identity and receipt regardless
    of weekly ranking changes or later model edits, and only fills missing/failed seats
    according to explicit substitutes, recovered original failed seats, or independent
    pool substitutes, recording explicit per-seat selection reasons.
    """
    import hashlib
    from .output_hygiene import detect_reasoning_leak
    from .task_scores import choose_pair

    try:
        frozen = json.loads(str(task.get("freeze_json") or "{}"))
    except (TypeError, ValueError):
        frozen = {}
    if not isinstance(frozen, dict):
        frozen = {}
    excluded = {str(item) for item in exclude_ids}
    workflow_allowed = (
        {str(item) for item in frozen_workflow_agents if isinstance(item, str) and item}
        if frozen_workflow_agents is not None else None
    )
    by_id = {str(n.get("node_id")): n for n in nodes}
    runs_by_id, started_by_run = _frozen_execution_meta(store, str(task["id"]))

    chosen: List[Dict[str, Any]] = []
    chosen_ids: set[str] = set()
    preserved_ids: List[str] = []
    seat_reasons: List[Dict[str, Any]] = []

    from .skill_review_gate import evaluate_skill_receipt, is_managed_skill_review, load_run_receipt_meta
    skill_review = is_managed_skill_review(task)
    receipt_meta_by_run: Dict[str, Dict[str, Any]] = {}
    if skill_review:
        with store.read_only() as db:
            receipt_meta_by_run = load_run_receipt_meta(db, str(task["id"]))

    # 1. Preserve valid frozen completed seats (immune to ranking/week rotation).
    for item in frozen.get("completed_runs") or []:
        if not isinstance(item, dict):
            continue
        run_id = normalize_run_id(item.get("run_id"))
        nid = str(item.get("agent") or "")
        if not run_id or not nid or nid in chosen_ids:
            continue
        if nid in excluded or (workflow_allowed is not None and nid not in workflow_allowed):
            seat_reasons.append({"node_id": nid, "action": "dropped", "reason": "excluded_or_outside_frozen_roster", "run_id": run_id})
            continue
        run = runs_by_id.get(run_id)
        if not run or run.get("status") != "completed" or not run.get("output"):
            seat_reasons.append({"node_id": nid, "action": "dropped", "reason": "frozen_run_missing_or_incomplete", "run_id": run_id})
            continue
        actual_sha = hashlib.sha256(str(run.get("output") or "").encode()).hexdigest()
        if actual_sha != item.get("output_sha256") or detect_reasoning_leak(str(run.get("output") or "")):
            seat_reasons.append({"node_id": nid, "action": "dropped", "reason": "frozen_run_hash_or_hygiene_invalid", "run_id": run_id})
            continue
        if skill_review and not evaluate_skill_receipt(run.get("output"), receipt_meta=receipt_meta_by_run.get(run_id))["ok"]:
            seat_reasons.append({"node_id": nid, "action": "dropped", "reason": "invalid_skill_review_receipt", "run_id": run_id})
            continue

        live = by_id.get(nid)
        started = started_by_run.get(run_id) or {}
        execution = started.get("execution") if isinstance(started.get("execution"), dict) else {}
        pool_score = execution.get("pool_score") if isinstance(execution.get("pool_score"), dict) else {}
        frozen_model = (
            pool_score.get("model")
            or execution.get("configured_model")
            or (started.get("workday_identity") or {}).get("model")
            or (live.get("model") if live else None)
        )
        if frozen_model == "未记录":
            frozen_model = live.get("model") if live else None
        frozen_source_ref = pool_score.get("source_ref") or execution.get("pool_source_ref") or (live.get("source_ref") if live else None)
        frozen_view = dict(live) if live else {
            "node_id": nid,
            "kind": "review",
            "role": ROLE_REVIEW,
            "name": nid,
            "entry": execution.get("driver") or nid,
            "model": frozen_model,
            "interface": "cli",
            "agent_type": execution.get("driver") or "other",
            "source_ref": frozen_source_ref or ("agent-entry:" + nid),
            "entry_program": pool_score.get("entry_program"),
            "enabled": True,
            "removed": False,
            "test_passed": True,
            "ready_review": True,
            "no_progress_seconds": DEFAULT_NO_PROGRESS_SECONDS,
        }
        if frozen_model is not None:
            frozen_view["model"] = frozen_model
        if pool_score.get("entry_program"):
            frozen_view["entry_program"] = pool_score["entry_program"]
        if frozen_source_ref:
            frozen_view["source_ref"] = frozen_source_ref
        frozen_ind = independence_pair(frozen_view)
        frozen_view["independence"] = frozen_ind
        binding = execution.get("seat_binding")
        if isinstance(binding, dict) and binding.get("version") == 1:
            frozen_view["_receipt_program_identity"] = binding.get("program_identity")
        if any(seat_conflict(frozen_view, other) for other in chosen):
            seat_reasons.append({"node_id": nid, "action": "dropped", "reason": "duplicate_independence_key", "run_id": run_id})
            continue
        frozen_view["_preserved_frozen"] = True
        frozen_view["_frozen_run_id"] = run_id
        live_model = live.get("model") if live else None
        model_changed = bool(live is not None and frozen_model is not None and live_model != frozen_model)
        chosen.append(frozen_view)
        chosen_ids.add(nid)
        preserved_ids.append(nid)
        seat_reasons.append({
            "node_id": nid,
            "action": "preserved",
            "reason": "valid_frozen_receipt_model_changed" if model_changed else "valid_frozen_receipt",
            "frozen_model": frozen_model,
            "live_model": live_model,
            "model_changed": model_changed,
            "run_id": run_id,
        })

    # 2. Compute eligible ready pool candidates for missing seats.
    review_nodes = _review_role_nodes(nodes)
    if workflow_allowed is not None:
        review_nodes = [n for n in review_nodes if str(n.get("node_id")) in workflow_allowed]
    eligible = [
        n for n in review_nodes
        if n.get("ready_review") and str(n.get("node_id")) not in excluded and str(n.get("node_id")) not in chosen_ids
    ]
    eligible_by_id = {str(n["node_id"]): n for n in eligible}
    resume_gen = int(task.get("resume_generation") or 0)
    explicit_substitutes = _latest_resume_substitutes(store, str(task["id"]), resume_gen)
    target_seats = 2

    def _same_entry_collision(node: Dict[str, Any]) -> bool:
        return any(seat_conflict(node, other) for other in chosen)

    collision_seen = False
    rejected_substitutes: List[Dict[str, Any]] = []

    # 2a. Honor explicit user substitutes first.
    for sub_id in explicit_substitutes:
        if len(chosen) >= target_seats:
            break
        node = eligible_by_id.get(sub_id)
        if node is None:
            rejected_substitutes.append({"node_id": sub_id, "reason": "substitute_not_ready_or_excluded"})
            seat_reasons.append({"node_id": sub_id, "action": "rejected", "reason": "explicit_substitute_unavailable"})
            continue
        if _same_entry_collision(node):
            collision_seen = True
            rejected_substitutes.append({"node_id": sub_id, "reason": "substitute_same_source_as_preserved"})
            seat_reasons.append({"node_id": sub_id, "action": "rejected", "reason": "explicit_substitute_same_entry_collision"})
            continue
        chosen.append(node)
        chosen_ids.add(sub_id)
        seat_reasons.append({
            "node_id": sub_id,
            "action": "selected",
            "reason": "explicit_user_substitute",
            "live_model": node.get("model"),
        })

    if explicit_substitutes and rejected_substitutes and len(chosen) < target_seats:
        reason_msg = SAME_ENTRY if collision_seen else f"显式指定的替补节点当前不可用：{', '.join(r['node_id'] for r in rejected_substitutes)}"
        return {
            "route": "blocked" if collision_seen else "ask_user",
            "reviewers": chosen,
            "host": False,
            "label": None,
            "message": reason_msg,
            "resume_selection": {
                "resume_generation": resume_gen,
                "preserved_seats": preserved_ids,
                "selected_seats": [str(n["node_id"]) for n in chosen],
                "seat_reasons": seat_reasons,
                "explicit_substitutes": explicit_substitutes,
                "rejected_substitutes": rejected_substitutes,
                "ranking_bypassed_for_preserved": True,
            },
        }

    # 2b. Prefer original failed seat(s) if currently ready & independent of preserved seats.
    failed_ids = list(dict.fromkeys(
        str(item.get("agent")) for item in (frozen.get("failures") or [])
        if isinstance(item, dict) and item.get("agent")
    ))
    failed_prior_models: Dict[str, Optional[str]] = {}
    for run_id, started in started_by_run.items():
        agent_name = str(started.get("agent") or "")
        if agent_name in failed_ids:
            execution = started.get("execution") if isinstance(started.get("execution"), dict) else {}
            pool_score = execution.get("pool_score") if isinstance(execution.get("pool_score"), dict) else {}
            failed_prior_models[agent_name] = pool_score.get("model") or execution.get("configured_model")

    for fid in failed_ids:
        if len(chosen) >= target_seats:
            break
        if fid in chosen_ids:
            continue
        node = eligible_by_id.get(fid)
        if node is None:
            seat_reasons.append({"node_id": fid, "action": "skipped", "reason": "original_failed_node_not_ready"})
            continue
        if _same_entry_collision(node):
            collision_seen = True
            seat_reasons.append({
                "node_id": fid,
                "action": "skipped",
                "reason": "original_failed_node_model_collided_with_preserved_seat",
                "live_model": node.get("model"),
            })
            continue
        prior_model = failed_prior_models.get(fid)
        model_changed = bool(prior_model is not None and node.get("model") != prior_model)
        chosen.append(node)
        chosen_ids.add(fid)
        seat_reasons.append({
            "node_id": fid,
            "action": "selected",
            "reason": "original_failed_node_retested_model_changed" if model_changed else "original_failed_node_recovered",
            "prior_model": prior_model,
            "live_model": node.get("model"),
            "model_changed": model_changed,
        })

    # 2c. Fill any still-missing seat from remaining independent ready pool nodes.
    while len(chosen) < target_seats:
        remaining = [
            n for n in eligible
            if str(n["node_id"]) not in chosen_ids and not _same_entry_collision(n)
        ]
        if not remaining:
            if any(str(n["node_id"]) not in chosen_ids and _same_entry_collision(n) for n in eligible):
                collision_seen = True
            break
        picked = choose_pair(remaining)[0]
        pid = str(picked["node_id"])
        chosen.append(picked)
        chosen_ids.add(pid)
        seat_reasons.append({
            "node_id": pid,
            "action": "selected",
            "reason": "pool_substitute_for_unavailable_seat",
            "live_model": picked.get("model"),
        })

    host_ok = bool(host) and not host.get("worked") and not host.get("author") and str(host.get("id") or "") not in excluded
    host_can_fill = len(chosen) == 1 and host_ok and not seat_conflict(chosen[0], host)

    resume_meta: Dict[str, Any] = {
        "resume_generation": resume_gen,
        "preserved_seats": preserved_ids,
        "selected_seats": [str(n["node_id"]) for n in chosen],
        "seat_reasons": seat_reasons,
        "explicit_substitutes": explicit_substitutes,
        "ranking_bypassed_for_preserved": True,
    }
    if len(chosen) >= target_seats:
        return {"route": "run", "reviewers": chosen[:target_seats], "host": False,
                "label": None, "message": "", "resume_selection": resume_meta}
    if host_can_fill:
        resume_meta["seat_reasons"].append({"node_id": str(host.get("id") or "host"), "action": "selected", "reason": "host_backfill"})
        return {"route": "run", "reviewers": chosen, "host": True,
                "label": None, "message": "", "resume_selection": resume_meta}
    if collision_seen and len(chosen) < target_seats:
        return {"route": "blocked", "reviewers": chosen[:1], "host": False,
                "label": None, "message": SAME_ENTRY, "resume_selection": resume_meta}
    if host and (host.get("worked") or host.get("author")) and len(chosen) < target_seats:
        return {"route": "ask_user", "reviewers": chosen, "host": False,
                "label": None, "message": HOST_WORKED, "resume_selection": resume_meta}
    if user_chose_host and host_ok and not chosen:
        return {"route": "host_fallback", "reviewers": [], "host": True,
                "label": NO_INDEPENDENT, "message": "", "resume_selection": resume_meta}
    if not review_nodes and not chosen:
        return {"route": "blocked", "reviewers": [], "host": False,
                "label": None, "message": SHORTAGE, "resume_selection": resume_meta}
    return {"route": "ask_user", "reviewers": chosen, "host": False,
            "label": None, "message": ASK_HOST, "resume_selection": resume_meta}


def task_exclude_ids(task: Optional[Dict[str, Any]]) -> List[str]:
    if not task:
        return []
    snapshot = snapshot_of(task)
    found: List[str] = []
    for key in ("executor_ids", "author_ids", "collaborator_ids", "executors", "authors", "collaborators"):
        for item in snapshot.get(key) or []:
            if item:
                found.append(str(item))
    for key in ("executor", "author"):
        if snapshot.get(key):
            found.append(str(snapshot[key]))
    return found


def task_host(task: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not task:
        return None
    snapshot = snapshot_of(task)
    host = snapshot.get("host")
    return host if isinstance(host, dict) else None


def worker_roster(config: Any, store: Any, task: Any = None) -> Dict[str, Any]:
    """Who the worker may call on this poll. Historical config agents are not it."""
    all_nodes = load_nodes(store)
    report = review_report(all_nodes)
    nodes = worker_nodes(all_nodes)
    snapshot = snapshot_of(task) if task else {}
    plan = snapshot.get('release_review')
    if plan is not None:
        from .review_binding import check_pair, verify_dispatch, require, expand_exclusions
        try:
            verify_dispatch(plan, snapshot, task, config)
            from .task_participants import execution_context
            live = execution_context(store, task)
            excluded = set(live['excluded_ids']) | set(plan['excluded']) | set(task_exclude_ids(task))
            excluded = expand_exclusions(nodes, excluded, live.get('host'))
            keys = check_pair(nodes, list(plan['pool']), excluded, live.get('host'))
            require(keys == plan['pool'], '审查席位入口或模型变更，请重新预检')
            nodes = [n for n in nodes if n['node_id'] in keys]
        except (KeyError, OSError, TypeError, ValueError) as exc:
            return {'mode':'blocked', 'agents':[], 'message':str(exc), 'nodes':nodes, 'report':report}
    if snapshot.get("workflow", {}).get("phase") == "work":
        if nodes:
            collabs = collab_nodes(nodes)
            if not collabs:
                return {"mode": "blocked", "agents": [], "message": NO_COLLAB, "report": report,
                        "nodes": nodes, "decision": {"route": "blocked", "message": NO_COLLAB}}
            return {
                "mode": "pool",
                "agents": [_agent_from_node(config, node, store) for node in collabs],
                "message": "",
                "report": report,
                "nodes": nodes,
                "host": False,
                "label": None,
            }
        mocks = _mock_agents(config)
        if mocks:
            return {"mode": "mock", "agents": mocks, "message": "", "report": report, "nodes": []}
        return {"mode": "blocked", "agents": [], "message": NO_COLLAB, "report": report,
                "nodes": nodes, "decision": {"route": "blocked", "message": NO_COLLAB}}
    if nodes:
        from .task_participants import execution_context
        execution = execution_context(store, task) if task else {}
        exclude = list(set(task_exclude_ids(task)) | set(execution.get("excluded_ids", [])))
        if plan is not None:
            exclude = sorted(set(exclude) | set(plan['excluded']))
        host = execution.get("host") or task_host(task)
        user_chose_host = bool(snapshot.get("user_chose_host"))
        # Ranking changes after dispatch cannot rewrite a frozen review plan.
        frozen = snapshot.get('workflow',{})
        frozen_workflow_agents = frozen.get('agents', []) if frozen.get('phase') == 'review' else None
        is_resumed_frozen = bool(
            task is not None
            and task.get("freeze_json")
            and int(task.get("resume_generation") or 0) > 0
        )
        if is_resumed_frozen:
            decision = select_resume_reviewers(
                store,
                task,
                nodes,
                exclude_ids=exclude,
                host=host,
                user_chose_host=user_chose_host,
                frozen_workflow_agents=frozen_workflow_agents,
            )
        else:
            selection_nodes = [n for n in nodes if n['node_id'] in (frozen_workflow_agents or [])] if frozen_workflow_agents is not None else nodes
            decision = select_reviewers(selection_nodes, exclude_ids=exclude, host=host, user_chose_host=user_chose_host)
        if plan is not None and (decision["route"] != "run" or
                {n['node_id'] for n in decision['reviewers']} != set(plan['pool']) or
                bool(decision.get('host')) != bool(plan['host'])):
            return {'mode':'blocked', 'agents':[], 'nodes':nodes, 'report':report,
                    'message':'验收实际席位与本轮预检不一致，请重新核对'}
        if decision["route"] == "run" and decision["reviewers"]:
            return {
                "mode": "pool",
                "agents": [_agent_from_node(config, node, store) for node in decision["reviewers"]],
                "message": "",
                "report": report,
                "nodes": nodes,
                "host": bool(decision.get("host")),
                "label": decision.get("label"),
                "decision": decision,
                **({"resume_selection": decision["resume_selection"]} if decision.get("resume_selection") else {}),
            }
        if decision["route"] == "host_fallback":
            return {"mode": "awaiting_host", "agents": [], "message": "",
                    "label": decision.get("label") or NO_INDEPENDENT,
                    "report": report, "nodes": nodes, "decision": decision, "host": True}
        if decision["route"] == "ask_user":
            retest = any(n.get("readiness", {}).get("reason") == "test_required" for n in nodes)
            return {"mode": "ask_user", "agents": [], "message": (("节点调用摘要已变化，请重测。" if retest else "") + (decision["message"] or ASK_HOST)),
                    "report": report, "nodes": nodes, "decision": decision}
        return {"mode": "blocked", "agents": [], "message": decision["message"] or report["message"],
                "report": report, "nodes": nodes, "decision": decision}
    mocks = _mock_agents(config)
    if mocks:
        return {"mode": "mock", "agents": mocks, "message": "", "report": report, "nodes": []}
    if any(getattr(agent, "type", "") == "mock" for agent in getattr(config, "agents", [])):
        return {"mode": "mock_disabled", "agents": [], "message": "", "report": report, "nodes": []}
    return {"mode": "blocked", "agents": [], "message": SHORTAGE, "report": report, "nodes": []}


def intake_blockers(store: Any, *, needs_review: bool = True, needs_collab: bool = False) -> List[str]:
    nodes = load_nodes(store)
    blockers: List[str] = []
    if needs_collab and not collab_nodes(worker_nodes(nodes)):
        blockers.append(NO_COLLAB)
    if needs_review:
        report = review_report(nodes)
        if not report["enough"]:
            blockers.append(report["message"] or SHORTAGE)
    return blockers


# 运行用途：`agent.started` 的 execution.purpose 已经有两个值（页面的协作运行写
# `collaboration`，Worker 的审查运行写 `review`）。没有写 purpose 的是旧记录，按审查票
# 处理；显式写了别的用途（节点测试运行、协作运行）的运行不是这一票。
REVIEW_RUN_PURPOSES = (None, "", "review")


def review_vote_runs(db: Any, task_id: str) -> Dict[str, Dict[str, Any]]:
    """本任务的审查票按节点取最后一次，取的是那次运行的 run_id，不是“最新一行”。

    节点测试运行、协作运行即使写了同一个 agent_name，也不参与这一票：等宿主补票期间
    点一次“测试运行”不会让已跑完的审查票作废，也不会让节点被重新派活。
    """
    runs = [dict(row) for row in db.execute(
        "SELECT * FROM agent_runs WHERE task_id=? ORDER BY created_at", (task_id,))]
    purposes: Dict[str, Any] = {}
    for row in db.execute(
        "SELECT payload_json FROM events WHERE task_id=? AND event_type='agent.started'", (task_id,)
    ):
        try:
            payload = json.loads(str(row[0]))
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        run_id = normalize_run_id(payload.get("run_id"))
        if not run_id:
            continue
        execution = payload.get("execution") if isinstance(payload.get("execution"), dict) else {}
        purposes[run_id] = execution.get("purpose")
    runs_by_agent: Dict[str, List[Dict[str, Any]]] = {}
    for run in runs:
        if purposes.get(normalize_run_id(run.get("id"))) not in REVIEW_RUN_PURPOSES:
            continue
        runs_by_agent.setdefault(str(run.get("agent_name")), []).append(run)

    task_row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    from .skill_review_gate import is_managed_skill_review, load_run_receipt_meta, select_agent_skill_vote
    if task_row is not None and is_managed_skill_review(dict(task_row)):
        meta_map = load_run_receipt_meta(db, task_id)
        votes: Dict[str, Dict[str, Any]] = {}
        for agent_name, agent_runs in runs_by_agent.items():
            picked = select_agent_skill_vote(agent_runs, receipt_meta_by_run=meta_map)
            if picked is not None:
                votes[agent_name] = picked
        return votes

    return {agent_name: agent_runs[-1] for agent_name, agent_runs in runs_by_agent.items()}


# 保留已通过文件回执校验的页眉审查字段；与正文一起进入现有 output 和摘要。
# 不复制任务身份、路径等运行资料，也不生成 FINAL_ACCEPTANCE 代替节点正文。
def pool_receipt_output(result: Dict[str, Any]) -> str:
    """文件回执的审查页眉和正文只在入口合并一次，后续取证统一读取 output。

    C11-01: the body is stripped of reasoning markup with the same
    ``strip_reasoning_markup`` that build_release uses before judging a vote,
    so a leaked <think> prefix never reaches the persisted receipt.  This is a
    sanitizer, not a verdict: unexecuted tool markup is deliberately preserved
    and rejected by the downstream marker/leak gates (B19), and an empty result
    or tool-only placeholder is still refused — never washed into success.
    """
    from .output_hygiene import strip_reasoning_markup
    body = strip_reasoning_markup(str(result.get("body") or "")).strip()
    metadata = result.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    header = [key + ": " + str(metadata[key]) for key in REVIEW_HEADER_FIELDS if key in metadata]
    refs = result.get("evidence_refs")
    if isinstance(refs, list):
        header.extend("证据引用: " + (json.dumps(ref, ensure_ascii=False, sort_keys=True)
                      if isinstance(ref, (dict, list)) else str(ref)) for ref in refs)
    return "\n".join(header) + "\n---\n" + body if header else body


REVIEW_VERDICT_FIELD = re.compile(
    r"(?:审查结论|结论|verdict|FINAL_ACCEPTANCE)\s*[:：]\s*(?:\*\*)?\s*(PASS|FAIL|NEEDS_INFO)")


def review_vote_problem(text: Any, task=None) -> str:
    """池节点这一票的完整回执（保留页眉和正文）必须能当审查回执用：非空、过 B19、写明审查结论字段。

    缺结论字段的正文（例如节点测试运行回显的挑战原文）不是审查回执，不能算这一票。
    """
    from .output_hygiene import contains_non_answer_markers, detect_reasoning_leak
    if not isinstance(text, str) or not text.strip():
        return "正文为空"
    if contains_non_answer_markers(text) or detect_reasoning_leak(text):
        return "正文违反 B19"
    verdicts = set(REVIEW_VERDICT_FIELD.findall(text))
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        payload = None
    if isinstance(payload, dict) and payload.get('verdict') in {'PASS', 'FAIL', 'NEEDS_INFO'}:
        verdicts.add(payload['verdict'])
    if not verdicts:
        return "缺少审查结论字段（PASS / FAIL / NEEDS_INFO）"
    if len(verdicts) > 1:
        return "审查结论自相矛盾"
    if task is not None:
        from .value_scoring import value_receipt_problem
        return value_receipt_problem(dict(task), text)
    return ""


def runnable_tasks(store: Any) -> List[Dict[str, Any]]:
    import time
    with store.read_only() as conn:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE status IN ('pending','retry') AND run_after<=? "
            "ORDER BY priority DESC, created_at ASC",
            (time.time(),),
        ).fetchall()
    return [dict(row) for row in rows]


def peek_runnable(store: Any) -> Optional[Dict[str, Any]]:
    return next(iter(runnable_tasks(store)), None)


def gate_node(node: Dict[str, Any]) -> Dict[str, Any]:
    """The pool row the acceptance gate receives, with its real entry kept.

    Four keys alone (``node_id``/``enabled``/``test_passed``/``independence``)
    dropped the entry on the way to ``release_acceptance``, so a verified
    program could only be compared inside the pool and never against the host
    vote. The extra keys are exactly what ``entry_program`` and
    ``program_identity`` read; they are copied verbatim, never recomputed or
    written back. The original four keep their old meaning, and a stored row
    that has no entry stays four keys, so old receipts and payloads keep their
    previous (key-only) behaviour instead of failing.
    """
    return {key: node[key] for key in (
        "node_id", "enabled", "test_passed", "independence",
        "entry", "entry_program", "model", "agent_type", "interface",
    ) if key in node}


def snapshot_of(task: Dict[str, Any]) -> Dict[str, Any]:
    try:
        value = json.loads(task.get("execution_snapshot_json") or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def needs_review(task: Dict[str, Any]) -> bool:
    snapshot = snapshot_of(task)
    if snapshot.get("needs_review") is False:
        return False
    if snapshot.get("workflow", {}).get("phase") == "work" and snapshot.get("needs_review") is not True:
        return False
    return True


def legacy_names(names: Iterable[str]) -> bool:
    return bool(set(names) & LEGACY_AGENT_NAMES)


def declared_work_tasks(snapshot: Dict[str, Any]) -> Tuple[List[str], bool]:
    """任务自己声明的来源工作任务，以及有没有明确写“没有来源工作任务”。

    发布验收要从来源任务读出作者和执行者，所以验收任务必须声明来源（`--work-task`），
    或者明确写明没有（`--no-work-task`）。什么都不写不算声明，构包拒收。
    """
    context = snapshot.get("review_context") if isinstance(snapshot.get("review_context"), dict) else {}
    workflow = snapshot.get("workflow") if isinstance(snapshot.get("workflow"), dict) else {}
    declared = []
    for value in (context.get("work_task_id"), workflow.get("work_task_id")):
        if isinstance(value, str) and value.strip():
            declared.append(value.strip())
    for value in snapshot.get("source_task_ids") or []:
        if isinstance(value, str) and value.strip():
            declared.append(value.strip())
    explicit_none = bool(context.get("no_work_task") or snapshot.get("no_work_task"))
    return sorted(set(declared)), explicit_none


FROZEN_HOST_FIELDS = ("id", "entry", "model")


def frozen_host_identity(evidence: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """Host id/entry/model as frozen in ``task.execution_snapshot_json``.

    ``host_vote_conclusion`` already read the model out of this record and
    checked that the host receipt is bound to the same frozen snapshot; it
    leaves only ``host_id``/``model`` on the conclusion, so the entry has to be
    read back from the record the upstream validator checked — never from a new
    field on the evidence or the conclusion.

    ``None`` means the evidence carries no frozen host record at all (old
    evidence, or conclusions built by hand in a fixture): that vote keeps its
    previous ``host:<id>`` + model key and is neither refused nor given a
    program check. When the record does claim a host, the three fields are
    returned as text (blank included) so an incomplete claim can never be
    mistaken for a matching vote.
    """
    if not isinstance(evidence, dict):
        return None
    task = evidence.get("task")
    if not isinstance(task, dict):
        return None
    context = snapshot_of(task).get("review_context")
    if not isinstance(context, dict):
        return None
    host = context.get("host")
    if not isinstance(host, dict):
        return None

    def text(field: str) -> str:
        value = host.get(field)
        return value.strip() if isinstance(value, str) else ""

    return {field: text(field) for field in FROZEN_HOST_FIELDS}


def host_vote_program_node(identity: Dict[str, str]) -> Dict[str, Any]:
    """One frozen host identity in the shape the program helpers already read.

    The host route is a CLI entry (``review_binding`` freezes exactly
    ``{id, entry, model}``), so it is marked ``cli``: without that flag an
    absolute entry would be kept as raw text instead of being verified and
    collapsed onto its family token, and a host could hide behind its own
    alias. Nothing is written back to the record.
    """
    host_id = str(identity.get("id") or "")
    return {"id": host_id, "node_id": "host:" + host_id, "interface": "cli",
            "entry": str(identity.get("entry") or ""),
            "model": identity.get("model") or None}


def _same_recorded_source(one: Sequence[Any], two: Sequence[Any]) -> bool:
    """Same recorded source identity, model ignored where the key ignores it.

    ``independence_pair`` returns ``(identity, model label)`` and blanks the
    label for DSH or a blank model. A host vote's own key is ``host:<id>``, so
    it can never collide with a pool key; comparing the identity parts closes
    the family-token-versus-real-path alias that ``program_conflict`` cannot
    see (a token is not an absolute path).
    """
    left, right = tuple(one or ()), tuple(two or ())
    if len(left) < 2 or len(right) < 2 or not left[0] or left[0] != right[0]:
        return False
    return not left[1] or not right[1] or left[1] == right[1]


def _bound(item: Dict[str, Any], evidence: Dict[str, Any]) -> bool:
    prompt = evidence.get("frozen_prompt_sha256")
    manifest = evidence.get("source_manifest_sha256")
    if not prompt or not manifest:
        return False
    return item.get("prompt_sha256") == prompt and item.get("manifest_sha256") == manifest


def release_acceptance(evidence: Dict[str, Any], pool_nodes: Sequence[Dict[str, Any]] = ()) -> Tuple[bool, str]:
    """At least two passing conclusions, one of them a live pool node.

    The host may be one vote only when execution records show that host did
    not write or run this release. Two host votes, a single vote, an old
    fixed-name pair, and a standby substitution are refused. Conclusions must
    share one frozen prompt and one source manifest.

    A host vote is bound to the host the *frozen record* names: the record must
    carry all three of id/entry/model, the id must be the id on the vote, the
    vote's model must be the record's model, and that entry/model are then
    compared against every pool vote by the same ``program_conflict`` used
    inside the pool (plus the recorded source identity, which is what a family
    token carries). An incomplete or disagreeing record is refused instead of
    falling back to the old ``host:<id>`` key. Evidence without a frozen host
    record at all keeps its previous behaviour.
    """
    if not isinstance(evidence, dict):
        return False, "验收证据不是对象"
    if evidence.get("standby_substituted") or evidence.get("successful_agents"):
        names = evidence.get("successful_agents") or []
        if legacy_names(names) or evidence.get("standby_substituted"):
            return False, "验收不再接受固定后台名字或备用补位"
        if names and not evidence.get("conclusions"):
            return False, "验收不再接受固定后台名字"
    conclusions = evidence.get("conclusions")
    if not isinstance(conclusions, list) or len(conclusions) < 2:
        return False, "合格结论不足 2 份"
    passed = [item for item in conclusions if isinstance(item, dict) and item.get("passed") is True]
    if len(passed) < 2:
        return False, "合格结论不足 2 份"
    if any(not _bound(item, evidence) for item in passed):
        return False, "回执没有绑定同一份冻结题面和源码清单"
    keys = []
    pool_votes = 0
    host_votes = 0
    voted: List[Tuple[Dict[str, Any], Tuple[str, str]]] = []
    host_identity = frozen_host_identity(evidence)
    by_id = {str(node.get("node_id")): node for node in pool_nodes}
    raw_execution = evidence.get("execution")
    if not isinstance(raw_execution, dict):
        if any(item.get("source") == "host" for item in passed):
            return False, "execution 记录缺失，拒绝宿主票"
        execution = {}
    else:
        execution = raw_execution
    authors = {str(item) for item in execution.get("author_ids") or []}
    executors = {str(item) for item in execution.get("executor_ids") or []}
    for item in passed:
        if item.get("source") == "host":
            host_votes += 1
            host_id = str(item.get("host_id") or "")
            if "checked_idle_ids" not in execution:
                return False, "execution 记录缺失，拒绝宿主票"
            if host_id in authors or host_id in executors:
                return False, "宿主是作者或执行者，不能计票"
            if host_id not in {str(v) for v in execution.get("checked_idle_ids") or []}:
                return False, "宿主没干活必须对照任务执行记录，不能只靠自述"
            if host_identity is not None:
                missing = [field for field in FROZEN_HOST_FIELDS if not host_identity[field]]
                if missing:
                    # A frozen record that cannot name the entry is not a second
                    # seat: falling back to host:<id>+model would silently pass
                    # the bypass this check exists for.
                    return False, ("冻结记录里的宿主身份不完整（缺 " + "、".join(missing)
                                   + "），不能算独立一票")
                if host_identity["id"] != host_id:
                    return False, "宿主票的宿主身份和冻结记录不一致"
                if str(item.get("model") or "").strip() != host_identity["model"]:
                    # 结论的模型必须就是冻结记录里的那个模型；任一侧为空都不算。
                    return False, "宿主的模型和冻结记录不一致，不能算独立一票"
            keys.append(("host:" + host_id, str(item.get("model") or "")))
            continue
        node_id = str(item.get("node_id") or "")
        if node_id in LEGACY_AGENT_NAMES:
            return False, "验收不再接受固定后台名字"
        node = by_id.get(node_id)
        if node is None or not node.get("enabled") or not node.get("test_passed"):
            return False, "池节点未开启或没有测试通过"
        if node_id in authors or node_id in executors:
            return False, "干过这次发布的节点不能计票"
        pool_votes += 1
        key = tuple(node.get("independence") or independence_pair(node))
        voted.append((node, key))
        keys.append(key)
    if host_votes > 1 or pool_votes < 1:
        return False, "至少 1 份结论来自池节点，不能两票都是宿主"
    if len(set(keys)) < len(keys):
        return False, "结论的入口程序和模型不是彼此独立"
    for index, (node, _key) in enumerate(voted):
        for other, _other in voted[index + 1:]:
            if program_conflict(node, other):
                return False, "结论的入口程序和模型不是彼此独立"
    if host_votes and host_identity is not None:
        try:
            host_node = host_vote_program_node(host_identity)
            host_key = independence_pair(host_node)
        except ValueError:
            # An entry that cannot be verified at all is not a second seat.
            return False, "宿主入口身份无法核实，不能算独立一票"
        for node, key in voted:
            if program_conflict(node, host_node) or _same_recorded_source(host_key, key):
                return False, "结论的入口程序和模型不是彼此独立"
    return True, ""
