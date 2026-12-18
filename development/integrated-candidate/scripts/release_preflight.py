#!/usr/bin/env python3
"""C11-02: deterministic, read-only preflight before dispatching release review.

One call reports *every* missing or stale declaration at once ("缺项一次列清").
It never dispatches a model, never writes a normal-retrieval event and never
mutates a file.  Version bumps, protected manifests and DEPLOYMENT binding
updates stay with the compliant desktop/user executor; this module only checks
and reports.

Self-reference note for ``docs/DEPLOYMENT.json.from_source_manifest_sha256``:
that field is the *predecessor* (live) release's ``agentos_source_manifest_sha256``
verified by ``switch_release.checked_spec`` against ``old[...]``.  It is NOT the
hash of the tree's own SOURCE_MANIFEST.  Demanding
``from_source_manifest_sha256 == sha256(current SOURCE_MANIFEST.json)`` is an
impossible equation: SOURCE_MANIFEST hashes DEPLOYMENT.json, so changing the
declaration re-hashes the manifest and the target moves.  We therefore check
it against the live predecessor's real value supplied by the caller, and flag
only a well-formed hash that wrongly points at the current tree itself.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.util
import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable, Optional

_ROOT = Path(__file__).resolve().parents[1]
_SCRIPTS = Path(__file__).resolve().parent


def _preflight_import_roots(root: Path) -> list[Path]:
    """Resolve the local release layout only. Packaged code never uses a sibling checkout."""
    roots = [root / "src", root / "scripts"]
    packaged = root / "src/xiaoba_review"
    if (root.name != "integrated-candidate" or root.parent.name != "development"
            or packaged.exists() or packaged.is_symlink()):
        return roots
    # In a checkout these exact files are projected to src/xiaoba_review at build time.
    ingress = root.parent / "review-ingress"
    module = ingress / "xiaoba_review"
    if (not ingress.is_symlink() and not module.is_symlink()
            and (module / "node_runtime.py").is_file() and (module / "resource_stdio.py").is_file()):
        roots.append(ingress)
    return roots


for _path in reversed(_preflight_import_roots(_ROOT)):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
from create_manifest import MANIFEST_NAME, collect_entries, manifest_digest, split_manifest_entries  # noqa: E402
from xiaoba_agentos import review_ui_install as _ui  # noqa: E402
from xiaoba_agentos.review_ui_install import (  # noqa: E402
    LEGACY_MANAGED_TARGETS,
    MANAGED_TRANSITION,
    MONITOR_ASSET_SOURCES,
    TARGETS,
    TRANSITION_ADDED_TARGETS,
    is_sha256,
    resolve_asset_path,
    validate_transition_manifest,
)

# Layout constants that the 3A managed install set is pinned to.  ``TARGETS`` /
# ``LEGACY_MANAGED_TARGETS`` stay the single source of truth; these literals are
# only used to reject a registry entry whose *path shape* was rewritten (an
# asset moved out of 工具/小八监看/ or integrations/review-center/ is no longer a
# monitored install target, whatever its name says).
_UI_MANIFEST_RELATIVE = "src/xiaoba_agentos/review_ui_assets/manifest.json"
_UI_ASSET_DIR_PREFIX = "src/xiaoba_agentos/review_ui_assets/"
_MONITOR_INSTALL_PREFIX = "工具/小八监看/"
_REVIEW_CENTER_PREFIX = "integrations/review-center/"
_LINEAGE_REQUIRED_FIELDS = ("asset", "base", "relative", "before_sha256", "after_sha256")

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_VERSION_RE = re.compile(r"^\s*version\s*=\s*[\"'](\d+\.\d+\.\d+)[\"']", re.MULTILINE)


def _sha256_file(path: Path) -> str:
    if not path.is_file():
        return ""  # absent self-manifest: no self-reference can be constructed
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _new_report() -> dict[str, Any]:
    return {"ok": True, "issues": [], "checks": {}}


def _issue(report: dict[str, Any], code: str, message: str) -> None:
    report["ok"] = False
    report["issues"].append({"code": code, "message": message})


def check_source_manifest(report: dict[str, Any], root: Path) -> None:
    """Freshness: the checked-in manifest must match every managed source file."""
    manifest_path = root / MANIFEST_NAME
    if not manifest_path.is_file() or manifest_path.is_symlink():
        _issue(report, "source_manifest_unavailable", f"源码清单不可用或为软链：{manifest_path}")
        return
    try:
        declared = json.loads(manifest_path.read_text(encoding="utf-8"))
        declared_files = declared.get("files", {})
        current = collect_entries(root)
    except Exception as exc:  # malformed manifest / symlink in managed tree
        _issue(report, "source_manifest_unreadable", f"源码清单无法核对：{type(exc).__name__}: {exc}")
        return
    if not isinstance(declared_files, dict):
        _issue(report, "source_manifest_invalid", "源码清单 files 字段不是对象")
        return
    changed = sorted(
        name for name in set(declared_files) | set(current)
        if declared_files.get(name) != current.get(name)
    )
    rt_entries, doc_entries = split_manifest_entries(current)
    report["checks"]["source_manifest"] = {
        "fresh": not changed,
        "changed": changed,
        "files": len(current),
        "runtime_files": len(rt_entries),
        "doc_files": len(doc_entries),
        "sha256": _sha256_file(manifest_path),
        "runtime_sha256": manifest_digest(rt_entries),
        "doc_sha256": manifest_digest(doc_entries),
    }
    if changed:
        _issue(report, "source_manifest_stale", "源码清单已过期，未覆盖文件：" + ", ".join(changed))


def check_pyproject_version(report: dict[str, Any], root: Path, expected_version: Optional[str]) -> None:
    path = root / "pyproject.toml"
    try:
        match = _VERSION_RE.search(path.read_text(encoding="utf-8"))
    except OSError as exc:
        _issue(report, "pyproject_unreadable", f"pyproject.toml 无法读取：{exc}")
        return
    version = match.group(1) if match else None
    report["checks"]["pyproject"] = {"version": version, "expected": expected_version}
    if version is None:
        _issue(report, "pyproject_version_missing", "pyproject.toml 未声明有效的三段式版本号")
    elif expected_version is not None and version != expected_version:
        _issue(report, "pyproject_version_mismatch",
               f"源码版本 {version} 与目标版本 {expected_version} 不一致；版本变更须由合规执行者落地")


def check_deployment(report: dict[str, Any], root: Path, predecessor_sha256: Optional[str]) -> None:
    """DEPLOYMENT predecessor binding — never compare against self manifest hash."""
    path = root / "docs" / "DEPLOYMENT.json"
    try:
        declaration = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _issue(report, "deployment_unreadable", f"DEPLOYMENT.json 无法读取：{exc}")
        return
    declared = str(declaration.get("from_source_manifest_sha256") or "")
    if not _SHA256_RE.match(declared):
        _issue(report, "deployment_binding_malformed", "DEPLOYMENT.json 的 from_source_manifest_sha256 不是 sha256")
        return
    self_manifest_sha = _sha256_file(root / MANIFEST_NAME)
    if declared == self_manifest_sha:
        _issue(report, "deployment_self_reference",
               "DEPLOYMENT.json 的前置哈希指向当前树自身清单，构成不可能的自引用")
    entry: dict[str, Any] = {
        "declared": declared,
        "self_manifest_sha256": self_manifest_sha,
        "is_self_reference": declared == self_manifest_sha,
        "meaning": "predecessor(live) release source-manifest sha256, not a self-hash",
    }
    if predecessor_sha256 is not None:
        entry["predecessor_sha256"] = predecessor_sha256
        if declared != predecessor_sha256:
            _issue(report, "deployment_predecessor_mismatch",
                   f"DEPLOYMENT 前置哈希 {declared} 与活动发布 {predecessor_sha256} 不符；"
                   "须由合规执行者按实际线上版本更新，不能只改版本字符串")
    else:
        entry["predecessor_verified"] = False
    report["checks"]["deployment"] = entry


def check_ui_manifest(
    report: dict[str, Any], root: Path, *, project: Optional[Path], assistant: Optional[Path]
) -> None:
    """Bidirectional hash check: bundled asset -> after_sha256 (forward), and
    external target -> before/after_sha256 (reverse, when roots are supplied).

    Structure is delegated to the installer's single validator so the manifest is
    checked against the same registry the installer will honour at switch time.
    The 17 -> 20 ``before_sha256`` policy is *not* applied here: this function
    cannot see the predecessor, and a normal 20 -> 20 release legitimately chains
    all three additions.  That belongs to :func:`check_ui_lineage`.
    """
    assets = root / "src" / "xiaoba_agentos" / "review_ui_assets"
    path = assets / "manifest.json"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _issue(report, "ui_manifest_unreadable", f"UI 资产清单无法读取：{exc}")
        return
    entries = manifest.get("files")
    row_count = len(entries) if isinstance(entries, list) else 0
    if manifest.get("version") != 1 or not isinstance(entries, list) or not entries:
        _issue(report, "ui_manifest_structure",
               f"UI 资产清单 version/files 结构不合法：version={manifest.get('version')!r}，"
               f"期望 {len(TARGETS)} 条，实际 {row_count} 条")
        return
    names = {e.get("asset") for e in entries if isinstance(e, dict)}
    if len(entries) != len(TARGETS) or names != set(TARGETS):
        missing = ", ".join(sorted(set(TARGETS) - names)) or "-"
        extra = ", ".join(sorted(names - set(TARGETS))) or "-"
        _issue(report, "ui_manifest_structure",
               f"UI 资产清单版本/条目数/资产集合不合法或有漏项：受管安装集为 "
               f"{MANAGED_TRANSITION[0]} -> {MANAGED_TRANSITION[1]}，期望 {len(TARGETS)} 条，实际 {len(entries)} 条；"
               f"漏项 [{missing}]；多项 [{extra}]；清单必须按当前注册表重算后才能派审")
        return
    try:
        validate_transition_manifest(entries, targets=TARGETS)
    except ValueError as exc:
        text = str(exc)
        if "target binding" in text or "unsupported target asset" in text:
            code = "ui_manifest_target"
        elif "before_sha256" in text or "after_sha256" in text:
            code = "ui_hash_malformed"
        else:
            code = "ui_manifest_structure"
        _issue(report, code,
               f"UI 资产清单结构不合法（期望 {len(TARGETS)} 条，实际 {len(entries)} 条）：{text}")
        # 不 return：forward/reverse 仍要把每个资产的真实状态一次列清。
    forward: dict[str, bool] = {}
    for position, entry in enumerate(entries):
        if not isinstance(entry, dict):
            _issue(report, "ui_manifest_structure", f"UI 资产清单第 {position} 行不是对象")
            continue
        asset = entry.get("asset")
        raw_before = entry.get("before_sha256")
        after = str(entry.get("after_sha256") or "")
        before_valid = raw_before is None or is_sha256(raw_before)
        if not before_valid or not is_sha256(after):
            _issue(report, "ui_hash_malformed", f"UI 资产 {asset} 的 before/after 哈希格式错误")
            continue
        if (entry.get("base"), entry.get("relative")) != TARGETS.get(asset):
            _issue(report, "ui_manifest_target", f"UI 资产 {asset} 声明了不支持的安装目标")
            continue
        try:
            asset_path = resolve_asset_path(assets, asset)
        except ValueError as exc:
            _issue(report, "ui_asset_missing", f"UI 资产文件不可用：{asset}（{exc}）")
            continue
        if not asset_path.is_file() or asset_path.is_symlink():
            _issue(report, "ui_asset_missing", f"UI 资产文件不可用：{asset}")
            continue
        actual = _sha256_file(asset_path)
        forward[asset] = actual == after
        if actual != after:
            _issue(report, "ui_asset_after_mismatch",
                   f"UI 资产 {asset} 实际哈希 {actual} 与 after_sha256 {after} 不符")
    info: dict[str, Any] = {"forward": forward, "expected_rows": len(TARGETS), "actual_rows": len(entries)}
    if project is not None and assistant is not None:
        try:
            from xiaoba_agentos.review_ui_install import prepare as ui_prepare
            ui_prepare(project, assistant, assets)  # reverse: target must equal before or after
            info["reverse"] = "ok"
        except (ValueError, OSError) as exc:
            _issue(report, "ui_target_drift", f"UI 安装目标与清单不一致，需 rebase：{exc}")
    else:
        info["reverse"] = "not_checked_no_roots"
    report["checks"]["ui_manifest"] = info


def _load_candidate_projections(root: Path) -> Any:
    """Read ``_MONITOR_UI_PROJECTIONS`` out of *this* tree's packaging script.

    Loaded under a private module name (never inserted into ``sys.path`` or
    ``sys.modules``) so a preflight run from one tree can inspect another, with
    bytecode writing suppressed so the read-only check leaves the tree clean.
    """
    script = root / "scripts" / "create_manifest.py"
    if script.is_symlink() or not script.is_file():
        raise ValueError(f"打包脚本不可用或为软链：{script}")
    spec = importlib.util.spec_from_file_location("_release_preflight_create_manifest", script)
    if spec is None or spec.loader is None:
        raise ValueError(f"打包脚本无法加载：{script}")
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    if not hasattr(module, "_MONITOR_UI_PROJECTIONS"):
        raise ValueError(f"打包脚本未声明 _MONITOR_UI_PROJECTIONS：{script}")
    return module._MONITOR_UI_PROJECTIONS


def check_projection_registry_agreement(report: dict[str, Any], root: Path) -> None:
    """Anti-dropout check: packaging projections, registry sources and target paths agree.

    Three registries have to describe the same managed set: ``TARGETS`` (where a
    file is installed), ``MONITOR_ASSET_SOURCES`` (the single authoritative
    monitor/ copy) and ``create_manifest._MONITOR_UI_PROJECTIONS`` (what ends up
    inside the release package).  A new asset missing from any one of them ships
    a release whose switch cannot install it, so the disagreement is an issue.
    """
    root = Path(root)
    problems: list[str] = []
    invalid_paths: list[str] = []
    for asset, binding in TARGETS.items():
        base, relative = binding if isinstance(binding, tuple) and len(binding) == 2 else (None, None)
        if (not isinstance(relative, str) or not relative or relative.startswith("/")
                or relative.startswith("\\") or ".." in Path(relative).parts):
            invalid_paths.append(f"{asset}: {relative!r}")
            continue
        if base == "assistant" and not relative.startswith(_MONITOR_INSTALL_PREFIX):
            invalid_paths.append(f"{asset}: assistant 基座必须落在 {_MONITOR_INSTALL_PREFIX} 下，实际 {relative!r}")
        elif base == "project" and not relative.startswith(_REVIEW_CENTER_PREFIX):
            invalid_paths.append(f"{asset}: project 基座必须落在 {_REVIEW_CENTER_PREFIX} 下，实际 {relative!r}")
        elif base not in ("assistant", "project"):
            invalid_paths.append(f"{asset}: 未知基座 {base!r}")
            continue
        if base == "assistant" and asset not in MONITOR_ASSET_SOURCES:
            problems.append(f"monitor 拥有的目标缺少单一源登记：{asset}")
    if invalid_paths:
        _issue(report, "ui_target_path_invalid", "受管 UI 安装目标路径不合法：" + "；".join(invalid_paths))
    try:
        raw = _load_candidate_projections(root)
    except (ValueError, OSError, SyntaxError, ImportError, RuntimeError) as exc:
        report["checks"]["projection_registry"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        _issue(report, "ui_projection_registry_mismatch", f"无法核对打包投影登记表：{type(exc).__name__}: {exc}")
        return
    if not isinstance(raw, (list, tuple)) or not raw:
        report["checks"]["projection_registry"] = {"ok": False, "error": "not a non-empty sequence"}
        _issue(report, "ui_projection_registry_mismatch", "_MONITOR_UI_PROJECTIONS 不是非空序列")
        return
    pairs: list[tuple[str, str]] = []
    for position, item in enumerate(raw):
        if (not isinstance(item, (list, tuple)) or len(item) != 2
                or not all(isinstance(part, str) and part for part in item)):
            problems.append(f"第 {position} 条投影结构不合法：{item!r}")
            continue
        pairs.append((item[0], item[1]))
    expected = {f"{_UI_ASSET_DIR_PREFIX}{asset}": source
                for asset, source in MONITOR_ASSET_SOURCES.items()}
    destinations = [destination for _, destination in pairs]
    if len(destinations) != len(set(destinations)):
        problems.append("投影目标重复：" + ", ".join(sorted({d for d in destinations if destinations.count(d) > 1})))
    sources = [source for source, _ in pairs]
    if len(sources) != len(set(sources)):
        problems.append("投影源重复：" + ", ".join(sorted({s for s in sources if sources.count(s) > 1})))
    by_destination = {destination: source for source, destination in pairs}
    missing = sorted(set(expected) - set(by_destination))
    extra = sorted(set(by_destination) - set(expected))
    mismatched = sorted(f"{destination}: {by_destination[destination]} != {expected[destination]}"
                        for destination in set(by_destination) & set(expected)
                        if by_destination[destination] != expected[destination])
    if missing:
        problems.append(f"缺少打包投影 [{', '.join(missing)}]")
    if extra:
        problems.append(f"多出打包投影 [{', '.join(extra)}]")
    if mismatched:
        problems.append("投影源与注册表不符 [" + "; ".join(mismatched) + "]")
    if len(pairs) != len(MONITOR_ASSET_SOURCES):
        problems.append(f"投影条数 {len(pairs)} 与 MONITOR_ASSET_SOURCES {len(MONITOR_ASSET_SOURCES)} 不符")
    report["checks"]["projection_registry"] = {
        "ok": not problems,
        "projections": len(pairs),
        "monitor_sources": len(MONITOR_ASSET_SOURCES),
        "targets": len(TARGETS),
        "managed_transition": list(MANAGED_TRANSITION),
        "missing": missing,
        "extra": extra,
        "mismatched": mismatched,
        "invalid_paths": invalid_paths,
    }
    if problems:
        _issue(report, "ui_projection_registry_mismatch",
               "打包投影/单一源登记与受管安装集不一致：" + "；".join(problems))


def _rows_by_asset(rows: Any, label: str) -> dict[str, dict[str, Any]]:
    """Index one manifest ``files`` listing, enforcing the per-row shape exactly once."""
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"{label} manifest files must be a non-empty list")
    indexed: dict[str, dict[str, Any]] = {}
    for position, entry in enumerate(rows):
        if not isinstance(entry, dict):
            raise ValueError(f"{label} entry not an object at index {position}")
        missing = [key for key in _LINEAGE_REQUIRED_FIELDS if key not in entry]
        if missing:
            raise ValueError(f"{label} entry missing required fields {'/'.join(missing)} at index {position}")
        name = entry["asset"]
        if not isinstance(name, str) or not name:
            raise ValueError(f"{label} asset name must be a non-empty string at index {position}")
        if name in indexed:
            raise ValueError(f"duplicate asset row {name!r} in {label} manifest")
        if not isinstance(entry["base"], str) or not entry["base"]:
            raise ValueError(f"{label} base must be a non-empty string for {name}")
        if not isinstance(entry["relative"], str) or not entry["relative"]:
            raise ValueError(f"{label} relative must be a non-empty string for {name}")
        if not is_sha256(entry["after_sha256"]):
            raise ValueError(f"{label} malformed after_sha256 for {name}")
        before = entry["before_sha256"]
        if before is not None and not is_sha256(before):
            raise ValueError(f"{label} malformed before_sha256 for {name}")
        indexed[name] = entry
    return indexed


def _enforce_transition_before_policy(rows: list[dict[str, Any]]) -> None:
    """Apply the installer's merged (17 -> 20) before-policy to a candidate listing.

    ``review_ui_install.check_transition_before_policy`` is the single owner of
    this rule.  The local copy below only keeps this module runnable against a
    tree whose installer has not yet exported the helper; it never relaxes it.
    """
    policy = getattr(_ui, "check_transition_before_policy", None)
    if callable(policy):
        policy(rows)
        return
    by_asset = {row["asset"]: row for row in rows}
    for name, spec in TRANSITION_ADDED_TARGETS.items():
        row = by_asset.get(name)
        if row is None:
            continue
        before = row.get("before_sha256")
        if spec["before_policy"] == "must_be_null" and before is not None:
            raise ValueError(f"{name} before_sha256 must be null in the 17 -> 20 transition")
        if spec["before_policy"] == "bound_predecessor_source" and not is_sha256(before):
            raise ValueError(f"{name} before_sha256 must be a predecessor SOURCE_MANIFEST digest")


def _safe_relative_key(key: Any) -> Path:
    """Reject any predecessor key that could escape its release package."""
    if not isinstance(key, str) or not key.strip():
        raise ValueError(f"predecessor key must be a non-empty relative path: {key!r}")
    if key.startswith("/") or key.startswith("\\") or os.path.isabs(key):
        raise ValueError(f"predecessor key must not be absolute: {key!r}")
    path = Path(key)
    if ".." in path.parts:
        raise ValueError(f"predecessor key must not contain '..': {key!r}")
    if not path.parts:
        raise ValueError(f"predecessor key must not be empty: {key!r}")
    return path


def _predecessor_regular_file(base: Path, key: Any) -> Path:
    """Return ``base/key`` only when it is a regular file reached without symlinks."""
    rel = _safe_relative_key(key)
    if base.is_symlink():
        raise ValueError(f"predecessor base is a symlink: {base}")
    if not base.is_dir():
        raise ValueError(f"predecessor base missing: {base}")
    resolved_base = base.resolve()
    current = base
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"predecessor path component is a symlink: {key!r}")
    if not current.is_file():
        raise ValueError(f"predecessor file missing: {key}")
    resolved = current.resolve()
    if resolved != resolved_base and resolved_base not in resolved.parents:
        raise ValueError(f"predecessor file escapes its package: {key!r}")
    return current


def _predecessor_path_exists(base: Path, key: Any) -> bool:
    """True when anything (including a dangling symlink) occupies ``base/key``."""
    rel = _safe_relative_key(key)
    if base.is_symlink() or not base.is_dir():
        raise ValueError(f"predecessor base missing or symlinked: {base}")
    resolved_base = base.resolve()
    resolved = (base / rel).resolve()
    if resolved != resolved_base and resolved_base not in resolved.parents:
        raise ValueError(f"predecessor key escapes its package: {key!r}")
    # lexists: a dangling symlink still proves the asset shipped.
    return os.path.lexists(base / rel)


def _verify_added_bindings(
    added: Iterable[str],
    proposed_rows: dict[str, dict[str, Any]],
    predecessor_files: Any,
    predecessor_base: Any,
) -> None:
    """Bind each 17 -> 20 addition to the predecessor package, never to the candidate."""
    if not isinstance(predecessor_files, dict):
        raise ValueError("predecessor SOURCE_MANIFEST files must be an object")
    if predecessor_base is None:
        raise ValueError("predecessor base is required to bind the 17 -> 20 additions")
    base = Path(predecessor_base)
    if base.is_symlink() or not base.is_dir():
        raise ValueError(f"predecessor base missing or symlinked: {base}")
    for name in sorted(added):
        spec = TRANSITION_ADDED_TARGETS.get(name)
        if spec is None:
            raise ValueError(f"unknown added asset {name!r}")
        if spec.get("target") != TARGETS.get(name):
            raise ValueError(f"{name} transition target disagrees with TARGETS: "
                             f"{spec.get('target')!r} != {TARGETS.get(name)!r}")
        row = proposed_rows[name]
        policy = spec["before_policy"]
        absent_keys = tuple(spec.get("predecessor_absent_keys") or ())
        absent_files = tuple(spec.get("predecessor_absent_files") or ())
        if policy == "must_be_null":
            if row["before_sha256"] is not None:
                raise ValueError(f"{name} before_sha256 must be null: the predecessor never shipped it")
            for key in absent_keys:
                _safe_relative_key(key)
                if key in predecessor_files:
                    raise ValueError(f"{name} is new, yet the predecessor SOURCE_MANIFEST already lists {key}")
            for key in absent_files:
                if _predecessor_path_exists(base, key):
                    raise ValueError(f"{name} is new, yet the predecessor package already ships {key}")
        elif policy == "bound_predecessor_source":
            keys = tuple(spec.get("predecessor_source_keys") or ())
            if len(keys) != 1:
                raise ValueError(f"{name} predecessor_source_keys must name exactly one source file")
            key = keys[0]
            _safe_relative_key(key)
            declared = predecessor_files.get(key)
            if declared is None:
                raise ValueError(f"predecessor file missing from SOURCE_MANIFEST: {key}")
            if not is_sha256(declared):
                raise ValueError(f"predecessor manifest digest is not a sha256 for {key}")
            if not is_sha256(row["before_sha256"]):
                raise ValueError(f"{name} before_sha256 not bound to predecessor: "
                                 f"{row['before_sha256']!r} is not a sha256")
            if row["before_sha256"] != declared:
                raise ValueError(f"{name} before_sha256 not bound to predecessor: "
                                 f"{row['before_sha256']} != SOURCE_MANIFEST[{key}]={declared}")
            source = _predecessor_regular_file(base, key)
            actual = _sha256_file(source)
            if actual != declared:
                raise ValueError(f"predecessor file not bound to its manifest: "
                                 f"{key} is {actual}, SOURCE_MANIFEST declares {declared}")
            for absent in absent_keys:
                _safe_relative_key(absent)
                if absent in predecessor_files:
                    raise ValueError(f"{name} must not be a predecessor UI asset, yet {absent} is listed")
            for absent in absent_files:
                if _predecessor_path_exists(base, absent):
                    raise ValueError(f"{name} must not exist in the predecessor package, yet {absent} does")
        else:
            raise ValueError(f"unknown before_policy for {name}: {policy!r}")


def verify_ui_lineage_edges(previous, proposed, *, predecessor_files, predecessor_base):
    """Cross-version UI digest-chain check between two *verified* manifest listings.

    ``previous`` is the live predecessor's ``review_ui_assets/manifest.json``
    ``files`` listing (already file-bound to its SOURCE_MANIFEST by
    :func:`check_ui_lineage`); ``proposed`` is the candidate's.  Only the frozen
    shapes are accepted: 17 -> 20 (the single merged transition, additions bound to
    the predecessor package), 17 -> 17 and 20 -> 20 (every row chained).  Every
    other shape -- an extra asset, a deletion, a redirected path, a duplicate
    row, an unbound or "third value" digest -- raises ``ValueError`` with a
    stable reason token.  Nothing here reads the candidate tree: the only
    digests used are the two listings plus the predecessor package itself.
    """
    prev_rows = _rows_by_asset(previous, "previous")
    prop_rows = _rows_by_asset(proposed, "proposed")
    legacy_names = set(LEGACY_MANAGED_TARGETS)
    target_names = set(TARGETS)
    prev_names, prop_names = set(prev_rows), set(prop_rows)

    if prev_names not in (legacy_names, target_names):
        raise ValueError(
            "unexpected previous asset set: expected the frozen "
            f"{len(legacy_names)}-item or {len(target_names)}-item managed set, "
            f"got {len(prev_names)} assets")
    removed = sorted(prev_names - prop_names)
    if removed:
        raise ValueError("removed asset(s) " + ", ".join(removed)
                         + ": the managed install set never shrinks")
    if prop_names not in (legacy_names, target_names):
        unknown = sorted(set(prop_names - prev_names) - set(TRANSITION_ADDED_TARGETS))
        if unknown:
            raise ValueError("unknown added asset(s) " + ", ".join(unknown)
                             + ": only " + ", ".join(sorted(TRANSITION_ADDED_TARGETS)) + " may join")
        raise ValueError("unexpected proposed asset set: got "
                         f"{len(prop_names)} assets, expected exactly "
                         f"{len(target_names)} (or the frozen {len(legacy_names)}-item set)")
    added = sorted(prop_names - prev_names)
    if prev_names == legacy_names and prop_names == target_names:
        mode = f"{MANAGED_TRANSITION[0]}->{MANAGED_TRANSITION[1]}"
        if set(added) != set(TRANSITION_ADDED_TARGETS):
            raise ValueError(f"incomplete {MANAGED_TRANSITION[0]} -> {MANAGED_TRANSITION[1]} addition set: " + ", ".join(added))
    elif prev_names == legacy_names and prop_names == legacy_names:
        mode = "17->17"
    elif prev_names == target_names and prop_names == target_names:
        mode = f"{MANAGED_TRANSITION[1]}->{MANAGED_TRANSITION[1]}"
    else:  # 20 -> 17: a deletion, refused above as well, kept as a closed door.
        raise ValueError("removed asset(s) " + ", ".join(sorted(prev_names - prop_names)))

    prev_binding = LEGACY_MANAGED_TARGETS if prev_names == legacy_names else TARGETS
    for name in sorted(prop_names):
        new_row = prop_rows[name]
        if (new_row["base"], new_row["relative"]) != TARGETS[name]:
            raise ValueError(f"path redirected in candidate row {name}: "
                             f"{(new_row['base'], new_row['relative'])!r} != {TARGETS[name]!r}")
    verified = 0
    for name in sorted(prev_names & prop_names):
        old_row, new_row = prev_rows[name], prop_rows[name]
        if (old_row["base"], old_row["relative"]) != prev_binding[name]:
            raise ValueError(f"path redirected in predecessor row {name}: "
                             f"{(old_row['base'], old_row['relative'])!r} != {prev_binding[name]!r}")
        if not is_sha256(old_row["after_sha256"]):
            raise ValueError(f"previous after_sha256 malformed for {name}")
        if new_row["before_sha256"] != old_row["after_sha256"]:
            raise ValueError(f"digest chain broken for {name}: candidate before_sha256 "
                             f"{new_row['before_sha256']!r} != predecessor after_sha256 "
                             f"{old_row['after_sha256']!r}")
        verified += 1

    if mode == f"{MANAGED_TRANSITION[0]}->{MANAGED_TRANSITION[1]}":
        _enforce_transition_before_policy(proposed)
        _verify_added_bindings(added, prop_rows, predecessor_files, predecessor_base)
        verified += len(added)

    return {
        "mode": mode,
        "from": len(previous),
        "to": len(proposed),
        "verified_count": verified,
        "additions": added,
        "carried": len(prev_names & prop_names),
    }


def _candidate_ui_listing(root: Path) -> tuple[Optional[list], Optional[int]]:
    """Read the candidate's UI manifest shape (None when it cannot be determined)."""
    path = root / _UI_MANIFEST_RELATIVE
    try:
        if path.is_symlink() or not path.is_file():
            return None, None
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    rows = payload.get("files") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows:
        return None, None
    names = {row.get("asset") for row in rows if isinstance(row, dict)}
    if names == set(TARGETS) and len(rows) == len(TARGETS):
        return rows, len(TARGETS)
    if names == set(LEGACY_MANAGED_TARGETS) and len(rows) == len(LEGACY_MANAGED_TARGETS):
        return rows, len(LEGACY_MANAGED_TARGETS)
    return rows, None


def _validate_managed_listing(rows: Any, targets: dict[str, tuple[str, str]]) -> None:
    """Structural validation owned by the installer; never the 17 -> 20 policy."""
    validate_transition_manifest(rows, targets=targets)


def _load_bound_predecessor(project: Path, predecessor_sha256: str) -> dict[str, Any]:
    """Resolve the live release record and prove its UI manifest is the bound one."""
    releases = Path(project) / ".runtime" / "releases"
    index_path = releases / "index.json"
    if index_path.is_symlink() or not index_path.is_file():
        raise ValueError(f"release index unavailable: {index_path}")
    index = json.loads(index_path.read_text(encoding="utf-8"))
    if not isinstance(index, dict):
        raise ValueError("release index is not an object")
    version = index.get("current_release")
    records = index.get("releases")
    if not isinstance(records, list):
        raise ValueError("release index has no releases list")
    matches = [record for record in records
               if isinstance(record, dict) and record.get("version") == version]
    if len(matches) != 1:
        raise ValueError(f"release index has {len(matches)} records for current_release {version!r}")
    record = matches[0]
    raw_path = record.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError(f"invalid release path: {raw_path!r}")
    rel = Path(raw_path)
    if rel.is_absolute() or len(rel.parts) != 1 or ".." in rel.parts:
        raise ValueError(f"release path must be one relative segment: {raw_path!r}")
    release_dir = releases / rel
    if release_dir.is_symlink():
        raise ValueError(f"release directory is a symlink: {release_dir}")
    base = release_dir / "agentos"
    if base.is_symlink() or not base.is_dir():
        raise ValueError(f"predecessor agentos directory missing or symlinked: {base}")
    source_path = _predecessor_regular_file(base, MANIFEST_NAME)
    source_sha = _sha256_file(source_path)
    if source_sha != predecessor_sha256:
        raise ValueError(f"predecessor changed: SOURCE_MANIFEST.json is {source_sha}, "
                         f"bound {predecessor_sha256}")
    source = json.loads(source_path.read_text(encoding="utf-8"))
    files = source.get("files") if isinstance(source, dict) else None
    if not isinstance(files, dict):
        raise ValueError("predecessor SOURCE_MANIFEST files is not an object")
    ui_path = _predecessor_regular_file(base, _UI_MANIFEST_RELATIVE)
    declared = files.get(_UI_MANIFEST_RELATIVE)
    if not is_sha256(declared):
        raise ValueError("predecessor UI manifest has no SOURCE_MANIFEST binding")
    ui_sha = _sha256_file(ui_path)
    if ui_sha != declared:
        raise ValueError(f"predecessor UI manifest not bound to its SOURCE_MANIFEST: "
                         f"{ui_sha} != {declared}")
    ui = json.loads(ui_path.read_text(encoding="utf-8"))
    if not isinstance(ui, dict) or ui.get("version") != 1:
        raise ValueError("predecessor UI manifest version unsupported")
    rows = ui.get("files")
    if not isinstance(rows, list) or not rows:
        raise ValueError("predecessor UI manifest files must be a non-empty list")
    return {"version": version, "base": base, "files": files, "rows": rows}


def check_ui_lineage(report, root, project, predecessor_sha256, *, required=False):
    """Bind the candidate UI manifest to the live predecessor release.

    A candidate that already declares the 20-item managed set (the merged 3A(2) + 9878(1)
    switch and every later release) *forces* this check: an offline report may no longer
    claim the UI is fine just because no predecessor was supplied.  Only
    :func:`verify_ui_lineage_edges` may write ``verified: True``.
    """
    root = Path(root)
    proposed_rows, candidate_shape = _candidate_ui_listing(root)
    # Only an *exactly* frozen 17-item candidate keeps the old semantics ("an
    # offline partial report may omit the predecessor unless required").  A
    # 20-item candidate -- and any undecidable/broken shape (a 18/19-row half merge,
    # duplicate rows, missing fields -> shape None) -- must not degrade into a warning:
    # the formal preflight cannot be replaced by the historical 17->17 helper.
    must_bind = bool(required) or candidate_shape != len(LEGACY_MANAGED_TARGETS)
    if not project or not predecessor_sha256:
        if candidate_shape == len(TARGETS):
            message = (f"候选受管 UI 安装集已是 {len(TARGETS)} 项（{MANAGED_TRANSITION[0]} -> "
                       f"{MANAGED_TRANSITION[1]} 过渡），必须绑定活动界面前驱才能派审；"
                       "离线局部检查不能替代，不能据此派审。"
                       "请提供项目根与切换前的前驱清单摘要。")
        elif candidate_shape is None:
            message = ("候选 UI 清单形状无法判定（条目缺失/重复/字段不合法），"
                       "不能退化成离线局部检查，不能据此派审，必须绑定活动界面前驱才能派审。"
                       "请提供项目根与切换前的前驱清单摘要。")
        else:
            message = "离线局部检查未核对活动界面前驱，不能据此派审。请提供项目根和切换前的前驱清单摘要。"
        report["checks"]["ui_lineage"] = {
            "verified": False, "scope": "partial", "reason": "no_bound_predecessor",
            "warning": message,
        }
        if must_bind:
            _issue(report, "ui_predecessor_required", message)
        return
    try:
        if proposed_rows is None:
            raise ValueError("candidate UI manifest is unavailable")
        _validate_managed_listing(
            proposed_rows,
            LEGACY_MANAGED_TARGETS if candidate_shape == len(LEGACY_MANAGED_TARGETS) else TARGETS)
        bound = _load_bound_predecessor(Path(project), predecessor_sha256)
        previous_rows = bound["rows"]
        prev_names = {row.get("asset") for row in previous_rows if isinstance(row, dict)}
        prev_targets = (LEGACY_MANAGED_TARGETS
                        if prev_names == set(LEGACY_MANAGED_TARGETS) and len(previous_rows) == len(LEGACY_MANAGED_TARGETS)
                        else TARGETS)
        _validate_managed_listing(previous_rows, prev_targets)
        result = verify_ui_lineage_edges(
            previous_rows, proposed_rows,
            predecessor_files=bound["files"], predecessor_base=bound["base"])
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        report["checks"]["ui_lineage"] = {
            "verified": False, "scope": "partial", "reason": "predecessor_not_bound",
            "error": str(exc),
        }
        _issue(report, "ui_predecessor_mismatch",
               "界面前值无法核对，请按上一版安装摘要重算：" + str(exc))
        return
    report["checks"]["ui_lineage"] = {
        "verified": True,
        "scope": "pre_switch",
        "mode": result["mode"],
        "from": result["from"],
        "to": result["to"],
        "count": len(previous_rows),
        "verified_count": result["verified_count"],
        "additions": result["additions"],
        "version": bound["version"],
        "bound_predecessor_sha256": predecessor_sha256,
    }


def verify_ui_edges(previous, proposed):
    """Historical same-set edge check (17 -> 17 only).

    Kept so the older release flow does not lose its check, but it cannot stand
    in for the formal preflight once the managed set grew: the 20-item candidate
    carries additions that only :func:`verify_ui_lineage_edges` can bind to the
    predecessor package.
    """
    def assets_of(listing):
        return {e.get("asset") for e in listing if isinstance(e, dict)} if isinstance(listing, list) else None

    previous_assets = assets_of(previous)
    proposed_assets = assets_of(proposed)
    proposed_count = len(proposed) if isinstance(proposed, list) else -1
    # Refuse the mixed entry point *before* any row-level work: the historical
    # helper cannot see the predecessor package, so a 20-item proposal reaching
    # it must fail for the right reason instead of by accident.
    if (previous_assets == set(LEGACY_MANAGED_TARGETS) and proposed_assets == set(TARGETS)) \
            or proposed_assets == set(TARGETS) or proposed_count == len(TARGETS):
        raise ValueError(f"legacy 17->17 edge check cannot validate the {len(TARGETS)}-item candidate; "
                         "use verify_ui_lineage_edges with a bound predecessor")

    def keyed(listing, label):
        result = _rows_by_asset(listing, label)
        if set(result) != set(LEGACY_MANAGED_TARGETS):
            raise ValueError(f"unexpected target set in {label} manifest: "
                             f"{len(result)} assets, expected {len(LEGACY_MANAGED_TARGETS)}")
        return result

    old, new = keyed(previous, "previous"), keyed(proposed, "proposed")
    for name, target in LEGACY_MANAGED_TARGETS.items():
        if any((e["base"], e["relative"]) != target for e in (old[name], new[name])):
            raise ValueError("target changed: " + name)
        prev = old[name]["after_sha256"]
        if not is_sha256(prev) or new[name]["before_sha256"] != prev:
            raise ValueError("digest chain broken: " + name)


def check_reviewer_conflict(
    report: dict[str, Any], *, reviewers: Iterable[str], authors: Iterable[str], executors: Iterable[str]
) -> None:
    reviewer_ids = {str(v) for v in reviewers if v}
    author_ids = {str(v) for v in authors if v}
    executor_ids = {str(v) for v in executors if v}
    conflicts = sorted(reviewer_ids & (author_ids | executor_ids))
    report["checks"]["reviewer_conflict"] = {
        "reviewers": sorted(reviewer_ids),
        "authors": sorted(author_ids),
        "executors": sorted(executor_ids),
        "conflicts": conflicts,
        "checked": bool(reviewer_ids),
    }
    # Conflict is only meaningful when the dispatch layer actually declares the
    # reviewers it is about to ask. Absence is recorded as "not checked" and is
    # reported by the wrapper so an operator can supply them; it is not silently
    # treated as a pass, nor does it block a tree that has nothing to compare.
    if conflicts:
        _issue(report, "reviewer_author_conflict", "审查员与作者/执行者重叠：" + ", ".join(conflicts))


FORBIDDEN_RELEASE_PROSE = (
    "AGY+DSH双后台",
    "候选未发布",
    "尚未正式发布",
)


def check_syntax_and_bytecode(report: dict[str, Any], root: Path) -> None:
    """W2-J1: deterministic AST syntax check (.py), bash -n (.sh), and zero .pyc check."""
    py_errors: list[str] = []
    sh_errors: list[str] = []
    pyc_files: list[str] = []
    checked_py = 0
    checked_sh = 0

    scan_dirs = [root / name for name in ("src", "scripts", "bin") if (root / name).is_dir()]
    review_dir = root.parent / "review-ingress" / "xiaoba_review"
    if review_dir.is_dir():
        scan_dirs.append(review_dir)

    for base in scan_dirs:
        for dp, dns, fns in os.walk(base, followlinks=False):
            dns[:] = [d for d in sorted(dns) if d != ".git"]
            for fn in sorted(fns):
                fp = Path(dp) / fn
                if fp.is_symlink():
                    continue
                if fn.endswith((".pyc", ".pyo")):
                    pyc_files.append(str(fp))
                elif fn.endswith(".py"):
                    checked_py += 1
                    try:
                        ast.parse(fp.read_text(encoding="utf-8"), filename=str(fp))
                    except (SyntaxError, UnicodeDecodeError, OSError) as exc:
                        py_errors.append(f"{fp.name}: {exc}")
                elif fn.endswith(".sh"):
                    checked_sh += 1
                    proc = subprocess.run(["bash", "-n", str(fp)], capture_output=True, text=True, check=False)
                    if proc.returncode != 0:
                        sh_errors.append(f"{fp.name}: {(proc.stderr or proc.stdout).strip()[:200]}")

    report["checks"]["syntax_and_bytecode"] = {
        "checked_py": checked_py,
        "checked_sh": checked_sh,
        "py_errors": py_errors,
        "sh_errors": sh_errors,
        "pyc_files": pyc_files,
    }
    if py_errors:
        _issue(report, "python_syntax_error", "Python 语法检查失败：" + "；".join(py_errors[:5]))
    if sh_errors:
        _issue(report, "shell_syntax_error", "Shell 语法检查失败：" + "；".join(sh_errors[:5]))
    if pyc_files:
        _issue(report, "bytecode_pollution", f"源码树存在 {len(pyc_files)} 个 .pyc/.pyo 字节码残留：" + ", ".join(pyc_files[:5]))


def check_forbidden_release_prose(report: dict[str, Any], root: Path, expected_version: Optional[str]) -> None:
    """W2-J1: verify release-facing current-state docs contain zero stale draft/legacy phrases."""
    hits: list[str] = []
    targets: list[Path] = []
    interface_skill = root.parent / "interface" / "SKILL.md"
    if interface_skill.is_file():
        targets.append(interface_skill)
    if expected_version:
        ver_tag = expected_version if str(expected_version).startswith("v") else f"v{expected_version}"
        rel_doc = root / "docs" / f"RELEASE_{ver_tag.upper()}.md"
        if rel_doc.is_file():
            targets.append(rel_doc)
    for path in targets:
        try:
            txt = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for phrase in FORBIDDEN_RELEASE_PROSE:
            if phrase in txt:
                hits.append(f"{path.name}:{phrase}")
    report["checks"]["forbidden_prose"] = {"checked_files": [p.name for p in targets], "hits": hits}
    if hits:
        _issue(report, "forbidden_release_prose", "发布正文残留过时/未发布禁词：" + ", ".join(hits))


def check_pool_nodes_live(report: dict[str, Any], pool_db: Optional[Path]) -> None:
    """Check two runnable independent seats. Host-assisted dispatch uses the task-aware wrapper."""
    if pool_db is None:
        report["checks"]["pool_nodes"] = {"checked": False}
        return
    if not pool_db.is_file():
        _issue(report, "pool_db_missing", f"Agent 池数据库不可读：{pool_db}")
        report["checks"]["pool_nodes"] = {"checked": True, "ok": False}
        return
    enabled_review = []
    problems = []
    conn = sqlite3.connect(pool_db.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("BEGIN")
        rows = conn.execute("SELECT id, data FROM ri_sources").fetchall()
        for sid, raw in rows:
            try:
                source = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if not isinstance(source, dict):
                continue
            node = source.get("node") if isinstance(source.get("node"), dict) else source
            kind = str(source.get("kind") or node.get("kind") or "")
            if node.get("removed") or not node.get("enabled"):
                continue
            if node.get("agent_type") == "workbuddy":
                problems.append(f"{node.get('name') or sid}: 已退役 workbuddy 引擎")
                continue
            if kind in ("review", "both", "dsh", "peer") and node.get("interface") != "tmux":
                entry = str(node.get("entry") or "").strip()
                if not entry:
                    problems.append(f"{node.get('name') or sid}: 缺少调用入口")
                    continue
                test_info = node.get("test") if isinstance(node.get("test"), dict) else {}
                enabled_review.append({
                    "id": sid,
                    "name": node.get("name"),
                    "model": node.get("model"),
                    "test_status": test_info.get("status"),
                })
        from xiaoba_agentos.review_binding import qualified_nodes, expand_exclusions
        from xiaoba_agentos.pool_dispatch import select_reviewers
        nodes = qualified_nodes(conn)
        ready = [n for n in nodes if n["ready_review"]]
        identities = report["checks"].get("reviewer_conflict", {})
        requested = set(identities.get("reviewers") or ())
        allowed = [n for n in ready if not requested or n["node_id"] in requested]
        excluded = expand_exclusions(nodes, identities.get("authors", []) + identities.get("executors", []), None)
        selection = select_reviewers(allowed, exclude_ids=excluded)
    except (sqlite3.Error, ValueError, KeyError, TypeError) as exc:
        _issue(report, "pool_db_error", f"读取 Agent 池失败：{exc}")
        report["checks"]["pool_nodes"] = {"checked": True, "ok": False}
        return
    finally:
        conn.close()
    report["checks"]["pool_nodes"] = {
        "checked": True,
        "enabled_review_count": len(enabled_review),
        "ready_review_count": len(ready),
        "eligible_reviewers": [n['node_id'] for n in selection['reviewers']],
        "nodes": enabled_review,
        "problems": problems,
    }
    if problems:
        _issue(report, "pool_node_invalid", "Agent 池节点配置异常：" + "；".join(problems))
    if selection["route"] != "run" or (requested and len(requested) != 2):
        _issue(report, "pool_reviewers_insufficient",
               f"启用 {len(enabled_review)} 席、就绪 {len(ready)} 席，未选出两席独立合格节点")


def check_deferred_items(report: dict[str, Any], deferred_ledger: Optional[Path]) -> None:
    """W2-J1: reconcile deferred items so nothing is silently dropped across releases."""
    if deferred_ledger is None:
        report["checks"]["deferred_items"] = {"checked": False}
        return
    try:
        data = json.loads(deferred_ledger.read_text(encoding="utf-8"))
        items = data.get("items") if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise ValueError("items 必须是数组")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        _issue(report, "deferred_ledger_invalid", f"推迟项台账无法读取：{exc}")
        report["checks"]["deferred_items"] = {"checked": True, "ok": False}
        return
    incomplete = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            incomplete.append(f"#{idx}: 非对象")
            continue
        missing = [k for k in ("id", "reason", "target_version", "owner") if not str(item.get(k) or "").strip()]
        if missing:
            incomplete.append(f"{item.get('id') or idx}: 缺 {'/'.join(missing)}")
    report["checks"]["deferred_items"] = {"checked": True, "count": len(items), "incomplete": incomplete}
    if incomplete:
        _issue(report, "deferred_items_incomplete", "推迟项对账缺失必填字段：" + "；".join(incomplete[:5]))


def preflight(
    source_root: Path,
    *,
    expected_version: Optional[str] = None,
    predecessor_sha256: Optional[str] = None,
    project: Optional[Path] = None,
    assistant: Optional[Path] = None,
    reviewers: Iterable[str] = (),
    authors: Iterable[str] = (),
    executors: Iterable[str] = (),
    pool_db: Optional[Path] = None,
    deferred_ledger: Optional[Path] = None,
    require_ui_lineage: bool = False,
) -> dict[str, Any]:
    """Return one report listing every issue. Read-only; never dispatches."""
    root = Path(source_root).resolve()
    report = _new_report()
    check_source_manifest(report, root)
    check_pyproject_version(report, root, expected_version)
    check_deployment(report, root, predecessor_sha256)
    check_ui_manifest(report, root, project=project, assistant=assistant)
    check_ui_lineage(report, root, project, predecessor_sha256, required=require_ui_lineage)
    check_projection_registry_agreement(report, root)
    check_reviewer_conflict(report, reviewers=reviewers, authors=authors, executors=executors)
    check_syntax_and_bytecode(report, root)
    check_forbidden_release_prose(report, root, expected_version)
    check_pool_nodes_live(report, pool_db)
    check_deferred_items(report, deferred_ledger)
    report["report_sha256"] = hashlib.sha256(
        json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agentos-root", type=Path, default=_ROOT)
    parser.add_argument("--expected-version")
    parser.add_argument("--predecessor-sha256")
    parser.add_argument("--require-ui-lineage", action="store_true",
                        help="切换前须核实活动界面前驱，不能只做离线局部检查")
    parser.add_argument("--project", type=Path)
    parser.add_argument("--assistant", type=Path)
    parser.add_argument("--reviewer", action="append", default=[])
    parser.add_argument("--author", action="append", default=[])
    parser.add_argument("--executor", action="append", default=[])
    parser.add_argument("--pool-db", type=Path, default=None)
    parser.add_argument("--deferred-ledger", type=Path, default=None)
    args = parser.parse_args(argv)
    report = preflight(
        args.agentos_root,
        expected_version=args.expected_version,
        predecessor_sha256=args.predecessor_sha256,
        project=args.project,
        assistant=args.assistant,
        reviewers=args.reviewer,
        authors=args.author,
        executors=args.executor,
        pool_db=args.pool_db,
        deferred_ledger=args.deferred_ledger,
        require_ui_lineage=args.require_ui_lineage,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
