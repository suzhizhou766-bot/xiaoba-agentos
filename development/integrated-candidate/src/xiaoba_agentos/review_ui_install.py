"""Install the source-bound portal adapter, with exact preimages and no backups.

This is a separate user-terminal action after the native release switch. The
external files are not part of the AgentOS runtime source mirror.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

ASSETS = Path(__file__).with_name("review_ui_assets")
TARGETS = {
    "agentos_config.py": ("assistant", "工具/小八监看/monitor_core/agentos_config.py"),
    "monitor_atlas.py": ("assistant", "工具/小八监看/monitor_core/modules/atlas.py"),
    "monitor_config.py": ("assistant", "工具/小八监看/monitor_core/config.py"),
    "monitor_overview.py": ("assistant", "工具/小八监看/monitor_core/modules/overview.py"),
    "monitor_review.py": ("assistant", "工具/小八监看/monitor_core/modules/review.py"),
    "monitor_review_backend.py": ("assistant", "工具/小八监看/monitor_core/review_backend.py"),
    "monitor_system.py": ("assistant", "工具/小八监看/monitor_core/modules/system.py"),
    "monitor_taskcards.py": ("assistant", "工具/小八监看/monitor_core/taskcards.py"),
    "monitor_taskcards_routes.py": ("assistant", "工具/小八监看/monitor_core/modules/taskcards.py"),
    "monitor_web.py": ("assistant", "工具/小八监看/monitor_core/web.py"),
    # 三期 3A(2) + 9878(1) 合并口径: three previously unmanaged monitor modules join the
    # managed install set (17 -> 20).  monitor_sfx.py is the 9878 sfx gateway module; it is
    # the *only* addition beyond the frozen 3A set, so the accepted shapes stay 17 -> 20,
    # 17 -> 17 (history) and 20 -> 20 (steady state).
    "monitor_backends.py": ("assistant", "工具/小八监看/monitor_core/modules/backends.py"),
    "monitor_portal.py": ("assistant", "工具/小八监看/monitor_core/modules/portal.py"),
    "monitor_sfx.py": ("assistant", "工具/小八监看/monitor_core/modules/sfx.py"),
    "workflow_query.py": ("project", "integrations/review-center/workflow_query.py"),
    "review_action.py": ("project", "integrations/review-center/review_action.py"),
    "server.py": ("project", "integrations/review-center/server.py"),
    "xiaoba-monitor.html": ("assistant", "工具/小八监看/xiaoba-monitor.html"),
    "xiaoba_monitor.py": ("assistant", "工具/小八监看/xiaoba_monitor.py"),
    "monitor-keypool.js": ("assistant", "工具/小八监看/monitor-keypool.js"),
    "monitor-review-center.js": ("assistant", "工具/小八监看/monitor-review-center.js"),
}
# W3-M1 / W4-P4: Monitor-owned assets live ONCE in top-level monitor/ (and are projected into
# review_ui_assets/ automatically during release packaging).
MONITOR_ASSET_SOURCES = {
    "agentos_config.py": "monitor_core/agentos_config.py",
    "monitor_atlas.py": "monitor_core/modules/atlas.py",
    "monitor_config.py": "monitor_core/config.py",
    "monitor_overview.py": "monitor_core/modules/overview.py",
    "monitor_review.py": "monitor_core/modules/review.py",
    "monitor_review_backend.py": "monitor_core/review_backend.py",
    "monitor_system.py": "monitor_core/modules/system.py",
    "monitor_taskcards.py": "monitor_core/taskcards.py",
    "monitor_taskcards_routes.py": "monitor_core/modules/taskcards.py",
    "monitor_web.py": "monitor_core/web.py",
    # 合并口径: the same three modules are projected from canonical monitor/ like the other 14.
    "monitor_backends.py": "monitor_core/modules/backends.py",
    "monitor_portal.py": "monitor_core/modules/portal.py",
    "monitor_sfx.py": "monitor_core/modules/sfx.py",
    "xiaoba-monitor.html": "xiaoba-monitor.html",
    "xiaoba_monitor.py": "xiaoba_monitor.py",
    "monitor-keypool.js": "monitor-keypool.js",
    "monitor-review-center.js": "monitor-review-center.js",
}

# ---------------------------------------------------------------------------
# 三期 3A(2) + 9878(1) 合并口径: the exact, frozen 17 -> 20 managed-set transition.
#
# ``LEGACY_MANAGED_TARGETS`` is the byte-for-byte snapshot of the managed install
# set as published by the predecessor (v1.6.30) release: 17 assets with their
# exact (base, relative) bindings.  The cross-version check compares the live
# predecessor manifest against *this literal*, so a predecessor that merely has
# 17 rows — or 17 rows whose paths were redirected — is still rejected.
#
# ``TRANSITION_ADDED_TARGETS`` is the only set of additions ever accepted, and it
# records how each addition must be bound to the predecessor release package.
# Anything else (an unknown new asset, a deleted asset, a re-bound path, a skipped
# predecessor value, or the same three assets under a different policy) fails
# closed.  A half merge is refused on both sides: the 17 -> 18 shape of the
# sfx-only variant and the 17 -> 19 shape of the portal/backends-only variant are
# neither one the merged managed set, and 18 -> 20 / 19 -> 20 (an increment over a
# half-merged predecessor) are not accepted shapes either.
# ---------------------------------------------------------------------------
LEGACY_MANAGED_TARGETS = {
    "agentos_config.py": ("assistant", "工具/小八监看/monitor_core/agentos_config.py"),
    "monitor_atlas.py": ("assistant", "工具/小八监看/monitor_core/modules/atlas.py"),
    "monitor_config.py": ("assistant", "工具/小八监看/monitor_core/config.py"),
    "monitor_overview.py": ("assistant", "工具/小八监看/monitor_core/modules/overview.py"),
    "monitor_review.py": ("assistant", "工具/小八监看/monitor_core/modules/review.py"),
    "monitor_review_backend.py": ("assistant", "工具/小八监看/monitor_core/review_backend.py"),
    "monitor_system.py": ("assistant", "工具/小八监看/monitor_core/modules/system.py"),
    "monitor_taskcards.py": ("assistant", "工具/小八监看/monitor_core/taskcards.py"),
    "monitor_taskcards_routes.py": ("assistant", "工具/小八监看/monitor_core/modules/taskcards.py"),
    "monitor_web.py": ("assistant", "工具/小八监看/monitor_core/web.py"),
    "workflow_query.py": ("project", "integrations/review-center/workflow_query.py"),
    "review_action.py": ("project", "integrations/review-center/review_action.py"),
    "server.py": ("project", "integrations/review-center/server.py"),
    "xiaoba-monitor.html": ("assistant", "工具/小八监看/xiaoba-monitor.html"),
    "xiaoba_monitor.py": ("assistant", "工具/小八监看/xiaoba_monitor.py"),
    "monitor-keypool.js": ("assistant", "工具/小八监看/monitor-keypool.js"),
    "monitor-review-center.js": ("assistant", "工具/小八监看/monitor-review-center.js"),
}

# ``before_policy``:
#   "must_be_null"              -> before_sha256 must be JSON null, and the asset must
#                                  be provably absent from the predecessor package.
#   "bound_predecessor_source"  -> before_sha256 must equal the hash the *predecessor's*
#                                  SOURCE_MANIFEST declares for its packaged source file
#                                  (verified against the real file in that package, never
#                                  recomputed from the candidate).
TRANSITION_ADDED_TARGETS = {
    "monitor_portal.py": {
        "target": ("assistant", "工具/小八监看/monitor_core/modules/portal.py"),
        "before_policy": "must_be_null",
        "predecessor_source_keys": (),
        "predecessor_absent_keys": (
            # predecessor UI asset manifest row + packaged projection
            "src/xiaoba_agentos/review_ui_assets/monitor_portal.py",
            # predecessor monitor source projection == original install location
            "src/xiaoba_monitor_shared/monitor_core/modules/portal.py",
        ),
        "predecessor_absent_files": (
            "src/xiaoba_agentos/review_ui_assets/monitor_portal.py",
            "src/xiaoba_monitor_shared/monitor_core/modules/portal.py",
        ),
        "candidate_projection": "src/xiaoba_agentos/review_ui_assets/monitor_portal.py",
    },
    "monitor_backends.py": {
        "target": ("assistant", "工具/小八监看/monitor_core/modules/backends.py"),
        "before_policy": "bound_predecessor_source",
        "predecessor_source_keys": (
            "src/xiaoba_monitor_shared/monitor_core/modules/backends.py",
        ),
        "predecessor_absent_keys": (
            # the predecessor never shipped it as a review-UI asset
            "src/xiaoba_agentos/review_ui_assets/monitor_backends.py",
        ),
        "predecessor_absent_files": (
            "src/xiaoba_agentos/review_ui_assets/monitor_backends.py",
        ),
        "candidate_projection": "src/xiaoba_agentos/review_ui_assets/monitor_backends.py",
    },
    "monitor_sfx.py": {
        "target": ("assistant", "工具/小八监看/monitor_core/modules/sfx.py"),
        "before_policy": "must_be_null",
        "predecessor_source_keys": (),
        "predecessor_absent_keys": (
            # predecessor UI asset manifest row + packaged projection
            "src/xiaoba_agentos/review_ui_assets/monitor_sfx.py",
            # predecessor monitor source projection == original install location
            "src/xiaoba_monitor_shared/monitor_core/modules/sfx.py",
        ),
        "predecessor_absent_files": (
            "src/xiaoba_agentos/review_ui_assets/monitor_sfx.py",
            "src/xiaoba_monitor_shared/monitor_core/modules/sfx.py",
        ),
        "candidate_projection": "src/xiaoba_agentos/review_ui_assets/monitor_sfx.py",
    },
}

MANAGED_TRANSITION = (len(LEGACY_MANAGED_TARGETS), len(TARGETS))  # (17, 20)

REQUIRED_ENTRY_FIELDS = ("asset", "base", "relative", "before_sha256", "after_sha256")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def is_sha256(value):
    return isinstance(value, str) and bool(_HEX64_RE.match(value))


def validate_transition_manifest(entries, *, targets=None):
    """Validate one ``review_ui_assets/manifest.json`` file-listing.

    Structural only (no filesystem access): required fields, uniqueness, exact
    managed-set coverage, exact target bindings and hash shapes.  Raises
    ``ValueError`` whose message starts with a stable reason token.

    This check is deliberately *mode-agnostic*.  The same managed set has to
    validate both for the 17 -> 20 transition and for every later 20 -> 20
    release, so no ``before_sha256`` value may be hard-wired here: the per-asset
    policy that only holds while the predecessor is the frozen 17-asset snapshot
    lives in ``check_transition_before_policy``.  A ``before_sha256`` of ``None``
    is therefore legal (the target may not exist in the predecessor), while an
    empty string, a truncated digest or any third value is still rejected.

    Cross-version digest chaining is *not* checked here -- that is
    ``release_preflight.verify_ui_lineage_edges``.
    """
    targets = TARGETS if targets is None else targets
    if not isinstance(entries, list) or not entries:
        raise ValueError("manifest files must be a non-empty list")
    seen = set()
    for position, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"entry not an object at index {position}")
        missing = [key for key in REQUIRED_ENTRY_FIELDS if key not in entry]
        if missing:
            raise ValueError(f"entry missing required fields {'/'.join(missing)} at index {position}")
        name = entry["asset"]
        if not isinstance(name, str) or not name:
            raise ValueError(f"asset name must be a non-empty string at index {position}")
        if name not in targets:
            raise ValueError(f"unsupported target asset {name!r}")
        if name in seen:
            raise ValueError(f"duplicate asset row {name!r}")
        seen.add(name)
        if (entry["base"], entry["relative"]) != targets[name]:
            raise ValueError(f"target binding mismatch for {name}: "
                             f"{(entry['base'], entry['relative'])!r} != {targets[name]!r}")
        if not is_sha256(entry["after_sha256"]):
            raise ValueError(f"malformed after_sha256 for {name}")
        before = entry["before_sha256"]
        if before is not None and not is_sha256(before):
            raise ValueError(f"malformed before_sha256 for {name}")
    if seen != set(targets):
        hint = ""
        if seen == set(LEGACY_MANAGED_TARGETS):
            hint = (f" (this manifest still declares the predecessor "
                    f"{len(LEGACY_MANAGED_TARGETS)}-asset managed set; the 3A transition is "
                    f"{MANAGED_TRANSITION[0]} -> {MANAGED_TRANSITION[1]})")
        raise ValueError("asset set does not match the managed targets: manifest has "
                         f"{len(entries)} rows for {len(seen)} assets but {len(targets)} are required"
                         + hint + "; missing="
                         + ",".join(sorted(set(targets) - seen))
                         + " extra=" + ",".join(sorted(seen - set(targets))))
    return True


def check_transition_before_policy(entries):
    """Enforce the merged (17 -> 20) per-addition ``before_sha256`` policy.

    Only the caller that has *proved* the predecessor is the frozen 17-asset
    snapshot may call this -- ``release_preflight.verify_ui_lineage_edges`` does
    so after matching the predecessor manifest against
    ``LEGACY_MANAGED_TARGETS``.  ``prepare()`` must not call it: the installer
    cannot know the predecessor's shape, and a normal 20 -> 20 release
    legitimately declares a real ``before_sha256`` for all three additions (the
    predecessor's own ``after_sha256``), which is exactly what this policy would
    forbid if it were welded into the structural check.

    ``TRANSITION_ADDED_TARGETS[*]["before_policy"]`` stays the data contract:
    "must_be_null" for an asset the predecessor never shipped, and
    "bound_predecessor_source" for an asset the predecessor already shipped as
    plain monitor source.  An addition that has no row at all in the listing is
    skipped (coverage is the structural check's job, not this one's), so callers
    must run ``validate_transition_manifest`` first.
    """
    if not isinstance(entries, list):
        raise ValueError("manifest files must be a non-empty list")
    for name, spec in TRANSITION_ADDED_TARGETS.items():
        row = next((entry for entry in entries
                    if isinstance(entry, dict) and entry.get("asset") == name), None)
        if row is None:
            continue
        policy = spec["before_policy"]
        before = row.get("before_sha256")
        if policy == "must_be_null" and before is not None:
            raise ValueError(f"{name} is a new install target in the 17 -> 20 transition and "
                             "must declare before_sha256 null")
        if policy == "bound_predecessor_source" and not is_sha256(before):
            raise ValueError(f"{name} must declare the predecessor SOURCE_MANIFEST digest as "
                             "a real before_sha256")
    return True


def resolve_asset_path(assets, asset_name):
    """Resolve an asset file, preferring local materialized copy then canonical monitor/ source."""
    assets_dir = Path(assets)
    direct = assets_dir / asset_name
    if direct.is_symlink():
        raise ValueError("symlink in UI asset source: " + str(direct))
    if direct.is_file():
        return direct
    mon_rel = MONITOR_ASSET_SOURCES.get(asset_name)
    if mon_rel is not None:
        # 1) Packaged sibling projection (release package: src/xiaoba_monitor_shared/...)
        src_dir = assets_dir.resolve().parents[1] if len(assets_dir.resolve().parents) >= 2 else None
        if src_dir is not None:
            projected = src_dir / "xiaoba_monitor_shared" / mon_rel
            if projected.is_symlink():
                raise ValueError("symlink in projected monitor asset: " + str(projected))
            if projected.is_file():
                return projected
        # 2) Authoritative dev monorepo source (repo/monitor/...)
        from .repo_paths import resolve_monitor_root, resolve_repo_root_from_src
        repo_root = resolve_repo_root_from_src(assets_dir.resolve().parent)
        if repo_root is not None:
            canonical = resolve_monitor_root(repo_root) / mon_rel
            if canonical.is_symlink():
                raise ValueError("symlink in canonical monitor asset: " + str(canonical))
            if canonical.is_file():
                return canonical
    return direct


def sha(data):
    return hashlib.sha256(data).hexdigest()


def current(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("UI target must be a regular file: " + str(path))
    return path.read_bytes() if path.exists() else None


def prepare(project, assistant, assets=ASSETS):
    manifest = json.loads((assets / "manifest.json").read_text())
    if not isinstance(manifest, dict):
        raise ValueError("invalid UI asset manifest: not a JSON object")
    if manifest.get("version") != 1:
        raise ValueError("invalid UI asset manifest: unsupported version")
    entries = manifest.get("files")
    # Structural, mode-agnostic check only: whether a *particular* before_sha256 is
    # legal depends on the predecessor release shape, which prepare() cannot see.
    validate_transition_manifest(entries)
    roots = {"project": Path(project).resolve(), "assistant": Path(assistant).resolve()}
    plan = []
    for entry in entries:
        if (entry["base"], entry["relative"]) != TARGETS[entry["asset"]]:
            raise ValueError("UI manifest contains an unsupported target")
        root = roots[entry["base"]]
        target = root / entry["relative"]
        for parent in [target] + list(target.parents):
            if parent == root:
                break
            if parent.is_symlink():
                raise ValueError("symlink in UI target path")
        new = resolve_asset_path(assets, entry["asset"]).read_bytes()
        if sha(new) != entry["after_sha256"]:
            raise ValueError("UI asset hash mismatch")
        old = current(target)
        old_sha = sha(old) if old is not None else None
        if old_sha not in (entry["before_sha256"], entry["after_sha256"]):
            raise ValueError("UI target changed since preparation; rebase required: " + str(target))
        if not target.parent.is_dir():
            raise ValueError("UI target parent is missing")
        plan.append({"path": target, "old": old, "new": new,
                     "changed": old_sha != entry["after_sha256"],
                     "mode": target.stat().st_mode & 0o777 if old is not None else 0o600})
    return plan


def atomic(path, data, mode):
    fd, name = tempfile.mkstemp(prefix=".review-ui-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            os.fchmod(handle.fileno(), mode)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def run(config, *, apply=False, assets=ASSETS):
    project = config.project_dir
    assistant = Path(config.memory["obsidian_vault"]).resolve().parent
    plan = prepare(project, assistant, assets)
    if apply:
        # Old bytes live only in memory. Nothing is copied to a backup path.
        with (config.runtime_dir / "review-ui-install.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            plan = prepare(project, assistant, assets)
            changed = []
            try:
                for entry in plan:
                    if not entry["changed"]:
                        continue
                    if current(entry["path"]) != entry["old"]:
                        raise ValueError("UI target changed during installation")
                    changed.append(entry)
                    atomic(entry["path"], entry["new"], entry["mode"])
                if any(current(e["path"]) != e["new"] for e in plan):
                    raise RuntimeError("UI installation readback failed")
            except Exception as exc:
                errors = []
                for entry in reversed(changed):
                    if current(entry["path"]) == entry["old"]:
                        continue
                    if current(entry["path"]) != entry["new"]:
                        errors.append(str(entry["path"]))
                        continue
                    if entry["old"] is None:
                        entry["path"].unlink()
                    else:
                        atomic(entry["path"], entry["old"], entry["mode"])
                if errors:
                    raise RuntimeError("UI installation interrupted; concurrent changes retained: " + ", ".join(errors)) from exc
                raise
    return {"ok": True, "applied": apply,
            "up_to_date": all(not e["changed"] for e in plan) or apply,
            "restart_monitor_required": apply and any(e["changed"] for e in plan),
            "files": [{"path": str(e["path"]), "changed": e["changed"], "after_sha256": sha(e["new"])} for e in plan]}
