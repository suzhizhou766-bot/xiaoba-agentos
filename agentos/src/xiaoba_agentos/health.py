from __future__ import annotations

import hashlib
import json
import os
import plistlib
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, Optional

from .config import AppConfig, file_identity, same_file_identity
from .adapters import CLI_IDLE_TIMEOUT_SECONDS
from .gateway import local_cli_readiness
from .interpreter import describe as describe_interpreter
from .knowledge import KnowledgeCatalog
from .memory import MemoryBridge
from .release import release_binding_status
from .retained import collect as retained_check
from .skills import SkillRegistry
from .store import EventStore
from .standby_health import coverable_health


def model_paths(agents: list[Any]) -> Dict[str, list[str]]:
    """Describe each enabled Agent's real network and credential path."""
    return {
        agent.name: (
            ["agy_cli", "antigravity_local_account", "antigravity_service"]
            if agent.type == "local_cli" and agent.raw.get("driver") == "agy"
            else
            ["dsh_cli", "dsh_local_settings", "provider_endpoint"]
            if agent.type == "local_cli" and agent.raw.get("driver") == "dsh"
            else
            ["qoder_cli", "qodercli_local_login", "qoder_service"]
            if agent.type == "local_cli" and agent.raw.get("driver") == "qoder"
            else []
        )
        for agent in agents
    }


_ENTRYPOINT_DEFAULT_CONFIG = re.compile(r'^DEFAULT_CONFIG = Path\("(?P<path>[^"\n]+)"\)$', re.MULTILINE)
_ENTRYPOINT_NAMES = ("xiaoba", "verify-release")
_ENTRYPOINT_ROOTS = (".agents", ".codex")
_SERVICE_LABELS = {
    "worker_service": "com.xiaoba.agentos",
    "review_center_service": "com.xiaoba.review-center",
}
# Written by the review backend while it runs (the monitor centre starts it on demand).
_REVIEW_BACKEND_STATE = ("review-center", "backend-state.json")


def runtime_identity_check(
    config: AppConfig,
    store: EventStore,
    *,
    expected_db_identity: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """R3: Verify that the in-memory AppConfig bytes and SQLite file identity still match disk."""
    problems: list[str] = []
    snapshot = config.identity_snapshot(database_path=store.path)
    disk_sha: Optional[str] = None
    if getattr(config, "_parsed_sha256", None) is not None:
        try:
            disk_sha = hashlib.sha256(config.path.read_bytes()).hexdigest()
        except OSError:
            problems.append(f"配置文件不可读：{config.path}")
        else:
            if disk_sha != config.config_sha256:
                problems.append("配置文件内容在加载后已变化（同路径换内容），请重新加载或重启进程")
    if config.database_path.resolve() != store.path.resolve():
        problems.append("配置数据库路径与当前运行库不一致")
    live_db = file_identity(store.path)
    if expected_db_identity is not None and not same_file_identity(expected_db_identity, live_db):
        problems.append("运行数据库文件在进程启动后已被替换，请重启进程")
    return {
        "ok": not problems,
        "problems": problems,
        "snapshot": snapshot,
        "disk_config_sha256": disk_sha,
        "database_identity": live_db,
    }


def monitor_database_identity(
    config: AppConfig,
    monitor_json: Optional[Path] = None,
    *,
    backend_state: Optional[Path] = None,
    env: Optional[Dict[str, str]] = None,
    worker_plist: Optional[Path] = None,
):
    """Read-only B09 check using the exact resolver shipped to the monitor.

    Missing optional monitor installation is unavailable, not a daily-task gate.
    A configured monitor with a different database/config is a real mismatch.
    """
    from .review_ui_install import ASSETS as _UI_ASSETS, resolve_asset_path as _resolve_ui_asset
    canonical = _resolve_ui_asset(_UI_ASSETS, "agentos_config.py")
    if (_UI_ASSETS / "agentos_config.py").is_file():
        from .review_ui_assets.agentos_config import agentos_config_path
    else:
        import importlib.util as _ilu
        _spec = _ilu.spec_from_file_location("xiaoba_agentos._canonical_agentos_config", canonical)
        _mod = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        agentos_config_path = _mod.agentos_config_path
    monitor_json = Path(monitor_json) if monitor_json else (
        Path(config.memory["obsidian_vault"]).expanduser().resolve().parent / "工具/小八监看/monitor.json")
    out = {"ok": False, "status": "unavailable", "monitor_json": str(monitor_json),
           "identities": {}, "problems": [], "warnings": []}
    if not monitor_json.is_file():
        out["warnings"].append("监看配置未安装或不可读，B09 无法核验")
        return out
    issues = []
    shared = monitor_json.parent / "monitor_core/agentos_config.py"
    try:
        matches = shared.read_bytes() == canonical.read_bytes()
    except OSError:
        issues.append("unavailable")
        out["problems"].append("监看公共配置解析器未安装或不可读")
    else:
        if not matches:
            issues.append("different_config")
            out["problems"].append("监看公共配置解析器与当前发布不一致")
    try:
        raw = json.loads(monitor_json.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("monitor.json 必须是对象")
        raw = dict(raw, root=str(monitor_json.parent))
        raw.setdefault("agentos_project", str(config.project_dir))
        selected = agentos_config_path(raw, env=env, worker_plist=worker_plist)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        out["problems"].append("监看配置不可读：" + type(exc).__name__)
        return out

    def identity(label, path):
        try:
            path = Path(path).expanduser().resolve()
            native = AppConfig.load(path)
            item = {"path": str(path), "database": str(native.database_path.resolve()),
                    "database_identity": file_identity(native.database_path),
                    "sha256": native.config_sha256}
            out["identities"][label] = item
            return item
        except Exception as exc:
            issues.append("unavailable")
            out["problems"].append(label + " 配置不可读：" + type(exc).__name__)
            return None
    session = identity("session", config.path)
    if session is not None and getattr(config, "_parsed_sha256", None) is not None:
        if config.config_sha256 != session["sha256"]:
            issues.append("different_config")
            out["problems"].append("当前会话加载的配置快照与磁盘配置内容不一致")
            session["loaded_sha256"] = config.config_sha256
    monitor = identity("monitor", selected)
    def compare(label, other):
        if session is None or other is None:
            return
        if session["database"] != other["database"]:
            issues.append("different_database")
            out["problems"].append(label + " 的库不同于当前会话库")
        elif session["sha256"] != other["sha256"]:
            issues.append("different_config")
            out["problems"].append(label + " 的配置内容不同于当前会话配置")
    compare("monitor", monitor)
    state_path = Path(backend_state) if backend_state else config.runtime_dir.joinpath(*_REVIEW_BACKEND_STATE)
    if state_path.is_file():
        try:
            record = json.loads(state_path.read_text(encoding="utf-8"))
            pid = record["pid"]
            recorded_path = record["config_path"]
            if type(pid) is not int or pid <= 0 or not isinstance(recorded_path, str) or not recorded_path.strip():
                raise ValueError("后端身份字段无效")
            try:
                os.kill(pid, 0)
                alive = True
            except ProcessLookupError:
                alive = False
            except PermissionError:
                alive = True
            if not alive:
                issues.append("stale")
                out["warnings"].append("裁决后端进程记录已过期（stale）")
                out["identities"]["review_backend"] = {"path": recorded_path, "pid": pid, "alive": False}
            else:
                backend = identity("review_backend", recorded_path)
                if backend:
                    backend.update(pid=pid, alive=True)
                    if record.get("process_generation"):
                        backend["process_generation"] = str(record["process_generation"])
                    recorded_sha = record.get("config_sha256")
                    recorded_db = record.get("database_path")
                    recorded_db_id = record.get("database_identity")
                    if isinstance(recorded_sha, str) and recorded_sha.strip():
                        backend["loaded_sha256"] = recorded_sha
                    if isinstance(recorded_db, str) and recorded_db.strip():
                        backend["loaded_database"] = str(Path(recorded_db).expanduser().resolve())
                    if isinstance(recorded_db_id, dict):
                        backend["loaded_database_identity"] = recorded_db_id
                    if session is not None:
                        if backend.get("loaded_database") and backend["loaded_database"] != session["database"]:
                            issues.append("different_database")
                            out["problems"].append("review_backend 启动时绑定的库不同于当前会话库")
                        elif isinstance(recorded_db_id, dict) and recorded_db_id.get("exists") and not same_file_identity(
                            recorded_db_id, session["database_identity"]
                        ):
                            issues.append("different_database")
                            out["problems"].append("review_backend 启动时绑定的数据库文件已被替换，请重启裁决后端")
                        elif backend.get("loaded_sha256") and backend["loaded_sha256"] != session["sha256"]:
                            issues.append("different_config")
                            out["problems"].append("review_backend 启动时加载的配置快照与当前配置内容不一致，请重启裁决后端")
                compare("review_backend", backend)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            issues.append("unavailable")
            out["problems"].append("裁决后端状态记录损坏：" + type(exc).__name__)
    else:
        out["warnings"].append("没有运行中的裁决后端，当前只核 monitor 与会话两方")
    priority = ("different_database", "different_config", "unavailable", "stale")
    out["status"] = next((v for v in priority if v in issues), "ok")
    out["ok"] = out["status"] == "ok"
    return out


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except (OSError, ValueError):
        return False


def _review_backend_record(config: AppConfig) -> Optional[Dict[str, Any]]:
    """Live identity record of the running review backend, if any."""
    state = config.runtime_dir.joinpath(*_REVIEW_BACKEND_STATE)
    try:
        record = json.loads(state.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            return None
        pid = int(record["pid"])
        raw_path = record["config_path"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if pid <= 0 or not isinstance(raw_path, str) or not raw_path.strip():
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except OSError:
        pass  # exists but not signalable from here (e.g. sandbox): still a live consumer
    return dict(record, pid=pid, config_path=raw_path)


def _review_backend_config(config: AppConfig) -> Optional[Path]:
    """Config path of the review backend that is running right now, if any."""
    record = _review_backend_record(config)
    return Path(record["config_path"]) if record else None


def config_consistency(
    config: AppConfig,
    release_binding: Optional[Dict[str, Any]] = None,
    *,
    home: Optional[Path] = None,
    monitor_json: Optional[Path] = None,
) -> Dict[str, Any]:
    """Check that the known consumers of this project run on one configuration.

    Scope, exactly: this session's config; the entrypoints installed under
    ~/.agents and ~/.codex (skills/xiaoba-agentos/scripts/{xiaoba,
    verify-release}); the XIAOBA_CONFIG of the worker and review-center
    LaunchAgents; and the config recorded by a review backend that is running
    on demand under the monitor centre. Installed entrypoints are compared with the release copy
    because the source manifest does not cover them. Copies installed anywhere
    else are not seen, so this is not a guarantee about every entrypoint.
    """
    home = home or Path.home()
    project = config.project_dir
    problems: list = []
    warnings: list = []
    consumers: Dict[str, Dict[str, Any]] = {}

    def register(name: str, path: Path) -> None:
        if not _inside(path, project):
            return  # belongs to another installation
        entry: Dict[str, Any] = {"path": str(path)}
        try:
            entry["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            entry["sha256"] = None
            problems.append(f"{name}: 配置文件不可读：{path}")
        consumers[name] = entry

    register("session", config.path)

    release_dir = (release_binding or {}).get("release_dir")
    reference_root = (
        Path(str(release_dir)) / "agentos" if release_dir else project
    ) / ".agents" / "skills" / "xiaoba-agentos" / "scripts"
    entrypoints: Dict[str, Any] = {}
    for install_root, name in (
        (root, name) for root in _ENTRYPOINT_ROOTS for name in _ENTRYPOINT_NAMES
    ):
        installed = home / install_root / "skills" / "xiaoba-agentos" / "scripts" / name
        key = f"{install_root}/{name}"
        if not installed.is_file():
            continue
        try:
            text = installed.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            problems.append(f"已安装入口不可读：{installed}")
            continue
        match = _ENTRYPOINT_DEFAULT_CONFIG.search(text)
        if not match:
            # Cannot tell which installation this is; never skip it silently.
            entrypoints[key] = {"installed": str(installed), "ok": False}
            problems.append(f"已安装入口的默认配置行无法解析：{installed}")
            continue
        if not _inside(Path(match.group("path")), project):
            continue  # belongs to another installation
        if name == "xiaoba":
            register(f"installed_entrypoint:{install_root}", Path(match.group("path")))
        reference = reference_root / name
        state: Dict[str, Any] = {"installed": str(installed), "reference": str(reference)}
        try:
            expected = reference.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            state["ok"] = False
            problems.append(f"入口参照文件不可读：{reference}")
        else:
            normalize = lambda value: _ENTRYPOINT_DEFAULT_CONFIG.sub("DEFAULT_CONFIG = <config>", value)
            state["ok"] = normalize(text) == normalize(expected)
            if not state["ok"]:
                problems.append(f"已安装入口与发布入口不一致（默认配置路径以外的差异）：{installed}")
        entrypoints[key] = state

    for name, label in _SERVICE_LABELS.items():
        plist = home / "Library" / "LaunchAgents" / f"{label}.plist"
        if not plist.is_file():
            continue
        try:
            with plist.open("rb") as handle:
                environment = plistlib.load(handle).get("EnvironmentVariables") or {}
        except (OSError, ValueError, plistlib.InvalidFileException):
            warnings.append(f"{name}: LaunchAgent 不可解析：{plist}")
            continue
        value = environment.get("XIAOBA_CONFIG")
        if value:
            register(name, Path(str(value)))

    backend_record = _review_backend_record(config)
    if backend_record is not None:
        backend_path = Path(backend_record["config_path"])
        register("review_backend", backend_path)
        if "review_backend" in consumers:
            recorded_sha = backend_record.get("config_sha256")
            recorded_db = backend_record.get("database_path")
            recorded_db_id = backend_record.get("database_identity")
            if isinstance(recorded_sha, str) and recorded_sha.strip():
                consumers["review_backend"]["loaded_sha256"] = recorded_sha
                consumers["review_backend"]["sha256"] = recorded_sha
            if backend_record.get("process_generation"):
                consumers["review_backend"]["process_generation"] = str(backend_record["process_generation"])
            if isinstance(recorded_db, str) and recorded_db.strip():
                consumers["review_backend"]["database"] = str(Path(recorded_db).expanduser().resolve())
                if Path(recorded_db).expanduser().resolve() != config.database_path.resolve():
                    problems.append("review_backend 启动时绑定的数据库路径与当前会话不一致")
            if isinstance(recorded_db_id, dict) and recorded_db_id.get("exists"):
                consumers["review_backend"]["database_identity"] = recorded_db_id
                if not same_file_identity(recorded_db_id, file_identity(config.database_path)):
                    problems.append("review_backend 启动时绑定的数据库文件已被替换，请重启裁决后端")

    monitor = monitor_database_identity(
        config, monitor_json, worker_plist=home / "Library/LaunchAgents/com.xiaoba.agentos.plist")
    # Only an actual mismatch gates execution. An absent monitor or stopped
    # backend remains explicit diagnostic information, never blocks daily work.
    if monitor["status"] in {"different_database", "different_config"}:
        problems.extend(monitor["problems"])
    elif Path(monitor["monitor_json"]).is_file():
        warnings.extend(monitor["problems"])
    if Path(monitor["monitor_json"]).is_file():
        warnings.extend(monitor["warnings"])

    hashes = {entry["sha256"] for entry in consumers.values() if entry["sha256"]}
    if len(hashes) > 1:
        problems.append(
            "各入口使用的配置内容不一致："
            + "；".join(f"{name}={entry['path']}" for name, entry in sorted(consumers.items()))
        )
    elif len({entry["path"] for entry in consumers.values()}) > 1:
        warnings.append(
            "各入口使用的配置路径不同，当前内容相同但后续修改会分叉："
            + "；".join(f"{name}={entry['path']}" for name, entry in sorted(consumers.items()))
        )
    return {
        "ok": not problems,
        "consumers": consumers,
        "installed_entrypoints": entrypoints,
        "monitor_database_identity": monitor,
        "problems": problems,
        "warnings": warnings,
    }


def execution_blockers(config: AppConfig, store: EventStore, *, needs_review: bool = True,
                       needs_collab: bool = False) -> list:
    """Why a task submitted right now would sit in the queue unexecuted.

    Review and collaboration come from the Agent pool. An all-mock config is
    the unit-test fixture and keeps the old local gate. Historical config
    agents are not called and do not have to be probed.
    """
    enabled = [agent for agent in config.agents if agent.enabled]
    if not enabled and config.agents and all(agent.type == "mock" for agent in config.agents):
        return ["没有启用任何 Agent"]
    if not (enabled and all(agent.type == "mock" for agent in enabled)):
        from .pool_dispatch import intake_blockers
        return intake_blockers(store, needs_review=needs_review, needs_collab=needs_collab)
    primaries = config.primary_agents
    standbys = config.standby_agents
    if not primaries and not standbys:
        return ["没有启用任何 Agent"]
    standby = standbys[0] if standbys else None
    blockers: list = []
    required = int(config.worker.get("minimum_successful_agents", 2))
    # Only with a standby: the message is about the standby. A legacy config
    # with too few primaries and no standby is refused by doctor's own
    # `enough_agents` check (ready_for_external_tasks stays false), worded
    # without the standby; run_once refuses it before leasing as well.
    if standby is not None and len(primaries) < required:
        blockers.append(
            f"启用的主后台只有 {len(primaries)} 个，少于 {required} 个；"
            "备用后台只在主后台故障时临时补位，不顶替被停用的主后台"
        )
    try:
        status = local_cli_readiness(config, primaries)
    except Exception as exc:  # noqa: BLE001 - a broken gate is itself a blocker
        blockers.append(f"{type(exc).__name__}: {exc}")
    else:
        if not status.get("ok", False):
            blockers.extend(str(item) for item in status.get("problems", []) or ["readiness check failed"])
    names = [agent.name for agent in primaries] + ([standby.name] if standby is not None else [])
    rows = {
        row["agent_name"]: row
        for row in store.agent_health(
            enabled_names=names,
            max_age_seconds=float(config.worker.get("health_max_age_seconds", 86400)),
        )
    }
    if rows or any(agent.type == "local_cli" for agent in primaries):
        unhealthy = [
            agent
            for agent in primaries
            if rows.get(agent.name, {}).get("status", "unprobed") != "healthy"
        ]
        covered = (
            1
            if (standby is not None and rows.get(standby.name, {}).get("status") == "healthy"
                and len(unhealthy) == 1 and coverable_health(rows.get(unhealthy[0].name)))
            else 0
        )
        if len(unhealthy) > covered:
            for agent in unhealthy:
                status = rows.get(agent.name, {}).get("status", "unprobed")
                blockers.append(f"{agent.name}: 实际推理健康状态为 {status}，需要先运行 session-start")
    return blockers


def declared_automatic_actions(config: AppConfig) -> list:
    """Recovery actions the loaded config still declares; none of them run."""
    declared = config.raw.get("recovery", {}).get("automatic_actions", []) or []
    return sorted({str(item) for item in declared})


def _release_read_only(binding: Dict[str, Any]) -> Dict[str, Any]:
    """Report (never fail on) whether the current release directory is sealed read-only.

    Since v1.6.5 a successful switch seals the activated release.  A writable
    release is not broken, but any process that writes into it -- a Python
    bytecode cache, for instance -- makes the entrypoint's file-set check fail.
    """
    release_dir = binding.get("release_dir")
    if not release_dir:
        return {"checked": False}
    root = Path(release_dir)
    writable = 0
    try:
        for path in [root, *root.rglob("*")]:
            if not path.is_symlink() and path.stat().st_mode & 0o222:
                writable += 1
    except OSError:
        return {"checked": False}
    return {"checked": True, "sealed": writable == 0, "writable_entries": writable}


def backend_cli_readiness(config: AppConfig) -> tuple:
    """(primaries, standby) CLI wiring checks.

    Only the primaries gate readiness. A standby never counts toward the pair,
    so a broken standby (e.g. qodercli's versioned link dangling after a
    self-update) must not block session-start, intake or install; doctor
    reports it on its own (v1.6.5 pre-review, R8).
    """
    primaries = local_cli_readiness(config, config.primary_agents)
    standbys = config.standby_agents
    standby = (local_cli_readiness(config, standbys) if standbys
               else {"ok": True, "checks": [], "problems": []})
    return primaries, standby


def _memory_lifecycle_checks(bridge: MemoryBridge, store: EventStore) -> tuple[dict, dict]:
    """Keep existing lifecycle gates; report already excluded rejection residue separately."""
    def failure(exc: Exception) -> dict:
        return {"ok": False, "checked": 0, "problems": [str(exc)]}

    failures = (OSError, RuntimeError, ValueError, sqlite3.Error)
    try:
        rows = store.memory_lifecycle_rows()
    except failures as exc:
        return failure(exc), {"ok": False, "checked": 0, "problems": [], "audit_unavailable": True}
    rejected = [row for row in rows if row["status"] == "final_rejected"]
    other = [row for row in rows if row["status"] != "final_rejected"]
    try:
        lifecycle = bridge.audit_lifecycle(other)
    except failures as exc:
        lifecycle = failure(exc)
    try:
        rejected_audit = bridge.audit_lifecycle(rejected) if rejected else {
            "ok": True, "checked": 0, "problems": [],
        }
    except failures as exc:
        rejected_audit = failure(exc)
    return lifecycle, rejected_audit


def doctor(config: AppConfig, store: EventStore, entity_root: Optional[Path] = None) -> Dict[str, Any]:
    integrations = config.integrations
    enabled = [agent for agent in config.agents if agent.enabled]
    required_drivers = {str(agent.raw.get("driver", "")) for agent in enabled}
    paths = {
        "project_dir": config.project_dir.exists(),
        "obsidian_vault": Path(config.memory["obsidian_vault"]).exists(),
        "knowlp_python": Path(config.memory["knowlp_python"]).is_file(),
        "knowlp_module": Path(config.memory["knowlp_module"]).is_file(),
        "node_command": Path(integrations["node_command"]).is_file(),
        "agy_command": "agy" not in required_drivers or Path(integrations.get("agy_command", "")).exists(),
        "dsh_command": "dsh" not in required_drivers or Path(integrations.get("dsh_command", "")).exists(),
    }
    credentials = {
        agent.name: (
            "managed_by_antigravity_local_account"
            if agent.type == "local_cli" and agent.raw.get("driver") == "agy"
            else "managed_by_dsh_local_settings"
            if agent.type == "local_cli" and agent.raw.get("driver") == "dsh"
            else "managed_by_qodercli_login"
            if agent.type == "local_cli" and agent.raw.get("driver") == "qoder"
            else "unknown"
        )
        for agent in config.agents
        if agent.type != "mock"
    }
    local_routes, standby_routes = backend_cli_readiness(config)
    memory_bridge = MemoryBridge(config, store)
    memory_probe = memory_bridge.probe()
    memory_lifecycle, rejected_memory_archive = _memory_lifecycle_checks(memory_bridge, store)
    skill_registry = SkillRegistry(config, entity_root=entity_root).verify()
    knowledge_catalog = KnowledgeCatalog(config).verify()
    # 受限方案丙：每一次撤销都可能把被认领的原对象留在私有名字下。自检必须
    # 枚举它们（并覆盖记录缺失/失配、对象缺失、不可读等异常），绝不能因为
    # "内存里没有记录" 或 "换个进程/重启过" 就静默当作没有。
    try:
        retained_objects = retained_check(config)
    except (OSError, RuntimeError, ValueError) as exc:
        retained_objects = {
            "ok": False,
            "enumeration_ok": False,
            "retained_count": 0,
            "object_count": 0,
            "pending_count": 0,
            "resolved_count": 0,
            "anomaly_count": 0,
            "manual_action_required": True,
            "reconciliation_required": True,
            "objects": [],
            "anomalies": [],
            "problems": [f"the retained-object self-check could not run: {exc}"],
        }
    database_schema = store.schema_status()
    release_binding = release_binding_status(config)
    config_check = config_consistency(config, release_binding)
    try:
        event_chain = store.verify_event_chain()
    except (OSError, RuntimeError, sqlite3.Error) as exc:
        event_chain = {"ok": False, "reason": str(exc)}
    warnings = list(config_check["warnings"])
    if not rejected_memory_archive["ok"]:
        warnings.append(
            "终审驳回经验的归档需人工核对：见 rejected_memory_archive。"
            "不改裁决、不自动移走文件；此项不阻断接单或版本切换。"
        )
    resolved_model_paths = model_paths(enabled)
    checks = {
        "paths": paths,
        "credentials": credentials,
        "event_chain": event_chain,
        "database_schema": database_schema,
        "release_binding": release_binding,
        "config_consistency": config_check,
        "local_cli_routes": local_routes,
        # Report only: does not enter ok / ready_for_external_tasks.
        "standby_cli_routes": standby_routes,
        "memory_probe": memory_probe,
        "memory_lifecycle": memory_lifecycle,
        # A rejected candidate is already excluded by the retrieval lifecycle
        # gate. Check for old file/catalog residue without blocking upgrades.
        "rejected_memory_archive": rejected_memory_archive,
        "skill_registry": skill_registry,
        "knowledge_catalog": knowledge_catalog,
        "retained_objects": retained_objects,
        # The pending retained objects are a reminder for the user, not a system
        # fault: they must be clearly visible here (count, list command, and what
        # to run) without turning the whole deployment into "not ok".
        "retained_manual_review": {
            "required": bool(retained_objects.get("manual_action_required")),
            "pending_count": int(retained_objects.get("pending_count") or 0),
            "resolved_count": int(retained_objects.get("resolved_count") or 0),
            "list_command": "memory-retained-list",
            "resolve_command": "memory-retained-resolve <retained_path> --trash|--confirm-deleted",
            "enumeration_ok": bool(retained_objects.get("enumeration_ok", False)),
            "note": (
                "有文件待人工核对：请亲自查看 memory-retained-list 并逐个处理；"
                "待核对保留物不阻断接单、切换或发布（用户裁定），但保留物模块自身的"
                "枚举错误仍然在这里如实上报"
            ),
        },
        "interpreter": describe_interpreter(),
        "release_read_only": _release_read_only(release_binding),
        "warnings": warnings,
        "enabled_agents": [a.name for a in enabled],
        "primary_agents": [a.name for a in config.primary_agents],
        "minimum_successful_agents": int(config.worker["minimum_successful_agents"]),
        "cli_execution_policy": {"task_timeout_seconds": None,
                                 "idle_timeout_seconds": CLI_IDLE_TIMEOUT_SECONDS,
                                 "progress_renews_lease": True,
                                 "configured_timeout_scope": "explicit_health_probe"},
        "model_path": (
            ["mixed_agent_routes"]
            if len({tuple(path) for path in resolved_model_paths.values()}) > 1
            else next(iter(resolved_model_paths.values()), [])
        ),
        "model_paths": resolved_model_paths,
        "memory_publish_enabled": bool(config.memory.get("publish_enabled")),
        "intake_routing": {
            "enabled": True,
            "policy_version": "v1.3",
            "routes": ["direct", "agentos_multi", "review", "ask_user"],
            "stores_full_direct_message": False,
        },
        "memory_review": {
            "delivery_review_required": True,
            "final_review_required": True,
            "index_verification_required": True,
            "formal_auto_retirement": False,
            "retirement_policy": "manual_final_review_only",
            "legacy_retire_after_failed_reuses_declared": (
                int(config.memory["retire_after_failed_reuses"])
                if "retire_after_failed_reuses" in config.memory
                else None
            ),
            "bulk_publish_allowed": False,
        },
        "recovery": {
            "live_inference_tested": False,
            "agent_health_last_recorded": store.agent_health(
                enabled_names=[agent.name for agent in enabled],
                max_age_seconds=float(config.worker.get("health_max_age_seconds", 86400)),
            ),
            "repair_jobs": store.repair_jobs(10),
            "pending_notifications": store.pending_notifications(acknowledge=False),
            "peer_auto_repair": "retired",
            # What this release does on its own is nothing, so the effective list
            # is empty. Actions a config still declares are drift and stay
            # visible rather than being reported as though they were in force.
            "automatic_actions": [],
            "declared_but_not_executed": declared_automatic_actions(config),
            "unfreeze_requires": "explicit task-resume with freeze hash",
        },
    }
    if checks["recovery"]["declared_but_not_executed"]:
        checks["warnings"].append(
            "recovery.automatic_actions 仍声明自动动作，但同伴自动修复已退役，这些动作不会执行："
            + ", ".join(checks["recovery"]["declared_but_not_executed"])
        )
    # Reviewer shortage is reported on its own. It does not flip doctor.ok:
    # nodes are created in the new page, and the new doctor must already pass
    # before that page exists. Tasks that need review stay blocked until then.
    from .pool_dispatch import _mock_agents, load_nodes, retired_engine_warnings, review_report
    nodes = load_nodes(store)
    checks["review_nodes"] = review_report(nodes)
    # 卡 45：内置 WorkBuddy 引擎已退役。旧节点数据保留，这里只按现有警告格式标出来，
    # 不改节点数据、不参与 ok 判定；测试运行与派活由 Agent 池自己拒绝。
    checks["warnings"].extend(retired_engine_warnings(nodes))
    # 卡 51：干活分评分账本一致性核查。账本不一致时在 doctor 报出警告，不让派活失败。
    try:
        from .task_scores import ledger_check
        task_scores = ledger_check(store)
        checks["task_scores"] = task_scores
        if not task_scores.get("ok") and task_scores.get("problems"):
            checks["warnings"].append(f"干活分评分账本不一致：{'; '.join(task_scores.get('problems', []))}")
    except Exception as exc:
        checks["warnings"].append(f"干活分评分账本检查异常：{exc}")
    # Card52: malformed historical score events stop all reuse scoring, but
    # valid delivery remains possible. Report this separately from chain damage.
    from .reuse_scores import ledger_check as reuse_ledger_check
    reuse_scores = reuse_ledger_check(store)
    checks["reuse_scores"] = reuse_scores
    if not reuse_scores["ok"]:
        checks["warnings"].append("复用分历史事件异常，单条坏payload已隔离：" + "; ".join(reuse_scores["problems"]))
    # 卡 43：doctor 只读展示节点测试失败时已脱敏的错误尾部（review-ingress 在
    # 测试记录里写好 error_tail，这里只读取既有字段）；不参与 ok 判定，不改变
    # 其它 doctor 语义。
    checks["review_node_error_tails"] = []
    for view in nodes:
        test = ((view.get("_source") or {}).get("node") or {}).get("test") or {}
        tail = test.get("error_tail")
        if isinstance(tail, str) and tail.strip():
            checks["review_node_error_tails"].append({
                "node_id": view.get("node_id"),
                "test_id": test.get("test_id"),
                "status": test.get("status"),
                "reason": test.get("reason"),
                "error_tail": tail,
            })
    if _mock_agents(config):
        enough_agents = len(config.primary_agents) >= checks["minimum_successful_agents"] > 0
    else:
        enough_agents = bool(checks["review_nodes"].get("enough"))
    checks["ok"] = (
        all(paths.values())
        and release_binding.get("ok", False)
        and config_check.get("ok", False)
        and database_schema.get("ok", False)
        and event_chain.get("ok", False)
        and local_routes.get("ok", False)
        and memory_probe.get("ok", False)
        and memory_lifecycle.get("ok", False)
        and skill_registry.get("ok", False)
        and knowledge_catalog.get("ok", False)
        # Retained original objects are deliberately *not* part of this gate.  The
        # user ruled that a pending manual review must not block intake, switching
        # or publishing: it stays loudly visible in checks["retained_objects"] and
        # checks["retained_manual_review"], and it is still reported by its own
        # check, but it never turns the whole deployment red.  A real fault in the
        # retention module itself is reported the same two ways (its own check is
        # not ok, the enumeration is not ok) instead of masquerading as ordinary
        # pending work.
    )
    try:
        from .workday_ledger import workday_status
        checks['workday']=workday_status(store,config)
    except Exception:
        checks['workday']={'ok':False,'message':'台账状态检查失败，业务不受影响'}
    workday=checks['workday'] if isinstance(checks['workday'],dict) else {}
    last=workday.get('last_warning') if isinstance(workday.get('last_warning'),dict) else {}
    if not workday.get('ok'):
        checks['warnings'].append(str(workday.get('message') or '台账状态异常，业务不受影响'))
    elif last:
        checks['warnings'].append(str(last.get('message') or '台账有告警，业务不受影响'))
    checks["ready_for_external_tasks"] = checks["ok"] and enough_agents
    return checks
