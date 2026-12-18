"""C11-03 完整 golden path —— **joined20（20 项受管集）口径**。

三份蓝本（全部读过，判定强度一律不降）：
  * ``followup_input/test_c11_golden_path.py`` —— 隔离版蓝本：真实子进程 public CLI、
    一个共享的 20 秒墙钟 deadline、步骤 1~6、副作用反例、``report_sha256`` 自校验。
  * ``integrated_tests/result/test_c11_golden_path.py`` —— 19 项整树适配版：前驱 1.6.30 夹具
    + backends 前驱旧源 + 双临时安装根 + ``--require-ui-lineage``，并把“本地可跑”与
    “仅完整树可跑”拆成两个类。
  * ``integrated_tests/sfx_first/test_c11_golden_path.py`` —— 18 项整树适配版：前驱“缺失面”
    正/负证据对、破坏后复原并复核干净预检（证明拒的是*这个原因*而不是连带噪音）。

本文件的 20 项口径（``joined20/_specs/JOINED20.md`` §1、``combined_20/SPEC.md`` §1）：
  ``TARGETS`` 20、``LEGACY_MANAGED_TARGETS`` 17、``TRANSITION_ADDED_TARGETS`` 三项
  （portal/sfx ``must_be_null``，backends ``bound_predecessor_source``）、
  ``MANAGED_TRANSITION == (17, 20)``；只接受 **17→20**、**17→17**（历史）、**20→20**（稳态），
  拒绝 17→18/17→19/18→20/19→20 的半合并形状；20 项候选（以及形状不可判定的候选）强制绑定
  活动界面前驱，warning 保留 ``不能据此派审``；历史 ``verify_ui_edges`` 入口必须拒绝 20 行候选。

保留的旧断言（“不降”清单，逐条见对应用例）：
  1. **安装事务** —— ``ui.run(...)`` 只经 ``atomic()`` 落盘、dry run 零写入、不留 ``.review-ui-*``；
  2. **回滚** —— 注入故障后新建项被 unlink 撤回、既有项逐字节恢复、第三方并发内容不被覆盖；
  3. **幂等** —— 全量升级后二次 apply 零改动、``restart_monitor_required`` 转 False；
  4. **20 秒** —— ``GOLDEN_DEADLINE_SECONDS = 20`` 墙钟预算，逐用例结束前断言；
  5. **报告自摘要** —— ``report_sha256`` 弹出后按 ``sort_keys``/``separators`` 重算必须相等；
  6. **只读性/副作用反例** —— 预检前后候选源码树逐文件哈希不变、漂移内容不被覆盖；
     完整树步骤 4/5/6 断言 tasks/events 行数不变。

边界（硬）：
  * 被测代码是 **joined20 的 ui/pf**：``joined20/src/xiaoba_agentos/review_ui_install.py`` 与
    ``joined20/scripts/release_preflight.py``（用例断言候选树随附副本与原件逐字节一致，并用
    真实子进程证死 ``review_ui_install``/``release_preflight`` 解析到的就是 joined20 的文件；
    不从 ``result/``、``sfx_first/`` 导入被测模块）。
  * **真实 CLI 子进程**：``[sys.executable, "-B", <joined20/scripts/release_preflight.py>, ...]``
    配 ``env PYTHONPATH=<joined20/src>:<joined20/scripts>:<候选树 src>``。
    **不加 ``-I``**：``-I`` 会忽略 PYTHONPATH，cwd 也不进 ``sys.path``，
    ``import xiaoba_agentos`` 直接失败——那样只剩合成驱动，等于绕过 CLI。
    候选树 src 补进 PYTHONPATH 只为让 ``xiaoba_agentos.release``（散文/运行时分流规则，
    joined20 隔离树未随附）可解析；``xiaoba_agentos`` 是 namespace package 且 ``joined20/src``
    排在最前，因此 ``review_ui_install``/``repo_paths`` 仍解析到 joined20。
  * **不做真实安装**：受管目标、前驱发布包、候选源码树全部只建在
    ``joined20/_artifacts/t4/<唯一运行名>/`` 下的合成树里；真实 ``工具/小八监看``、真实工程目录、
    真实发布目录一律不读不写。不联网、不装依赖、不改环境、不 git 写、不起服务、不碰
    9878/8799/8890-8893；标准库 only，``sys.dont_write_bytecode = True``，不产生 ``__pycache__``/``.pyc``。
  * **产物不自动删除**（主控 2026-12-16 修正）：不用 ``TemporaryDirectory``，每次运行一个唯一目录
    并**保留**，目录内写 ``RUN.txt`` 记录 run id / 时间 / 被测树 / 用例，供事后取证；
    本文件不删除任何文件（用例内“复原”只撤销它自己刚种下的那一个篡改文件）。

装载位置：工程 ``tests/test_c11_golden_path.py``（``CANDIDATE`` 未设 env 时取 ``parents[1]``，
即 joined20 根）。本地自证：

    python3 -I -B joined20/tests/test_c11_golden_path.py LocalGoldenPathTests   # 全绿
    python3 -I -B joined20/tests/test_c11_golden_path.py                        # 含完整树类，如实红

``GoldenPathTest``（蓝本原步骤 1~6）依赖 ``xiaoba_agentos.cli``/``store``/``config``、
``tests/fixtures_review``、``scripts/submit_release_acceptance.py``——joined20 隔离树未随附这些
输入，**仅完整树可跑**，本工作区里它如实报错：不删用例、不 skip、不放宽断言、不伪装通过
（``integrated_tests/_specs/COMMON.md`` §6）。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

# -I 下脚本目录不进 sys.path：被测树的路径由本文件自己注入（蓝本同规则）。
sys.dont_write_bytecode = True

CANDIDATE = Path(os.environ.get("XBA_INTEGRATED_CANDIDATE")
                 or Path(__file__).resolve().parents[1]).resolve()
for _missing in ("src/xiaoba_agentos/review_ui_install.py",
                 "src/xiaoba_agentos/repo_paths.py",
                 "scripts/release_preflight.py",
                 "scripts/create_manifest.py",
                 "src/xiaoba_agentos/review_ui_assets/manifest.json"):
    if not (CANDIDATE / _missing).is_file():
        raise SystemExit(
            f"候选树不完整，缺少 {_missing}：{CANDIDATE}\n"
            "完整树里本文件应放在 <工程>/tests/；本地请设 XBA_INTEGRATED_CANDIDATE 指向候选树根。")

for _path in (str(CANDIDATE / "src"), str(CANDIDATE / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from xiaoba_agentos import review_ui_install as ui  # noqa: E402
import release_preflight as pf  # noqa: E402

TARGETS = ui.TARGETS
LEGACY = ui.LEGACY_MANAGED_TARGETS
ADDED = ui.TRANSITION_ADDED_TARGETS
MONITOR_SOURCES = ui.MONITOR_ASSET_SOURCES

PY = sys.executable
GOLDEN_DEADLINE_SECONDS = 20

# §4.3 口径（只增不减）：零 legacy 守卫 walk `REPO_ROOT/{development,monitor,scripts}`；
# dev-worktree 形状里 CANDIDATE 本身就在 `development/` 内，保留式产物根不能落在扫描树里。
SCAN_SUBTREES = ("development", "monitor", "scripts")
REPO_ROOT = CANDIDATE.parents[1]


def _artifact_base():
    for _name in SCAN_SUBTREES:
        _base = REPO_ROOT / _name
        if str(CANDIDATE) == str(_base) or str(CANDIDATE).startswith(str(_base) + os.sep):
            return REPO_ROOT / "_c11_artifacts" / "t4"      # 扫描树外（仓库根直属）
    return CANDIDATE / "_artifacts" / "t4"                  # 隔离/整树形状：本就在扫描树外


ARTIFACT_ROOT = _artifact_base()
SOURCE_VERSION = "1.6.31"         # 合成候选树的版本；只写产物树，不动真实清单/版本
PREDECESSOR_VERSION = "v1.6.30"   # 冻结前驱：真实 17 项受管集
PREDECESSOR_UI_KEY = "src/xiaoba_agentos/review_ui_assets/manifest.json"
PREDECESSOR_BACKENDS_KEY = "src/xiaoba_monitor_shared/monitor_core/modules/backends.py"
PREDECESSOR_FIXTURE = Path("tests/fixtures/review-ui-v1.6.30.json")
PREDECESSOR_BACKENDS_FIXTURE = Path("tests/fixtures/v1630/monitor_core/modules/backends.py")
UI_ASSET_DIR = Path("src/xiaoba_agentos/review_ui_assets")
NEW_TARGETS = ("monitor_portal.py", "monitor_sfx.py")   # 17→20 里前驱三处缺失的两个新建目标
UPGRADED_ADDITION = "monitor_backends.py"               # bound_predecessor_source：按升级处理
ADDITION_ORDER = ["monitor_backends.py", "monitor_portal.py", "monitor_sfx.py"]

# §4.2 修订（REPORT §4.2，三处 pin 只增不减）：**不可变历史 17 项 ≠ 候选 20 项**，
# 是两个不同对象、两条独立校验：
#   * 前驱 17 项只从 `tests/fixtures/review-ui-v1.6.30.json` 取（夹具），逐项绑定必须等于
#     `LEGACY_MANAGED_TARGETS`；夹具允许重新序列化，但逐行绑定与逐行摘要必须等于冻结的
#     3A v1.6.30 清单（规范化内容摘要 = ``LEGACY_LISTING_DIGEST``）。
#   * 候选 20 项只从候选树随附的 `src/xiaoba_agentos/review_ui_assets/manifest.json` 取，
#     逐项绑定必须等于 `TARGETS`；它的摘要只能来自候选树自己的清单。
#   * 两者互斥：候选清单逐字节等于冻结前驱（``ccc69cd3…``）或内容等于 17 项前驱时必须红；
#     数量只能精确 17 / 20，不得任选其一通过。
LEGACY_SHIPPED_SHA256 = "ccc69cd3784a06e6dca774ecf60df1dedd9efdde9268eb2c6dde8c346a0efef1"
LEGACY_LISTING_DIGEST = "513be6dd265fb425ca57fbd025a5997a05c217483bb4e518b3aa91e4c4fbe76f"

# 冻结 17 项快照的独立副本：LEGACY_MANAGED_TARGETS 若被重定向，这里就会分歧。
LEGACY_LITERALLY = {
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

# joined20 隔离树未随附 xiaoba_agentos.release（真实完整树里有）。补进候选树 src 只为让
# create_manifest.split_manifest_entries 的散文/运行时分流规则可解析，语义与真实规则一致。
RELEASE_STUB = (
    '"""TEST-ONLY stand-in for xiaoba_agentos.release (absent from the joined20 tree)."""\n'
    "\n\n"
    "def is_prose_doc_path(rel_path: str) -> bool:\n"
    '    text = str(rel_path)\n'
    '    return text.endswith(".md") or text.startswith("docs/")\n'
)


LISTING_FIELDS = ("asset", "base", "relative", "before_sha256", "after_sha256")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def listing_digest(rows) -> str:
    """清单的规范化内容摘要：逐行绑定 + 逐行摘要一起钉死，与序列化风格无关。"""
    canonical = [{key: row[key] for key in LISTING_FIELDS} for row in rows]
    canonical.sort(key=lambda row: row["asset"])
    return sha(json.dumps(canonical, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":")).encode("utf-8"))


def listing_bytes(rows) -> bytes:
    return json.dumps({"version": 1, "files": rows}, ensure_ascii=False,
                      indent=2).encode("utf-8")


def new_bytes(asset: str) -> bytes:
    # 合成载荷写成合法 Python 注释：候选树里的 .py 资产会被 check_syntax_and_bytecode 解析。
    return ("# joined20 c11 candidate asset " + asset + "\n").encode()


def old_bytes(asset: str) -> bytes:
    return ("# v1.6.30 installed " + asset + "\n").encode()


def predecessor_backends_bytes() -> bytes:
    """前驱包里的 backends 旧源：完整树用真实夹具，本地用确定性合成字节。"""
    fixture = CANDIDATE / PREDECESSOR_BACKENDS_FIXTURE
    if fixture.is_file() and not fixture.is_symlink():
        return fixture.read_bytes()
    return b"# v1.6.30 predecessor monitor_core/modules/backends.py\n"


def write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _run(args, env, cwd, timeout):
    """真实子进程：**不得加 -I**（-I 忽略 PYTHONPATH 且 cwd 不入 sys.path）。"""
    return subprocess.run(
        [PY, "-B", *args], env=env, cwd=str(cwd), capture_output=True, text=True, timeout=timeout
    )


def _json(proc, which):
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:  # pragma: no cover - diagnostic aid only
        raise AssertionError(
            f"{which} 未输出 JSON（rc={proc.returncode}）：\n"
            f"stdout tail: {proc.stdout[-2000:]}\nstderr tail: {proc.stderr[-2000:]}")


def make_rows(before_of):
    """按候选资产字节生成 20 行清单（顺序稳定：sorted(TARGETS)）。"""
    return [{"asset": asset, "base": TARGETS[asset][0], "relative": TARGETS[asset][1],
             "before_sha256": before_of(asset), "after_sha256": sha(new_bytes(asset))}
            for asset in sorted(TARGETS)]


def transition_before_of(predecessor_after, backends_digest):
    """17→20 的正验前值：17 项链到前驱 after，backends 绑前驱源摘要，portal/sfx 必须 null。"""
    def before_of(asset):
        if asset in predecessor_after:
            return predecessor_after[asset]
        if asset == UPGRADED_ADDITION:
            return backends_digest
        if asset in ADDED:
            return None
        raise AssertionError(f"未知受管目标，既不在 17 项快照也不是三项新增：{asset}")
    return before_of


def steady_before_of(predecessor_after, backends_digest):
    """20→20 稳态前值：每一行的 before 都是前驱同一行的 after（三项新增也已受管）。"""
    return lambda asset: sha(new_bytes(asset))


class _GoldenTreeMixin:
    """两个用例类共用的产物树装配（不继承 TestCase，避免被当成空用例收集）。

    全部落在 ``joined20/_artifacts/t4/<唯一运行名>/`` 下，测完**不删除**。
    """

    def setUp(self):
        started = time.monotonic()
        self.started = started
        self.deadline = started + GOLDEN_DEADLINE_SECONDS
        self.results = {}
        test_name = getattr(self, "_testMethodName", "case") or "case"
        stamp = time.strftime("%Y%m%dT%H%M%S", time.localtime())
        base_name = f"run-{stamp}-{os.getpid()}-{test_name}"
        self.run_dir = ARTIFACT_ROOT / base_name
        suffix = 0
        while self.run_dir.exists():      # 同一秒内的同名重跑：递增后缀，绝不覆盖、绝不删
            suffix += 1
            self.run_dir = ARTIFACT_ROOT / f"{base_name}-{suffix}"
        self.run_dir.mkdir(parents=True)
        self.assertTrue(str(self.run_dir).startswith(str(ARTIFACT_ROOT) + os.sep),
                        f"产物必须落在 {ARTIFACT_ROOT} 下：{self.run_dir}")
        self.run_name = self.run_dir.name
        write(self.run_dir / "RUN.txt", (
            f"run\t{self.run_name}\n"
            f"started_local\t{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime())}\n"
            f"candidate\t{CANDIDATE}\n"
            f"test\t{type(self).__name__}.{test_name}\n"
            "contents\tcandidate/（20 项候选+前驱发布包）/ install-project/ / install-assistant/"
            " / install-assets/ / runtime/\n"
            "note\tjoined20 c11 golden path 合成产物树；真实 CLI 子进程不带 -I。\n"
            "policy\t产物保留，不自动删除；本文件不删任何文件。\n"
        ).encode("utf-8"))
        print(f"[joined20-c11] artifacts: {self.run_dir}", flush=True)
        self.predecessor_digest = None
        self.roots = None
        self.predecessor_ui_source = None
        self.listing_evidence = {}
        self.predecessor_validated_rows = 0
        self.candidate_validated_rows = 0
        self.assert_artifact_root_outside_scan_tree()

    def _remaining(self):
        return max(1.0, self.deadline - time.monotonic())

    def assert_within_budget(self, label):
        elapsed = time.monotonic() - self.started
        self.assertLess(elapsed, GOLDEN_DEADLINE_SECONDS,
                        f"{label} 超出 20 秒墙钟预算：{elapsed:.2f}s")

    def assert_artifact_root_outside_scan_tree(self):
        """新增断言（只增不减）：保留式产物根不得落在被扫描子树内。"""
        inside = [str(base) for base in (REPO_ROOT / name for name in SCAN_SUBTREES)
                  if str(ARTIFACT_ROOT) == str(base)
                  or str(ARTIFACT_ROOT).startswith(str(base) + os.sep)]
        self.assertEqual([], inside,
                         f"产物根落在被扫描子树内：{ARTIFACT_ROOT}（命中 {inside}）；"
                         f"扫描树是 REPO_ROOT/{{{','.join(SCAN_SUBTREES)}}}，"
                         "产物根必须在扫描树外（dev-worktree 形状用 REPO_ROOT/_c11_artifacts/t4）")
        scanned_candidate = any(str(CANDIDATE).startswith(str(REPO_ROOT / name) + os.sep)
                                for name in SCAN_SUBTREES)
        if scanned_candidate:
            stale = CANDIDATE / "_artifacts"
            self.assertFalse(stale.exists(),
                             f"扫描树内出现 c11 产物根：{stale}（旧写法把产物留在 CANDIDATE 下，"
                             "会被 §4.3 的零 legacy 守卫扫进）。产物根必须移到扫描树外。")

    def record_listing(self, kind, *, source, data, rows):
        """逐条记录两侧对象的校验明细与哈希（各自独立，写进本次运行的 LISTINGS.json）。"""
        self.listing_evidence[kind] = {
            "source": source,
            "file_sha256": sha(data),
            "listing_digest": listing_digest(rows),
            "rows": len(rows),
            "assets": sorted(row["asset"] for row in rows),
            "frozen_predecessor": {
                "bytes": LEGACY_SHIPPED_SHA256,
                "content": LEGACY_LISTING_DIGEST,
            },
        }
        write(self.run_dir / "LISTINGS.json",
              json.dumps(self.listing_evidence, ensure_ascii=False, indent=2,
                         sort_keys=True).encode("utf-8"))

    # -- 输入①：前驱 17 项（不可变历史）——只从夹具取，缺夹具就显式红 -----------
    def predecessor_fixture(self):
        fixture = CANDIDATE / PREDECESSOR_FIXTURE
        if fixture.is_symlink():
            raise AssertionError(f"前驱夹具不符：{fixture} 是软链，不是普通文件")
        if not fixture.is_file():
            raise AssertionError(
                f"前驱夹具缺失：{PREDECESSOR_FIXTURE} 不在候选树 {CANDIDATE} 里。"
                "前驱 17 项只能取自该夹具（REPORT §4.2）：不得回落到候选树随附清单，"
                "更不得用 20 行候选顶替；请把冻结的 v1.6.30 17 行清单装进夹具后重跑。")
        return fixture

    def predecessor_ui_manifest(self):
        data = self.predecessor_fixture().read_bytes()
        payload = self.assert_predecessor_listing(data, source="fixture")
        self.predecessor_ui_source = "fixture"
        return data, payload

    def assert_predecessor_listing(self, data, *, source):
        """历史 17 项独立校验：精确 17 行 + 逐项绑定 == LEGACY + 冻结内容摘要。"""
        payload = json.loads(data.decode("utf-8"))
        self.assertIs(type(payload), dict, f"前驱清单（{source}）不符：顶层不是 JSON 对象")
        self.assertEqual(1, payload.get("version"),
                         f'前驱清单（{source}）不符：不是 {{"version":1,...}}')
        rows = payload.get("files")
        self.assertIs(type(rows), list, f"前驱清单（{source}）不符：files 不是数组")
        self.assertEqual(17, len(rows),
                         f"前驱清单（{source}）必须是精确的 17 行冻结历史，实际 {len(rows)} 行")
        names = []
        for position, row in enumerate(rows):
            self.assertIs(type(row), dict, f"前驱清单（{source}）第 {position} 行不是对象")
            self.assertIn("asset", row, f"前驱清单（{source}）第 {position} 行缺 asset")
            names.append(row["asset"])
        self.assertEqual(sorted(LEGACY), sorted(names),
                         f"前驱清单（{source}）资产集合与 LEGACY_MANAGED_TARGETS 不一致："
                         f"missing={sorted(set(LEGACY) - set(names))}"
                         f" extra={sorted(set(names) - set(LEGACY))}")
        for row in rows:
            self.assertEqual(LEGACY[row["asset"]], (row["base"], row["relative"]),
                             f"前驱清单（{source}）绑定被重定向：{row['asset']}")
            self.assertTrue(ui.is_sha256(row["after_sha256"]),
                            f"前驱清单（{source}）after 非法：{row['asset']}")
            before = row["before_sha256"]
            self.assertTrue(before is None or ui.is_sha256(before),
                            f"前驱清单（{source}）before 非法：{row['asset']}")
        self.assertEqual(LEGACY_LISTING_DIGEST, listing_digest(rows),
                         f"前驱清单（{source}）内容摘要不符：17 行绑定/摘要已不是冻结的 "
                         "v1.6.30 清单（夹具可以重新序列化，逐行绑定与摘要不许变）")
        self.predecessor_validated_rows = len(rows)
        self.record_listing("predecessor", source=source, data=data, rows=rows)
        return payload

    # -- 输入②：候选 20 项——只从候选树随附清单取 ------------------------------
    def candidate_shipped_manifest(self):
        path = CANDIDATE / UI_ASSET_DIR / "manifest.json"
        if path.is_symlink() or not path.is_file():
            self.fail(f"候选清单缺失或不是普通文件：{path}"
                      "（候选 20 项必须取候选树随附的 review_ui_assets/manifest.json）")
        data = path.read_bytes()
        payload = self.assert_candidate_listing(data, source=str(path))
        return data, payload

    def assert_candidate_listing(self, data, *, source):
        """候选 20 项独立校验：精确 20 行 + 逐项绑定 == TARGETS + 与前驱互斥 + 摘要形状。"""
        payload = json.loads(data.decode("utf-8"))
        self.assertIs(type(payload), dict, f"候选清单（{source}）不符：顶层不是 JSON 对象")
        self.assertEqual(1, payload.get("version"),
                         f'候选清单（{source}）不符：不是 {{"version":1,...}}')
        rows = payload.get("files")
        self.assertIs(type(rows), list, f"候选清单（{source}）不符：files 不是数组")
        names = [row.get("asset") if type(row) is dict else None for row in rows]
        # 反例①：候选清单就是冻结前驱（逐字节 == ccc69cd3…）→ 用前驱冒充候选。
        self.assertNotEqual(
            LEGACY_SHIPPED_SHA256, sha(data),
            f"候选清单仍是 17 行前驱：{source} 逐字节等于冻结的 ccc69cd3…（c11 随附清单）。"
            "候选 20 项必须取候选树随附清单，不得用前驱冒充候选")
        # 反例②：内容（绑定 + 逐行摘要）与 17 项历史同一份 → 同样是被顶替。
        try:
            candidate_content = listing_digest(rows)
        except (KeyError, TypeError) as exc:
            self.fail(f"候选清单（{source}）缺字段，无法计算内容摘要：{exc!r}")
        self.assertNotEqual(
            LEGACY_LISTING_DIGEST, candidate_content,
            f"候选清单仍是 17 行前驱：{source} 的内容与冻结的 v1.6.30 清单同一份，"
            "不得用前驱冒充候选")
        missing = sorted(set(TARGETS) - set(names))
        extra = sorted(set(names) - set(TARGETS))
        # 反例③：19 行 / 21 行 / 任何非 20 行 → 红到行数与缺失/多项。
        self.assertEqual(20, len(rows),
                         f"候选清单（{source}）必须是精确的 20 行候选，实际 {len(rows)} 行；"
                         f"missing={missing} extra={extra}")
        self.assertEqual(sorted(TARGETS), sorted(names),
                         f"候选清单（{source}）资产集合与 20 项注册表不一致："
                         f"missing={missing} extra={extra}")
        try:
            self.assertTrue(ui.validate_transition_manifest(rows))
        except ValueError as exc:
            self.fail(f"候选清单（{source}）未通过 20 项结构契约：{exc}")
        self.candidate_validated_rows = len(rows)
        self.record_listing("candidate", source=source, data=data, rows=rows)
        return payload

    # -- 候选源码树 + 前驱发布包 + 双安装根 -----------------------------------
    def build_candidate_tree(self, *, rows_builder, predecessor_shape="17"):
        """组装候选源码树/前驱发布包/双安装根；``rows_builder(prev_after, backends_digest)``
        决定 20 行清单的 before 前值，``predecessor_shape`` 决定前驱包是 17 项还是 20 项。"""
        tree = self.run_dir / "candidate"
        (tree / "docs").mkdir(parents=True, exist_ok=True)
        (tree / "scripts").mkdir(parents=True, exist_ok=True)
        assets = tree / UI_ASSET_DIR
        assets.mkdir(parents=True, exist_ok=True)
        write(tree / "README.md", b"# joined20 c11 golden path fixture\n")
        write(tree / "pyproject.toml", f'version = "{SOURCE_VERSION}"\n'.encode("utf-8"))
        write(tree / ".gitignore", b"")
        write(tree / "CAPABILITY.json", b"{}\n")
        for rel in ("src/xiaoba_agentos/review_ui_install.py", "src/xiaoba_agentos/repo_paths.py",
                    "scripts/create_manifest.py", "scripts/release_preflight.py"):
            shutil.copyfile(CANDIDATE / rel, write(tree / rel, b""))
        write(tree / "src/xiaoba_agentos/release.py", RELEASE_STUB.encode("utf-8"))

        predecessor_ui_bytes, predecessor_payload = self.predecessor_ui_manifest()
        backends = predecessor_backends_bytes()
        backends_digest = sha(backends)

        releases = self.run_dir / "install-project" / ".runtime" / "releases"
        pkg = releases / "fixture" / "agentos"
        declared = {}
        if predecessor_shape == "17":
            previous_rows = predecessor_payload["files"]
            write(pkg / PREDECESSOR_UI_KEY, predecessor_ui_bytes)
            write(pkg / PREDECESSOR_BACKENDS_KEY, backends)   # 前驱里只是普通 monitor 源
            declared[PREDECESSOR_UI_KEY] = sha(predecessor_ui_bytes)
            declared[PREDECESSOR_BACKENDS_KEY] = backends_digest
        else:
            # 20→20 稳态：前驱发布包已是 20 项受管集（backends 已入清单，portal/sfx 已受管）。
            previous_rows = make_rows(lambda asset: sha(old_bytes(asset)))
            write(pkg / PREDECESSOR_UI_KEY,
                  json.dumps({"version": 1, "files": previous_rows},
                             ensure_ascii=False, indent=2).encode("utf-8"))
            write(pkg / PREDECESSOR_BACKENDS_KEY, backends)
            declared[PREDECESSOR_UI_KEY] = sha((pkg / PREDECESSOR_UI_KEY).read_bytes())
            declared[PREDECESSOR_BACKENDS_KEY] = backends_digest
        write(pkg / "SOURCE_MANIFEST.json", json.dumps({"algorithm": "sha256", "files": declared}).encode())
        self.predecessor_digest = sha((pkg / "SOURCE_MANIFEST.json").read_bytes())
        write(releases / "index.json", json.dumps({
            "current_release": PREDECESSOR_VERSION,
            "releases": [{"version": PREDECESSOR_VERSION, "path": "fixture"}]}).encode())
        write(tree / "docs/DEPLOYMENT.json", json.dumps(
            {"schema_version": 1, "from_source_manifest_sha256": self.predecessor_digest,
             "steps": []}).encode("utf-8"))

        for asset in TARGETS:
            write(assets / asset, new_bytes(asset))
        predecessor_after = {row["asset"]: row["after_sha256"] for row in previous_rows}
        rows = make_rows(rows_builder(predecessor_after, backends_digest))
        self.write_candidate_manifest(tree, rows)
        self.regenerate_source_manifest(tree)

        roots = {"project": self.run_dir / "install-project",
                 "assistant": self.run_dir / "install-assistant"}
        self.roots = roots
        self.seed_roots(roots, target="new")
        return {"tree": tree, "assets": assets, "pkg": pkg, "releases": releases,
                "roots": roots, "rows": rows, "predecessor_after": predecessor_after,
                "backends_digest": backends_digest, "predecessor_rows": previous_rows,
                "predecessor_shape": predecessor_shape}

    def write_candidate_manifest(self, tree, rows):
        write(tree / UI_ASSET_DIR / "manifest.json", listing_bytes(rows))

    def read_candidate_rows(self, tree):
        return json.loads((tree / UI_ASSET_DIR / "manifest.json")
                          .read_text(encoding="utf-8"))["files"]

    @staticmethod
    def row(rows, asset):
        return next(item for item in rows if item["asset"] == asset)

    def regenerate_source_manifest(self, tree):
        """用真实打包工具（joined20/scripts/create_manifest.py）重算候选树源码清单。"""
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1",
                   PYTHONPATH=f"{CANDIDATE / 'src'}:{CANDIDATE / 'scripts'}")
        gen = _run(["-c",
                    "import json,sys; from pathlib import Path; sys.path.insert(0,'scripts');"
                    "from create_manifest import collect_entries;"
                    "print(json.dumps({'algorithm':'sha256','files':collect_entries(Path('.'))}))"],
                   env, tree, self._remaining())
        self.assertEqual(0, gen.returncode, gen.stderr)
        write(tree / "SOURCE_MANIFEST.json", gen.stdout.strip().encode("utf-8") + b"\n")

    def seed_roots(self, roots, *, target="new", drift=None):
        """双安装根按候选字节（new）/前驱态（old）预置；``drift`` 指定注入漂移的资产。"""
        for asset in TARGETS:
            base, relative = TARGETS[asset]
            path = roots[base] / relative
            if asset == drift:
                write(path, b"")
                path.write_text("TEST unexpected drift", encoding="utf-8")
                continue
            if target == "old" and asset in NEW_TARGETS:
                if path.exists():
                    path.unlink()        # 17→20 的起点：两个新建目标本就不存在
                path.parent.mkdir(parents=True, exist_ok=True)
                continue
            write(path, new_bytes(asset) if target == "new" else old_bytes(asset))

    def sync_deployment(self, tree):
        """DEPLOYMENT 绑定前驱摘要（改过前驱就要同步，否则失败原因会被 stale 噪音污染）。"""
        write(tree / "docs/DEPLOYMENT.json", json.dumps(
            {"schema_version": 1, "from_source_manifest_sha256": self.predecessor_digest,
             "steps": []}).encode("utf-8"))

    # -- 真实 CLI -------------------------------------------------------------
    def pythonpath(self, tree):
        # joined20/src 必须排最前：xiaoba_agentos 是 namespace package，顺序决定
        # review_ui_install 解析到 joined20（被测代码）；候选树 src 只补 xiaoba_agentos.release。
        return os.pathsep.join([str(CANDIDATE / "src"), str(CANDIDATE / "scripts"), str(tree / "src")])

    def cli_env(self, tree):
        return dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=self.pythonpath(tree))

    def run_preflight(self, tree, *, bind=True, required=True, extra=()):
        args = [str(CANDIDATE / "scripts" / "release_preflight.py"),
                "--agentos-root", str(tree), "--expected-version", SOURCE_VERSION]
        if bind:
            args += ["--predecessor-sha256", self.predecessor_digest]
        if self.roots is not None:
            args += ["--project", str(self.roots["project"]),
                     "--assistant", str(self.roots["assistant"])]
        if required:
            args.append("--require-ui-lineage")
        args += ["--reviewer", "rev-1", *extra]
        proc = _run(args, self.cli_env(tree), CANDIDATE, self._remaining())
        return proc, _json(proc, "release_preflight")

    def assert_clean_preflight(self, tree, label, *, mode="17->20", verified_count=20,
                               count=17, additions=None):
        proc, report = self.run_preflight(tree)
        self.assertEqual(0, proc.returncode, proc.stdout[-1500:] + proc.stderr[-1500:])
        self.assertTrue(report["ok"], json.dumps(report["issues"], ensure_ascii=False))
        lineage = report["checks"]["ui_lineage"]
        self.assertIs(True, lineage["verified"], json.dumps(lineage, ensure_ascii=False))
        self.assertEqual("pre_switch", lineage["scope"])
        self.assertEqual(mode, lineage["mode"])
        self.assertEqual(count, lineage["count"])
        self.assertEqual(verified_count, lineage["verified_count"])
        self.assertEqual({"from": count, "to": 20},
                         {"from": lineage["from"], "to": lineage["to"]})
        if additions is not None:
            self.assertEqual(additions, lineage["additions"])
        self.assertEqual(PREDECESSOR_VERSION, lineage["version"])
        self.assertEqual(self.predecessor_digest, lineage["bound_predecessor_sha256"])
        ui_manifest = report["checks"]["ui_manifest"]
        self.assertEqual(20, ui_manifest["expected_rows"])
        self.assertEqual(20, ui_manifest["actual_rows"])
        self.assertEqual("ok", ui_manifest["reverse"])
        self.assertEqual(sorted(TARGETS), sorted(ui_manifest["forward"]))
        self.assertNotIn(False, list(ui_manifest["forward"].values()))
        registry = report["checks"]["projection_registry"]
        self.assertTrue(registry["ok"], json.dumps(registry, ensure_ascii=False))
        self.assertEqual([17, 20], registry["managed_transition"])
        self.assertEqual(17, registry["projections"])
        self.assertEqual(17, registry["monitor_sources"])
        self.assertEqual(20, registry["targets"])
        source = report["checks"]["source_manifest"]
        self.assertTrue(source["fresh"], json.dumps(source["changed"], ensure_ascii=False))
        self.assertEqual([], source["changed"])
        self.assert_report_self_summary(json.loads(json.dumps(report)))
        self.results[label] = True
        return report

    def assert_refused_for(self, tree, token, label):
        """拒的是*这个原因*：rc=1、专属 code、error 含 token，且不含 stale/deployment 噪音。"""
        proc, report = self.run_preflight(tree)
        self.assertEqual(1, proc.returncode, proc.stdout[-1500:] + proc.stderr[-1500:])
        self.assertFalse(report["ok"])
        self.assertIs(False, report["checks"]["ui_lineage"]["verified"])
        self.assertIn(token, str(report["checks"]["ui_lineage"].get("error", "")))
        codes = [issue["code"] for issue in report["issues"]]
        self.assertIn("ui_predecessor_mismatch", codes)
        self.assertEqual([], report["checks"]["source_manifest"]["changed"],
                         "失败原因不能是源码清单过期")
        self.assertNotIn("deployment_predecessor_mismatch", codes,
                         "失败原因不能是 DEPLOYMENT 绑定过期")
        self.assert_report_self_summary(report)
        self.results[label] = True
        return report

    def assert_report_self_summary(self, report):
        """旧断言 5：报告自摘要（report_sha256 弹出后按同一规则重算必须相等）。"""
        claimed = report.pop("report_sha256")
        self.assertTrue(ui.is_sha256(claimed), f"report_sha256 不是 sha256：{claimed!r}")
        self.assertEqual(claimed, sha(json.dumps(
            report, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")))

    def tree_fingerprint(self, root):
        return {p.relative_to(root).as_posix(): sha(p.read_bytes())
                for p in sorted(Path(root).rglob("*")) if p.is_file()}

    def assert_no_bytecode(self):
        junk = [str(p) for p in ARTIFACT_ROOT.rglob("*")
                if p.name == "__pycache__" or p.suffix in {".pyc", ".pyo"}]
        self.assertEqual([], junk, "子进程必须带 -B / PYTHONDONTWRITEBYTECODE=1，不得留字节码")


class LocalGoldenPathTests(_GoldenTreeMixin, unittest.TestCase):
    """本地可全跑的 20 项 golden path：真实 joined20 CLI + 真实 ui 事务，全在产物树里。"""

    # -- 0. 被测代码就是 joined20 的 ui/pf（真实子进程证明解析顺序） ------------
    def test_code_under_test_resolves_to_joined20_ui_and_pf(self):
        self.build_candidate_tree(rows_builder=transition_before_of)
        code = ("import json; import xiaoba_agentos.review_ui_install as ui;"
                "import release_preflight as pf; import create_manifest as cm;"
                "import xiaoba_agentos.release as rel;"
                "print(json.dumps({'ui': ui.__file__, 'pf': pf.__file__, 'cm': cm.__file__,"
                " 'release': rel.__file__, 'targets': len(ui.TARGETS),"
                " 'legacy': len(ui.LEGACY_MANAGED_TARGETS),"
                " 'transition': list(ui.MANAGED_TRANSITION),"
                " 'added': sorted(ui.TRANSITION_ADDED_TARGETS)}))")
        proc = _run(["-c", code], self.cli_env(self.run_dir / "candidate"), CANDIDATE, self._remaining())
        self.assertEqual(0, proc.returncode, proc.stderr)
        payload = _json(proc, "import probe")
        self.assertEqual(str(CANDIDATE / "src/xiaoba_agentos/review_ui_install.py"),
                         str(Path(payload["ui"]).resolve()))
        self.assertEqual(str(CANDIDATE / "scripts/release_preflight.py"),
                         str(Path(payload["pf"]).resolve()))
        self.assertEqual(str(CANDIDATE / "scripts/create_manifest.py"),
                         str(Path(payload["cm"]).resolve()))
        # release.py 只能来自候选树 src（隔离树没有它）或 CANDIDATE/src（完整树自带），
        # 不得来自别处——它只服务 create_manifest 的散文/运行时分流，不参与被测判定。
        self.assertIn(str(Path(payload["release"]).resolve()),
                      {str(CANDIDATE / "src/xiaoba_agentos/release.py"),
                       str(self.run_dir / "candidate/src/xiaoba_agentos/release.py")})
        self.assertEqual(20, payload["targets"])
        self.assertEqual(17, payload["legacy"])
        self.assertEqual([17, 20], payload["transition"])
        self.assertEqual(ADDITION_ORDER, payload["added"])
        for rel in ("src/xiaoba_agentos/review_ui_install.py", "src/xiaoba_agentos/repo_paths.py",
                    "scripts/create_manifest.py", "scripts/release_preflight.py"):
            self.assertEqual(sha((CANDIDATE / rel).read_bytes()),
                             sha((self.run_dir / "candidate" / rel).read_bytes()),
                             f"候选树随附的 {rel} 与 joined20 原件分歧")
        self.assert_no_bytecode()
        self.assert_within_budget("被测代码解析自证")

    # -- A. 注册表 / 形状 / 历史入口守卫 -------------------------------------
    def test_registry_is_the_frozen_17_to_20_transition(self):
        self.assertEqual(20, len(TARGETS))
        self.assertEqual(17, len(LEGACY))
        self.assertEqual(3, len(ADDED))
        self.assertEqual((17, 20), ui.MANAGED_TRANSITION)
        self.assertEqual(LEGACY_LITERALLY, LEGACY, "17 项冻结快照被改：路径或集合分歧")
        self.assertEqual(set(LEGACY) | set(ADDED), set(TARGETS),
                         "20 项 != 17 项冻结快照 ∪ 三项新增（JOINED20 §2.7 红线）")
        self.assertEqual({a: LEGACY[a] for a in LEGACY}, {a: TARGETS[a] for a in LEGACY},
                         "legacy 绑定在 20 项注册表里被重定向")
        for asset, spec in ADDED.items():
            self.assertEqual(TARGETS[asset], tuple(spec["target"]), f"{asset} 过渡绑定与 TARGETS 分歧")
        self.assertEqual("bound_predecessor_source",
                         ADDED[UPGRADED_ADDITION]["before_policy"])
        self.assertEqual((PREDECESSOR_BACKENDS_KEY,),
                         tuple(ADDED[UPGRADED_ADDITION]["predecessor_source_keys"]))
        for asset in NEW_TARGETS:
            self.assertEqual("must_be_null", ADDED[asset]["before_policy"])
            self.assertEqual((), tuple(ADDED[asset]["predecessor_source_keys"]))
            for key in ADDED[asset]["predecessor_absent_keys"]:
                self.assertTrue(key.startswith("src/"), f"缺失面键必须树内相对路径：{key}")
        self.assertEqual(17, len(MONITOR_SOURCES))
        for asset in ADDED:
            self.assertIn(asset, MONITOR_SOURCES, f"{asset} 缺少单一源登记")
        self.assert_within_budget("注册表契约")

    def test_historical_edge_check_cannot_validate_the_20_item_candidate(self):
        # 候选 20 项取候选树随附清单；前驱 17 项取夹具（REPORT §4.2，两条独立校验）。
        proposed = self.candidate_shipped_manifest()[1]["files"]
        predecessor = self.predecessor_ui_manifest()[1]["files"]
        self.assertEqual(20, self.candidate_validated_rows)
        self.assertEqual(17, self.predecessor_validated_rows)
        self.assertEqual(20, len(proposed))
        self.assertEqual(17, len(predecessor))
        with self.assertRaisesRegex(
                ValueError, r"legacy 17->17 edge check cannot validate the 20-item candidate"):
            pf.verify_ui_edges(predecessor, proposed)
        with self.assertRaisesRegex(ValueError, "cannot validate"):
            pf.verify_ui_edges(proposed, proposed)      # 20 行候选从任一侧进来都要拒
        # 历史 17→17 仍可用：同集合逐行成链（before == 前驱 after）时必须放行。
        paired = [{**row, "before_sha256": row["after_sha256"]} for row in predecessor]
        self.assertIsNone(pf.verify_ui_edges(paired, paired))
        self.assertEqual(17, len(paired))
        self.assert_within_budget("历史入口守卫")

    def test_half_merged_shapes_are_refused(self):
        """17→18 / 17→19 / 18→20 / 19→20 都不是合并口径：逐项拒到具体 token。

        两侧对象各自取源（REPORT §4.2）：前驱 17 行 = 夹具；候选 20 行 = 候选树随附清单。
        """
        legacy_bytes, legacy_payload = self.predecessor_ui_manifest()
        legacy_rows = legacy_payload["files"]
        base_rows = self.candidate_shipped_manifest()[1]["files"]
        self.assertEqual(17, len(legacy_rows))
        self.assertEqual(20, len(base_rows))
        pkg = self.run_dir / "pkg"          # half-merge 负例的最小前驱基座（不参与其它用例）
        pkg.mkdir(parents=True, exist_ok=True)
        write(pkg / PREDECESSOR_UI_KEY, legacy_bytes)   # 前驱包里的 UI 清单就是夹具本身
        files = {PREDECESSOR_UI_KEY: sha(legacy_bytes)}
        for shape, drop in (("17->18", ["monitor_backends.py", "monitor_portal.py"]),
                           ("17->19", ["monitor_sfx.py"])):
            proposed = [dict(r) for r in base_rows if r["asset"] not in drop]
            with self.subTest(shape=shape), self.assertRaisesRegex(
                    ValueError, "unexpected proposed asset set"):
                pf.verify_ui_lineage_edges(legacy_rows, proposed,
                                           predecessor_files=files, predecessor_base=pkg)
        for shape in ("18->20", "19->20"):
            drop = {"18->20": ["monitor_backends.py", "monitor_portal.py"],
                    "19->20": ["monitor_portal.py"]}[shape]
            previous = [dict(r) for r in base_rows if r["asset"] not in drop]
            with self.subTest(shape=shape), self.assertRaisesRegex(
                    ValueError, "unexpected previous asset set"):
                pf.verify_ui_lineage_edges(previous, base_rows,
                                           predecessor_files=files, predecessor_base=pkg)
        self.assert_within_budget("半合并形状拒绝")

    def test_predecessor_and_candidate_listings_are_two_separately_validated_objects(self):
        """§4.2：前驱 17 项（夹具）与候选 20 项（候选树）严格分离，各自校验明细与哈希。

        覆盖形状：两条校验都实际执行（计数）；19 行 / 21 行候选；候选清单 == 前驱清单
        （同一份被顶替）；18 行 / 19 行半合并候选（安装器契约按精确 20 项拒绝）。
        """
        candidate_bytes, candidate_payload = self.candidate_shipped_manifest()
        fixture_bytes, predecessor_payload = self.predecessor_ui_manifest()
        candidate_rows = candidate_payload["files"]
        predecessor_rows = predecessor_payload["files"]
        # 两条独立校验各自覆盖了全部行（不是任选其一通过）。
        self.assertEqual(20, self.candidate_validated_rows,
                         "候选 20 项校验没有实际执行/没有覆盖全部行")
        self.assertEqual(17, self.predecessor_validated_rows,
                         "前驱 17 项校验没有实际执行/没有覆盖全部行")
        self.assertEqual(20, len(candidate_rows))
        self.assertEqual(17, len(predecessor_rows))
        self.assertEqual(set(TARGETS), {row["asset"] for row in candidate_rows},
                         "候选清单资产集合不是 20 项注册表")
        self.assertEqual(set(LEGACY), {row["asset"] for row in predecessor_rows},
                         "前驱清单资产集合不是 17 项冻结历史")
        # 两个对象不同：文件哈希与内容摘要都不一样。
        self.assertNotEqual(sha(candidate_bytes), sha(fixture_bytes),
                            "候选清单与 17 行前驱清单是同一个文件——两个对象没有分离")
        self.assertNotEqual(listing_digest(candidate_rows), listing_digest(predecessor_rows),
                            "候选清单内容与 17 行前驱清单同一份——用前驱冒充候选")
        self.assertEqual({"predecessor", "candidate"}, set(self.listing_evidence),
                         "两侧校验明细没有各自留档")
        for kind in ("predecessor", "candidate"):
            evidence = self.listing_evidence[kind]
            self.assertTrue(ui.is_sha256(evidence["file_sha256"]), f"{kind} 文件哈希非法")
            self.assertTrue(ui.is_sha256(evidence["listing_digest"]), f"{kind} 内容摘要非法")
        # 反例①：候选清单 == 前驱清单（同一份被顶替）→ 红到专属 token。
        with self.assertRaisesRegex(AssertionError, "候选清单仍是 17 行前驱"):
            self.assert_candidate_listing(fixture_bytes, source="反例:候选==前驱夹具")
        # 反例②：19 行候选（少 monitor_portal.py）→ 红到行数与缺失项。
        short = [row for row in candidate_rows if row["asset"] != "monitor_portal.py"]
        self.assertEqual(19, len(short))
        with self.assertRaisesRegex(AssertionError,
                                    r"精确的 20 行.*实际 19 行.*monitor_portal\.py"):
            self.assert_candidate_listing(listing_bytes(short), source="反例:19 行候选")
        # 反例③：21 行候选（多一个未知资产）→ 红到行数与多项。
        extra = candidate_rows + [dict(candidate_rows[0], asset="monitor_unknown.py")]
        self.assertEqual(21, len(extra))
        with self.assertRaisesRegex(AssertionError,
                                    r"实际 21 行.*monitor_unknown\.py"):
            self.assert_candidate_listing(listing_bytes(extra), source="反例:21 行候选")
        # 反例④：18 行 / 19 行半合并候选 → 安装器结构契约按精确 20 项拒绝。
        for drop, shape in ((["monitor_backends.py", "monitor_portal.py"], "18 行"),
                            (["monitor_portal.py"], "19 行")):
            half = [row for row in candidate_rows if row["asset"] not in drop]
            with self.subTest(shape=shape), self.assertRaisesRegex(
                    ValueError, r"asset set does not match the managed targets"):
                ui.validate_transition_manifest(half)
        self.assert_within_budget("前驱/候选两条独立校验")

    def test_installer_contract_validates_the_20_row_listing(self):
        rows = make_rows(lambda asset: None)
        self.assertTrue(ui.validate_transition_manifest(rows))
        # 17→20 专属策略下 backends 必须带前驱源摘要；补齐后（20→20 形状）必须放行。
        with self.assertRaisesRegex(
                ValueError, r"monitor_backends.py must declare the predecessor SOURCE_MANIFEST digest"):
            ui.check_transition_before_policy(rows)
        steady = [dict(r, before_sha256=sha(b"steady predecessor row"))
                  if r["asset"] == UPGRADED_ADDITION else r for r in rows]
        self.assertTrue(ui.check_transition_before_policy(steady))
        missing = [r for r in rows if r["asset"] != "monitor_sfx.py"]
        with self.assertRaisesRegex(ValueError, "does not match the managed targets"):
            ui.validate_transition_manifest(missing)
        redirected = [dict(r) for r in rows]
        self.row(redirected, "monitor_sfx.py")["relative"] = \
            "工具/小八监看/monitor_core/modules/other.py"
        with self.assertRaisesRegex(ValueError, "target binding mismatch for monitor_sfx"):
            ui.validate_transition_manifest(redirected)
        duplicated = rows + [dict(rows[0])]
        with self.assertRaisesRegex(ValueError, "duplicate asset row"):
            ui.validate_transition_manifest(duplicated)
        third_value = [dict(r) for r in rows]
        self.row(third_value, "agentos_config.py")["before_sha256"] = "z" * 64
        with self.assertRaisesRegex(ValueError, "malformed before_sha256"):
            ui.validate_transition_manifest(third_value)
        with self.assertRaisesRegex(ValueError,
                                    r"monitor_portal.py .*must declare before_sha256 null"):
            ui.check_transition_before_policy([dict(r, before_sha256="a" * 64)
                                               if r["asset"] == "monitor_portal.py" else r
                                               for r in rows])
        with self.assertRaisesRegex(
                ValueError, r"monitor_backends.py must declare the predecessor SOURCE_MANIFEST digest"):
            ui.check_transition_before_policy([dict(r, before_sha256=None)
                                               if r["asset"] == UPGRADED_ADDITION else r
                                               for r in rows])
        self.assert_within_budget("安装器结构契约")

    # -- B. 正式入口：17→20 正验、20→20 稳态、17 行清单 fail-closed -----------
    def test_preflight_cli_verifies_the_17_to_20_candidate(self):
        scenario = self.build_candidate_tree(rows_builder=transition_before_of,
                                             predecessor_shape="17")
        tree, pkg, rows = scenario["tree"], scenario["pkg"], self.read_candidate_rows(
            scenario["tree"])
        self.assertEqual(20, len(rows))
        self.assertEqual(17, len(scenario["predecessor_rows"]))
        # 三项新增的前驱“缺失面”先自证：前驱包既没登记键也没落文件。
        source_files = json.loads((pkg / "SOURCE_MANIFEST.json").read_text(encoding="utf-8"))["files"]
        self.assertEqual(sorted([PREDECESSOR_UI_KEY, PREDECESSOR_BACKENDS_KEY]),
                         sorted(source_files))
        for asset in NEW_TARGETS:
            self.assertIsNone(self.row(rows, asset)["before_sha256"],
                              f"17→20 里 {asset} 的 before 必须为 null")
            for key in (ADDED[asset]["candidate_projection"],
                        *ADDED[asset]["predecessor_absent_files"]):
                self.assertNotIn(key, source_files, f"前驱包不该登记 {key}")
                self.assertFalse((pkg / key).exists(), f"前驱包不该落文件 {key}")
        self.assertEqual(scenario["backends_digest"],
                         self.row(rows, UPGRADED_ADDITION)["before_sha256"],
                         "backends 的 before 没绑定前驱 SOURCE_MANIFEST 摘要")
        before_fingerprint = self.tree_fingerprint(tree)
        report = self.assert_clean_preflight(tree, "preflight_17_to_20", mode="17->20",
                                            verified_count=20, count=17, additions=ADDITION_ORDER)
        self.assertEqual(SOURCE_VERSION, report["checks"]["pyproject"]["version"])
        self.assertEqual("ok", report["checks"]["ui_manifest"]["reverse"])
        # 副作用反例：正式预检只读——候选树逐文件字节不变。
        self.assertEqual(before_fingerprint, self.tree_fingerprint(tree),
                         "release_preflight 必须只读，不得改动候选源码树")
        self.assert_no_bytecode()
        self.assert_within_budget("17→20 正验（含建树与真实 CLI）")

    def test_preflight_cli_verifies_the_20_to_20_steady_state(self):
        scenario = self.build_candidate_tree(rows_builder=steady_before_of,
                                             predecessor_shape="20")
        tree = scenario["tree"]
        rows = self.read_candidate_rows(tree)
        self.assertEqual(20, len(rows))
        self.assertEqual(scenario["predecessor_after"],
                         {r["asset"]: r["before_sha256"] for r in rows},
                         "20→20 稳态里每一行的 before 必须等于前驱同一行的 after")
        report = self.assert_clean_preflight(tree, "preflight_20_to_20", mode="20->20",
                                            verified_count=20, count=20, additions=[])
        self.assertEqual(20, len(scenario["predecessor_rows"]))
        self.assertEqual([], report["checks"]["ui_lineage"]["additions"],
                         "稳态发布里不该再出现“新增项”")
        self.assert_within_budget("20→20 稳态（含建树与真实 CLI）")

    def test_preflight_cli_rejects_the_shipped_17_row_candidate_manifest(self):
        """旧 17 行清单必须仍被拒，且不能被“完整新候选”顶替（JOINED20 §2.7 红线）。

        §4.2 修订：被拒的 17 行清单取**前驱夹具**；候选 20 项取**候选树随附清单**。
        原先这里直接读随附清单当“前驱”，等于把随附清单的 17 行同时当成候选侧的 20 行来验证。
        """
        candidate_bytes, _ = self.candidate_shipped_manifest()    # 候选 20 项取候选树
        fixture_bytes, _ = self.predecessor_ui_manifest()        # 前驱 17 项取夹具
        self.assertEqual(20, self.candidate_validated_rows)
        self.assertEqual(17, self.predecessor_validated_rows)
        self.assertEqual(20, len(json.loads(candidate_bytes.decode("utf-8"))["files"]))
        self.assertEqual(17, len(json.loads(fixture_bytes.decode("utf-8"))["files"]))
        self.assertNotEqual(sha(candidate_bytes), sha(fixture_bytes),
                            "候选清单与 17 行前驱清单成了同一份——用前驱冒充候选")
        scenario = self.build_candidate_tree(rows_builder=transition_before_of,
                                             predecessor_shape="17")
        tree = scenario["tree"]
        self.assert_clean_preflight(tree, "preflight_before_replace")
        candidate_manifest = (tree / UI_ASSET_DIR / "manifest.json").read_bytes()
        self.assertNotEqual(sha(fixture_bytes), sha(candidate_manifest),
                            "候选清单与 17 行前驱清单成了同一份——正验被顶替了")
        write(tree / UI_ASSET_DIR / "manifest.json", fixture_bytes)
        self.regenerate_source_manifest(tree)
        proc, report = self.run_preflight(tree)
        self.assertEqual(1, proc.returncode, proc.stdout[-1500:])
        self.assertFalse(report["ok"])
        codes = [issue["code"] for issue in report["issues"]]
        self.assertIn("ui_manifest_structure", codes)
        message = next(i["message"] for i in report["issues"] if i["code"] == "ui_manifest_structure")
        self.assertIn("期望 20 条，实际 17 条", message)
        self.assertIn("17 -> 20", message)
        for asset in ADDITION_ORDER:
            self.assertIn(asset, message)
        self.assertEqual([], report["checks"]["source_manifest"]["changed"])
        self.assert_report_self_summary(report)
        self.assert_within_budget("17 行清单 fail-closed")

    def test_20_item_candidate_without_bound_predecessor_cannot_be_dispatched(self):
        self.build_candidate_tree(rows_builder=transition_before_of, predecessor_shape="17")
        tree = self.run_dir / "candidate"
        for label, options in (("no_digest_no_require", {"bind": False, "required": False}),
                              ("no_digest_required", {"bind": False, "required": True})):
            with self.subTest(case=label):
                proc, report = self.run_preflight(tree, **options)
                self.assertEqual(1, proc.returncode, proc.stdout[-1200:])
                self.assertFalse(report["ok"])
                codes = [issue["code"] for issue in report["issues"]]
                self.assertIn("ui_predecessor_required", codes)
                lineage = report["checks"]["ui_lineage"]
                self.assertIs(False, lineage["verified"])
                self.assertEqual("partial", lineage["scope"])
                self.assertEqual("no_bound_predecessor", lineage["reason"])
                self.assertIn("不能据此派审", lineage["warning"])
                self.assertIn("20 项", lineage["warning"])
                self.assertIn("17 -> 20", lineage["warning"])
                self.assert_report_self_summary(report)
        self.assert_within_budget("未绑定前驱的负例")

    def test_ui_target_drift_blocks_preflight_and_report_self_hashes(self):
        """旧断言 5/6：drift 阻断 + report_sha256 自摘要 + 预检只读（漂移内容不被覆盖）。"""
        scenario = self.build_candidate_tree(rows_builder=transition_before_of,
                                             predecessor_shape="17")
        tree, roots = scenario["tree"], scenario["roots"]
        self.assert_clean_preflight(tree, "preflight_before_drift")
        self.seed_roots(roots, target="new", drift="xiaoba-monitor.html")
        drifted = roots["assistant"] / TARGETS["xiaoba-monitor.html"][1]
        before = self.tree_fingerprint(tree)
        proc, report = self.run_preflight(tree)
        self.assertEqual(1, proc.returncode, proc.stderr)
        self.assertFalse(report["ok"])
        codes = [issue["code"] for issue in report["issues"]]
        self.assertIn("ui_target_drift", codes)
        drift_message = next(i["message"] for i in report["issues"] if i["code"] == "ui_target_drift")
        self.assertIn("rebase required", drift_message)
        self.assertIs(True, report["checks"]["ui_lineage"]["verified"],
                      "漂移的是安装目标，前驱链本身仍然成立")
        self.assertNotIn("reverse", report["checks"]["ui_manifest"],
                         "漂移后不得再声明 reverse 通过")
        self.assert_report_self_summary(report)
        self.assertEqual(before, self.tree_fingerprint(tree),
                         "release_preflight 必须只读，不得改动候选源码树")
        self.assertEqual("TEST unexpected drift", drifted.read_text(encoding="utf-8"),
                         "预检不得覆盖他人的漂移内容")
        self.assert_within_budget("drift 负例")

    # -- C. 前驱绑定拒绝面（每项破坏后复原并复核干净预检） --------------------
    def test_new_targets_before_must_be_null_in_the_17_to_20_candidate(self):
        scenario = self.build_candidate_tree(rows_builder=transition_before_of,
                                             predecessor_shape="17")
        tree = scenario["tree"]
        clean_manifest = (tree / UI_ASSET_DIR / "manifest.json").read_bytes()
        for asset in NEW_TARGETS:
            with self.subTest(asset=asset):
                rows = [dict(r, before_sha256=sha(b"candidate self-attested before"))
                        if r["asset"] == asset else r for r in self.read_candidate_rows(tree)]
                self.write_candidate_manifest(tree, rows)
                self.regenerate_source_manifest(tree)
                self.assert_refused_for(
                    tree, f"{asset} is a new install target in the 17 -> 20 transition and "
                          "must declare before_sha256 null", "new_target_before_not_null")
                write(tree / UI_ASSET_DIR / "manifest.json", clean_manifest)
                self.regenerate_source_manifest(tree)
                self.assert_clean_preflight(tree, "preflight_restored")
        self.assert_within_budget("两项新建目标的 before 拒绝面")

    def test_backends_before_is_bound_to_the_predecessor_source(self):
        scenario = self.build_candidate_tree(rows_builder=transition_before_of,
                                             predecessor_shape="17")
        tree, pkg = scenario["tree"], scenario["pkg"]
        clean_manifest = (tree / UI_ASSET_DIR / "manifest.json").read_bytes()
        source_manifest = (pkg / "SOURCE_MANIFEST.json").read_bytes()
        backends_file = pkg / PREDECESSOR_BACKENDS_KEY
        original_backends = backends_file.read_bytes()

        def rows_with_backends_before(value):
            return [dict(r, before_sha256=value) if r["asset"] == UPGRADED_ADDITION else r
                    for r in self.read_candidate_rows(tree)]

        cases = [
            ("before_null", rows_with_backends_before(None), None,
             "monitor_backends.py must declare the predecessor SOURCE_MANIFEST digest "
             "as a real before_sha256"),
            ("before_self_attested", rows_with_backends_before(sha(b"candidate-invented before")),
             None, "before_sha256 not bound to predecessor"),
            ("predecessor_file_tampered", None, ("file", b"# tampered predecessor backends\n"),
             "predecessor file not bound to its manifest"),
            ("predecessor_key_dropped", None, ("drop_key", PREDECESSOR_BACKENDS_KEY),
             "predecessor file missing from SOURCE_MANIFEST"),
            ("predecessor_ui_asset_listed", None, ("add_ui_asset_key",),
             "monitor_backends.py must not be a predecessor UI asset"),
        ]
        for label, mutated_rows, mutated_pkg, token in cases:
            with self.subTest(case=label):
                if mutated_rows is not None:
                    self.write_candidate_manifest(tree, mutated_rows)
                if mutated_pkg is not None:
                    kind = mutated_pkg[0]
                    value = mutated_pkg[1] if len(mutated_pkg) > 1 else None
                    if kind == "file":
                        backends_file.write_bytes(value)
                    else:
                        files = json.loads(source_manifest.decode("utf-8"))["files"]
                        if kind == "drop_key":
                            files.pop(value)
                        else:
                            files[ADDED[UPGRADED_ADDITION]["candidate_projection"]] = sha(b"wrong")
                        (pkg / "SOURCE_MANIFEST.json").write_text(json.dumps({"files": files}))
                        self.predecessor_digest = sha((pkg / "SOURCE_MANIFEST.json").read_bytes())
                        self.sync_deployment(tree)
                self.regenerate_source_manifest(tree)
                self.assert_refused_for(tree, token, "backends_binding_refused")
                # 复原并复核干净预检：证明刚才拒的是这个原因，不是连带噪音。
                write(tree / UI_ASSET_DIR / "manifest.json", clean_manifest)
                (pkg / "SOURCE_MANIFEST.json").write_bytes(source_manifest)
                backends_file.write_bytes(original_backends)
                self.predecessor_digest = sha(source_manifest)
                self.sync_deployment(tree)
                self.regenerate_source_manifest(tree)
                self.assert_clean_preflight(tree, "preflight_restored")
        self.assert_within_budget("backends 前驱绑定拒绝面")

    def test_additions_must_be_absent_from_the_predecessor_package(self):
        """portal/sfx 在前驱的“三处缺失”是合并口径的正证据：出现任一处都必须被拒。"""
        scenario = self.build_candidate_tree(rows_builder=transition_before_of,
                                             predecessor_shape="17")
        tree, pkg = scenario["tree"], scenario["pkg"]
        source_manifest = (pkg / "SOURCE_MANIFEST.json").read_bytes()
        for asset in NEW_TARGETS:
            spec = ADDED[asset]
            projection = spec["candidate_projection"]      # 前驱打包投影
            install_place = spec["predecessor_absent_files"][1]   # 前驱原安装位置（monitor 源）
            for mode, token in (("shipped", "already ships"), ("listed", "already lists")):
                with self.subTest(asset=asset, tamper=mode):
                    planted = pkg / install_place
                    if mode == "shipped":
                        write(planted, b"# pre-existing monitor source in the predecessor\n")
                    else:
                        files = json.loads(source_manifest.decode("utf-8"))["files"]
                        files[projection] = sha(b"planted")
                        (pkg / "SOURCE_MANIFEST.json").write_text(json.dumps({"files": files}))
                        self.predecessor_digest = sha((pkg / "SOURCE_MANIFEST.json").read_bytes())
                        self.sync_deployment(tree)
                    self.regenerate_source_manifest(tree)
                    self.assert_refused_for(tree, token, "predecessor_absence_violated")
                    if mode == "shipped":
                        planted.unlink()   # 只撤销本用例自己种下的这一个文件
                    (pkg / "SOURCE_MANIFEST.json").write_bytes(source_manifest)
                    self.predecessor_digest = sha(source_manifest)
                    self.sync_deployment(tree)
                    self.regenerate_source_manifest(tree)
                    self.assert_clean_preflight(tree, "preflight_restored")
        self.assert_no_bytecode()
        self.assert_within_budget("前驱缺失面拒绝")

    # -- E. 安装事务：新建/升级/幂等/故障回滚（真实 ui.run，产物安装根） -------
    def install_scenario(self):
        """安装事务根：17 项 + backends 在盘（旧字节），portal/sfx 缺失；20 行事务清单。

        这里的事务清单是**安装器契约形状**（before 可复现），不是 17→20 的 lineage 清单：
        lineage 清单的 before 是真实前驱 after 摘要（本工作区没有那些字节），
        而 prepare()/run() 只认“目标当前字节 == before 或 after”。
        """
        assets = self.run_dir / "install-assets"
        roots = {"project": self.run_dir / "install-project",
                 "assistant": self.run_dir / "install-assistant"}
        self.roots = roots
        rows = make_rows(lambda asset: None if asset in NEW_TARGETS else sha(old_bytes(asset)))
        for asset in TARGETS:
            write(assets / asset, new_bytes(asset))
        write(assets / "manifest.json",
              json.dumps({"version": 1, "files": rows}, ensure_ascii=False, indent=2).encode())
        write(self.run_dir / "INSTALL.txt", (
            "install transaction fixture\n"
            "  on-disk: 17 legacy + monitor_backends.py at v1.6.30 bytes\n"
            "  absent : monitor_portal.py, monitor_sfx.py (before_sha256 = null)\n"
            "  apply  : upgrade 18 existing + create 2 new, all to candidate bytes\n"
        ).encode())
        self.seed_roots(roots, target="old")   # 17→20 的起点：两项新建目标不在盘上
        runtime = self.run_dir / "runtime"
        runtime.mkdir(parents=True, exist_ok=True)
        config = SimpleNamespace(project_dir=roots["project"], runtime_dir=runtime,
                                 memory={"obsidian_vault": str(roots["assistant"] / "vault")})
        return {"assets": assets, "roots": roots, "rows": rows, "config": config,
                "runtime": runtime}

    def installed(self, scenario, asset):
        base, relative = TARGETS[asset]
        return scenario["roots"][base] / relative

    def assert_all_old(self, scenario):
        for asset in TARGETS:
            if asset in NEW_TARGETS:
                self.assertFalse(self.installed(scenario, asset).exists(), asset)
            else:
                self.assertEqual(old_bytes(asset), self.installed(scenario, asset).read_bytes(), asset)

    def assert_all_new(self, scenario):
        for asset in TARGETS:
            self.assertEqual(new_bytes(asset), self.installed(scenario, asset).read_bytes(), asset)

    def assert_no_temp_leftovers(self, scenario):
        leftovers = [str(p) for base in ("project", "assistant")
                     for p in scenario["roots"][base].rglob(".review-ui-*")]
        self.assertEqual([], leftovers, "atomic() 的事务临时文件必须清干净")

    def test_install_dry_run_writes_nothing(self):
        """旧断言 1：dry run 只出计划，一个字节都不写，也不建锁。"""
        scenario = self.install_scenario()
        report = ui.run(scenario["config"], assets=scenario["assets"])
        self.assertEqual(20, len(report["files"]))
        self.assertEqual(20, sum(1 for f in report["files"] if f["changed"]))
        self.assertFalse(report["applied"])
        self.assertFalse(report["up_to_date"])
        self.assertFalse(report["restart_monitor_required"])
        self.assertEqual(20, sum(1 for f in report["files"] if ui.is_sha256(f["after_sha256"])))
        self.assert_all_old(scenario)
        self.assertEqual([], [p.name for p in scenario["runtime"].iterdir()])
        self.assert_no_temp_leftovers(scenario)
        self.assert_within_budget("安装 dry run")
        self.results["install_dry_run"] = True

    def test_apply_upgrades_existing_and_creates_new_then_is_idempotent(self):
        """旧断言 1/3：三项新增落地 + 既有升级，二次 apply 零改动（幂等）。"""
        scenario = self.install_scenario()
        report = ui.run(scenario["config"], apply=True, assets=scenario["assets"])
        self.assertTrue(report["applied"])
        self.assertTrue(report["up_to_date"])
        self.assertTrue(report["restart_monitor_required"])
        self.assert_all_new(scenario)
        for asset in NEW_TARGETS:      # 新建目标按最小权限落地
            self.assertEqual(0o600, self.installed(scenario, asset).stat().st_mode & 0o777, asset)
        self.assert_no_temp_leftovers(scenario)
        again = ui.run(scenario["config"], apply=True, assets=scenario["assets"])
        self.assertTrue(again["up_to_date"])
        self.assertFalse(again["restart_monitor_required"])
        self.assertFalse(any(f["changed"] for f in again["files"]))
        self.assertTrue(ui.run(scenario["config"], assets=scenario["assets"])["up_to_date"])
        plan = ui.prepare(scenario["roots"]["project"], scenario["roots"]["assistant"],
                          scenario["assets"])
        self.assertEqual(20, len(plan))
        self.assertFalse(any(entry["changed"] for entry in plan))
        self.assertEqual(["review-ui-install.lock"],
                         [p.name for p in scenario["runtime"].iterdir()])
        self.assert_no_temp_leftovers(scenario)
        self.assert_within_budget("安装事务 + 幂等")
        self.results["install_idempotent"] = True

    def test_fault_after_new_targets_are_created_withdraws_them_and_restores_existing(self):
        """旧断言 2：注入故障后新建项被 unlink 撤回、既有项逐字节恢复、无临时残留。"""
        scenario = self.install_scenario()
        order = [row["asset"] for row in scenario["rows"]]
        fail_at = order.index("monitor_portal.py") + 2   # portal 已建，再多写一项之后失败
        self.assertGreater(fail_at, order.index("monitor_portal.py"))
        real = ui.atomic
        calls = []

        def failing(path, data, mode):
            real(path, data, mode)
            calls.append(path)
            if len(calls) == fail_at:
                raise OSError("failure after replacement")

        with patch.object(ui, "atomic", failing):
            with self.assertRaises(OSError):
                ui.run(scenario["config"], apply=True, assets=scenario["assets"])
        self.assert_all_old(scenario)
        self.assertLessEqual(fail_at, len(calls))        # 回滚自身也走 atomic()
        self.assertIn(self.installed(scenario, "monitor_portal.py"), calls[:fail_at])
        self.assert_no_temp_leftovers(scenario)
        self.assert_within_budget("故障回滚")
        self.results["install_rollback"] = True

    def test_third_value_on_a_new_target_is_refused_before_any_write(self):
        """旧断言 1/2：第三值在规划期就被拒，且一个字节都不写。"""
        scenario = self.install_scenario()
        portal = self.installed(scenario, "monitor_portal.py")
        portal.parent.mkdir(parents=True, exist_ok=True)
        portal.write_bytes(b"foreign content\n")
        with self.assertRaisesRegex(ValueError, "rebase required"):
            ui.run(scenario["config"], apply=True, assets=scenario["assets"])
        self.assertEqual(b"foreign content\n", portal.read_bytes(),
                         "安装器不得覆盖第三方内容")
        for asset in TARGETS:
            if asset == "monitor_portal.py":
                continue
            if asset in NEW_TARGETS:
                self.assertFalse(self.installed(scenario, asset).exists(), asset)
            else:
                self.assertEqual(old_bytes(asset), self.installed(scenario, asset).read_bytes(), asset)
        self.assertEqual([], [p.name for p in scenario["runtime"].iterdir()])
        self.assert_no_temp_leftovers(scenario)
        self.assert_within_budget("第三值拒绝")
        self.results["install_third_value"] = True


class GoldenPathTest(_GoldenTreeMixin, unittest.TestCase):
    """蓝本原步骤 1~6（**仅完整树可跑**：依赖 cli/store/config/fixtures_review/wrapper）。

    joined20 隔离树不含 ``xiaoba_agentos.cli``/``store``/``config``、
    ``tests/fixtures_review.py``、``scripts/submit_release_acceptance.py``，因此本类在本地如实
    报错（``ModuleNotFoundError``）。这是有意保留的红：**不删用例、不 skip、不放宽断言**
    （``integrated_tests/_specs/COMMON.md`` §6）。完整树装载后本类就是 C11-03 的 golden path，
    步骤 3/6 的预检断言按 20 项口径（``mode == "17->20"``、``verified_count == 20``）。
    """

    def _init_temp_db(self):
        from xiaoba_agentos.config import AppConfig
        from xiaoba_agentos.store import EventStore
        sys.path.insert(0, str(CANDIDATE / "tests"))
        from fixtures_review import _raw_config
        config_path = self.run_dir / "config.json"
        write(config_path, json.dumps(_raw_config(self.run_dir)).encode("utf-8"))
        cfg = AppConfig.load(config_path)
        EventStore(cfg.database_path).initialize()
        return config_path

    def test_golden_path_within_20_seconds(self):
        started = time.monotonic()
        config_path = self._init_temp_db()

        # 1) Public read-only query entry: memory-pending-index (empty store).
        p = _run(["-m", "xiaoba_agentos.cli", "--config", str(config_path), "memory-pending-index"],
                 self.cli_env(CANDIDATE), CANDIDATE, self._remaining())
        self.assertEqual(0, p.returncode, p.stderr)
        payload = _json(p, "memory-pending-index")
        self.assertEqual(1, payload["version"])
        self.assertEqual([], payload["entries"])
        self.results["pending_index"] = True

        # 2) Second read-only entry: memory-trial-match (suggest-only, no execution).
        p = _run(["-m", "xiaoba_agentos.cli", "--config", str(config_path),
                  "memory-trial-match", "--problem-key", "nonexistent"],
                 self.cli_env(CANDIDATE), CANDIDATE, self._remaining())
        self.assertEqual(0, p.returncode, p.stderr)
        self.assertEqual("suggest_only", _json(p, "memory-trial-match")["action"])
        self.results["trial_match"] = True

        # 3) Deterministic preflight entry on a clean temp source tree: passes.
        #    20 项候选强制绑定前驱与双安装根，所以装配必须在预检之前（JOINED20 §1）。
        scenario = self.build_candidate_tree(rows_builder=transition_before_of,
                                             predecessor_shape="17")
        tree = scenario["tree"]
        shutil.copyfile(CANDIDATE / "scripts/submit_release_acceptance.py",
                        write(tree / "scripts/submit_release_acceptance.py", b""))
        self.assertEqual(sha((CANDIDATE / "scripts/submit_release_acceptance.py").read_bytes()),
                         sha((tree / "scripts/submit_release_acceptance.py").read_bytes()))
        # d45：wrapper 是在 build_candidate_tree 重算清单**之后**才复制进来的，
        # 直接跑真实预检会被 check_source_manifest 判成未登记文件（source_manifest_stale）。
        # 顺序必须是：移入脚本 → 校对字节 → 重算 SOURCE_MANIFEST → 才调用真实预检。
        wrapper_rel = "scripts/submit_release_acceptance.py"
        stale = json.loads((tree / "SOURCE_MANIFEST.json").read_text(encoding="utf-8"))["files"]
        self.assertNotIn(wrapper_rel, stale,
                         "装配顺序变了：wrapper 在复制前就被登记，d45 的重算守卫失去意义")
        self.regenerate_source_manifest(tree)
        registered = json.loads((tree / "SOURCE_MANIFEST.json").read_text(encoding="utf-8"))["files"]
        self.assertIn(wrapper_rel, registered,
                      "复制进来的 wrapper 没登记进 SOURCE_MANIFEST：清单没重算")
        self.assertEqual(sha((tree / wrapper_rel).read_bytes()), registered[wrapper_rel],
                         "SOURCE_MANIFEST 记录的 wrapper 摘要与盘上字节不符")
        self.assertEqual(sha((CANDIDATE / wrapper_rel).read_bytes()), registered[wrapper_rel],
                         "SOURCE_MANIFEST 登记的 wrapper 与 CANDIDATE 原件不是同一份字节")
        # 预检前抓树指纹，预检后必须原样：既证明预检只读，也证明后续断言没有引用"又被改动后的树 + 旧摘要"。
        tree_before_preflight = self.tree_fingerprint(tree)
        manifest_before_preflight = (tree / "SOURCE_MANIFEST.json").read_bytes()
        report = self.assert_clean_preflight(tree, "preflight", mode="17->20",
                                            verified_count=20, count=17, additions=ADDITION_ORDER)
        self.assertEqual(tree_before_preflight, self.tree_fingerprint(tree),
                         "真实预检改动了候选树：其后不得再引用预检前的清单摘要")
        self.assertEqual(manifest_before_preflight, (tree / "SOURCE_MANIFEST.json").read_bytes(),
                         "SOURCE_MANIFEST 在预检前后不一致")
        self.assertEqual("pre_switch", report["checks"]["ui_lineage"]["scope"])
        self.assertEqual(PREDECESSOR_VERSION, report["checks"]["ui_lineage"]["version"])
        self.assertEqual(20, report["checks"]["ui_manifest"]["expected_rows"])
        self.results["preflight"] = True

        # 4) Rejection with no side effect: release-acceptance submit without a
        #    work-task declaration is blocked before any retrieval; no task row
        #    and no memory.formal_retrieved event are written.
        p = _run(["-m", "xiaoba_agentos.cli", "--config", str(config_path), "submit",
                  "TEST golden rejection", "--release-acceptance", "--memory-kind", "audit"],
                 self.cli_env(CANDIDATE), CANDIDATE, self._remaining())
        self.assertNotEqual(0, p.returncode, p.stdout)
        rejected = _json(p, "submit --release-acceptance")
        self.assertEqual("blocked", rejected["status"])
        self.assertIn("来源工作任务", rejected["error"])
        from xiaoba_agentos.store import EventStore
        from xiaoba_agentos.config import AppConfig
        store = EventStore(AppConfig.load(config_path).database_path)
        with store.read_only() as db:
            self.assertEqual(0, db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0])
            formal = db.execute(
                "SELECT COUNT(*) FROM events WHERE event_type LIKE '%formal_retrieved%'"
            ).fetchone()[0]
        self.assertEqual(0, formal)
        self.results["rejection_no_side_effect"] = True

        # 5) The release-acceptance wrapper itself fails closed when the operator
        #    has not declared every preflight identity/binding/root.
        with store.read_only() as db:
            task_count_before = db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            event_count_before = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        p = _run([str(tree / "scripts/submit_release_acceptance.py"), "--config", str(config_path),
                  "TEST release acceptance"], self.cli_env(tree), tree, self._remaining())
        self.assertEqual(tree_before_preflight, self.tree_fingerprint(tree),
                         "wrapper 拒跑改了候选树：预检摘要已失效，必须重算后才能继续断言")
        self.assertNotEqual(0, p.returncode, p.stdout)
        # d46：正式 wrapper 把 JSON 打在 stderr（scripts/submit_release_acceptance.py:224
        # print(json.dumps(...), file=sys.stderr)），stdout 为空；v1.6.30 蓝本同样 json.loads(p.stderr)。
        wrapper_report = json.loads(p.stderr)
        self.assertIn("dispatch_preflight_context_missing",
                      [issue["code"] for issue in wrapper_report["issues"]])
        self.assert_report_self_summary(wrapper_report)
        with store.read_only() as db:
            self.assertEqual(task_count_before, db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0])
            self.assertEqual(event_count_before, db.execute("SELECT COUNT(*) FROM events").fetchone()[0])
        self.results["release_wrapper_requires_context"] = True

        # 6) A fresh 20-item bundle passes against two real temporary install roots;
        #    drifting one target then blocks the actual wrapper before CLI import.
        roots = scenario["roots"]
        args = [str(tree / "scripts/submit_release_acceptance.py"), "--config", str(config_path),
                "--preflight-expected-version", SOURCE_VERSION,
                "--preflight-predecessor-sha256", self.predecessor_digest,
                "--preflight-project-root", str(roots["project"]),
                "--preflight-assistant-root", str(roots["assistant"]),
                "--preflight-reviewer", "rev-1", "--preflight-no-author", "--preflight-no-executor"]
        p = _run([*args, "--preflight-only"], self.cli_env(tree), tree, self._remaining())
        self.assertEqual(0, p.returncode, p.stderr)
        only = json.loads(p.stderr)
        self.assertTrue(only["ok"])
        self.assertTrue(only["checks"]["ui_lineage"]["verified"])
        self.assertEqual("17->20", only["checks"]["ui_lineage"]["mode"])
        self.assertEqual(20, only["checks"]["ui_lineage"]["verified_count"])
        (roots["assistant"] / TARGETS["xiaoba-monitor.html"][1]).write_text(
            "TEST unexpected drift", encoding="utf-8")
        p = _run([*args, "TEST drift must stop dispatch", "--no-work-task"],
                 self.cli_env(tree), tree, self._remaining())
        self.assertEqual(1, p.returncode, p.stderr)
        drift_report = json.loads(p.stderr)
        self.assertIn("ui_target_drift", [item["code"] for item in drift_report["issues"]])
        self.assert_report_self_summary(drift_report)
        with store.read_only() as db:
            self.assertEqual(task_count_before, db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0])
            self.assertEqual(event_count_before, db.execute("SELECT COUNT(*) FROM events").fetchone()[0])
        self.results["dual_root_drift_stops_dispatch"] = True

        elapsed = time.monotonic() - started
        self.assertLess(elapsed, GOLDEN_DEADLINE_SECONDS,
                        f"golden path exceeded 20s: {elapsed:.2f}s")
        self.assertEqual(
            {"pending_index", "trial_match", "preflight", "rejection_no_side_effect",
             "release_wrapper_requires_context", "dual_root_drift_stops_dispatch"},
            set(self.results),
        )


if __name__ == "__main__":
    unittest.main()
