"""Read-only rule references. No request parameter selects a path or a file."""
import ast
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

_DOCS = {
    "宪": "10_治理与裁决/运行宪法.md",
    "模": "10_治理与裁决/模型链路与认证.md",
    "记": "10_治理与裁决/记忆与发布边界.md",
    "恢": "10_治理与裁决/故障自愈与任务恢复.md",
    "态": "60_当前上下文/系统当前态.md",
}
# Associations only. Terms identify existing lines in the canonical documents.
_BINDINGS = (
    ("发布及切换", "宪", "用户决定目标", "scripts/switch_release.py:preflight"),
    ("高风险路由", "宪", "用户决定目标", "routing:decide_route"),
    ("备份及恢复", "宪", "备份要求", "review_ui_install:run"),
    ("保留物处置", "记", "恢复退役归档", "retained:resolve_retained"),
    ("资料入库", "记", "凭据", "memory:MemoryBridge._sensitive_reason"),
    ("经验发布证据", "记", "发布成功证据", "memory:MemoryBridge.publish_candidate"),
    ("答复与判断", "宪", "当前直接检查", None),
    ("加载活动发布", "宪", "现行发布内容", "release:release_binding_status"),
    ("配置一致性", "恢", "发布绑定失配", "config:AppConfig.identity_snapshot"),
    ("构包验票", "模", "独立的合格结论", "scripts/build_release.py:_validate_acceptance_payload"),
    ("经验审核", "记", "两次批准", "store_memory:MemoryStoreMixin._final_approval_binds_evidence"),
    ("历史退役线路", "恢", "已退役", "pool_dispatch:worker_roster"),
    ("知识检索", "记", "回读本 Vault", "memory:MemoryBridge.retrieve_with_receipt"),
    ("索引校验", "记", "只有一个根", "memory:MemoryBridge._rebuild_and_verify_index"),
    ("冻结任务恢复", "恢", "freeze-hash", "store_tasks:TaskStoreMixin.resume_task"),
    ("分配节点", "模", "节点是否可派", "src/xiaoba_review/node_runtime.py:readiness"),
    ("故障与重试", "恢", "退避重试", "recovery:classify_failure"),
    ("节点模型来源", "恢", "模型来源", "pool_dispatch:node_view"),
    ("回执正文校验", "态", "已执行事实", "output_hygiene:contains_non_answer_markers"),
    ("结算与租约", "恢", "执行权丢失", "store_tasks:TaskStoreMixin.complete"),
    ("派工材料", "恢", "冻结快照", "task_context:freeze_materials"),
    ("权限边界", "宪", "不自行扩大权限", "routing:capability_gate_result"),
    ("分工与评分", "态", "后台建议", "orchestrator:DeterministicJudge.explain"),
    ("门户请求", "宪", "不自行扩大权限", "src/xiaoba_monitor_shared/monitor_core/web.py:App.check"),
)
# Fully qualified, release-owned locations. Additional positions are not new approval rules.
_RELATED = {
    "B03": ("memory:MemoryBridge._index_output_snapshot",),
    "B06": ("memory:MemoryBridge._publish_candidate_unlocked",),
    "B16": ("src/xiaoba_review/node_runtime.py:NodeRuntime.readiness",),
    "B23": ("orchestrator:DeterministicJudge.choose",),
}
_PARTIAL = {"B01", "B04", "B23", "B24"}
_NOTES = {
    "B01": "测试涉及发布切换，不能推断所有重大决定均受拦截。",
    "B03": "界面安装回滚和经验索引回滚使用内存中的旧内容，不能据此断言所有入口都无备份。",
    "B04": "覆盖失败恢复保留物处置，其他删除需另核。",
    "B07": "独立判断由人评价。运行宪法提供证据原则，具体要求另见项目 AGENTS.md 第 0 节。",
    "B16": "DSH 等节点需启用、未冷却且通过测试。配置或执行器变更、缺少有效测试回执都会阻止派工。实际状态见运行总览，此页不重测。",
    "B18": "历史测试标签与现行模型来源可能不同。以治理原文、节点实测和本次实际回执分别核对。",
    "B23": "现有标记只验证评分可复算，未验证用户转交。系统当前态提供工作分工的相关依据。",
    "B24": "这里只检查本机门户请求入口。其他底线须逐项另核。",
}
_CLIENTS = [
    {"client": "DSH", "limit": "无守卫钩子，依赖沙箱和工作区隔离"},
    {"client": "Codex", "limit": "不支持需确认弹窗"},
    {"client": "Qoder", "limit": "不支持需确认弹窗"},
    {"client": "Antigravity CLI", "limit": "非交互模式不能弹窗"},
]
_STATUS_ERRORS = (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError, SyntaxError)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _file(root, name, expected=None):
    p = root / name
    if (not p.is_relative_to(root) or p.resolve(strict=True) != p or
            not p.is_file() or p.stat().st_size > 4_000_000):
        raise ValueError("invalid resource")
    b = p.read_bytes()
    if expected is not None and _sha(b) != expected:
        raise ValueError("resource digest")
    return b


def _unique_object(pairs):
    obj = {}
    for name, value in pairs:
        if name in obj:
            raise ValueError("duplicate declaration")
        obj[name] = value
    return obj


def _source(data, doc, anchor):
    lines = data.decode("utf-8").splitlines()
    heading = "# " + Path(doc).stem
    # Only unambiguous, top-level front matter is authoritative; body text is not.
    if not lines or lines[0] != "---":
        raise ValueError("metadata missing")
    end = lines.index("---", 1)
    meta = lines[1:end]
    for field, accepted in (("status", {'"active"', "active", "'active'"}), ("authority", {"true"})):
        keys = [t for t in meta if t.partition(":")[0].strip().strip("'\\\"") == field]
        if len(keys) != 1 or not keys[0].startswith(field + ":") or keys[0].partition(":")[2].strip() not in accepted:
            raise ValueError("inactive or ambiguous source")
    offsets = [i for i, line in enumerate(lines) if i > end and line == heading]
    if len(offsets) != 1:
        raise ValueError("section unavailable")
    hits, fence = [], ""
    for i in range(offsets[0] + 1, len(lines)):
        text = lines[i].strip()
        if fence:
            if text.startswith(fence):
                fence = ""
            continue
        if text.startswith(("~~~", chr(96) * 3)):
            fence = text[:3]
            continue
        if text.startswith("# "):
            break
        if anchor in text:
            hits.append(i)
    if len(hits) != 1:
        raise ValueError("missing or ambiguous reference")
    return {"section": heading[2:], "line": hits[0] + 1, "sha256": _sha(data)}


def _index(data, *, tests):
    """No nested helpers. A test marked only by basename must be unique."""
    result = {}
    tree = ast.parse(data)
    def record(node, owner=""):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return
        key = node.name if tests or not owner else owner + "." + node.name
        result[key] = None if key in result else node
    for obj in tree.body:
        if isinstance(obj, ast.ClassDef):
            for method in obj.body:
                record(method, obj.name)
        else:
            record(obj)
    return result


def _direct_readiness(node):
    # Verify this exact static handoff; two matching names alone aren't a call edge.
    body = node.body
    if ast.get_docstring(node) is not None:
        body = body[1:]
    target = ast.parse("return readiness(db, source, self.backends.adapter_for)").body[0]
    return (len(body) == 1 and ast.dump(body[0]) == ast.dump(target)
            and [arg.arg for arg in node.args.args] == ["self", "db", "source"])


def collect(core, vault, manifest_sha, version):
    """Check only declaration locations. Never infer tests passed or an action was blocked."""
    core, vault = Path(core), Path(vault)
    if not re.fullmatch("[a-f0-9]{64}", manifest_sha):
        raise ValueError("unverified manifest")
    if not isinstance(version, str) or not version.strip():
        raise ValueError("missing release")
    manifest = json.loads(_file(core, "SOURCE_MANIFEST.json", manifest_sha), object_pairs_hook=_unique_object)["files"]

    def checked(name):
        expected = manifest.get(name)
        if not isinstance(expected, str) or len(expected) != 64:
            raise ValueError("unlisted source")
        return _file(core, name, expected)

    marks = json.loads(checked("tests/guardrail_marks.json"), object_pairs_hook=_unique_object)
    entries = marks["baselines"]
    ids = ["B%02d" % i for i in range(1, 25)]
    if type(marks.get("schema_version")) is not int or marks["schema_version"] != 1 or sorted(entries) != ids or len(ids) != len(_BINDINGS):
        raise ValueError("incomplete catalogue")
    symbols, documents = {}, {}

    def declaration(path, symbol):
        if path not in symbols:
            symbols[path] = {}
            symbols[path] = _index(checked(path), tests=path.startswith("tests/"))
        node = symbols[path].get(symbol)
        if node is None:
            raise ValueError("missing or ambiguous declaration")
        return node

    result = []
    for code, (action, doc_key, anchor, enforcer) in zip(ids, _BINDINGS):
        entry = entries[code]
        if not isinstance(entry.get("name"), str) or not entry["name"].strip():
            raise ValueError("invalid title")
        untested = entry.get("untested_rules", [])
        if not isinstance(untested, list) or not all(isinstance(rule, str) for rule in untested):
            raise ValueError("invalid rule mapping")
        tests = entry["tests"]
        if not isinstance(tests, list) or not all(isinstance(s, str) for s in tests):
            raise ValueError("invalid test list")
        gaps, invalid, locations = [], [], []
        doc = _DOCS[doc_key]
        try:
            if doc not in documents:
                documents[doc] = b""
                documents[doc] = _file(vault, doc)
            reference = _source(documents[doc], doc, anchor)
        except _STATUS_ERRORS:
            reference = None
            gaps.append("权威原文或段落无法唯一定位")
        for location in ((enforcer,) + _RELATED.get(code, ()) if enforcer else ()):
            name, fn = location.split(":")
            path = name if "/" in name else "src/xiaoba_agentos/" + name + ".py"
            try:
                node = declaration(path, fn)
                line = node.lineno
                if code == "B16" and fn == "NodeRuntime.readiness" and not _direct_readiness(node):
                    gaps.append("就绪入口转调关系已变更，需重新核对")
            except _STATUS_ERRORS:
                line = None
                gaps.append("执行位置不唯一、缺失或源码摘要未核实")
            locations.append({"path": path, "function": fn, "line": line})
        test_lines = {}
        for item in tests:
            match = re.fullmatch(r"(test_\w+\.py)::(test_\w+)", item, re.ASCII)
            if not match:
                raise ValueError("invalid test reference")
            try:
                test_lines[item] = declaration("tests/" + match[1], match[2]).lineno
            except _STATUS_ERRORS:
                invalid.append(item)
        if invalid:
            gaps.append("测试或源码摘要未核实")
        if tests != sorted(set(tests)) or (code == "B07") != (not tests) or (
                entry.get("status") != ("guarded" if tests else "no_automated_test")):
            gaps.append("标记状态与测试清单不一致")
        if (code in _PARTIAL and entry.get("coverage") != "partial") or (code != "B07" and entry.get("coverage") not in (None, "partial")):
            gaps.append("部分覆盖标记发生变化，需重新复核")
        level = "human_only" if code == "B07" else (
            "partial" if code in _PARTIAL or entry.get("coverage") == "partial" else "mapped")
        note = _NOTES.get(code)
        result.append({"rule_id": code, "title": action if code == "B18" else entry["name"],
                       "authority_doc": doc, "reference": reference, "applies_to": action,
                       "test_lines": test_lines, "tests": tests, "invalid_tests": invalid, "enforcers": locations,
                       "coverage_level": level, "reference_ok": not gaps,
                       "known_gaps": gaps + ([note] if note else []),
                       "untested_rules": untested,
                       "last_passed_at": None, "blocks": None, "false_positives": None,
                       "maintenance_cost": None})
    return {"schema_version": 1, "release": version, "source_sha256": manifest_sha,
            "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source": "tests/guardrail_marks.json", "client_limits": _CLIENTS, "rules": result}


def report(loader):
    if not getattr(loader, "extension", None) or not getattr(loader, "rule_sources", None):
        return 503, {"error": "活动版本未核实，暂停展示底线数据"}
    try:
        return 200, collect(*loader.rule_sources)
    except _STATUS_ERRORS:
        return 503, {"error": "清单、测试标记或发布绑定异常，无法展示底线数据"}


def active(ctx):
    # This lives in the loaded release. No path comes from the HTTP request.
    try:
        from monitor_core import config
        from xiaoba_agentos.config import AppConfig
        from xiaoba_agentos.release import release_binding_status
        cfg = AppConfig.load(config.agentos_config_path(ctx.config))
        project = Path(ctx.config["agentos_project"]).resolve()
        if cfg.project_dir.resolve() != project:
            raise ValueError("wrong project")
        info = release_binding_status(cfg)
        core = Path(info["release_dir"]).resolve() / "agentos"
        if (info.get("ok") is not True or info.get("skipped") is not False
                or Path(__file__).resolve() != core / "src/xiaoba_review/guardrails.py"):
            raise ValueError("stale module")
        data = collect(core, Path(cfg.memory["obsidian_vault"]).expanduser(),
                       info["release_source_manifest_sha256"], cfg.expected_release_version)
        data["binding_mode"] = "candidate" if info.get("acceptance_mode") else "release"
        return 200, data
    except _STATUS_ERRORS + (ImportError,):
        return 503, {"error": "活动版本或清单未核实，暂停展示底线数据"}
