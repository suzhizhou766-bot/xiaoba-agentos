"""The merged 20-item portal update refuses drift and can undo in memory without a backup.

JOINED20 变体（受管集 17 -> 20）适配版：口径取 ``result/tests/test_review_ui_install.py``
与 ``sfx_first/tests/test_review_ui_install.py`` 的**并集**——蓝本 8 条用例一条不少、断言只加强
不放宽（sfx_first 的“故障点后移 + 新建项被 unlink 撤回 + 无 .review-ui-* 残留”全保留），并按
20 项形状改造：

- ``setUp`` 逐 ``ui.TARGETS`` 造 **20** 项合成资产/安装目标/清单；
- 前驱里不存在的集合 = ``workflow_query.py`` + ``monitor_portal.py`` + ``monitor_sfx.py``
  （三项 ``before_sha256`` 显式为 null）；``monitor_backends.py`` 是
  ``bound_predecessor_source``，前像**非空**，回滚时必须还原字节而不是 unlink；
- sfx 的两套名字同时钉死：asset 名 ``monitor_sfx.py``（清单/资产文件键），安装目标
  ``工具/小八监看/monitor_core/modules/sfx.py``（基名 ``sfx.py``）；断言安装树里不存在以
  asset 名命名的文件；
- 软链负例分别命中 ``prepare`` 的目标路径扫描（``symlink in UI target path``）与
  ``resolve_asset_path`` 的资产源分支（``symlink in UI asset source``），不用裸 ``"symlink"``
  蒙混；目标被目录占据时命中 ``UI target must be a regular file``；父目录缺失只有在
  ``before_sha256`` 为 null 的行上才会走到，按该分支单独验。

**红/ERROR 的唯一来源（与 result 19 项、sfx_first 18 项变体同形，不许删用例、不许新增 skip）**：
本隔离候选不带真实 ``review_ui_assets/`` 资产实体，也不带 ``tests/fixtures/`` 的
``review-ui-v1.6.26/27.json``，所以
``test_v1627_manifest_accepts_existing_v1626_install_and_upgrades_only_changed`` 必然
ERROR（FileNotFoundError），按蓝本原样保留；``test_red_provenance_is_missing_input_only``
把成因钉成“输入脱敏、注册表本身没走偏”。整树里补上资产与夹具后会自然转绿。

**§4.1 修订（``test_shipped_assets_match_their_manifest``）**：原用例把**随附清单**的行数钉在
**17**（``assertEqual(17, len(manifest["files"]))``）。这套数字抄自不可变前驱，一旦集成工序
换上真实 **20 行**候选清单，该断言就从 ERROR 变成 FAIL（``17 != 20``）——它把“候选清单”和
“历史清单”当成了同一个对象。修订后是两个对象、两条独立校验：

* 候选清单的 ``version`` 与行集合；行是对象且字段集合精确（``asset/base/relative/
  before_sha256/after_sha256``，不多不少）；行数**恰好 20**；每行 ``(base, relative)``
  等于 ``ui.TARGETS`` 的绑定；``after_sha256`` 是 64 位十六进制且等于资产实体字节摘要
  （20/20 全绑）；三项新增的 ``before_sha256`` 按 ``TRANSITION_ADDED_TARGETS`` 的
  ``before_policy`` 钉死（``must_be_null`` / ``bound_predecessor_source``）。
* 历史清单走**冻结副本**（``tests/fixtures/review-ui-v1.6.30.json``）：**恰好 17 行**、
  每行绑定等于 ``ui.LEGACY_MANAGED_TARGETS``（按映射比较，不依赖文件行序）。
* 两个对象必须**不同**：候选清单不得当前驱副本用，前驱副本也不得拿候选清单顶替。
  隔离候选随附的正是 17 行前驱副本 ⇒ 候选侧**明确失败**，token 写明“候选清单仍是 17 行前驱”。

数量、绑定、摘要三样都精确断言：**禁止**任选数量（``in (17, 20)``、``== 17 or == 20``、
``>=``/``max()`` 兜底、``try/except`` 吞掉数量错误）。负例形状（19/21 行、半合并
17→18 / 17→19 / 18→20 / 19→20、同一份被顶替）逐条钉在
``test_listing_shapes_are_refused_at_their_own_tokens`` 里，各自专属 token。

边界：只用标准库；不联网、不 git；合成树**保留**（不用 ``TemporaryDirectory``、不清理、
不删任何文件/目录）。产物根默认落在候选的 ``_artifacts/t2/<RUN_NAME>/``；候选位于被扫描树
（``REPO_ROOT/{development,monitor,scripts}``，``test_zero_legacy_…`` 的 walk 范围）之内时
自动上移到 ``REPO_ROOT/_artifacts-outside-scan-tree/install/``；可用环境变量
``JOINED20_INSTALL_ARTIFACT_BASE`` 覆盖，且 ``test_retained_artifacts_stay_outside_the_scanned_trees``
会复核“产物根不在被扫描树内”。

Run (``-I`` ignores PYTHONPATH, so the driver injects ``src``/``scripts`` first)::

    python3 -I -B -c "import sys, unittest; from pathlib import Path; \\
        c = Path('joined20').resolve(); \\
        sys.path[:0] = [str(c / 'src'), str(c / 'scripts')]; \\
        unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.discover( \\
            str(c / 'tests'), pattern='test_review_ui_install.py'))"
"""
from __future__ import annotations

import itertools
import json
import os
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

CANDIDATE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CANDIDATE / "src"))
sys.path.insert(0, str(CANDIDATE / "scripts"))

from xiaoba_agentos import review_ui_install as ui  # noqa: E402
from xiaoba_agentos.review_ui_install import resolve_asset_path  # noqa: E402

# 前驱里不存在的目标：workflow_query.py 原本就缺；三期 3A(2) 的 portal 与 9878 的 sfx 在前驱
# 中同样不存在（before_sha256 显式 null）。backends 走 bound_predecessor_source，前像非空。
MISSING_IN_PREDECESSOR = ("workflow_query.py", "monitor_portal.py", "monitor_sfx.py")
BOUND_ADDITION = "monitor_backends.py"

# sfx 两套名字：asset 名（清单/资产键）与安装目标文件名，任何 sfx 断言都同时出现。
SFX_ASSET = "monitor_sfx.py"
SFX_REL = "工具/小八监看/monitor_core/modules/sfx.py"

ASSET_DIR_REL = "src/xiaoba_agentos/review_ui_assets"
FIXTURES = Path(__file__).with_name("fixtures")

# §4.1：候选清单（20 行）与不可变历史清单（17 行）是两个对象、两条独立校验；数量、绑定、摘要
# 都精确钉死，禁止 `in (17, 20)`、`== 17 or == 20`、`>=`/`max()` 之类的“任一数量通过”。
CANDIDATE_LISTING_ROWS = 20                 # == len(ui.TARGETS)：候选清单必须恰好这么多行
LEGACY_LISTING_ROWS = 17                    # == len(ui.LEGACY_MANAGED_TARGETS)：冻结副本必须恰好这么多行
LEGACY_FROZEN_LISTING = FIXTURES / "review-ui-v1.6.30.json"   # 历史 17 项的冻结副本（单独校验）
TRANSITION_FROZEN_LISTING = FIXTURES / "review-ui-v1.6.31.json"   # 历史 17 -> 20，当前 20 -> 20 的前驱
MANIFEST_ROW_FIELDS = ("asset", "base", "relative", "before_sha256", "after_sha256")

# §4.3 边界（本文件也遵守）：零 legacy 守卫 walk REPO_ROOT/{development,monitor,scripts}，凡落在
# 这些子树里的保留式产物都会被扫进（悬空软链还会把守卫拖崩）。候选位于扫描树内时产物根上移。
REPO_ROOT = CANDIDATE.parents[1]
SCANNED_TREES = tuple((REPO_ROOT / name).resolve() for name in ("development", "monitor", "scripts"))
ARTIFACT_ENV = "JOINED20_INSTALL_ARTIFACT_BASE"


def _default_artifact_base() -> Path:
    """保留式合成树的根：能确定在扫描树内时上移到扫描树之外。"""
    resolved = CANDIDATE.resolve()
    if any(tree == resolved or tree in resolved.parents for tree in SCANNED_TREES):
        return (REPO_ROOT / "_artifacts-outside-scan-tree" / "install").resolve()
    return CANDIDATE / "_artifacts" / "t2"


# 合成树保留、不清理、不删除，回报绝对路径（可用 JOINED20_INSTALL_ARTIFACT_BASE 覆盖根目录）。
ARTIFACT_BASE = (Path(os.environ[ARTIFACT_ENV]).resolve() if os.environ.get(ARTIFACT_ENV)
                 else _default_artifact_base())
RUN_NAME = f"install-{time.strftime('%Y%m%dT%H%M%S')}-{os.getpid()}"
_ARTIFACT_SEQ = itertools.count()
ARTIFACT_PATHS: list[Path] = []


def artifact_dir(label: str) -> Path:
    """Create (never delete) one retained synthetic-tree directory for this run."""
    run_dir = ARTIFACT_BASE / RUN_NAME
    run_dir.mkdir(parents=True, exist_ok=True)
    while True:
        suffix = next(_ARTIFACT_SEQ)
        path = run_dir / (label if not suffix else f"{label}-{suffix}")
        try:
            path.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            continue
        ARTIFACT_PATHS.append(path)
        return path


def build_tree(base, *, skip_parents=(), relax_rows=(), symlink_assets=(), directory_targets=()):
    """Create one retained synthetic project/assistant/assets/runtime tree under ``base``.

    ``skip_parents``: relative parent dirs never created (to reach the "parent is missing" branch).
    ``relax_rows``: assets whose manifest row declares ``before_sha256: null`` (preimage absent).
    ``symlink_assets``: asset files replaced by a symlink (asset-source symlink branch).
    ``directory_targets``: install targets occupied by a directory (non-regular-file branch).
    """
    assets = base / "assets"
    assets.mkdir(parents=True)
    project, assistant = base / "project", base / "assistant"
    runtime = base / "runtime"
    runtime.mkdir()
    outside = base / "outside"
    outside.mkdir()
    for name in symlink_assets:
        (outside / name).write_bytes(b"outside " + name.encode())

    before: dict[Path, bytes | None] = {}
    by_asset: dict[str, Path] = {}
    entries = []
    for name in ui.TARGETS:
        placement, relative = ui.TARGETS[name]
        target = (project if placement == "project" else assistant) / relative
        parent_rel = Path(relative).parent.as_posix()
        by_asset[name] = target
        if parent_rel not in skip_parents:
            target.parent.mkdir(parents=True, exist_ok=True)
        absent = name in MISSING_IN_PREDECESSOR or name in relax_rows or name in directory_targets
        old = None if absent else ("before " + name).encode()
        new = ("after " + name).encode()
        if old is not None:
            target.write_bytes(old)
        elif name in directory_targets and parent_rel not in skip_parents:
            target.mkdir()
        before[target] = old
        if name in symlink_assets:
            (assets / name).symlink_to(outside / name)
        else:
            (assets / name).write_bytes(new)
        entries.append({"asset": name, "base": placement, "relative": relative,
                        "before_sha256": ui.sha(old) if old is not None else None,
                        "after_sha256": ui.sha(new)})
    (assets / "manifest.json").write_text(
        json.dumps({"version": 1, "files": entries}, ensure_ascii=False), encoding="utf-8")
    config = SimpleNamespace(project_dir=project, runtime_dir=runtime,
                             memory={"obsidian_vault": str(assistant / "vault")})
    return SimpleNamespace(root=base, assets=assets, project=project, assistant=assistant,
                           runtime=runtime, config=config, before=before, by_asset=by_asset,
                           entries=entries,
                           entries_by_asset={entry["asset"]: entry for entry in entries})


class ReviewUIInstallTest(unittest.TestCase):
    def setUp(self):
        self.scenario = build_tree(artifact_dir(f"{type(self).__name__}.{self._testMethodName}"))
        self.root = self.scenario.root
        self.assets = self.scenario.assets
        self.project = self.scenario.project
        self.assistant = self.scenario.assistant
        self.runtime = self.scenario.runtime
        self.config = self.scenario.config
        self.before = self.scenario.before
        self.by_asset = self.scenario.by_asset
        self.entries = self.scenario.entries

        self.assertEqual(20, len(ui.TARGETS))
        self.assertEqual(17, len(ui.LEGACY_MANAGED_TARGETS))
        self.assertEqual((17, 20), ui.MANAGED_TRANSITION)
        self.assertEqual(20, len(self.before))
        self.assertEqual(set(MISSING_IN_PREDECESSOR),
                         {entry["asset"] for entry in self.entries if entry["before_sha256"] is None})
        self.assertEqual("monitor_sfx.py", SFX_ASSET)
        self.assertEqual(SFX_REL, ui.TARGETS[SFX_ASSET][1])
        self.assertEqual("sfx.py", Path(SFX_REL).name)
        self.assertEqual("monitor_core/modules/sfx.py", ui.MONITOR_ASSET_SOURCES[SFX_ASSET])
        self.assertEqual(17, len(ui.MONITOR_ASSET_SOURCES))
        self.assertEqual(f"{ASSET_DIR_REL}/{SFX_ASSET}",
                         ui.TRANSITION_ADDED_TARGETS[SFX_ASSET]["candidate_projection"])

    def tearDown(self):
        # 新边界：合成树必须保留，不清理、不删除。
        self.assertTrue(self.root.is_dir(), "artifact tree must be retained")
        self.assertTrue(any(self.root.iterdir()), "artifact tree must not be empty")
        self.assertTrue((self.assets / "manifest.json").is_file())
        self.assertEqual(20, len(json.loads((self.assets / "manifest.json").read_text())["files"]))

    # ------------------------------------------------------------------
    # 原 8 条（result + sfx_first 并集加强版）
    # ------------------------------------------------------------------
    def test_plan_is_read_only(self):
        report = ui.run(self.config, assets=self.assets)
        self.assertFalse(report["up_to_date"])
        self.assertFalse(report["restart_monitor_required"])
        self.assertEqual(20, len(report["files"]))
        self.assertEqual(20, len({entry["path"] for entry in report["files"]}))
        self.assertTrue(all(entry["changed"] for entry in report["files"]))
        for path, old in self.before.items():
            self.assertEqual(ui.current(path), old)
        for name in MISSING_IN_PREDECESSOR:
            self.assertFalse(self.by_asset[name].exists(), f"new target written by a dry run: {name}")
        self.assertFalse((self.runtime / "review-ui-install.lock").exists())

    def test_apply_readback_and_repeat_without_backup(self):
        modes_before = {path: path.stat().st_mode & 0o777
                        for path, old in self.before.items() if old is not None}
        report = ui.run(self.config, apply=True, assets=self.assets)
        self.assertTrue(report["up_to_date"])
        self.assertTrue(report["restart_monitor_required"])
        self.assertEqual(20, len(report["files"]))
        self.assertTrue(ui.run(self.config, assets=self.assets)["up_to_date"])
        self.assertFalse(ui.run(self.config, apply=True, assets=self.assets)["restart_monitor_required"])
        self.assertEqual(["review-ui-install.lock"], [p.name for p in self.runtime.iterdir()])
        for name in ui.TARGETS:
            self.assertEqual(("after " + name).encode(), self.by_asset[name].read_bytes(), name)
        for path, mode in modes_before.items():
            self.assertEqual(mode, path.stat().st_mode & 0o777, f"mode not preserved: {path}")
        # sfx: asset 名 -> 安装目标，且安装树里没有以 asset 名命名的文件。
        self.assertEqual(b"after monitor_sfx.py", (self.assistant / SFX_REL).read_bytes())
        self.assertEqual("sfx.py", (self.assistant / SFX_REL).name)
        self.assertEqual(0o600, (self.assistant / SFX_REL).stat().st_mode & 0o777)
        self.assertFalse((self.assistant / Path(SFX_REL).parent / SFX_ASSET).exists())
        # backends 是“绑定前驱源”的续存项，前像非空 -> 走升级而不是新建。
        self.assertTrue((self.assistant / ui.TARGETS[BOUND_ADDITION][1]).is_file())
        self.assertIsNotNone(self.scenario.entries_by_asset[BOUND_ADDITION]["before_sha256"])

    def test_shipped_assets_match_their_manifest(self):
        """现行 20 -> 20 前驱摘要链与历史 17 -> 20 新增规则分开校验。

        原用例把**随附清单**钉在 17 行（``assertEqual(17, len(...))``），等于拿不可变前驱的
        数量冒充候选；集成工序换上真实 20 行候选清单后它只会从 ERROR 变成 FAIL。修订后：

        * 候选对象 ``ui.ASSETS/manifest.json``：**恰好 20 行**，每行字段集合精确、
          ``(base, relative)`` == ``ui.TARGETS``、``sha256(资产实体字节)`` == ``after_sha256``，
          三项新增的 ``before_sha256`` 按 ``TRANSITION_ADDED_TARGETS`` 的 ``before_policy`` 钉死；
        * 历史对象 ``LEGACY_FROZEN_LISTING``（前驱 17 行冻结副本）：**恰好 17 行**，每行绑定
          == ``ui.LEGACY_MANAGED_TARGETS``（按映射比较，文件行序不参与）；
        * 两个对象必须不同：候选清单不得当前驱副本用，前驱副本也不得拿候选清单顶替。
          隔离候选随附的正是 17 行前驱副本 ⇒ 候选侧**明确失败**，token 写明“候选清单仍是 17 行前驱”。
        * 没有“任一数量通过”的余地：19 行、21 行、半合并与顶替形状见
          ``test_listing_shapes_are_refused_at_their_own_tokens``。
        """
        shipped = ui.ASSETS / "manifest.json"
        self.assertTrue(shipped.is_file(), f"shipped candidate listing missing: {shipped}")
        shipped_bytes = shipped.read_bytes()
        candidate_rows = self.assert_candidate_listing(
            json.loads(shipped_bytes.decode("utf-8")), source=shipped, verify_asset_bytes=True,
            check_transition_before=False)
        transition_rows = self.assert_candidate_listing(
            json.loads(TRANSITION_FROZEN_LISTING.read_bytes()), source=TRANSITION_FROZEN_LISTING)
        self.assertEqual(len(transition_rows), 20)
        import runpy
        previous_listing = runpy.run_path(str(Path(__file__).with_name('ui_predecessor.py')))['previous_listing']
        previous_version, signed_previous = previous_listing()
        previous_rows = json.loads(signed_previous)["files"]
        self.assertEqual(
            {row["asset"]: row["after_sha256"] for row in previous_rows},
            {row["asset"]: row["before_sha256"] for row in candidate_rows},
            "shipped 20 -> 20 must bind every row to the independently verified predecessor after hash",
        )

        # 历史侧：冻结副本单独校验，绝不作为候选清单的替身。
        self.assertTrue(LEGACY_FROZEN_LISTING.is_file(),
                        f"history frozen copy missing: {LEGACY_FROZEN_LISTING} "
                        "(the predecessor 17-row listing must be provided as a fixture)")
        frozen_bytes = LEGACY_FROZEN_LISTING.read_bytes()
        self.assertNotEqual(shipped.resolve(), LEGACY_FROZEN_LISTING.resolve(),
                            "candidate listing and history frozen copy must be two distinct objects")
        candidate_digest = ui.sha(shipped_bytes)
        history_digest = ui.sha(frozen_bytes)
        self.assertNotEqual(candidate_digest, history_digest,
                            "the candidate listing must not be the predecessor copy shipped in its "
                            f"place: one file may not serve as both objects "
                            f"(candidate_sha256 == history_sha256 == {candidate_digest})")
        history_rows = self.assert_history_listing(json.loads(frozen_bytes.decode("utf-8")))

        # 两条校验都真的执行过：行数、覆盖、以及“候选 - 历史 = 三项新增”都要成立。
        self.assertEqual(CANDIDATE_LISTING_ROWS, len(candidate_rows),
                         "candidate rows actually checked (no permissive count)")
        self.assertEqual(LEGACY_LISTING_ROWS, len(history_rows),
                         "history rows actually checked (no permissive count)")
        self.assertEqual(sorted(ui.TRANSITION_ADDED_TARGETS),
                         sorted(set(ui.TARGETS) - {row["asset"] for row in history_rows}),
                         "candidate - history must be exactly the three transition additions")

    def test_v1627_manifest_accepts_existing_v1626_install_and_upgrades_only_changed(self):
        # 依赖 tests/fixtures/ 的前驱/当前两份发布清单；隔离候选不带夹具 -> 本用例 ERROR（既有限制）。
        published = json.loads((Path(__file__).with_name("fixtures") / "review-ui-v1.6.26.json").read_text())
        current = json.loads((Path(__file__).with_name("fixtures") / "review-ui-v1.6.27.json").read_text())
        pub_by_asset = {entry["asset"]: entry for entry in published["files"]}
        changed_assets = set()
        for entry in current["files"]:
            v1626_after = pub_by_asset[entry["asset"]]["after_sha256"]
            self.assertIn(v1626_after, (entry["before_sha256"], entry["after_sha256"]),
                          f"existing v1.6.26 install would be rejected on {entry['asset']}")
            if v1626_after != entry["after_sha256"]:
                changed_assets.add(entry["asset"])
        self.assertEqual({"monitor_overview.py", "xiaoba-monitor.html"}, changed_assets)

        # 在隔离候选里演练“既有 18 项已最新 + 2 项待从 before 升级”的完整幂等升级链路
        for name in ui.TARGETS:
            if name in changed_assets:
                continue
            base, relative = ui.TARGETS[name]
            target = (self.project if base == "project" else self.assistant) / relative
            target.write_bytes((self.assets / name).read_bytes())
        dry = ui.run(self.config, apply=False, assets=self.assets)
        self.assertFalse(dry["up_to_date"])
        self.assertEqual(
            sorted(ui.TARGETS[n][1] for n in changed_assets),
            sorted(Path(f["path"]).relative_to(self.assistant).as_posix() for f in dry["files"] if f["changed"]),
        )
        applied = ui.run(self.config, apply=True, assets=self.assets)
        self.assertTrue(applied["up_to_date"])
        self.assertTrue(applied["restart_monitor_required"])
        repeat = ui.run(self.config, apply=True, assets=self.assets)
        self.assertTrue(repeat["up_to_date"])
        self.assertFalse(repeat["restart_monitor_required"])

    def test_drift_is_refused_before_any_write(self):
        changed = self.assistant / ui.TARGETS["xiaoba-monitor.html"][1]
        changed.write_text("another editor's work")
        with self.assertRaisesRegex(ValueError, "rebase required"):
            ui.run(self.config, apply=True, assets=self.assets)
        self.assertEqual(changed.read_text(), "another editor's work")
        for name in MISSING_IN_PREDECESSOR:
            self.assertFalse(self.by_asset[name].exists(), f"refused run still created: {name}")
        self.assertFalse((self.project / ui.TARGETS["workflow_query.py"][1]).exists())
        self.assertFalse((self.assistant / SFX_REL).exists())
        self.assertFalse((self.runtime / "review-ui-install.lock").exists())

    def test_post_replace_failure_rolls_back_original_bytes(self):
        real = ui.atomic
        plan_order = [self.by_asset[name] for name in ui.TARGETS]   # setUp 按 ui.TARGETS 顺序登记
        portal_target = self.by_asset["monitor_portal.py"]
        sfx_target = self.by_asset[SFX_ASSET]
        backends_target = self.by_asset[BOUND_ADDITION]

        def inject_after(k, sink):
            def failing(path, data, mode):
                real(path, data, mode)
                sink.append(path)
                if len(sink) == k:
                    raise OSError("failure after replacement")
            return failing

        def assert_pristine():
            self.assert_all_old()
            for name in MISSING_IN_PREDECESSOR:
                self.assertFalse(self.by_asset[name].exists(),
                                 f"new target left behind after rollback: {name}")
            self.assertEqual([], [str(p) for p in self.root.rglob(".review-ui-*")])

        # 蓝本口径：第 2 次替换后注入 OSError —— 头两个目标已落盘，回滚必须逐字节还原。
        calls = []
        with patch.object(ui, "atomic", inject_after(2, calls)):
            with self.assertRaises(OSError):
                ui.run(self.config, apply=True, assets=self.assets)
        self.assertEqual([plan_order[0], plan_order[1]], calls[:2])
        assert_pristine()

        # 并集口径：故障点后移到 sfx 落盘之后 —— 两项新建（portal/sfx）先写出、再被 unlink 撤回；
        # backends 前像非空，必须还原字节而不是删掉。
        calls2 = []
        k = plan_order.index(sfx_target) + 2
        with patch.object(ui, "atomic", inject_after(k, calls2)):
            with self.assertRaises(OSError):
                ui.run(self.config, apply=True, assets=self.assets)
        self.assertIn(portal_target, calls2[:k], "portal 必须先被写出，才谈得上回滚撤回")
        self.assertIn(sfx_target, calls2[:k], "sfx 必须先被写出，才谈得上回滚撤回")
        self.assertIn(backends_target, calls2[:k], "backends 是既有前像，回滚必须还原字节")
        assert_pristine()

    def test_modified_asset_is_refused(self):
        (self.assets / "server.py").write_text("tampered")
        with self.assertRaisesRegex(ValueError, "asset hash mismatch"):
            ui.run(self.config, apply=True, assets=self.assets)
        self.assert_all_old()

        # 新增项的资产同样按 asset 名校验：干净的树里只篡改 monitor_sfx.py，
        # 用 sha 比对把成因唯一归属到那个 asset 名，而不是靠异常文本猜。
        scenario = build_tree(artifact_dir("install-tampered-sfx-asset"))
        self.assertEqual("monitor_sfx.py", SFX_ASSET)
        self.assertTrue(SFX_REL.endswith("monitor_core/modules/sfx.py"))
        (scenario.assets / SFX_ASSET).write_text("tampered sfx asset")
        mismatching = [name for name in ui.TARGETS
                       if ui.sha((scenario.assets / name).read_bytes())
                       != scenario.entries_by_asset[name]["after_sha256"]]
        self.assertEqual([SFX_ASSET], mismatching)
        with self.assertRaisesRegex(ValueError, "asset hash mismatch"):
            ui.run(scenario.config, apply=True, assets=scenario.assets)
        self.assertFalse((scenario.assistant / SFX_REL).exists(),
                         "篡改 monitor_sfx.py 资产不得写出安装目标 modules/sfx.py")
        self.assert_all_old(scenario)
        self.assertFalse((scenario.runtime / "review-ui-install.lock").exists())

    def test_symlink_target_is_refused(self):
        # 1) 目标本体是软链 -> prepare 的目标路径扫描（不是 current() 的“非常规文件”分支）。
        target = self.by_asset["workflow_query.py"]
        target.symlink_to(self.root / "outside-target.py")
        with self.assertRaisesRegex(ValueError, "^symlink in UI target path$") as caught:
            ui.run(self.config, apply=True, assets=self.assets)
        self.assertEqual("symlink in UI target path", str(caught.exception))
        self.assertTrue(target.is_symlink())
        # 归属唯一：整棵树里只有这一个软链，被拒的就是 workflow_query.py 的安装目标。
        self.assertEqual([target], [p for p in self.root.rglob("*") if p.is_symlink()])
        self.assert_all_old(squatted=(target,))

        # 2) 资产源是软链 -> resolve_asset_path 的 materialized 资产分支。
        asset_scenario = build_tree(artifact_dir("install-symlink-asset-source"),
                                    symlink_assets=(SFX_ASSET,))
        with self.assertRaisesRegex(ValueError, "^symlink in UI asset source: ") as caught:
            ui.run(asset_scenario.config, apply=True, assets=asset_scenario.assets)
        message = str(caught.exception)
        self.assertIn("monitor_sfx.py", message)          # asset 名
        self.assertNotIn("modules/sfx.py", message)       # 不是安装目标路径
        self.assert_all_old(asset_scenario)

        # 3) 目标父目录是软链 -> 仍是 prepare 的目标路径扫描。
        modules_parent = Path(SFX_REL).parent.as_posix()
        relaxed = {name for name in ui.TARGETS
                   if Path(ui.TARGETS[name][1]).parent.as_posix() == modules_parent}
        parent_scenario = build_tree(artifact_dir("install-symlink-parent"),
                                     skip_parents=(modules_parent,), relax_rows=relaxed)
        moved = parent_scenario.assistant / "modules-moved"
        moved.mkdir()
        (parent_scenario.assistant / modules_parent).symlink_to(moved, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "^symlink in UI target path$") as caught:
            ui.run(parent_scenario.config, apply=True, assets=parent_scenario.assets)
        self.assertEqual("symlink in UI target path", str(caught.exception))
        # 归属唯一：树里唯一的软链就是 modules/ 这个父目录，被拒的只能是它下面的安装目标。
        self.assertEqual([parent_scenario.assistant / modules_parent],
                         [p for p in parent_scenario.root.rglob("*") if p.is_symlink()])
        self.assertTrue((parent_scenario.assistant / modules_parent).is_symlink())
        self.assertFalse((parent_scenario.assistant / SFX_REL).exists())
        self.assert_all_old(parent_scenario)

    # ------------------------------------------------------------------
    # 追加口径：20 项专属分支（全部在隔离候选内可跑通）
    # ------------------------------------------------------------------
    def test_red_provenance_is_missing_input_only(self):
        """把红/ERROR 的成因钉死成“输入脱敏”，而不是实现或注册表走偏。"""
        # (a) 资产解析是“要么全在、要么全缺”：不存在半套注册表。
        resolved = {name: resolve_asset_path(ui.ASSETS, name) for name in ui.TARGETS}
        present = [path for path in resolved.values() if path.is_file()]
        self.assertIn(len(present), (0, len(ui.TARGETS)),
                      "asset resolution must be uniformly real or uniformly missing")
        shipped_manifest = ui.ASSETS / "manifest.json"
        if not shipped_manifest.is_file():
            # 与 test_shipped_assets_match_their_manifest 的 ERROR 同源：清单/资产实体缺席。
            with self.assertRaises(FileNotFoundError):
                shipped_manifest.read_text(encoding="utf-8")
            self.assertEqual([], present)
        # (b) 夹具是“要么都在、要么都不在”：与 v1.6.26/27 那条 ERROR 同源。
        pair = (FIXTURES / "review-ui-v1.6.26.json", FIXTURES / "review-ui-v1.6.27.json")
        self.assertIn(sum(path.is_file() for path in pair), (0, 2),
                      "the v1.6.26/v1.6.27 fixtures must be uniformly present or uniformly absent")
        if not any(path.is_file() for path in pair):
            with self.assertRaises(FileNotFoundError):
                pair[0].read_text(encoding="utf-8")
        # (c) 红/跳都不是靠隐藏失败：两条被允许的红用例仍在，且本类没有 skip 装饰。
        self.assertIn("test_shipped_assets_match_their_manifest", dir(self))
        self.assertIn("test_v1627_manifest_accepts_existing_v1626_install_and_upgrades_only_changed",
                      dir(self))
        self.assertFalse(any(getattr(method, "__unittest_skip__", False)
                             for name, method in vars(type(self)).items()
                             if name.startswith("test_")))

    def test_asset_name_is_not_the_installed_file_name(self):
        report = ui.run(self.config, apply=True, assets=self.assets)
        self.assertTrue(report["up_to_date"])
        paths = [entry["path"] for entry in report["files"]]
        self.assertEqual(20, len(paths))
        self.assertEqual(20, len(set(paths)))

        # sfx：清单/资产键是 monitor_sfx.py，落盘文件是 modules/sfx.py。
        sfx_target = self.assistant / SFX_REL
        self.assertEqual("monitor_sfx.py", SFX_ASSET)
        self.assertEqual("sfx.py", sfx_target.name)
        self.assertTrue(SFX_REL.endswith("monitor_core/modules/sfx.py"))
        self.assertEqual(b"after monitor_sfx.py", sfx_target.read_bytes())
        self.assertFalse((sfx_target.parent / SFX_ASSET).exists())
        sfx_report = next(entry for entry in report["files"]
                          if Path(entry["path"]).name == "sfx.py" and "modules" in Path(entry["path"]).parts)
        self.assertTrue(sfx_report["path"].endswith("monitor_core/modules/sfx.py"))
        self.assertFalse(sfx_report["path"].endswith("monitor_sfx.py"))
        self.assertEqual(ui.sha(b"after monitor_sfx.py"), sfx_report["after_sha256"])

        # taskcards 一对：安装基名相同，只有 asset 名能区分，串了就会被这里抓到。
        left = self.assistant / ui.TARGETS["monitor_taskcards.py"][1]
        right = self.assistant / ui.TARGETS["monitor_taskcards_routes.py"][1]
        self.assertEqual("taskcards.py", left.name)
        self.assertEqual("taskcards.py", right.name)
        self.assertNotEqual(left, right)
        self.assertEqual(b"after monitor_taskcards.py", left.read_bytes())
        self.assertEqual(b"after monitor_taskcards_routes.py", right.read_bytes())

        installed_names = {p.name for p in self.assistant.rglob("*") if p.is_file()}
        self.assertNotIn("monitor_sfx.py", installed_names)
        self.assertNotIn("monitor_taskcards.py", installed_names)
        self.assertNotIn("monitor_taskcards_routes.py", installed_names)
        self.assertIn("sfx.py", installed_names)
        self.assertEqual(1, len(list(self.assistant.rglob("sfx.py"))))

    def test_target_must_be_a_regular_file(self):
        scenario = build_tree(artifact_dir("install-non-regular-target"),
                              directory_targets=(SFX_ASSET,))
        with self.assertRaisesRegex(ValueError, "UI target must be a regular file") as caught:
            ui.run(scenario.config, apply=True, assets=scenario.assets)
        self.assertIn("monitor_core/modules/sfx.py", str(caught.exception))
        self.assertEqual("sfx.py", Path(SFX_REL).name)      # 安装文件名
        self.assertEqual("monitor_sfx.py", SFX_ASSET)        # asset 名（另一套）
        self.assertTrue(scenario.by_asset[SFX_ASSET].is_dir())
        self.assert_all_old(scenario, squatted=(scenario.by_asset[SFX_ASSET],))

    def test_missing_parent_directory_is_refused(self):
        # 只有前像允许缺失（before_sha256 为 null）的行才会走到“父目录缺失”分支：
        # 先把 modules/ 下的行全部放开前像，再让这个父目录从未被创建（不删任何文件）。
        modules_parent = Path(SFX_REL).parent.as_posix()
        relaxed = {name for name in ui.TARGETS
                   if Path(ui.TARGETS[name][1]).parent.as_posix() == modules_parent}
        self.assertIn(SFX_ASSET, relaxed)
        self.assertIn(BOUND_ADDITION, relaxed)
        scenario = build_tree(artifact_dir("install-missing-parent"),
                              skip_parents=(modules_parent,), relax_rows=relaxed)
        self.assertFalse((scenario.assistant / modules_parent).exists())
        with self.assertRaisesRegex(ValueError, "UI target parent is missing"):
            ui.run(scenario.config, apply=True, assets=scenario.assets)
        self.assertFalse((scenario.assistant / SFX_REL).exists())
        self.assert_all_old(scenario)
        self.assertFalse((scenario.runtime / "review-ui-install.lock").exists())

    def test_legacy_17_item_manifest_is_refused(self):
        fixtures = FIXTURES / "review-ui-v1.6.30.json"
        base = artifact_dir("install-legacy-17-manifest")
        assets = base / "assets"
        assets.mkdir(parents=True)
        if fixtures.is_file():
            published = json.loads(fixtures.read_text(encoding="utf-8"))
            self.assertEqual(1, published.get("version"), "fixture must be a v1 review-ui manifest")
            rows = published["files"]
            self.assertEqual(17, len(rows), "fixture must be the frozen 17-item listing")
            self.assertEqual(set(ui.LEGACY_MANAGED_TARGETS), {row["asset"] for row in rows})
            self.assertEqual([ui.LEGACY_MANAGED_TARGETS[row["asset"]] for row in rows],
                             [(row["base"], row["relative"]) for row in rows])
        else:
            # 夹具缺失时按 COMMON §3 用 LEGACY_MANAGED_TARGETS 真造 17 行并继续断言被拒。
            rows = [{"asset": name, "base": placement, "relative": relative,
                     "before_sha256": None,
                     "after_sha256": ui.sha(b"legacy " + name.encode())}
                    for name, (placement, relative) in ui.LEGACY_MANAGED_TARGETS.items()]
        for row in rows:
            (assets / row["asset"]).write_bytes(b"legacy " + row["asset"].encode())
        (assets / "manifest.json").write_text(
            json.dumps({"version": 1, "files": rows}, ensure_ascii=False), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "asset set does not match the managed targets") as caught:
            ui.run(self.config, apply=True, assets=assets)
        message = str(caught.exception)
        self.assertIn("monitor_backends.py", message)
        self.assertIn("monitor_portal.py", message)
        self.assertIn("monitor_sfx.py", message)
        self.assertIn("missing=" + ",".join(sorted(set(ui.TARGETS) - set(ui.LEGACY_MANAGED_TARGETS))),
                      message)
        self.assertIn("17", message)
        self.assertIn("20", message)
        self.assertIn("17 -> 20", message)
        self.assert_all_old()
        self.assertFalse((self.runtime / "review-ui-install.lock").exists())

    def test_structural_manifest_rejections_hit_their_own_tokens(self):
        rows = json.loads((self.assets / "manifest.json").read_text(encoding="utf-8"))["files"]
        sfx_index = [row["asset"] for row in rows].index(SFX_ASSET)

        def variant(label, mutate):
            target_dir = artifact_dir(label)
            payload = mutate(json.loads(json.dumps(rows)))
            (target_dir / "manifest.json").write_text(
                json.dumps({"version": 1, "files": payload}, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(ValueError) as caught:
                ui.run(self.config, apply=True, assets=target_dir)
            return str(caught.exception)

        def sfx_row(payload):
            return next(row for row in payload if row["asset"] == SFX_ASSET)

        # 1) 用安装文件名冒充 asset 名 -> 不是受管目标。
        message = variant("install-manifest-unsupported",
                          lambda payload: payload + [{"asset": "sfx.py", "base": "assistant",
                                                      "relative": SFX_REL,
                                                      "before_sha256": None,
                                                      "after_sha256": ui.sha(b"install name is not an asset name")}])
        self.assertIn("unsupported target asset 'sfx.py'", message)
        self.assertNotIn("unsupported target asset 'monitor_sfx.py'", message)

        # 2) 重复行。
        message = variant("install-manifest-duplicate",
                          lambda payload: payload + [dict(sfx_row(payload))])
        self.assertIn(f"duplicate asset row {SFX_ASSET!r}", message)

        # 3) 缺必填字段（before_sha256）。
        def drop_before(payload):
            sfx_row(payload).pop("before_sha256")
            return payload
        message = variant("install-manifest-missing-field", drop_before)
        self.assertIn(f"entry missing required fields before_sha256 at index {sfx_index}", message)

        # 4) 路径被重定向 -> 绑定不符。
        def redirect(payload):
            sfx_row(payload)["relative"] = SFX_REL.replace("modules/sfx.py", "modules/sfx_moved.py")
            return payload
        message = variant("install-manifest-redirected", redirect)
        self.assertIn(f"target binding mismatch for {SFX_ASSET}", message)
        self.assertIn("modules/sfx_moved.py", message)

        # 5) 摘要形状不对（after / before 两个方向）。
        def bad_after(payload):
            sfx_row(payload)["after_sha256"] = "deadbeef"
            return payload
        self.assertIn(f"malformed after_sha256 for {SFX_ASSET}",
                      variant("install-manifest-bad-after", bad_after))

        def third_value_before(payload):
            sfx_row(payload)["before_sha256"] = "third value"
            return payload
        self.assertIn(f"malformed before_sha256 for {SFX_ASSET}",
                      variant("install-manifest-third-value", third_value_before))

        self.assert_all_old()
        self.assertFalse((self.runtime / "review-ui-install.lock").exists())

    def test_listing_shapes_are_refused_at_their_own_tokens(self):
        """§4.1 负例：19/21 行、半合并 17→18 / 17→19 / 18→20 / 19→20、同一份被顶替。

        每个形状都必须红，且 token 点名自己的成因（行数 + 缺失/多项，或三项新增的
        ``before_sha256`` 契约）。21 行形状是“20 项全覆盖 + 一条重复行”——行集合仍是 20 项，
        只有精确行数断言能抓住它；任何“行集合 ⊆ 注册表且非空”的写法都会放行。
        """
        good = json.loads((self.assets / "manifest.json").read_text(encoding="utf-8"))["files"]
        self.assertEqual(CANDIDATE_LISTING_ROWS, len(good), "synthetic scenario must be the 20-row set")
        legacy = [{"asset": name, "base": base, "relative": relative,
                   "before_sha256": None,
                   "after_sha256": ui.sha(b"history " + name.encode())}
                  for name, (base, relative) in ui.LEGACY_MANAGED_TARGETS.items()]
        self.assertEqual(LEGACY_LISTING_ROWS, len(legacy), "synthetic history must be the 17-row set")

        def refused(row_list, label):
            """把变体写成一份保留清单，跑候选侧校验，返回 AssertionError 文本。"""
            base = artifact_dir(label)
            (base / "manifest.json").write_text(
                json.dumps({"version": 1, "files": row_list}, ensure_ascii=False), encoding="utf-8")
            payload = json.loads((base / "manifest.json").read_text(encoding="utf-8"))
            with self.assertRaises(AssertionError) as caught:
                self.assert_candidate_listing(payload, source=base / "manifest.json")
            return str(caught.exception)

        shapes: dict[str, str] = {}

        # 19 行：候选少一项。
        shapes["candidate-19-rows"] = refused(
            [row for row in good if row["asset"] != SFX_ASSET], "listing-candidate-19-rows")
        # 21 行：20 项全覆盖 + 一条重复行。
        shapes["candidate-21-rows"] = refused(good + [dict(good[0])], "listing-candidate-21-rows")
        # 半合并 17 -> 18（9878 那一支）：前驱 17 行 + sfx。
        shapes["half-merge-17-18"] = refused(
            legacy + [row for row in good if row["asset"] == SFX_ASSET], "listing-half-merge-17-18")
        # 半合并 17 -> 19（3A(2) 那一支）：前驱 17 行 + portal + backends。
        shapes["half-merge-17-19"] = refused(
            legacy + [row for row in good if row["asset"] in ("monitor_portal.py", BOUND_ADDITION)],
            "listing-half-merge-17-19")
        # 半合并 18 -> 20：20 行全覆盖，但前驱是 17+sfx 的半合并包 -> backends 没有前驱源摘要。
        rows_18_20 = [dict(row) for row in good]
        for row in rows_18_20:
            if row["asset"] == BOUND_ADDITION:
                row["before_sha256"] = None
        shapes["half-merge-18-20"] = refused(rows_18_20, "listing-half-merge-18-20")
        # 半合并 19 -> 20：20 行全覆盖，但前驱是 17+portal+backends 的半合并包 -> portal 不该有前像。
        rows_19_20 = [dict(row) for row in good]
        for row in rows_19_20:
            if row["asset"] == "monitor_portal.py":
                row["before_sha256"] = ui.sha(b"half-merged predecessor portal")
        shapes["half-merge-19-20"] = refused(rows_19_20, "listing-half-merge-19-20")
        # 同一份被顶替：候选清单 == 前驱副本（隔离候选随附的正是这一份）。
        shapes["candidate-is-predecessor"] = refused(legacy, "listing-candidate-is-predecessor")

        self.assertEqual(7, len(shapes), "every negative shape must have been exercised")
        self.assertIn("got 19", shapes["candidate-19-rows"])
        self.assertIn("missing=monitor_sfx.py", shapes["candidate-19-rows"])
        self.assertIn("got 21", shapes["candidate-21-rows"])
        self.assertIn("duplicate=agentos_config.py", shapes["candidate-21-rows"])
        self.assertIn("got 18", shapes["half-merge-17-18"])
        self.assertIn("missing=monitor_backends.py,monitor_portal.py", shapes["half-merge-17-18"])
        self.assertIn("got 19", shapes["half-merge-17-19"])
        self.assertIn("missing=monitor_sfx.py", shapes["half-merge-17-19"])
        self.assertIn("monitor_backends.py", shapes["half-merge-18-20"])
        self.assertIn("predecessor SOURCE_MANIFEST digest", shapes["half-merge-18-20"])
        self.assertIn("monitor_portal.py", shapes["half-merge-19-20"])
        self.assertIn("before_sha256 null", shapes["half-merge-19-20"])
        self.assertIn("got 17", shapes["candidate-is-predecessor"])
        self.assertIn("still the 17-row frozen predecessor", shapes["candidate-is-predecessor"])

        # 反向顶替：把 20 行候选清单塞进历史冻结副本的位置 -> 历史侧必须红。
        with self.assertRaises(AssertionError) as caught:
            self.assert_history_listing({"version": 1, "files": [dict(row) for row in good]})
        history_message = str(caught.exception)
        self.assertIn("history frozen copy", history_message)
        self.assertIn("exactly 17 rows", history_message)
        self.assertIn("got 20", history_message)
        self.assertIn("never stand in for the history object", history_message)

        # 负例之所以红不是因为形状本身不可用：同一份 20 行/17 行清单在正确的一侧是放行的。
        self.assertEqual(CANDIDATE_LISTING_ROWS,
                         len(self.assert_candidate_listing({"version": 1, "files": good},
                                                           source="synthetic-20-row-candidate")))
        self.assertEqual(LEGACY_LISTING_ROWS,
                         len(self.assert_history_listing({"version": 1, "files": legacy})))

        # 证据留档（保留，不删）：形状 -> token。
        evidence = artifact_dir("listing-shape-tokens")
        (evidence / "tokens.json").write_text(
            json.dumps({label: message for label, message in sorted(shapes.items())},
                       ensure_ascii=False, indent=2), encoding="utf-8")

    def test_retained_artifacts_stay_outside_the_scanned_trees(self):
        """§4.1/§4.3 边界：保留式产物根不得落在被扫描树（development/monitor/scripts）里。

        零 legacy 守卫 walk ``REPO_ROOT/{development,monitor,scripts}``；本套件的产物里有故意
        造的软链/悬空软链，一旦落在扫描树内就会把守卫拖崩（基线实测）。所以产物根必须在扫描树
        之外，并且**保留**（不清理、不删除）。
        """
        scanned = tuple(tree.resolve() for tree in SCANNED_TREES)
        self.assertEqual(3, len(scanned), "development/monitor/scripts must all be covered")
        self.assertTrue(ARTIFACT_PATHS, "this run must have created retained artifact trees")
        for path in [ARTIFACT_BASE.resolve()] + [created.resolve() for created in ARTIFACT_PATHS]:
            for tree in scanned:
                self.assertFalse(tree == path or tree in path.parents,
                                 f"retained artifact root is inside a scanned tree: {path} (scanned: {tree})")
            self.assertFalse(path.is_symlink(), f"artifact root must not be a symlink: {path}")
        self.assertTrue(ARTIFACT_BASE.is_dir(), f"artifact base must be retained on disk: {ARTIFACT_BASE}")
        self.assertTrue(any(ARTIFACT_BASE.iterdir()), "artifact base must not be empty")
        for created in ARTIFACT_PATHS:
            self.assertTrue(created.is_dir(), f"retained artifact tree missing: {created}")
            self.assertEqual(ARTIFACT_BASE.resolve(), created.resolve().parent.parent,
                             f"artifact tree must live under ARTIFACT_BASE/RUN_NAME: {created}")

    # ------------------------------------------------------------------
    def assert_all_old(self, scenario=None, *, squatted=()):
        """No byte of the pre-images moved; new targets stayed absent.

        ``squatted``: targets deliberately occupied by a symlink/directory in this
        scenario -- ``ui.current()`` refuses to read those, so assert instead that
        the squat itself is untouched (the installer must not have replaced it).
        """
        scenario = self.scenario if scenario is None else scenario
        squatted = set(squatted)
        for path, old in scenario.before.items():
            if path in squatted:
                self.assertFalse(path.is_file(), f"squatted target was replaced by a file: {path}")
                continue
            self.assertEqual(ui.current(path), old, str(path))
        for name in MISSING_IN_PREDECESSOR:
            if scenario.by_asset[name] in squatted:
                continue
            self.assertFalse(scenario.by_asset[name].exists(), f"new target left behind: {name}")
        self.assertEqual([], [str(p) for p in scenario.root.rglob(".review-ui-*")])

    # ------------------------------------------------------------------
    # §4.1 清单校验：候选 20 行 / 历史冻结副本 17 项，两条独立口径，数量-绑定-摘要都精确断言
    # ------------------------------------------------------------------
    def assert_manifest_rows(self, listing, *, label):
        """明细：JSON 形状、版本、行对象与字段集合（不多不少）。"""
        self.assertIsInstance(listing, dict, f"{label}: listing must be a JSON object")
        self.assertEqual(1, listing.get("version"), f"{label}: unsupported listing version")
        self.assertIn("files", listing, f"{label}: listing has no files key")
        rows = listing["files"]
        self.assertIsInstance(rows, list, f"{label}: files must be a list")
        for position, row in enumerate(rows):
            self.assertIsInstance(row, dict, f"{label}: row {position} is not an object")
            missing = [field for field in MANIFEST_ROW_FIELDS if field not in row]
            self.assertEqual([], missing, f"{label}: row {position} is missing fields {missing}")
            extra = sorted(set(row) - set(MANIFEST_ROW_FIELDS))
            self.assertEqual([], extra, f"{label}: row {position} carries unexpected fields {extra}")
        return rows

    def assert_row_binding(self, row, *, bindings, label, position):
        """绑定 + 摘要形状：一条边都不放过。"""
        name = row["asset"]
        self.assertIsInstance(name, str, f"{label}: row {position} asset must be a string")
        self.assertIn(name, bindings, f"{label}: row {position} names unsupported asset {name!r}")
        binding = (row["base"], row["relative"])
        self.assertEqual(bindings[name], binding,
                         f"{label}: binding mismatch for {name}: {binding!r} != {bindings[name]!r}")
        self.assertTrue(ui.is_sha256(row["after_sha256"]),
                        f"{label}: malformed after_sha256 for {name}: {row['after_sha256']!r}")
        before = row["before_sha256"]
        self.assertTrue(before is None or ui.is_sha256(before),
                        f"{label}: malformed before_sha256 for {name}: {before!r}")
        return name

    @staticmethod
    def candidate_count_token(rows, source="candidate listing"):
        """候选行数不对时点名：实际行数、缺失项、重复项、以及“被前驱副本顶替”。"""
        assets = [row.get("asset") for row in rows if isinstance(row, dict)]
        missing = sorted(set(ui.TARGETS) - set(assets))
        duplicated = sorted({name for name in assets if assets.count(name) > 1})
        token = (f"{source} must declare exactly {CANDIDATE_LISTING_ROWS} rows "
                 f"(the 17 -> 20 managed set), got {len(rows)} rows; "
                 f"missing={','.join(missing) or '-'}; duplicate={','.join(duplicated) or '-'}")
        if len(rows) == LEGACY_LISTING_ROWS and set(assets) == set(ui.LEGACY_MANAGED_TARGETS):
            token += (" — candidate listing is still the 17-row frozen predecessor: the shipped "
                      "manifest must be the 20-row candidate listing; the predecessor copy is only "
                      "ever validated separately as history")
        return token

    @staticmethod
    def history_count_token(rows):
        """历史冻结副本行数不对时点名：实际行数、缺失/多项、以及“拿候选清单顶替”。"""
        assets = [row.get("asset") for row in rows if isinstance(row, dict)]
        token = ("history frozen copy must declare exactly "
                 f"{LEGACY_LISTING_ROWS} rows (the immutable predecessor managed set), "
                 f"got {len(rows)} rows; missing="
                 f"{','.join(sorted(set(ui.LEGACY_MANAGED_TARGETS) - set(assets))) or '-'}; extra="
                 f"{','.join(sorted(set(assets) - set(ui.LEGACY_MANAGED_TARGETS))) or '-'}")
        if len(rows) == CANDIDATE_LISTING_ROWS:
            token += (" — this is the 20-row candidate listing, not the frozen predecessor copy: "
                      "the candidate listing must never stand in for the history object")
        return token

    def assert_candidate_listing(self, listing, *, source, verify_asset_bytes=False,
                                 check_transition_before=True):
        """候选清单：严格 20 行、逐项绑定 == ``ui.TARGETS``、逐行摘要 == 资产实体字节摘要。

        ``verify_asset_bytes`` 只在负例里关掉（被拒形状在行/绑定/契约层就该红，不需要资产实体）；
        主用例跑的是 ``True``，并且断言行数 == 20 证明 20/20 行都哈希过。
        """
        rows = self.assert_manifest_rows(listing, label="candidate")
        self.assertEqual(CANDIDATE_LISTING_ROWS, len(rows),
                         self.candidate_count_token(rows, f"candidate listing {source}"))
        seen: list[str] = []
        for position, row in enumerate(rows):
            name = self.assert_row_binding(row, bindings=ui.TARGETS, label="candidate",
                                           position=position)
            self.assertNotIn(name, seen, f"candidate: row {position} duplicates asset {name!r}")
            seen.append(name)
        self.assertEqual(set(ui.TARGETS), set(seen),
                         "candidate: asset coverage must equal the managed targets; missing="
                         + ",".join(sorted(set(ui.TARGETS) - set(seen)))
                         + " extra=" + ",".join(sorted(set(seen) - set(ui.TARGETS))))
        self.assertEqual(CANDIDATE_LISTING_ROWS, len(seen), "candidate: distinct assets")
        # Historical shape/negative fixtures still use the 17 -> 20 rules.
        # The shipped steady-state caller checks the full predecessor chain.
        by_asset = {row["asset"]: row for row in rows}
        policies = ui.TRANSITION_ADDED_TARGETS if check_transition_before else {}
        for name, spec in policies.items():
            policy = spec["before_policy"]
            if policy == "must_be_null":
                self.assertIsNone(by_asset[name]["before_sha256"],
                                  f"candidate: {name} joins the managed set in the 17 -> 20 "
                                  "transition and must declare before_sha256 null (a half-merged "
                                  "predecessor is not an accepted shape)")
            elif policy == "bound_predecessor_source":
                self.assertTrue(ui.is_sha256(by_asset[name]["before_sha256"]),
                                f"candidate: {name} must declare the predecessor SOURCE_MANIFEST "
                                "digest as a real before_sha256")
            else:
                self.fail(f"candidate: unknown before_policy {policy!r} for {name}")
        if not verify_asset_bytes:
            return rows
        hashed = 0
        for row in rows:
            asset_path = ui.resolve_asset_path(ui.ASSETS, row["asset"])
            self.assertEqual(ui.sha(asset_path.read_bytes()), row["after_sha256"],
                             f"candidate: asset hash mismatch for {row['asset']}")
            hashed += 1
        self.assertEqual(CANDIDATE_LISTING_ROWS, hashed, "candidate: every row bound to asset bytes")
        return rows

    def assert_history_listing(self, listing):
        """历史清单：冻结副本严格 17 行、逐项绑定 == ``ui.LEGACY_MANAGED_TARGETS``（单独校验）。"""
        rows = self.assert_manifest_rows(listing, label="history")
        self.assertEqual(LEGACY_LISTING_ROWS, len(rows), self.history_count_token(rows))
        seen: list[str] = []
        for position, row in enumerate(rows):
            name = self.assert_row_binding(row, bindings=ui.LEGACY_MANAGED_TARGETS,
                                           label="history", position=position)
            self.assertNotIn(name, seen, f"history: row {position} duplicates asset {name!r}")
            seen.append(name)
        self.assertEqual(set(ui.LEGACY_MANAGED_TARGETS), set(seen),
                         "history: frozen copy must cover the whole legacy managed set")
        self.assertEqual(LEGACY_LISTING_ROWS, len(seen), "history: distinct assets")
        self.assertEqual(dict(ui.LEGACY_MANAGED_TARGETS),
                         {row["asset"]: (row["base"], row["relative"]) for row in rows},
                         "history: frozen copy must keep the legacy bindings (row order independent)")
        self.assertEqual(LEGACY_LISTING_ROWS, len(ui.LEGACY_MANAGED_TARGETS),
                         "history: in-source frozen registry must stay the 17-asset snapshot")
        self.assertEqual(CANDIDATE_LISTING_ROWS - LEGACY_LISTING_ROWS,
                         len(ui.TRANSITION_ADDED_TARGETS),
                         "history: the 17 -> 20 transition adds exactly three targets")
        return rows


if __name__ == "__main__":
    unittest.main()
