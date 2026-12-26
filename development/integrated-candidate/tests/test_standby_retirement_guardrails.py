"""Guardrail proofs for legacy standby cover retirement and retained dual-review paths.

Covers the 4 N-class (retained-path equivalent) and 9 R-class (retired-capability
non-resurrection) tests replacing legacy standby guardrail marks without altering
any B01-B24 rule definition.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from xiaoba_agentos import health
from xiaoba_agentos.adapters import (
    AgentResult,
    BaseAdapter,
    TransientAdapterError,
    _OUTPUT_LIMIT_ERROR,
    _output_limit_failure,
)
from xiaoba_agentos.config import AppConfig, ConfigError
from xiaoba_agentos.legacy_compat import (
    LEGACY_STANDBY_EVENT_TYPE,
    read_prior_standby_substitution,
)
from xiaoba_agentos.memory import MemoryBridge
from xiaoba_agentos.orchestrator import Orchestrator
from xiaoba_agentos.pool_dispatch import release_acceptance, worker_roster
from xiaoba_agentos.recovery import HEALTH_MARKER, live_agent_probe
from xiaoba_agentos.store import EventStore

_BUILD_SPEC = importlib.util.spec_from_file_location(
    "build_release_cut2_guardrails", PROJECT / "scripts" / "build_release.py"
)
BUILD_RELEASE = importlib.util.module_from_spec(_BUILD_SPEC)
_BUILD_SPEC.loader.exec_module(BUILD_RELEASE)

_TEMPLATE = json.loads((PROJECT / "config" / "agentos.json").read_text(encoding="utf-8"))

_LEGACY_AGENTS = [
    {
        "name": "agy_review",
        "type": "local_cli",
        "driver": "agy",
        "cli_route": "local_agy",
        "enabled": True,
        "timeout_seconds": 30,
        "role": "historical",
    },
    {
        "name": "dsh_review",
        "type": "local_cli",
        "driver": "dsh",
        "cli_route": "local_dsh",
        "enabled": True,
        "timeout_seconds": 30,
        "role": "historical",
    },
    {
        "name": "qoder_review",
        "type": "local_cli",
        "driver": "qoder",
        "cli_route": "local_qoder",
        "enabled": True,
        "standby": True,
        "timeout_seconds": 30,
        "role": "historical",
    },
]

_MOCK_PRIMARIES = [
    {"name": "a", "type": "mock", "enabled": True, "timeout_seconds": 5, "role": "主审 A"},
    {"name": "b", "type": "mock", "enabled": True, "timeout_seconds": 5, "role": "主审 B"},
]


def _make_config(
    root: Path,
    agents: list[dict],
    *,
    extra_routes: dict | None = None,
    extra_integrations: dict | None = None,
    skip_release_binding: bool = True,
    patch_home: bool = True,
) -> AppConfig:
    root.mkdir(parents=True, exist_ok=True)
    raw = copy.deepcopy(_TEMPLATE)
    raw["project_dir"] = str(root)
    raw["runtime_dir"] = str(root / "runtime")
    raw["agents"] = copy.deepcopy(agents)
    raw["memory"].update(
        knowlp_enabled=False,
        obsidian_vault=str(root / "vault"),
        publish_enabled=False,
    )
    raw.setdefault("paths", {})["obsidian_vault"] = str(root / "vault")
    raw["skills"].update(
        root_dir=str(root / "skills"),
        index_path=str(root / "skills" / "index.json"),
    )
    raw["worker"]["minimum_successful_agents"] = 2
    raw["worker"]["max_agent_invocations_per_task"] = 6
    raw["worker"]["retry_base_seconds"] = 0
    raw["worker"]["retry_max_seconds"] = 0
    if skip_release_binding:
        raw["release_policy"] = {
            **raw.get("release_policy", {}),
            "required": False,
        }
    routes = raw.setdefault("cli_routes", {})
    routes.pop("local_qoder", None)
    integrations = raw.setdefault("integrations", {})
    if any(item.get("driver") == "qoder" for item in agents):
        integrations.setdefault("qoder_command", "/usr/bin/true")
        routes["local_qoder"] = {
            "driver": "qoder",
            "selection": "qodercli_settings",
            "settings_path": str(root / ".qoder" / "settings.json"),
        }
    if any(item.get("driver") == "agy" for item in agents):
        integrations.setdefault("agy_command", "/usr/bin/true")
        routes.setdefault(
            "local_agy",
            {
                "driver": "agy",
                "selection": "configured_model",
                "model": "TEST-AGY-MODEL",
            },
        )
    if any(item.get("driver") == "dsh" for item in agents):
        integrations.setdefault("dsh_command", "/usr/bin/true")
        routes.setdefault(
            "local_dsh",
            {
                "driver": "dsh",
                "selection": "local_harness",
                "desktop_config": str(root / "dsh-desktop.json"),
            },
        )
    if extra_routes:
        routes.update(extra_routes)
    if extra_integrations:
        integrations.update(extra_integrations)
    path = root / "agentos.json"
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    if patch_home:
        with patch.object(Path, "home", return_value=root):
            return AppConfig.load(path)
    return AppConfig.load(path)


def _seed_pool_sources(store: EventStore, sources: list[dict]) -> None:
    with store.connect() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS ri_sources (id TEXT PRIMARY KEY, data TEXT NOT NULL)"
        )
        for item in sources:
            conn.execute(
                "INSERT OR REPLACE INTO ri_sources (id, data) VALUES (?, ?)",
                (item["reviewer_id"], json.dumps(item, ensure_ascii=False)),
            )


def _pool_source(
    node_id: str,
    entry: str,
    model: str,
    *,
    kind: str = "review",
    agent_type: str = "other",
) -> dict:
    return {
        "reviewer_id": node_id,
        "kind": kind,
        "source_ref": "agent-entry:" + node_id,
        "node": {
            "version": 1,
            "revision": 1,
            "enabled": True,
            "removed": False,
            "name": node_id,
            "agent": node_id,
            "interface": "cli",
            "entry": entry,
            "entry_program": entry,
            "model": model,
            "agent_type": agent_type,
            "test": {"status": "passed"},
        },
    }


def _make_executable(path: Path) -> str:
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o700)
    return str(path)


class _ScriptedAdapter(BaseAdapter):
    def __init__(self, agent, behavior: dict, calls: dict):
        super().__init__(agent)
        self._behavior = behavior
        self._calls = calls

    def run(self, prompt: str, context: str) -> AgentResult:
        name = self.config.name
        self._calls[name] = self._calls.get(name, 0) + 1
        outcome = self._behavior.get(
            name,
            f"审查结论：PASS\n审查类型：new_experience\n适用条件：TEST fixtures only\n评分：7\n重复经验：无\n依据：{name} 完成核对",
        )
        if isinstance(outcome, BaseException):
            raise outcome
        if callable(outcome):
            return outcome(self.config, prompt, context)
        return AgentResult(name, str(outcome), 5, provider="mock", model="m", route_source="test")


class StandbyRetirementConfigAndDispatchTest(unittest.TestCase):
    """R-class B10 proofs: retired standby config never activates or bypasses dual review."""

    def test_config_standby_flags_never_activate_standby_or_bypass_dual_review(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = _make_config(root, _LEGACY_AGENTS)
            store = EventStore(config.database_path)
            store.initialize()
            _seed_pool_sources(store, [_pool_source("north-node", "cli:codex", "alpha")])
            task_id = store.submit(
                "仅有一个池节点但配置残留 standby",
                2,
                snapshot={"prompt": "仅有一个池节点但配置残留 standby", "needs_review": True},
            )
            roster = worker_roster(config, store)
            self.assertNotEqual("pool", roster["mode"])
            calls: dict[str, int] = {}
            with patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}), \
                 patch("xiaoba_agentos.orchestrator.build_adapter", side_effect=lambda a: _ScriptedAdapter(a, {}, calls)):
                result = Orchestrator(config, store).run_once()
            self.assertEqual("ask_user", result["status"], result)
            self.assertEqual({}, calls)
            self.assertEqual("pending", store.get_task(task_id)["status"])
            with store.read_only() as conn:
                sub_count = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE task_id=? AND event_type=?",
                    (task_id, LEGACY_STANDBY_EVENT_TYPE),
                ).fetchone()[0]
            self.assertEqual(0, sub_count)

            # Legacy configs carrying non-boolean standby or an explicit
            # standby_agents=[] key still load cleanly without activating
            # standby cover or bypassing dual-review gating.
            bad_agents = copy.deepcopy(_LEGACY_AGENTS)
            bad_agents[0]["standby"] = "yes"
            loaded = _make_config(root / "nonbool", bad_agents)
            cfg_with_legacy_key = json.loads(loaded.path.read_text(encoding="utf-8"))
            cfg_with_legacy_key["standby_agents"] = []
            legacy_path = root / "nonbool" / "legacy_standby_key.json"
            legacy_path.write_text(json.dumps(cfg_with_legacy_key, ensure_ascii=False, indent=2), encoding="utf-8")
            with patch("pathlib.Path.home", return_value=root / "nonbool"):
                reloaded = AppConfig.load(legacy_path)
            legacy_store = EventStore(reloaded.database_path)
            legacy_store.initialize()
            _seed_pool_sources(legacy_store, [_pool_source("north-node", "cli:codex", "alpha")])
            legacy_task_id = legacy_store.submit(
                "旧配置含非布尔 standby 与 standby_agents 键",
                2,
                snapshot={"prompt": "旧配置含非布尔 standby 与 standby_agents 键", "needs_review": True},
            )
            self.assertNotEqual("pool", worker_roster(reloaded, legacy_store)["mode"])
            legacy_calls: dict[str, int] = {}
            with patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}), \
                 patch("xiaoba_agentos.orchestrator.build_adapter", side_effect=lambda a: _ScriptedAdapter(a, {}, legacy_calls)):
                legacy_result = Orchestrator(reloaded, legacy_store).run_once()
            self.assertEqual("ask_user", legacy_result["status"], legacy_result)
            self.assertEqual({}, legacy_calls)
            self.assertEqual("pending", legacy_store.get_task(legacy_task_id)["status"])
            with legacy_store.read_only() as conn:
                sub_count_after = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE task_id=? AND event_type=?",
                    (legacy_task_id, LEGACY_STANDBY_EVENT_TYPE),
                ).fetchone()[0]
            self.assertEqual(0, sub_count_after)

    def test_pool_review_never_dispatches_legacy_standby_as_third_reviewer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = _make_config(root, _LEGACY_AGENTS)
            store = EventStore(config.database_path)
            store.initialize()
            _seed_pool_sources(store, [
                _pool_source("north-node", "cli:codex", "alpha"),
                _pool_source("south-node", "cli:claude", "beta"),
            ])
            task_id = store.submit(
                "双池节点正常审查绝不派旧备用做第三席",
                2,
                snapshot={"prompt": "双池节点正常审查绝不派旧备用做第三席", "needs_review": True},
            )
            calls: dict[str, int] = {}
            with patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}), \
                 patch("xiaoba_agentos.orchestrator.build_adapter", side_effect=lambda a: _ScriptedAdapter(a, {}, calls)):
                result = Orchestrator(config, store).run_once()
            self.assertEqual("completed", result["status"], result)
            self.assertEqual({"north-node": 1, "south-node": 1}, calls)
            self.assertNotIn("qoder_review", calls)
            self.assertEqual(2, len(result["scores"]))
            with store.read_only() as conn:
                sub_count = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE task_id=? AND event_type=?",
                    (task_id, LEGACY_STANDBY_EVENT_TYPE),
                ).fetchone()[0]
            self.assertEqual(0, sub_count)

    def test_two_failed_pool_seats_never_invoke_legacy_standby_cover(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = _make_config(root, _LEGACY_AGENTS)
            store = EventStore(config.database_path)
            store.initialize()
            _seed_pool_sources(store, [
                _pool_source("north-node", "cli:codex", "alpha"),
                _pool_source("south-node", "cli:claude", "beta"),
            ])
            task_id = store.submit(
                "双池节点均遇外部故障绝不触发旧备用补位",
                1,
                snapshot={"prompt": "双池节点均遇外部故障绝不触发旧备用补位", "needs_review": True},
            )
            err1 = TransientAdapterError("north upstream HTTP 503")
            err1.external_upstream = True
            err2 = TransientAdapterError("south upstream HTTP 503")
            err2.external_upstream = True
            calls: dict[str, int] = {}
            behavior = {"north-node": err1, "south-node": err2}
            with patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}), \
                 patch("xiaoba_agentos.orchestrator.build_adapter", side_effect=lambda a: _ScriptedAdapter(a, behavior, calls)):
                result = Orchestrator(config, store).run_once()
            self.assertEqual("failed", result["status"], result)
            self.assertEqual({"north-node": 1, "south-node": 1}, calls)
            self.assertNotIn("qoder_review", calls)
            with store.read_only() as conn:
                sub_count = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE task_id=? AND event_type=?",
                    (task_id, LEGACY_STANDBY_EVENT_TYPE),
                ).fetchone()[0]
            self.assertEqual(0, sub_count)


class StandbyRetirementReleaseGateTest(unittest.TestCase):
    """R-class B10 proofs: release acceptance gates refuse any standby substitution evidence."""

    def _build_acceptance_fixture(
        self,
        root: Path,
        *,
        completed_agents: list[str],
        standby_event: dict | None = None,
        judge_payload: dict | None = None,
        failed_run: tuple[str, str] | None = None,
    ) -> Path:
        (root / "config").mkdir(exist_ok=True)
        (root / "config" / "agentos.json").write_text(
            json.dumps(
                {
                    "worker": {"minimum_successful_agents": 2},
                    "agents": [
                        {"name": "agy_review", "enabled": True, "standby": False},
                        {"name": "dsh_review", "enabled": True, "standby": False},
                        {"name": "qoder_review", "enabled": True, "standby": True},
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        manifest_path = root / "SOURCE_MANIFEST.json"
        manifest_path.write_text("{}\n", encoding="utf-8")
        manifest_sha = hashlib.sha256(manifest_path.read_bytes()).hexdigest()

        db_path = root / "acceptance.sqlite3"
        conn = sqlite3.connect(db_path)
        conn.executescript(
            """
            CREATE TABLE tasks (
                id TEXT PRIMARY KEY,
                status TEXT,
                execution_mode TEXT,
                result TEXT,
                provenance_json TEXT,
                execution_snapshot_json TEXT,
                execution_snapshot_hash TEXT,
                prompt TEXT
            );
            CREATE TABLE agent_runs (
                id TEXT PRIMARY KEY,
                task_id TEXT,
                agent_name TEXT,
                status TEXT,
                output TEXT,
                failure_class TEXT,
                created_at REAL
            );
            CREATE TABLE memory_candidates (
                task_id TEXT PRIMARY KEY,
                status TEXT,
                evidence_sha256 TEXT
            );
            CREATE TABLE events (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT,
                event_type TEXT,
                payload_json TEXT
            );
            """
        )
        snap = json.dumps(
            {
                "source_manifest_sha256": manifest_sha,
                "review_context": {"no_work_task": True, "release_acceptance": True},
            },
            ensure_ascii=False,
        )
        prov = json.dumps(
            {"kind": "agentos_multi_adjudicated", "minimum_successful_agents": 2},
            ensure_ascii=False,
        )
        conn.execute(
            "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?)",
            (
                "task-1",
                "completed",
                "production",
                "本回答：小八 AgentOS 双 Agent 裁判\n\nFINAL_ACCEPTANCE: PASS",
                prov,
                snap,
                hashlib.sha256(snap.encode("utf-8")).hexdigest(),
                "正式验收",
            ),
        )
        for idx, agent_name in enumerate(completed_agents, 1):
            conn.execute(
                "INSERT INTO agent_runs VALUES (?,?,?,?,?,?,?)",
                (
                    f"run-{idx}",
                    "task-1",
                    agent_name,
                    "completed",
                    "结论：通过。\nFINAL_ACCEPTANCE: PASS",
                    None,
                    float(idx),
                ),
            )
        if failed_run is not None:
            conn.execute(
                "INSERT INTO agent_runs VALUES (?,?,?,?,?,?,?)",
                ("run-fail", "task-1", failed_run[0], "transient_error", "", failed_run[1], 0.5),
            )
        conn.execute(
            "INSERT INTO memory_candidates VALUES (?,?,?)",
            ("task-1", "pending_delivery_review", "abc123"),
        )
        if standby_event is not None:
            conn.execute(
                "INSERT INTO events (task_id, event_type, payload_json) VALUES (?,?,?)",
                ("task-1", LEGACY_STANDBY_EVENT_TYPE, json.dumps(standby_event, ensure_ascii=False)),
            )
        judge = judge_payload or {"winner": completed_agents[0], "successful_agents": len(completed_agents)}
        conn.execute(
            "INSERT INTO events (task_id, event_type, payload_json) VALUES (?,?,?)",
            ("task-1", "judge.decided", json.dumps(judge, ensure_ascii=False)),
        )
        conn.commit()
        conn.close()
        return db_path

    def test_release_gate_rejects_any_standby_substituted_event_in_database(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = self._build_acceptance_fixture(
                root,
                completed_agents=["agy_review", "qoder_review"],
                failed_run=("dsh_review", "external_upstream"),
                standby_event={
                    "replaced": "dsh_review",
                    "standby": "qoder_review",
                    "reason": "external_failure",
                    "failure_class": "external_upstream",
                },
            )
            with self.assertRaisesRegex(RuntimeError, "备用补位|standby|固定后台"):
                BUILD_RELEASE.validate_acceptance_database(db, "task-1", root)

    def test_release_gate_rejects_payload_carrying_standby_substitution_metadata(self):
        bound = {"prompt_sha256": "p", "manifest_sha256": "m"}
        nodes = [
            {"node_id": "north-node", "enabled": True, "test_passed": True, "independence": ("cli:codex", "alpha")},
            {"node_id": "south-node", "enabled": True, "test_passed": True, "independence": ("cli:claude", "beta")},
        ]
        valid_evidence = {
            "frozen_prompt_sha256": "p",
            "source_manifest_sha256": "m",
            "conclusions": [
                {"source": "pool", "node_id": "north-node", "passed": True, **bound},
                {"source": "pool", "node_id": "south-node", "passed": True, **bound},
            ],
            "execution": {"author_ids": [], "executor_ids": [], "checked_idle_ids": []},
            "pool_nodes": nodes,
        }
        self.assertTrue(release_acceptance(valid_evidence, nodes)[0])
        tampered = {**valid_evidence, "standby_substituted": True, "replaced": "north-node"}
        accepted, reason = release_acceptance(tampered, nodes)
        self.assertFalse(accepted, reason)

    def test_release_gate_rejects_judge_payload_with_standby_substitution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = self._build_acceptance_fixture(
                root,
                completed_agents=["agy_review", "qoder_review"],
                standby_event=None,
                judge_payload={
                    "winner": "agy_review",
                    "successful_agents": 2,
                    "standby_substitution": {
                        "replaced": "dsh_review",
                        "standby": "qoder_review",
                        "reason": "external_failure",
                        "failure_class": "external_upstream",
                    },
                },
            )
            with self.assertRaisesRegex(RuntimeError, "备用补位|standby|固定后台"):
                BUILD_RELEASE.validate_acceptance_database(db, "task-1", root)


class RetainedDualReviewGuardrailTest(unittest.TestCase):
    """N-class B10 proof: completed seat conclusion (including FAIL) is never re-reviewed on retry."""

    def test_completed_fail_seat_is_never_rerun_when_peer_retries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = _make_config(root, [])
            store = EventStore(config.database_path)
            store.initialize()
            _seed_pool_sources(store, [
                _pool_source("north-node", "cli:codex", "alpha"),
                _pool_source("south-node", "cli:claude", "beta"),
            ])
            task_id = store.submit(
                "一席已给 FAIL 时同伴重试不得重跑已结论席位",
                3,
                snapshot={"prompt": "一席已给 FAIL 时同伴重试不得重跑已结论席位", "needs_review": True},
            )
            fail_body = (
                "审查结论：FAIL\n审查类型：new_experience\n适用条件：TEST fixtures only\n"
                "评分：4\n重复经验：无\n依据：缺少可复跑验证步骤"
            )
            pass_body = (
                "审查结论：PASS\n审查类型：new_experience\n适用条件：TEST fixtures only\n"
                "评分：7\n重复经验：无\n依据：复查通过"
            )

            calls_round1: dict[str, int] = {}
            round1_behavior = {
                "north-node": fail_body,
                "south-node": TransientAdapterError("temporary peer error"),
            }
            with patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}), \
                 patch("xiaoba_agentos.orchestrator.build_adapter", side_effect=lambda a: _ScriptedAdapter(a, round1_behavior, calls_round1)):
                first = Orchestrator(config, store).run_once()
            self.assertEqual("retry", first["status"], first)
            self.assertEqual({"north-node": 1, "south-node": 1}, calls_round1)

            calls_round2: dict[str, int] = {}
            round2_behavior = {"north-node": pass_body, "south-node": pass_body}
            with patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}), \
                 patch("xiaoba_agentos.orchestrator.build_adapter", side_effect=lambda a: _ScriptedAdapter(a, round2_behavior, calls_round2)):
                second = Orchestrator(config, store).run_once()
            self.assertEqual("completed", second["status"], second)
            self.assertEqual({"south-node": 1}, calls_round2)
            self.assertEqual(fail_body, store.latest_agent_runs(task_id)["north-node"]["output"])
            with store.read_only() as conn:
                decided = json.loads(
                    conn.execute(
                        "SELECT payload_json FROM events WHERE task_id=? AND event_type='judge.decided' ORDER BY sequence DESC LIMIT 1",
                        (task_id,),
                    ).fetchone()[0]
                )
            self.assertEqual({"north-node", "south-node"}, set(decided["scores"]))
            self.assertTrue(decided.get("verdict_conflict"))


class StandbyRetirementHealthTest(unittest.TestCase):
    """R-class B16 proofs: retired standby never blocks doctor readiness or turns failed probes green."""

    def test_doctor_keeps_empty_standby_cli_routes_and_stays_unblocked(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # 1. Clean config (no standby configured): standby_cli_routes stays present & empty.
            clean_cfg = _make_config(root / "clean", _MOCK_PRIMARIES)
            clean_store = EventStore(clean_cfg.database_path)
            clean_store.initialize()
            clean_doc = health.doctor(clean_cfg, clean_store)
            self.assertIn("standby_cli_routes", clean_doc)
            self.assertEqual(
                {"ok": True, "checks": [], "problems": []},
                clean_doc["standby_cli_routes"],
            )

            # 2. Broken standby entry must never block primaries readiness or local_cli_routes.
            broken_root = root / "broken"
            broken_root.mkdir()
            (broken_root / ".qoder").mkdir()
            (broken_root / ".qoder" / "settings.json").write_text(
                '{"model": {"name": "qfmodel"}}', encoding="utf-8"
            )
            broken_agents = copy.deepcopy(_MOCK_PRIMARIES) + [
                {
                    "name": "qoder_review",
                    "type": "local_cli",
                    "driver": "qoder",
                    "cli_route": "local_qoder",
                    "enabled": True,
                    "standby": True,
                    "timeout_seconds": 30,
                    "role": "historical",
                }
            ]
            broken_cfg = _make_config(
                broken_root,
                broken_agents,
                extra_integrations={"qoder_command": str(broken_root / "missing" / "qodercli")},
            )
            primaries_check, _standby_check = health.backend_cli_readiness(broken_cfg)
            self.assertTrue(primaries_check["ok"], primaries_check)
            broken_store = EventStore(broken_cfg.database_path)
            broken_store.initialize()
            broken_doc = health.doctor(broken_cfg, broken_store)
            self.assertIn("standby_cli_routes", broken_doc)
            self.assertTrue(broken_doc["local_cli_routes"]["ok"], broken_doc["local_cli_routes"])

    def test_live_probe_blocks_when_primaries_fail_even_with_legacy_standby_configured(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = _make_config(root, _MOCK_PRIMARIES)
            # Attach a legacy standby mock entry directly to config.agents to verify
            # live_agent_probe never promotes or substitutes when both primaries fail.
            raw_standby = {
                "name": "qoder_review",
                "type": "mock",
                "enabled": True,
                "standby": True,
                "timeout_seconds": 5,
                "role": "historical",
            }
            config.raw["agents"].append(raw_standby)
            from xiaoba_agentos.config import AgentConfig
            config.agents.append(
                AgentConfig(
                    name="qoder_review",
                    type="mock",
                    enabled=True,
                    role="historical",
                    timeout_seconds=5,
                    app_config=config,
                    raw=raw_standby,
                )
            )
            store = EventStore(config.database_path)
            store.initialize()

            class _ProbeAdapter(BaseAdapter):
                def run(self, _prompt: str, _context: str) -> AgentResult:
                    if self.config.name in {"a", "b"}:
                        err = TransientAdapterError(f"{self.config.name} upstream HTTP 503")
                        err.external_upstream = True
                        raise err
                    return AgentResult(self.config.name, HEALTH_MARKER, 5, provider="mock", model="m")

            with patch("xiaoba_agentos.recovery.build_adapter", side_effect=lambda a: _ProbeAdapter(a)):
                result = live_agent_probe(config, store)
            self.assertFalse(result["ok"], result)
            self.assertEqual("degraded_blocked", result["session_mode"])
            self.assertNotIn("standby_substitution", result)


class RetainedFailureClassificationGuardrailTest(unittest.TestCase):
    """N-class B17 proof: output budget exhaustion freezes without degrading backend health."""

    def test_output_budget_exhaustion_freezes_without_degrading_health_or_substituting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = _make_config(root, _MOCK_PRIMARIES)
            store = EventStore(config.database_path)
            store.initialize()
            store.record_agent_health("a", "healthy", provider="mock", model="m")
            store.record_agent_health("b", "healthy", provider="mock", model="m")
            task_id = store.submit("单轮输出预算耗尽应冻结且不污染后台健康", 3)

            budget_err = _output_limit_failure(_OUTPUT_LIMIT_ERROR)
            calls: dict[str, int] = {}
            with patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}), \
                 patch("xiaoba_agentos.orchestrator.build_adapter", side_effect=lambda a: _ScriptedAdapter(a, {"b": budget_err}, calls)):
                result = Orchestrator(config, store).run_once()

            self.assertEqual("frozen_paused", result["status"], result)
            self.assertTrue(result["output_budget_exhausted"])
            self.assertEqual({"a": 1, "b": 1}, calls)
            health_map = {
                row["agent_name"]: row["status"]
                for row in store.agent_health(enabled_names=["a", "b"])
            }
            self.assertEqual({"a": "healthy", "b": "healthy"}, health_map)
            with store.read_only() as conn:
                sub_count = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE task_id=? AND event_type=?",
                    (task_id, LEGACY_STANDBY_EVENT_TYPE),
                ).fetchone()[0]
            self.assertEqual(0, sub_count)


class RetainedQoderRouteConfigTest(unittest.TestCase):
    """N-class B18 proof: retained local_cli qoder route enforces standard ~/.qoder/settings.json."""

    def test_qoder_cli_route_requires_standard_user_settings_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fake_home = Path("/Users/fixture")
            base_agents = [
                {
                    "name": "qoder_local",
                    "type": "local_cli",
                    "driver": "qoder",
                    "cli_route": "local_qoder",
                    "enabled": True,
                    "timeout_seconds": 30,
                    "role": "local_qoder_route",
                }
            ]
            invalid_paths = (
                "",
                "relative/settings.json",
                "./settings.json",
                "/Users/fixture/.qoder-cn/settings.json",
                "/Users/fixture/.qoder/config.json",
                "/tmp/anywhere/.qoder/settings.json",
                "/Users/someone-else/.qoder/settings.json",
            )
            with patch.object(Path, "home", return_value=fake_home):
                for bad_path in invalid_paths:
                    with self.subTest(settings_path=bad_path):
                        with self.assertRaises(ConfigError):
                            _make_config(
                                root / f"bad-{abs(hash(bad_path))}",
                                base_agents,
                                extra_routes={
                                    "local_qoder": {
                                        "driver": "qoder",
                                        "selection": "qodercli_settings",
                                        "settings_path": bad_path,
                                    }
                                },
                                patch_home=False,
                            )
                valid_cfg = _make_config(
                    root / "ok",
                    base_agents,
                    extra_routes={
                        "local_qoder": {
                            "driver": "qoder",
                            "selection": "qodercli_settings",
                            "settings_path": "/Users/fixture/.qoder/settings.json",
                        }
                    },
                    patch_home=False,
                )
                self.assertEqual(
                    "/Users/fixture/.qoder/settings.json",
                    valid_cfg.cli_routes["local_qoder"]["settings_path"],
                )
                omitted_cfg = _make_config(
                    root / "omitted",
                    base_agents,
                    extra_routes={
                        "local_qoder": {
                            "driver": "qoder",
                            "selection": "qodercli_settings",
                        }
                    },
                    patch_home=False,
                )
                self.assertNotIn("settings_path", omitted_cfg.cli_routes["local_qoder"])


class StandbyRetirementEventChainTest(unittest.TestCase):
    """R & N-class B20 proofs: historical standby events stay readable and settlement happens once."""

    def test_early_failure_preserves_historical_standby_event_readonly_and_valid_chain(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = _make_config(root, _MOCK_PRIMARIES)
            store = EventStore(config.database_path)
            store.initialize()
            store.record_agent_health("a", "healthy", provider="mock", model="m")
            store.record_agent_health("b", "healthy", provider="mock", model="m")
            task_id = store.submit("早期校验失败保留历史只读记录与事件链", 3)
            historical = {"replaced": "b", "standby": "qoder_review", "reason": "external_failure"}
            store.append_event(task_id, LEGACY_STANDBY_EVENT_TYPE, historical)

            calls: dict[str, int] = {}
            with patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}), \
                 patch("xiaoba_agentos.orchestrator.validate_plan", side_effect=ValueError("synthetic invalid plan")), \
                 patch("xiaoba_agentos.orchestrator.build_adapter", side_effect=lambda a: _ScriptedAdapter(a, {}, calls)):
                result = Orchestrator(config, store).run_once()

            self.assertEqual("failed", result["status"], result)
            self.assertEqual({}, calls)
            self.assertEqual("failed", store.get_task(task_id)["status"])
            with store.read_only() as conn:
                prior = read_prior_standby_substitution(conn, task_id)
                judge_count = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE task_id=? AND event_type='judge.decided'",
                    (task_id,),
                ).fetchone()[0]
                sub_count = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE task_id=? AND event_type=?",
                    (task_id, LEGACY_STANDBY_EVENT_TYPE),
                ).fetchone()[0]
            self.assertEqual(historical, prior)
            self.assertEqual(0, judge_count)
            self.assertEqual(1, sub_count)
            self.assertTrue(store.verify_event_chain()["ok"])

    def test_staging_retry_reuses_completed_runs_completes_once_and_keeps_history(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = _make_config(root, _MOCK_PRIMARIES)
            store = EventStore(config.database_path)
            store.initialize()
            store.record_agent_health("a", "healthy", provider="mock", model="m")
            store.record_agent_health("b", "healthy", provider="mock", model="m")
            task_id = store.submit("暂存失败重试复用已完成结论且恰好结算一次", 3)
            historical = {"replaced": "b", "standby": "qoder_review", "reason": "external_failure"}
            store.append_event(task_id, LEGACY_STANDBY_EVENT_TYPE, historical)

            calls1: dict[str, int] = {}
            with patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}), \
                 patch.object(MemoryBridge, "stage_experience", side_effect=OSError("synthetic disk full")), \
                 patch("xiaoba_agentos.orchestrator.build_adapter", side_effect=lambda a: _ScriptedAdapter(a, {}, calls1)):
                first = Orchestrator(config, store).run_once()
            self.assertEqual("retry", first["status"], first)
            self.assertEqual({"a": 1, "b": 1}, calls1)
            self.assertIsNone(store.get_memory_candidate(task_id))
            with store.read_only() as conn:
                completed_before = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE task_id=? AND event_type='task.completed'",
                    (task_id,),
                ).fetchone()[0]
            self.assertEqual(0, completed_before)

            calls2: dict[str, int] = {}
            with patch("xiaoba_agentos.orchestrator.release_binding_status", return_value={"ok": True}), \
                 patch("xiaoba_agentos.orchestrator.build_adapter", side_effect=lambda a: _ScriptedAdapter(a, {}, calls2)):
                second = Orchestrator(config, store).run_once()
            self.assertEqual("completed", second["status"], second)
            self.assertEqual({}, calls2)
            with store.read_only() as conn:
                completed_after = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE task_id=? AND event_type='task.completed'",
                    (task_id,),
                ).fetchone()[0]
                prior = read_prior_standby_substitution(conn, task_id)
                sub_count = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE task_id=? AND event_type=?",
                    (task_id, LEGACY_STANDBY_EVENT_TYPE),
                ).fetchone()[0]
            self.assertEqual(1, completed_after)
            self.assertEqual(historical, prior)
            self.assertEqual(1, sub_count)
            self.assertTrue(store.verify_event_chain()["ok"])


if __name__ == "__main__":
    unittest.main()
