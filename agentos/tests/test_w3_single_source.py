"""Wave 3 (W3-M1~M5 & W3-N1) single-source-of-truth structural regression guards.

JOINED20 变体（受管集 17 -> 20）适配版：口径取 ``result/tests/test_w3_single_source.py``
与 ``sfx_first/tests/test_w3_single_source.py`` 的**并集**——蓝本 4 条用例一条不少，sfx_first
里加强过的计数/投影覆盖面/软链断言全部保留，只把形状换成 JOINED20 的真实值：

- 受管集 **20** = 冻结的 17 项 ``LEGACY_MANAGED_TARGETS``（逐项绑定不可变）+ 三项新增
  ``monitor_backends.py`` / ``monitor_portal.py`` / ``monitor_sfx.py``；
- ``MONITOR_ASSET_SOURCES`` **17** 项；``create_manifest._MONITOR_UI_PROJECTIONS`` **17** 条；
- **asset 名与安装目标文件名是两套名字**：清单行、投影目标基名用 asset 名
  （``monitor_sfx.py``），装到用户目录的文件名来自 ``TARGETS`` 的 relative
  （``工具/小八监看/monitor_core/modules/sfx.py``，基名 ``sfx.py``）；两者不可互换。
  ``monitor_taskcards.py`` 与 ``monitor_taskcards_routes.py`` 的安装基名同为 ``taskcards.py``，
  只有 asset 名能把它们分开；
- 软链负例必须命中 ``resolve_asset_path`` 的**三条不同分支**（materialized 资产 / 打包投影 /
  canonical monitor 源），用分支专属 token + 路径特征互斥断言，防止“命中了别的软链分支”也算过；
- 投影负例（漏一条、把投影目标写成安装文件名、打包脚本是软链、登记表为空）必须命中
  ``ui_projection_registry_mismatch`` 及各自的具体原因串。

**红/跳的唯一来源（与 result 19 项、sfx_first 18 项变体同形，不许删用例、不许新增 skip）**：
本隔离候选不带真实 ``monitor/`` 源与 ``review_ui_assets/`` 实体资产，所以
``test_all_targets_resolve_and_exist`` 只能在“解析到真实资产文件”那一步红；三条 dev-worktree
守卫用例按蓝本原条件 ``IS_DEV_WORKTREE`` 为假而 skip。两者都不是实现走偏。

**§4.3 修订（``verify_delta/d43``，只增不减）**：``test_zero_legacy_package_paths_in_active_code_and_removed_snapshots``
扫的是 ``REPO_ROOT/{development,monitor,scripts}``，而旧写法把保留式产物放在
``CANDIDATE/_artifacts/t2/``；dev-worktree 形状里 ``CANDIDATE == REPO_ROOT/development/integrated-candidate``，
产物正好落在被扫描树**内部**，第 4 条用例留下的悬空软链会让守卫 ``read_text()`` 直接
``FileNotFoundError``——所以“整树里会自然转绿”对这条守卫原本并不成立。现在产物根按形状外移：

- 隔离树形状（``CANDIDATE`` 不在扫描树内）：``CANDIDATE/_artifacts/t2``，本就在扫描树外，
  既有产物原位保留（不删、不移、不清理）；
- dev-worktree 形状（``CANDIDATE`` 在扫描树内）：``REPO_ROOT/_w3_artifacts/t2``，仓库根直属、
  扫描树之外。

守卫另加两条**新增**断言：本次运行的保留式产物根不在被扫描树内；被扫描树内不得出现
``_artifacts/``。修好后这条守卫在 dev-worktree 形状可绿；``test_release_pipeline_…`` 那条
仍取决于真实 ``scripts/release_pipeline/`` 与 ``START_HERE.md``，本补丁不改变其判定。

边界：只用标准库；不联网、不 git；合成树一律落在上面按形状选定的
``<ARTIFACT_BASE>/<RUN_NAME>/`` 并**保留**（不用 ``TemporaryDirectory``、不清理、
不删任何文件/目录），每次运行一个唯一目录。

Run standalone (stdlib only, no network)::

    python3 -I -B joined20/tests/test_w3_single_source.py
"""
from __future__ import annotations

import ast
import itertools
import json
import os
import sys
import time
import unittest
from pathlib import Path

CANDIDATE = Path(__file__).resolve().parents[1]
REPO_ROOT = CANDIDATE.parents[1]
sys.path.insert(0, str(CANDIDATE / "src"))
sys.path.insert(0, str(CANDIDATE / "scripts"))

import create_manifest as cm  # noqa: E402
from xiaoba_agentos.repo_paths import (  # noqa: E402
    MONITOR_REL_PATH,
    resolve_monitor_root,
    resolve_repo_root_from_src,
)
from xiaoba_agentos.review_ui_install import (  # noqa: E402
    ASSETS,
    LEGACY_MANAGED_TARGETS,
    MANAGED_TRANSITION,
    MONITOR_ASSET_SOURCES,
    TARGETS,
    TRANSITION_ADDED_TARGETS,
    resolve_asset_path,
)

LEGACY_PREFIX = "architecture-package-" + "20261027"
IS_DEV_WORKTREE = (REPO_ROOT / ".git").exists() and (REPO_ROOT / "development" / "integrated-candidate").is_dir()

# JOINED20 的真实形状：20 目标 / 17 monitor 源 / 17 条打包投影。
MANAGED_SET_SIZE = 20
LEGACY_SET_SIZE = 17
MONITOR_SOURCE_COUNT = 17
PROJECTION_COUNT = 17
ADDED_ASSETS = {"monitor_backends.py", "monitor_portal.py", "monitor_sfx.py"}
PROJECTED_ASSET_DIR = "src/xiaoba_agentos/review_ui_assets"

# sfx 的两套名字，任何 sfx 断言都必须同时钉住两边。
SFX_ASSET = "monitor_sfx.py"
SFX_TARGET = ("assistant", "工具/小八监看/monitor_core/modules/sfx.py")
SFX_MONITOR_SOURCE = "monitor_core/modules/sfx.py"

# asset 名与安装基名相同的 5 个（直通名），其余 12 个必须不同。
PASS_THROUGH_ASSET_NAMES = {
    "agentos_config.py",
    "xiaoba-monitor.html",
    "xiaoba_monitor.py",
    "monitor-keypool.js",
    "monitor-review-center.js",
}
RENAMED_ASSET_NAMES = {
    "monitor_atlas.py",
    "monitor_config.py",
    "monitor_overview.py",
    "monitor_review.py",
    "monitor_review_backend.py",
    "monitor_system.py",
    "monitor_taskcards.py",
    "monitor_taskcards_routes.py",
    "monitor_web.py",
    "monitor_backends.py",
    "monitor_portal.py",
    "monitor_sfx.py",
}

# ---- §4.3：保留式产物根必须落在被扫描树之外（两种形状各自的树外位置）-----------
# 零 legacy 守卫 walk REPO_ROOT/{development,monitor,scripts}；任何落在这些子树里的
# 保留式产物都会被扫进来，第 4 条用例故意留下的悬空软链更会让 read_text() 直接
# FileNotFoundError。所以产物根按形状选位置：
#   隔离树形状    CANDIDATE 不在扫描树内 → CANDIDATE/_artifacts/t2（原位，既有产物不删不移）
#   dev-worktree  CANDIDATE 在扫描树内   → REPO_ROOT/_w3_artifacts/t2（仓库根直属，扫描树之外）
ARTIFACT_DIR_NAME = "_artifacts"            # 扫描树内不得出现的目录名（新增断言）
SCANNED_SUBTREES = ("development", "monitor", "scripts")
OUTSIDE_SCAN_ARTIFACT_DIR = "_w3_artifacts"
RUN_STAMP = "t2"


def scanned_roots() -> tuple[Path, ...]:
    """本守卫会 walk 的子树 == 保留式产物**不得**落入的范围。"""
    return tuple(REPO_ROOT / sub for sub in SCANNED_SUBTREES)


def is_within(child: Path, parent: Path) -> bool:
    """child 是否等于或位于 parent 之内（纯路径比较；不要求存在，不读内容）。"""
    c, p = Path(child).resolve(), Path(parent).resolve()
    return c.parts[:len(p.parts)] == p.parts


def is_inside_scanned_tree(path: Path) -> bool:
    return any(is_within(path, root) for root in scanned_roots())


# CANDIDATE 自身在扫描树内 → dev-worktree 形状，产物根外移；否则隔离树形状，原位保留。
ARTIFACT_SHAPE = "dev-worktree" if is_inside_scanned_tree(CANDIDATE) else "isolated"
ARTIFACT_BASE = (
    REPO_ROOT / OUTSIDE_SCAN_ARTIFACT_DIR / RUN_STAMP
    if ARTIFACT_SHAPE == "dev-worktree"
    else CANDIDATE / ARTIFACT_DIR_NAME / RUN_STAMP
)
RUN_NAME = f"w3-{time.strftime('%Y%m%dT%H%M%S')}-{os.getpid()}"
RUN_ROOT = ARTIFACT_BASE / RUN_NAME
_ARTIFACT_SEQ = itertools.count()


def artifact_dir(label: str) -> Path:
    """Create (never delete) one retained synthetic-tree directory for this run.

    §4.3 前置断言（新增；两种形状每次建目录都实际执行）：新建的保留式产物目录本身
    就必须在被扫描树之外，否则本套件自己的产物会拖崩零 legacy 守卫。违反即红，
    不做 except 兜底、不把产物挪走。
    """
    run_dir = RUN_ROOT
    run_dir.mkdir(parents=True, exist_ok=True)
    while True:
        suffix = next(_ARTIFACT_SEQ)
        path = run_dir / (label if not suffix else f"{label}-{suffix}")
        try:
            path.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            continue
        if is_inside_scanned_tree(path):
            raise AssertionError(
                f"retained artifact dir is inside the scanned tree: {path} "
                f"(shape={ARTIFACT_SHAPE}, scanned={[str(r) for r in scanned_roots()]})")
        return path


def projection_pairs() -> tuple[tuple[str, str], ...]:
    """(monitor-relative source, packaged destination) —— 目标基名按 asset 名登记。"""
    return tuple(cm._MONITOR_UI_PROJECTIONS)


class Wave3SingleSourceTests(unittest.TestCase):
    def test_all_targets_resolve_and_exist(self):
        # ---- 注册表：20 / 17 / 20（sfx_first 的加强口径，换成 JOINED20 的真实值） ----
        self.assertEqual(MANAGED_SET_SIZE, len(TARGETS))
        self.assertEqual(LEGACY_SET_SIZE, len(LEGACY_MANAGED_TARGETS))
        self.assertEqual((LEGACY_SET_SIZE, MANAGED_SET_SIZE), MANAGED_TRANSITION)
        self.assertEqual(ADDED_ASSETS, set(TARGETS) - set(LEGACY_MANAGED_TARGETS))
        self.assertEqual(ADDED_ASSETS, set(TRANSITION_ADDED_TARGETS))
        for asset, binding in LEGACY_MANAGED_TARGETS.items():
            self.assertEqual(binding, TARGETS[asset], f"legacy binding moved: {asset}")

        # ---- sfx：asset 名与安装目标文件名必须同时出现、且明确不同 ----
        self.assertEqual("monitor_sfx.py", SFX_ASSET)
        self.assertEqual(SFX_TARGET, TARGETS[SFX_ASSET])
        self.assertEqual(SFX_TARGET, TRANSITION_ADDED_TARGETS[SFX_ASSET]["target"])
        self.assertEqual("sfx.py", Path(SFX_TARGET[1]).name)
        self.assertNotEqual(SFX_ASSET, Path(SFX_TARGET[1]).name)
        self.assertTrue(SFX_TARGET[1].endswith("monitor_core/modules/sfx.py"))
        self.assertFalse(SFX_TARGET[1].endswith(SFX_ASSET))
        self.assertEqual(SFX_MONITOR_SOURCE, MONITOR_ASSET_SOURCES[SFX_ASSET])
        self.assertEqual(f"{PROJECTED_ASSET_DIR}/{SFX_ASSET}",
                         TRANSITION_ADDED_TARGETS[SFX_ASSET]["candidate_projection"])
        self.assertIn(f"src/xiaoba_agentos/review_ui_assets/{SFX_ASSET}",
                      TRANSITION_ADDED_TARGETS[SFX_ASSET]["predecessor_absent_keys"])
        self.assertIn("src/xiaoba_monitor_shared/monitor_core/modules/sfx.py",
                      TRANSITION_ADDED_TARGETS[SFX_ASSET]["predecessor_absent_keys"])

        # ---- 17 个 monitor 源 + 17 条打包投影，投影目标按 asset 名登记 ----
        self.assertEqual(MONITOR_SOURCE_COUNT, len(MONITOR_ASSET_SOURCES))
        self.assertEqual(PROJECTION_COUNT, len(projection_pairs()))
        projections = dict(projection_pairs())
        self.assertEqual(MONITOR_SOURCE_COUNT, len(projections))
        self.assertIn((SFX_MONITOR_SOURCE, f"{PROJECTED_ASSET_DIR}/{SFX_ASSET}"), projection_pairs())
        for asset, mon_rel in MONITOR_ASSET_SOURCES.items():
            self.assertEqual(f"{PROJECTED_ASSET_DIR}/{asset}", projections[mon_rel],
                             f"projection destination must be keyed by the asset name: {asset}")
        self.assertEqual(CANDIDATE / "src" / "xiaoba_agentos" / "review_ui_assets", ASSETS)

        # 隔离候选里没有真实 monitor/ 源与 review_ui_assets/ 实体：这条按蓝本同样的失败语义保留
        # （不 skip、不删、不放宽），失败信息写清“只因缺真实资产”，与 18/19 变体同形。
        unresolved = []
        for asset in TARGETS:
            path = resolve_asset_path(ASSETS, asset)
            if not path.is_file():
                unresolved.append(f"{asset} -> {path}")
        self.assertEqual(
            [], unresolved,
            "missing resolved asset（隔离候选不带真实 monitor/ 源与 review_ui_assets/ 实体副本，"
            "整树里会自然转绿；19 项 result 版与 18 项 sfx_first 版同形，不删用例、不新增 skip）")

    def test_dev_worktree_eliminates_duplicate_monitor_assets_and_projects_them(self):
        if not IS_DEV_WORKTREE:
            self.skipTest("dev-worktree-only guard")

        monitor_root = resolve_monitor_root(REPO_ROOT)
        self.assertEqual((REPO_ROOT / MONITOR_REL_PATH).resolve(), monitor_root.resolve())
        self.assertTrue((monitor_root / "xiaoba-monitor.html").is_file())

        self.assertEqual(MONITOR_SOURCE_COUNT, len(MONITOR_ASSET_SOURCES))
        self.assertEqual(PROJECTION_COUNT, len(projection_pairs()))

        # W3-M1: the 17 monitor-owned files must NOT be duplicated inside review_ui_assets/ in git
        for asset, mon_rel in MONITOR_ASSET_SOURCES.items():
            self.assertFalse(
                (ASSETS / asset).exists(),
                f"duplicate monitor asset must not exist in dev review_ui_assets/: {asset}",
            )
            self.assertEqual(
                (monitor_root / mon_rel).resolve(),
                resolve_asset_path(ASSETS, asset).resolve(),
            )

        # Projection table covers MONITOR_ASSET_SOURCES exactly, same source path per asset.
        projected = {dst.rsplit("/", 1)[-1]: src for src, dst in projection_pairs()}
        self.assertEqual(set(MONITOR_ASSET_SOURCES), set(projected))
        for asset, mon_rel in MONITOR_ASSET_SOURCES.items():
            self.assertEqual(mon_rel, projected[asset], f"projection source moved: {asset}")
        for added in ADDED_ASSETS:
            self.assertIn(
                f"{PROJECTED_ASSET_DIR}/{added}",
                {dst for _, dst in projection_pairs()},
            )

        # Manifest projection still exposes all 17 under src/xiaoba_agentos/review_ui_assets/
        entries = cm.collect_entries(CANDIDATE)
        for asset in MONITOR_ASSET_SOURCES:
            key = f"{PROJECTED_ASSET_DIR}/{asset}"
            self.assertIn(key, entries, f"projected manifest entry missing: {key}")

    def test_zero_legacy_package_paths_in_active_code_and_removed_snapshots(self):
        if not IS_DEV_WORKTREE:
            self.skipTest("dev-worktree-only guard")
        # W3-N1: obsolete snapshot directories moved out of repo root
        self.assertFalse((REPO_ROOT / LEGACY_PREFIX).exists())
        self.assertFalse((REPO_ROOT / "release").exists())

        roots = scanned_roots()
        # §4.3 新增断言 1（只增不减）：本次运行的保留式产物根必须在被扫描树之外。
        for kept in (ARTIFACT_BASE, RUN_ROOT):
            self.assertFalse(
                is_inside_scanned_tree(kept),
                f"retained artifact root is inside the scanned tree: {kept}"
                f" (shape={ARTIFACT_SHAPE}, scanned={[str(r) for r in roots]})")

        # §4.3 新增断言 2（只增不减）：被扫描树内不得出现 `_artifacts/`。
        # 先只按目录名走一遍（与下面字面量 walk 用同一套排除项、同一个 SCANNED_SUBTREES 范围），
        # 命中即带精确 token 变红；这样历史形状（产物落在 development/ 内）在这里就红，
        # 而不是到 read_text() 才崩在自家悬空软链上——FileNotFoundError 除栈帧外给不出
        # "谁污染了扫描树"的定位。
        excluded = ("__pycache__", ".git", "node_modules")
        stray = []
        for base in roots:
            for root, dirs, _files in os.walk(base):
                stray.extend(
                    (Path(root) / name).relative_to(REPO_ROOT).as_posix() + "/"
                    for name in dirs if name == ARTIFACT_DIR_NAME)
                dirs[:] = [d for d in dirs if d not in excluded]
        self.assertEqual(
            [], sorted(stray),
            f"_artifacts/ must not appear inside the scanned tree: {sorted(stray)}"
            f" (shape={ARTIFACT_SHAPE}, scanned={[str(r) for r in roots]})")

        # W3-M3: zero legacy path literals in active code
        hits = []
        for sub in SCANNED_SUBTREES:
            base = REPO_ROOT / sub
            for root, dirs, files in os.walk(base):
                dirs[:] = [d for d in dirs if d not in excluded]
                for fn in files:
                    if not fn.endswith((".py", ".sh", ".js", ".html", ".json")):
                        continue
                    p = Path(root) / fn
                    rel = p.relative_to(REPO_ROOT).as_posix()
                    if rel.endswith("SOURCE_MANIFEST.json"):
                        continue
                    if LEGACY_PREFIX in p.read_text(encoding="utf-8", errors="ignore"):
                        hits.append(rel)
        self.assertEqual([], hits, f"legacy path still referenced in code: {hits}")

    def test_release_pipeline_scripts_ast_valid_and_start_here_concise(self):
        if not IS_DEV_WORKTREE:
            self.skipTest("dev-worktree-only guard")
        # W3-M4: collected release pipeline scripts parse cleanly
        pipeline_dir = REPO_ROOT / "scripts" / "release_pipeline"
        self.assertTrue((pipeline_dir / "README.md").is_file())
        py_files = []
        for root, dirs, files in os.walk(pipeline_dir):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for fn in files:
                if fn.endswith(".py"):
                    p = Path(root) / fn
                    py_files.append(p)
                    ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        self.assertGreaterEqual(len(py_files), 60)

        # W3-M5: START_HERE.md exists and stays concise
        start_here = REPO_ROOT / "START_HERE.md"
        self.assertTrue(start_here.is_file())
        lines = start_here.read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(lines), 60, f"START_HERE.md too long: {len(lines)} lines")
        text = "\n".join(lines)
        self.assertIn("monitor/", text)
        self.assertIn("scripts/release_pipeline/", text)
        self.assertIn("switch_release.py", text)

    # ------------------------------------------------------------------
    # 追加口径（两份蓝本都没覆盖的部分）：asset 名 vs 安装文件名、软链分支、投影负例。
    # ------------------------------------------------------------------
    def test_asset_names_are_distinct_from_installed_file_names(self):
        monitor_owned = {asset for asset, (placement, _) in TARGETS.items() if placement == "assistant"}
        self.assertEqual(MONITOR_SOURCE_COUNT, len(monitor_owned))
        self.assertEqual(set(MONITOR_ASSET_SOURCES), monitor_owned)
        self.assertEqual({"workflow_query.py", "review_action.py", "server.py"},
                         {asset for asset, (placement, _) in TARGETS.items() if placement == "project"})
        for asset in ("workflow_query.py", "review_action.py", "server.py"):
            self.assertNotIn(asset, MONITOR_ASSET_SOURCES)

        # 只有 asset 名能区分同名安装文件（taskcards.py 两份）。
        installed_basenames = {asset: Path(TARGETS[asset][1]).name for asset in monitor_owned}
        self.assertEqual(2, list(installed_basenames.values()).count("taskcards.py"))
        self.assertEqual({"monitor_taskcards.py", "monitor_taskcards_routes.py"},
                         {asset for asset, name in installed_basenames.items() if name == "taskcards.py"})
        self.assertEqual(16, len(set(installed_basenames.values())))

        same = {asset for asset, name in installed_basenames.items() if name == asset}
        differ = {asset for asset, name in installed_basenames.items() if name != asset}
        self.assertEqual(PASS_THROUGH_ASSET_NAMES, same)
        self.assertEqual(RENAMED_ASSET_NAMES, differ)

        # 每个 monitor 源文件与对应安装文件的基名一致；asset 名是投影登记键，不是源文件名。
        projections = dict(projection_pairs())
        self.assertEqual(MONITOR_SOURCE_COUNT, len({dst for _, dst in projection_pairs()}))
        for asset, mon_rel in MONITOR_ASSET_SOURCES.items():
            self.assertEqual(f"{PROJECTED_ASSET_DIR}/{asset}", projections[mon_rel], asset)
            self.assertTrue(projections[mon_rel].endswith(f"/{asset}"), asset)
            self.assertEqual(PROJECTED_ASSET_DIR, str(Path(projections[mon_rel]).parent),
                             f"projection destination must be keyed by the asset name: {asset}")
            self.assertEqual(Path(mon_rel).name, installed_basenames[asset], asset)

        # 三项新增逐个钉死两套名字。
        for asset in sorted(ADDED_ASSETS):
            self.assertEqual(Path(MONITOR_ASSET_SOURCES[asset]).name, installed_basenames[asset], asset)
            self.assertTrue(projections[MONITOR_ASSET_SOURCES[asset]].endswith(f"/{asset}"))
        self.assertEqual("sfx.py", installed_basenames["monitor_sfx.py"])
        self.assertEqual("portal.py", installed_basenames["monitor_portal.py"])
        self.assertEqual("backends.py", installed_basenames["monitor_backends.py"])
        self.assertEqual("monitor_core/modules/sfx.py", MONITOR_ASSET_SOURCES["monitor_sfx.py"])

    def test_resolve_asset_path_prefers_materialized_then_projection_then_canonical(self):
        base = artifact_dir("w3-resolve-precedence")
        asset, mon_rel = SFX_ASSET, SFX_MONITOR_SOURCE

        # 1) 打包后的实体副本：按 asset 名落盘，安装文件名 sfx.py 放旁边不得被采用。
        materialized = base / "materialized" / "src" / "xiaoba_agentos" / "review_ui_assets"
        materialized.mkdir(parents=True)
        (materialized / asset).write_bytes(b"materialized asset\n")
        (materialized / "sfx.py").write_bytes(b"decoy named like the install file\n")
        resolved = resolve_asset_path(materialized, asset)
        self.assertEqual((materialized / asset).resolve(), resolved.resolve())
        self.assertEqual("monitor_sfx.py", resolved.name)
        self.assertNotEqual((materialized / "sfx.py").resolve(), resolved.resolve())

        # 2) 打包投影：src/xiaoba_monitor_shared/<monitor rel>，源文件名是 sfx.py。
        packaged = base / "packaged" / "src" / "xiaoba_agentos" / "review_ui_assets"
        packaged.mkdir(parents=True)
        self.assertFalse((packaged / asset).exists())
        projected = packaged.parents[1] / "xiaoba_monitor_shared" / mon_rel
        projected.parent.mkdir(parents=True)
        projected.write_bytes(b"projected monitor source\n")
        resolved = resolve_asset_path(packaged, asset)
        self.assertEqual(projected.resolve(), resolved.resolve())
        self.assertEqual("sfx.py", resolved.name)
        self.assertEqual("monitor_sfx.py", asset)
        self.assertNotEqual(asset, resolved.name)

        # 3) dev monorepo 的 canonical monitor/ 源。
        dev = base / "dev"
        canonical_assets = (dev / "development" / "integrated-candidate" / "src"
                            / "xiaoba_agentos" / "review_ui_assets")
        canonical_assets.mkdir(parents=True)
        canonical = dev / "monitor" / mon_rel
        canonical.parent.mkdir(parents=True)
        canonical.write_bytes(b"canonical monitor source\n")
        self.assertEqual(dev.resolve(),
                         resolve_repo_root_from_src(canonical_assets.parent).resolve(),
                         "precondition: this synthetic layout must be recognised as a dev monorepo root")
        resolved = resolve_asset_path(canonical_assets, asset)
        self.assertEqual(canonical.resolve(), resolved.resolve())
        self.assertEqual("sfx.py", resolved.name)

        # 4) 实体副本优先于投影。
        (packaged / asset).write_bytes(b"packaged materialized asset\n")
        self.assertEqual((packaged / asset).resolve(), resolve_asset_path(packaged, asset).resolve())

    def test_resolve_asset_path_symlink_branches_are_distinct(self):
        base = artifact_dir("w3-resolve-symlink")
        asset, mon_rel = SFX_ASSET, SFX_MONITOR_SOURCE
        outside = base / "outside-sfx.py"
        outside.write_bytes(b"outside the tree\n")

        # 1) 实体资产软链 -> "symlink in UI asset source: <assets>/monitor_sfx.py"
        direct_assets = base / "direct" / "assets"
        direct_assets.mkdir(parents=True)
        (direct_assets / asset).symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "^symlink in UI asset source: ") as caught:
            resolve_asset_path(direct_assets, asset)
        message = str(caught.exception)
        self.assertIn("monitor_sfx.py", message)
        self.assertNotIn("modules/sfx.py", message)
        self.assertNotIn("projected", message)
        self.assertNotIn("canonical", message)

        # 2) 打包投影软链 -> "symlink in projected monitor asset: .../modules/sfx.py"
        packaged = base / "packaged" / "src" / "xiaoba_agentos" / "review_ui_assets"
        packaged.mkdir(parents=True)
        projected = packaged.parents[1] / "xiaoba_monitor_shared" / mon_rel
        projected.parent.mkdir(parents=True)
        projected.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "^symlink in projected monitor asset: ") as caught:
            resolve_asset_path(packaged, asset)
        message = str(caught.exception)
        self.assertIn("xiaoba_monitor_shared", message)
        self.assertIn("monitor_core/modules/sfx.py", message)
        self.assertNotIn("monitor_sfx.py", message)
        self.assertNotIn("canonical", message)

        # 3) canonical monitor 源软链 -> "symlink in canonical monitor asset: .../monitor/modules/sfx.py"
        dev = base / "dev"
        canonical_assets = (dev / "development" / "integrated-candidate" / "src"
                            / "xiaoba_agentos" / "review_ui_assets")
        canonical_assets.mkdir(parents=True)
        canonical = dev / "monitor" / mon_rel
        canonical.parent.mkdir(parents=True)
        canonical.symlink_to(outside)
        self.assertEqual(dev.resolve(),
                         resolve_repo_root_from_src(canonical_assets.parent).resolve())
        with self.assertRaisesRegex(ValueError, "^symlink in canonical monitor asset: ") as caught:
            resolve_asset_path(canonical_assets, asset)
        message = str(caught.exception)
        self.assertIn("monitor/monitor_core/modules/sfx.py", message)
        self.assertNotIn("monitor_sfx.py", message)
        self.assertNotIn("projected", message)

    def test_projection_registry_agreement_and_its_negative_cases(self):
        import release_preflight as pf

        report = {"ok": True, "issues": [], "checks": {}}
        pf.check_projection_registry_agreement(report, CANDIDATE)
        entry = report["checks"]["projection_registry"]
        self.assertTrue(entry["ok"], report["issues"])
        self.assertEqual([], report["issues"])
        self.assertEqual(PROJECTION_COUNT, entry["projections"])
        self.assertEqual(MONITOR_SOURCE_COUNT, entry["monitor_sources"])
        self.assertEqual(MANAGED_SET_SIZE, entry["targets"])
        self.assertEqual([LEGACY_SET_SIZE, MANAGED_SET_SIZE], entry["managed_transition"])
        for key in ("missing", "extra", "mismatched", "invalid_paths"):
            self.assertEqual([], entry[key], key)

        pairs = projection_pairs()

        def synthetic(label, *, rows=None, script_text=None, symlink_script=False):
            root = artifact_dir(label)
            scripts = root / "scripts"
            scripts.mkdir()
            script = scripts / "create_manifest.py"
            if symlink_script:
                script.symlink_to(root / "absent-create_manifest.py")
            elif script_text is not None:
                script.write_text(script_text, encoding="utf-8")
            else:
                body = "".join(f"    {row!r},\n" for row in rows)
                script.write_text("_MONITOR_UI_PROJECTIONS = (\n" + body + ")\n", encoding="utf-8")
            return root

        def run_check(root):
            local = {"ok": True, "issues": [], "checks": {}}
            pf.check_projection_registry_agreement(local, root)
            return local, local["checks"]["projection_registry"], {i["code"] for i in local["issues"]}

        # 负例 1：漏掉 sfx 投影（16 条）。
        dropout = synthetic("w3-projection-dropout",
                            rows=[row for row in pairs if not row[1].endswith(f"/{SFX_ASSET}")])
        local, entry, codes = run_check(dropout)
        self.assertFalse(entry["ok"])
        self.assertIn("ui_projection_registry_mismatch", codes)
        self.assertEqual([f"{PROJECTED_ASSET_DIR}/{SFX_ASSET}"], entry["missing"])
        self.assertIn("monitor_sfx.py", json.dumps(entry, ensure_ascii=False))
        self.assertIn("MONITOR_ASSET_SOURCES", json.dumps(local["issues"], ensure_ascii=False))

        # 负例 2：把投影目标写成安装文件名 sfx.py（asset 名才是登记键）。
        renamed = synthetic("w3-projection-renamed-to-target",
                            rows=[(src, f"{PROJECTED_ASSET_DIR}/sfx.py")
                                  if dst.endswith(f"/{SFX_ASSET}") else (src, dst)
                                  for src, dst in pairs])
        local, entry, codes = run_check(renamed)
        self.assertFalse(entry["ok"])
        self.assertIn("ui_projection_registry_mismatch", codes)
        self.assertEqual([f"{PROJECTED_ASSET_DIR}/{SFX_ASSET}"], entry["missing"])
        self.assertEqual([f"{PROJECTED_ASSET_DIR}/sfx.py"], entry["extra"])
        message = json.dumps(local["issues"], ensure_ascii=False)
        self.assertIn(f"{PROJECTED_ASSET_DIR}/{SFX_ASSET}", message)
        self.assertIn(f"{PROJECTED_ASSET_DIR}/sfx.py", message)
        self.assertIn("缺少打包投影", message)
        self.assertIn("多出打包投影", message)

        # 负例 3：打包脚本是软链（不得顺着软链读树外内容）。
        symlinked = synthetic("w3-projection-symlinked-script", symlink_script=True)
        local, entry, codes = run_check(symlinked)
        self.assertFalse(entry["ok"])
        self.assertIn("ui_projection_registry_mismatch", codes)
        self.assertIn("打包脚本不可用或为软链", entry["error"])

        # 负例 4：登记表不是非空序列（report 侧英文标记 + issue 侧中文口径同时断言）。
        empty = synthetic("w3-projection-empty", script_text="_MONITOR_UI_PROJECTIONS = ()\n")
        local, entry, codes = run_check(empty)
        self.assertFalse(entry["ok"])
        self.assertIn("ui_projection_registry_mismatch", codes)
        self.assertIn("not a non-empty sequence", entry["error"])
        self.assertIn("不是非空序列", json.dumps(local["issues"], ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
