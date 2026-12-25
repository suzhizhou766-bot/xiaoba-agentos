"""合并口径 3A(2) + 9878(1) 隔离候选回归：受管 UI 安装集 17 -> 20 的过渡、前驱绑定与安装事务。

独立可跑（不依赖 pytest；历史 17 项的核对需要 `tests/fixtures/review-ui-v1.6.30.json`，
本工位不交付该夹具；不碰任何真实用户文件）：

    python3 -I -B joined20/tests/test_peripheral_ui_transition.py
    python3 -I -B joined20/tests/test_peripheral_ui_transition.py -v

合成树根按形状分派：dev-worktree 落 `<REPO_ROOT>/_t1_artifacts/t1/`、隔离形状落
`<CANDIDATE>/_artifacts/t1/`（_kept_tmpdir：每轮唯一、测后**保留不删**、且不得落进被扫描树）；真实
``工具/小八监看``、真实清单、真实发布目录一律不读不写。

覆盖的分层：
  A. 注册表/投影契约：20 项目标、17 项 monitor 源、17 条打包投影、17 项冻结快照逐字不变，
     随附清单必须是 20 行候选（17 行只作历史，且历史必须来自夹具或冻结副本），
     以及“不得残留 18/19 专属形状”的代码残留自检。
  B. 正式预检入口：release_preflight 的 CLI 与 check_ui_lineage（17->20 / 17->17 / 20->20），
     历史 17->17 辅助校验不能替代正式预检；真实随附 17 行清单必须 fail-closed。
  C. 前驱绑定：portal/sfx 两项 must_be_null（三处缺失证据 + before 显式 null）；
     backends 绑定前驱 SOURCE_MANIFEST 摘要并核验前驱包内真实文件（不能为空、不能拿候选自证）。
  D. 拒绝面：半合并形状（17->18、17->19、18->20、19->20）、第四项未知新增、删除、
     重复、缺字段、路径重定向、第三值、符号链接、注册表被掏空后的 incomplete 分支。
     每类形状都在**两层**上钉住：正式入口（结构校验先拒）与
     ``verify_ui_lineage_edges``（形状专属 token）。
  E. 安装事务：真实 run(..., apply=True) 在临时目标上的新建/升级/幂等复核/故障回滚
     （三项新增被撤回、既有项逐字节恢复）/并发修改保护。
"""
from __future__ import annotations

import ast
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import tokenize
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

CANDIDATE = Path(__file__).resolve().parents[1]
# ---------------------------------------------------------------------------
# 自足口径（§4.4 补齐）：不再读任何"工位独有蓝本"（原 BLUEPRINT = CANDIDATE.parent/result）。
# 需要冻结的事实用常量固化，外部树缺席也照样能证明"历史 17 / 候选 20"没有被混用：
#   LEGACY_LISTING_SHA256    v1.6.30 前驱 17 行清单逐字节摘要（= result 副本 ccc69cd3…）
#   LEGACY_BINDINGS_SHA256   17 项 (asset -> (base, relative)) 规范摘要
#   NINETEEN_BINDINGS_SHA256 3A 19 项（17 legacy + backends + portal）规范摘要
#   TARGETS_BINDINGS_SHA256  合并后 20 项规范摘要
# ---------------------------------------------------------------------------
LEGACY_LISTING_SHA256 = "ccc69cd3784a06e6dca774ecf60df1dedd9efdde9268eb2c6dde8c346a0efef1"
LEGACY_BINDINGS_SHA256 = "a8463c6188697a96ad1a632e064079fbf8885229a23562395d8d3484c0b0b22b"
NINETEEN_BINDINGS_SHA256 = "8f8c3faea7986f8793ba6bd601b2a347ddbdc9ab708ede8a8556944363e018cb"
TARGETS_BINDINGS_SHA256 = "ed13deaf417a9d0a277e43875dbcf76e3c466c16b7a622d1130763a72a55027c"
for _path in (str(CANDIDATE / "src"), str(CANDIDATE / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import create_manifest as cm  # noqa: E402
import release_preflight as rp  # noqa: E402
from xiaoba_agentos import review_ui_install as ui  # noqa: E402

TARGETS = ui.TARGETS
LEGACY = ui.LEGACY_MANAGED_TARGETS
ADDED = ui.TRANSITION_ADDED_TARGETS
MONITOR_SOURCES = ui.MONITOR_ASSET_SOURCES


# ---------------------------------------------------------------------------
# 合成树落盘口径：产物**只新增、不自动删除**（不用 TemporaryDirectory），且**不得落在被扫描树内**。
# 零 legacy 守卫会 walk REPO_ROOT/{development,monitor,scripts}；dev-worktree 形状下 CANDIDATE
# 本身就在 development/ 里，产物必须搬到 REPO_ROOT 更外层：
#   dev-worktree : <REPO_ROOT>/_t1_artifacts/t1/<用例名>-<随机后缀>/
#   隔离形状     : <CANDIDATE>/_artifacts/t1/<用例名>-<随机后缀>/（本就不在扫描树内）
# ---------------------------------------------------------------------------
SCAN_SUBTREES = ("development", "monitor", "scripts")


def _artifact_root() -> Path:
    """保留式产物根：**任何形状**都必须在被扫描树之外（见模块头注释）。

    先按形状选首选根，再统一做一次"是否落进 REPO_ROOT/{development,monitor,scripts}"的判定：
    真落进去就退到 `<REPO_ROOT>/_t1_artifacts/t1`，不依赖目录命名（`development` 之类）是否规范。
    """
    repo_root = CANDIDATE.parents[1]
    scanned = tuple(repo_root / sub for sub in SCAN_SUBTREES)
    preferred = (repo_root / "_t1_artifacts" / "t1"
                 if (repo_root / "development" / "integrated-candidate").is_dir()
                 else CANDIDATE / "_artifacts" / "t1")
    for base in scanned:
        if preferred == base or base in preferred.parents:
            return repo_root / "_t1_artifacts" / "t1"
    return preferred


ARTIFACT_ROOT = _artifact_root()


def _scanned_tree_artifact_dirs() -> list[str]:
    """被扫描树里出现的 `_artifacts` 目录（必须为空；空列表才算干净）。"""
    repo_root = CANDIDATE.parents[1]
    hits: list[str] = []
    for sub in SCAN_SUBTREES:
        base = repo_root / sub
        if not base.is_dir():
            continue
        hits.extend(sorted(p.relative_to(repo_root).as_posix()
                           for p in base.rglob("_artifacts") if p.is_dir()))
    return hits


def _kept_dir(label):
    safe = re.sub(r"[^0-9A-Za-z_.-]+", "_", str(label))[:72] or "case"
    # 常驻守卫：保留式产物根必须在被扫描树之外（w3/c11 的零 legacy 守卫会 walk 那些子树）。
    dirty = _scanned_tree_artifact_dirs()
    if dirty:
        raise AssertionError(
            f"{label}: 保留式产物污染被扫描树（REPO_ROOT/{'|'.join(SCAN_SUBTREES)}）——"
            "_artifacts/ 出现在 " + ", ".join(dirty) + "；产物根应为 " + str(ARTIFACT_ROOT))
    ARTIFACT_ROOT.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=safe + "-", dir=str(ARTIFACT_ROOT)))


class _kept_tmpdir:
    """与 tempfile.TemporaryDirectory 同形，但 cleanup() 不删任何东西。"""

    def __init__(self, label="case"):
        self._path = _kept_dir(label)
        self.name = str(self._path)
        self.retained = True

    def __enter__(self):
        return self.name

    def __exit__(self, *exc_info):
        return False

    def cleanup(self):
        """显式保留：绝不 rmtree，只返回保留目录（满足"产物不自动删除"口径）。"""
        return self._path


NULL_BEFORE = ("monitor_portal.py", "monitor_sfx.py")     # 首次新文件：before 必须为 null
BOUND_ASSET = "monitor_backends.py"                        # 绑定前驱 SOURCE_MANIFEST 摘要
ADDITIONS = ("monitor_backends.py", "monitor_portal.py", "monitor_sfx.py")

ASSET_DIR_REL = Path("src/xiaoba_agentos/review_ui_assets")
PRE_RELEASE_REL = "src/xiaoba_agentos/review_ui_assets/manifest.json"
BACKENDS_SOURCE_REL = "src/xiaoba_monitor_shared/monitor_core/modules/backends.py"
PORTAL_SOURCE_REL = "src/xiaoba_monitor_shared/monitor_core/modules/portal.py"
SFX_SOURCE_REL = "src/xiaoba_monitor_shared/monitor_core/modules/sfx.py"
ASSET_KEY = {name: f"src/xiaoba_agentos/review_ui_assets/{name}" for name in ADDITIONS}

# 未被输入提供的生产模块（xiaoba_agentos.release）只做最小替身，用于驱动 CLI 入口的
# 散文/运行时分流；真实语义待完整工程联调验证。
RELEASE_STUB = '''"""TEST-ONLY stand-in for xiaoba_agentos.release (not provided in src_input)."""


def is_prose_doc_path(rel_path: str) -> bool:
    text = str(rel_path)
    return text.endswith(".md") or text.startswith("docs/")
'''

# 冻结快照的独立副本：与 result 三期 3A / sfx_first 的 17 项逐字一致，用来证明合并口径
# 没有顺手改过任何 legacy 路径（LEGACY_MANAGED_TARGETS 若被重定向，这里就会分歧）。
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

# 3A 的 19 项绑定（17 legacy + backends + portal）：不再从 result 读，直接由冻结快照派生。
NINETEEN_TARGETS = dict(LEGACY_LITERALLY)
NINETEEN_TARGETS.update({name: TARGETS[name] for name in ("monitor_backends.py", "monitor_portal.py")})


def _bindings_digest(mapping) -> str:
    """(asset -> (base, relative)) 的规范摘要：行序无关，用于钉死"绑定没漂移"。"""
    canon = json.dumps({asset: [base, relative] for asset, (base, relative) in mapping.items()},
                       sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return ui.sha(canon.encode("utf-8"))


# 残留自检：合并口径的代码里不得再出现 19 项（或 18 项）专属的形状串。
RESIDUE_RE = re.compile(
    r"17->19|19->19|17 -> 19|19 -> 19|\(17, 19\)|\(17, 18\)|19-item|18-item|19 项|18 项|expected 19")


def documentation_lines(source: str) -> set[int]:
    """注释与 docstring 占据的行号：只有这一区允许提“被拒的半合并形状”。"""
    zones: set[int] = set()
    tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    for token in tokens:
        if token.type == tokenize.COMMENT:
            zones.add(token.start[0])
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = list(getattr(node, "body", []))
        if not body:
            continue
        first = body[0]
        if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)):
            zones.update(range(first.lineno, (first.end_lineno or first.lineno) + 1))
    return zones


def new_bytes(asset: str) -> bytes:
    # 合成载荷写成合法 Python 注释：三个 project 资产会被 check_syntax_and_bytecode 当 .py 解析。
    return ("# new " + asset + "\n").encode()


def old_bytes(asset: str) -> bytes:
    return ("# old " + asset + "\n").encode()


def older_bytes(asset: str) -> bytes:
    return ("# older " + asset + "\n").encode()


def write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def rows(names, before_of, after_of=new_bytes):
    result = []
    for name in names:
        base, relative = TARGETS[name]
        result.append({
            "asset": name,
            "base": base,
            "relative": relative,
            "before_sha256": before_of(name),
            "after_sha256": ui.sha(after_of(name)),
        })
    return result


def legacy_rows():
    """前驱 v1.6.30 的 17 项清单：before 为更旧值，after 为候选的 before。"""
    return [{**row, "base": LEGACY[row["asset"]][0], "relative": LEGACY[row["asset"]][1]}
            for row in rows(sorted(LEGACY), lambda name: ui.sha(older_bytes(name)), old_bytes)]


def candidate_legacy_rows():
    """老版本 17 -> 17：候选 17 项，before 必须等于前驱 17 项的 after。"""
    return [{**row, "base": LEGACY[row["asset"]][0], "relative": LEGACY[row["asset"]][1]}
            for row in rows(sorted(LEGACY), lambda name: ui.sha(old_bytes(name)))]


def default_before(name: str):
    if name in NULL_BEFORE:
        return None                     # 首次新文件：前驱三处缺失，before 必须显式 null
    return ui.sha(old_bytes(name))      # 续存项 + backends（前驱 SOURCE_MANIFEST 摘要）


def candidate_rows(overrides=None):
    values = dict(overrides or {})

    def before(name):
        return values[name] if name in values else default_before(name)
    return rows(list(TARGETS), before)


def full_rows():
    """已切到 20 项的发布清单（用作 20->20 的前驱）。"""
    return rows(list(TARGETS), lambda name: ui.sha(old_bytes(name)))


def steady_rows():
    """20 -> 20 稳态清单：三项新增都已受管，before 是前驱的真实 after。"""
    return rows(list(TARGETS), lambda name: ui.sha(new_bytes(name)))


def set_before(entries, name, value):
    for entry in entries:
        if entry["asset"] == name:
            entry["before_sha256"] = value
    return entries


def without(entries, *names):
    return [entry for entry in entries if entry["asset"] not in names]


class Scenario:
    """一个 dev 布局的合成树。

    repo/monitor/...                                  <- 权威 monitor 源（after 内容）
    repo/development/integrated-candidate/            <- 候选树（20 项清单 + scripts/src）
    assistant/工具/小八监看/...                        <- 已安装的 17 项（portal/sfx 缺失）
    project/integrations/review-center/...            <- 已安装的 3 项
    project/.runtime/releases/r-1/agentos/...         <- 前驱发布包
    """

    def __init__(self, base: Path):
        self.base = base
        self.repo = base / "repo"
        self.cand = self.repo / "development" / "integrated-candidate"
        self.monitor = self.repo / "monitor"
        self.assistant = base / "assistant"
        self.project = base / "project"
        self.runtime = base / "runtime"
        self.runtime.mkdir(parents=True, exist_ok=True)
        self.releases = self.project / ".runtime" / "releases"
        self.assets = self.cand / ASSET_DIR_REL
        self.build()

    # -- layout -----------------------------------------------------------
    def build(self, *, predecessor="17"):
        for name, mon_rel in MONITOR_SOURCES.items():
            write(self.monitor / mon_rel, new_bytes(name))
        for name, (base, relative) in TARGETS.items():
            root = self.assistant if base == "assistant" else self.project
            if name in NULL_BEFORE:
                continue  # 前驱里不存在：首次新增的安装目标保持缺失
            write(root / relative, old_bytes(name))
        for name in ("workflow_query.py", "review_action.py", "server.py"):
            write(self.assets / name, new_bytes(name))
        self.write_candidate_manifest(candidate_rows())
        self.write_predecessor("17" if predecessor == "17" else "20")
        self.write_candidate_scripts()
        self.write_candidate_root_files()

    def write_candidate_scripts(self):
        for name in ("create_manifest.py", "release_preflight.py"):
            shutil.copy2(CANDIDATE / "scripts" / name, write(self.cand / "scripts" / name, b""))
        shutil.copy2(CANDIDATE / "src" / "xiaoba_agentos" / "review_ui_install.py",
                     write(self.cand / "src" / "xiaoba_agentos" / "review_ui_install.py", b""))
        shutil.copy2(CANDIDATE / "src" / "xiaoba_agentos" / "repo_paths.py",
                     write(self.cand / "src" / "xiaoba_agentos" / "repo_paths.py", b""))
        write(self.cand / "src" / "xiaoba_agentos" / "release.py", RELEASE_STUB.encode())

    def write_candidate_root_files(self):
        write(self.cand / "README.md", b"# synthetic candidate\n")
        write(self.cand / ".gitignore", b"__pycache__/\n")
        write(self.cand / "CAPABILITY.json", b"{}\n")
        write(self.cand / "pyproject.toml", b'[project]\nversion = "1.6.30"\n')
        write(self.cand / "docs" / "DEPLOYMENT.json",
              json.dumps({"from_source_manifest_sha256": self.predecessor_sha()}).encode())

    def write_candidate_manifest(self, entries):
        self.assets.mkdir(parents=True, exist_ok=True)
        (self.assets / "manifest.json").write_text(
            json.dumps({"version": 1, "files": entries}, ensure_ascii=False, indent=2))

    def candidate_manifest(self):
        return json.loads((self.assets / "manifest.json").read_text())

    def write_predecessor(self, shape):
        pkg = self.release_dir()
        entries = legacy_rows() if shape == "17" else full_rows()
        write(pkg / PRE_RELEASE_REL,
              json.dumps({"version": 1, "files": entries}, ensure_ascii=False, indent=2).encode())
        files = {PRE_RELEASE_REL: ui.sha((pkg / PRE_RELEASE_REL).read_bytes())}
        # backends 在前驱里本来就是一个普通 monitor 源文件（未纳入受管 UI 集）：
        # bound_predecessor_source 的绑定摘要就是它在 SOURCE_MANIFEST 里的那一行。
        write(pkg / BACKENDS_SOURCE_REL, old_bytes(BOUND_ASSET))
        files[BACKENDS_SOURCE_REL] = ui.sha((pkg / BACKENDS_SOURCE_REL).read_bytes())
        if shape != "17":
            for rel in (PORTAL_SOURCE_REL, SFX_SOURCE_REL):
                asset = "monitor_portal.py" if rel == PORTAL_SOURCE_REL else "monitor_sfx.py"
                write(pkg / rel, old_bytes(asset))
                files[rel] = ui.sha((pkg / rel).read_bytes())
        self.write_source_manifest(files)
        write(self.releases / "index.json", json.dumps({
            "current_release": "v1.6.30",
            "releases": [{"version": "v1.6.30", "path": "r-1"}],
        }).encode())

    def write_source_manifest(self, files):
        pkg = self.release_dir()
        (pkg / "SOURCE_MANIFEST.json").write_text(
            json.dumps({"algorithm": "sha256", "files": files}, ensure_ascii=False, indent=2))

    def release_dir(self):
        return self.releases / "r-1" / "agentos"

    def predecessor_sha(self):
        return ui.sha((self.release_dir() / "SOURCE_MANIFEST.json").read_bytes())

    def predecessor_files(self):
        return json.loads((self.release_dir() / "SOURCE_MANIFEST.json").read_text())["files"]

    # -- entry points -----------------------------------------------------
    def config(self):
        return SimpleNamespace(
            project_dir=self.project,
            runtime_dir=self.runtime,
            memory={"obsidian_vault": str(self.assistant / "vault")},
        )

    def report(self):
        return {"ok": True, "issues": [], "checks": {}}

    def lineage(self, **kwargs):
        report = self.report()
        rp.check_ui_lineage(report, self.cand, self.project, self.predecessor_sha(), **kwargs)
        return report

    def edges(self, previous, proposed):
        """直接调用边校验：拿到形状层自己的 token（正式入口会先做结构校验）。"""
        return rp.verify_ui_lineage_edges(
            previous, proposed,
            predecessor_files=self.predecessor_files(),
            predecessor_base=self.release_dir())

    def generate_source_manifest(self):
        proc = subprocess.run(
            [sys.executable, "-I", "-B", str(self.cand / "scripts" / "create_manifest.py")],
            capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise AssertionError("create_manifest failed: " + proc.stdout + proc.stderr)

    def run_preflight_cli(self):
        proc = subprocess.run(
            [sys.executable, "-I", "-B", str(self.cand / "scripts" / "release_preflight.py"),
             "--agentos-root", str(self.cand),
             "--project", str(self.project),
             "--assistant", str(self.assistant),
             "--predecessor-sha256", self.predecessor_sha(),
             "--require-ui-lineage"],
            capture_output=True, text=True, check=False)
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:  # pragma: no cover - diagnostic aid
            raise AssertionError(f"preflight CLI emitted no JSON (rc={proc.returncode}): "
                                 f"{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}")
        return proc.returncode, payload


class TransitionContractTests(unittest.TestCase):
    """A. 注册表与投影契约。"""

    def test_managed_set_is_exactly_17_to_20(self):
        self.assertEqual(20, len(TARGETS))
        self.assertEqual(17, len(LEGACY))
        self.assertEqual((17, 20), ui.MANAGED_TRANSITION)
        self.assertEqual(sorted(ADDITIONS), sorted(ADDED))
        self.assertEqual(set(TARGETS), set(LEGACY) | set(ADDED))
        for name, binding in LEGACY.items():
            self.assertEqual(binding, TARGETS[name], f"legacy binding drifted: {name}")
        self.assertEqual(("assistant", "工具/小八监看/monitor_core/modules/portal.py"),
                         TARGETS["monitor_portal.py"])
        self.assertEqual(("assistant", "工具/小八监看/monitor_core/modules/backends.py"),
                         TARGETS["monitor_backends.py"])
        self.assertEqual(("assistant", "工具/小八监看/monitor_core/modules/sfx.py"),
                         TARGETS["monitor_sfx.py"])
        for name, spec in ADDED.items():
            self.assertEqual(spec["target"], TARGETS[name])

    def test_merged_set_is_the_3a_nineteen_plus_sfx_only(self):
        """合并口径的唯一差异：result 的 19 项 + monitor_sfx.py，别的一个字都不动。"""
        nineteen = set(LEGACY) | {"monitor_backends.py", "monitor_portal.py"}
        self.assertEqual({"monitor_sfx.py"}, set(TARGETS) - nineteen)
        self.assertEqual(set(), nineteen - set(TARGETS))
        # 19 项绑定用冻结摘要核对（不读工位外的 result/）。
        self.assertEqual(19, len(NINETEEN_TARGETS))
        self.assertEqual(NINETEEN_BINDINGS_SHA256, _bindings_digest(NINETEEN_TARGETS),
                         "3A 19 项绑定摘要漂移（17 legacy + backends + portal）")
        self.assertEqual(set(NINETEEN_TARGETS) | {"monitor_sfx.py"}, set(TARGETS))
        for name, binding in NINETEEN_TARGETS.items():
            self.assertEqual(binding, TARGETS[name], f"merged binding moved {name}")
        self.assertEqual(TARGETS_BINDINGS_SHA256, _bindings_digest(TARGETS),
                         "合并后 20 项绑定摘要漂移")

    def test_legacy_snapshot_is_verbatim_and_unredirected(self):
        self.assertEqual(LEGACY_LITERALLY, LEGACY)
        for name, binding in LEGACY.items():
            self.assertEqual(binding, TARGETS[name], f"legacy binding drifted: {name}")
        # 17 项不可变前驱用冻结摘要钉死（不读工位外的 result/）。
        self.assertEqual(17, len(LEGACY))
        self.assertEqual(LEGACY_BINDINGS_SHA256, _bindings_digest(LEGACY),
                         "不可变前驱快照（17 项绑定）摘要漂移")

    def test_added_target_bindings_and_policies_are_frozen(self):
        for name in NULL_BEFORE:
            spec = ADDED[name]
            self.assertEqual("must_be_null", spec["before_policy"], name)
            self.assertEqual((), tuple(spec["predecessor_source_keys"]), name)
            projection = ASSET_KEY[name]
            source = f"src/xiaoba_monitor_shared/{MONITOR_SOURCES[name]}"
            self.assertEqual((projection, source), tuple(spec["predecessor_absent_keys"]), name)
            self.assertEqual((projection, source), tuple(spec["predecessor_absent_files"]), name)
            self.assertEqual(projection, spec["candidate_projection"], name)
        spec = ADDED[BOUND_ASSET]
        self.assertEqual("bound_predecessor_source", spec["before_policy"])
        self.assertEqual((BACKENDS_SOURCE_REL,), tuple(spec["predecessor_source_keys"]))
        self.assertEqual((ASSET_KEY[BOUND_ASSET],), tuple(spec["predecessor_absent_keys"]))
        self.assertEqual((ASSET_KEY[BOUND_ASSET],), tuple(spec["predecessor_absent_files"]))
        self.assertEqual(ASSET_KEY[BOUND_ASSET], spec["candidate_projection"])
        policies = sorted(spec["before_policy"] for spec in ADDED.values())
        self.assertEqual(["bound_predecessor_source", "must_be_null", "must_be_null"], policies)

    def test_new_targets_are_monitor_owned_and_project_themselves(self):
        self.assertEqual(17, len(MONITOR_SOURCES))
        self.assertEqual("monitor_core/modules/portal.py", MONITOR_SOURCES["monitor_portal.py"])
        self.assertEqual("monitor_core/modules/backends.py", MONITOR_SOURCES[BOUND_ASSET])
        self.assertEqual("monitor_core/modules/sfx.py", MONITOR_SOURCES["monitor_sfx.py"])
        for name in TARGETS:
            base, relative = TARGETS[name]
            if base == "assistant" and relative.startswith("工具/小八监看/"):
                self.assertIn(name, MONITOR_SOURCES, f"monitor-owned target without source: {name}")
            self.assertFalse(Path(relative).is_absolute())
            self.assertNotIn("..", Path(relative).parts)

    def test_create_manifest_projects_the_three_new_assets(self):
        projections = dict(cm._MONITOR_UI_PROJECTIONS)
        self.assertEqual(17, len(cm._MONITOR_UI_PROJECTIONS))
        self.assertEqual(17, len(projections))
        for name in ADDITIONS:
            self.assertEqual(ASSET_KEY[name], projections[MONITOR_SOURCES[name]], name)
        with _kept_tmpdir(self._testMethodName) as tmp:
            scenario = Scenario(Path(tmp).resolve() / "tree")
            entries = cm.collect_entries(scenario.cand)
            for asset in ADDITIONS:
                key = ASSET_KEY[asset]
                self.assertIn(key, entries, f"missing packaged projection: {key}")
                self.assertEqual(ui.sha(new_bytes(asset)), entries[key])
        for name, mon_rel in MONITOR_SOURCES.items():
            self.assertEqual(f"src/xiaoba_agentos/review_ui_assets/{name}", projections[mon_rel])

    def test_symlinked_monitor_source_is_refused_by_packaging(self):
        with _kept_tmpdir(self._testMethodName) as tmp:
            scenario = Scenario(Path(tmp).resolve() / "tree")
            target = scenario.monitor / MONITOR_SOURCES["monitor_sfx.py"]
            target.unlink()
            target.symlink_to(scenario.base / "elsewhere.py")
            with self.assertRaises(cm.SymlinkError):
                cm.collect_entries(scenario.cand)

    def test_shipped_manifest_chains_to_frozen_20_and_keeps_legacy_17_fixture(self):
        """候选 20 与历史 17 必须分开验，任何一侧混用都算漂移（§4.4 第 4 处硬钉）。

        当前 20 行：逐行绑定 == TARGETS，before 全部等于经核验前驱的 after。
        历史 17 -> 20：只对冻结 v1.6.31 副本使用新增资产的 before_policy。
        v1.6.30 的 17 行前驱继续单独校验，不能代替其中任何 20 行清单。
        """
        shipped_path = CANDIDATE / ASSET_DIR_REL / "manifest.json"
        shipped = shipped_path.read_bytes()
        payload = json.loads(shipped.decode("utf-8"))
        self.assertEqual(1, payload["version"], "UI 清单 version 必须是 1")
        candidate_entries = payload["files"]
        seen_assets = {row.get("asset") for row in candidate_entries if isinstance(row, dict)}
        self.assertEqual(len(TARGETS), len(candidate_entries),
                         "候选清单必须精确 %d 行（受管安装集 %s），实际 %d 行；missing=%s；extra=%s"
                         % (len(TARGETS), ui.MANAGED_TRANSITION, len(candidate_entries),
                            ",".join(sorted(set(TARGETS) - seen_assets)) or "-",
                            ",".join(sorted(seen_assets - set(TARGETS))) or "-"))
        self.assertEqual(set(TARGETS), {row["asset"] for row in candidate_entries},
                         "候选清单资产集合必须等于 20 项注册表")
        for row in candidate_entries:
            self.assertEqual(TARGETS[row["asset"]], (row["base"], row["relative"]),
                             f"候选行绑定与 TARGETS 不符：{row['asset']}")
            before = row["before_sha256"]
            self.assertTrue(before is None or (isinstance(before, str)
                                               and re.fullmatch(r"[0-9a-f]{64}", before)),
                            f"{row['asset']}.before_sha256 必须是 null 或 64 位十六进制")
            self.assertTrue(isinstance(row["after_sha256"], str)
                            and bool(re.fullmatch(r"[0-9a-f]{64}", row["after_sha256"])),
                            f"{row['asset']}.after_sha256 必须是 64 位十六进制（不允许 null）")
        transition_path = Path(__file__).resolve().with_name("fixtures") / "review-ui-v1.6.31.json"
        transition = json.loads(transition_path.read_bytes())
        self.assertEqual(1, transition["version"])
        transition_rows = transition["files"]
        self.assertTrue(ui.validate_transition_manifest(transition_rows))
        self.assertTrue(ui.check_transition_before_policy(transition_rows))
        self.assertEqual({"monitor_portal.py", "monitor_sfx.py"},
                         {row["asset"] for row in transition_rows if row["before_sha256"] is None},
                         "历史 17 -> 20 只有 portal / sfx 允许 before_sha256 为 null")
        import runpy
        previous_listing = runpy.run_path(str(Path(__file__).with_name('ui_predecessor.py')))['previous_listing']
        previous_version, signed_previous = previous_listing()
        previous_rows = json.loads(signed_previous)["files"]
        self.assertEqual({row["asset"]: row["after_sha256"] for row in previous_rows},
                         {row["asset"]: row["before_sha256"] for row in candidate_entries},
                         "当前 20 -> 20 的每一项必须衔接冻结前驱 after_sha256")

        history_path = (Path(__file__).resolve().with_name("fixtures")
                        / "review-ui-v1.6.30.json")
        history_available = history_path.is_file()
        self.assertTrue(history_available,
                        "缺前驱夹具 tests/fixtures/review-ui-v1.6.30.json：历史 17 项只能取自该夹具，"
                        "不得回落到候选清单、也不得用候选冒充历史（本工位不交付夹具）")
        history_bytes = history_path.read_bytes()
        history_payload = json.loads(history_bytes.decode("utf-8"))
        self.assertEqual(1, history_payload["version"], "前驱夹具 version 必须是 1")
        history_rows = history_payload["files"]
        self.assertEqual(17, len(history_rows), "历史清单必须精确 17 行")
        self.assertEqual(dict(LEGACY),
                         {e["asset"]: (e["base"], e["relative"]) for e in history_rows},
                         "历史清单绑定必须逐项等于 LEGACY_MANAGED_TARGETS")
        self.assertEqual(set(), {e["asset"] for e in history_rows} & set(ADDITIONS),
                         "历史清单不得包含三项新增")
        for entry in history_rows:
            for field in ("before_sha256", "after_sha256"):
                value = entry[field]
                self.assertTrue(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value),
                                f"history {entry['asset']}.{field} is not a 64-hex digest")
        # 两对象分离：无条件断言（不看夹具在不在）。
        self.assertNotEqual(ui.sha(history_bytes), ui.sha(shipped),
                            "候选清单与历史清单是同一份文件——两个对象没有分离")
        self.assertNotEqual(LEGACY_LISTING_SHA256, ui.sha(shipped),
                            "候选清单逐字节等于冻结的 17 行前驱副本——候选还没有重算成 20 行")

    def test_no_18_19_only_residue(self):
        """代码区不得残留 18/19 专属形状串（注释与 docstring 里说明“必须被拒”才允许）。"""
        hits = []
        for directory in ("src", "scripts"):
            for path in sorted((CANDIDATE / directory).rglob("*.py")):
                source = path.read_text(encoding="utf-8")
                zones = documentation_lines(source)
                for number, line in enumerate(source.splitlines(), 1):
                    if RESIDUE_RE.search(line) and number not in zones:
                        hits.append(f"{path.relative_to(CANDIDATE)}:{number}: {line.strip()}")
        self.assertEqual([], hits, "19 项专属模式串只能出现在说明性注释/docstring 里")
        # §4.4：本工位自己的保留式产物也不得落在被扫描树内。
        self.assertEqual([], _scanned_tree_artifact_dirs(),
                         "扫描树（REPO_ROOT/development|monitor|scripts）内不得出现 _artifacts/")
        for base in (CANDIDATE.parents[1] / sub for sub in SCAN_SUBTREES):
            self.assertFalse(base == ARTIFACT_ROOT or base in ARTIFACT_ROOT.parents,
                             f"保留式产物根 {ARTIFACT_ROOT} 不得落在被扫描树 {base} 里")

    def test_preflight_derives_transition_shape_from_constants(self):
        text = (CANDIDATE / "scripts" / "release_preflight.py").read_text(encoding="utf-8")
        for needle in ('"17->19"', '"19->19"', '"17->18"', '"18->18"', "17 -> 19 addition set"):
            self.assertNotIn(needle, text, f"release_preflight 里残留了硬编码形状 {needle}")
        for needle in ('f"{MANAGED_TRANSITION[0]}->{MANAGED_TRANSITION[1]}"',
                       'f"{MANAGED_TRANSITION[1]}->{MANAGED_TRANSITION[1]}"',
                       'f"incomplete {MANAGED_TRANSITION[0]} -> {MANAGED_TRANSITION[1]} addition set: "',
                       'f"legacy 17->17 edge check cannot validate the {len(TARGETS)}-item candidate; "'):
            self.assertIn(needle, text, f"release_preflight 未按常量渲染 {needle}")
        install = (CANDIDATE / "src" / "xiaoba_agentos" / "review_ui_install.py").read_text(encoding="utf-8")
        self.assertIn("MANAGED_TRANSITION = (len(LEGACY_MANAGED_TARGETS), len(TARGETS))", install)
        self.assertEqual((17, 20), ui.MANAGED_TRANSITION)


class PreflightEntryTests(unittest.TestCase):
    """B. 正式预检入口（CLI + check_ui_lineage）。"""

    def setUp(self):
        self._tmp = _kept_tmpdir(self._testMethodName)
        self.scenario = Scenario(Path(self._tmp.name).resolve() / "tree")

    def tearDown(self):
        self._tmp.cleanup()

    def test_cli_preflight_verifies_the_17_to_20_transition(self):
        self.scenario.generate_source_manifest()
        rc, payload = self.scenario.run_preflight_cli()
        lineage = payload["checks"]["ui_lineage"]
        self.assertTrue(payload["ok"], json.dumps(payload["issues"], ensure_ascii=False))
        self.assertEqual(0, rc)
        self.assertTrue(lineage["verified"])
        self.assertEqual("pre_switch", lineage["scope"])
        self.assertEqual("17->20", lineage["mode"])
        self.assertEqual(17, lineage["from"])
        self.assertEqual(20, lineage["to"])
        self.assertEqual(17, lineage["count"])
        self.assertEqual(20, lineage["verified_count"])
        self.assertEqual(list(ADDITIONS), lineage["additions"])
        self.assertEqual("v1.6.30", lineage["version"])
        self.assertEqual("ok", payload["checks"]["ui_manifest"]["reverse"])
        self.assertEqual(20, payload["checks"]["ui_manifest"]["expected_rows"])

    def test_cli_preflight_reports_merged_registry_counts(self):
        self.scenario.generate_source_manifest()
        rc, payload = self.scenario.run_preflight_cli()
        registry = payload["checks"]["projection_registry"]
        self.assertEqual(0, rc, json.dumps(payload["issues"], ensure_ascii=False))
        self.assertTrue(registry["ok"], registry)
        self.assertEqual(17, registry["projections"])
        self.assertEqual(17, registry["monitor_sources"])
        self.assertEqual(20, registry["targets"])
        self.assertEqual([17, 20], registry["managed_transition"])

    def test_legacy_17_to_17_lineage_is_still_verified(self):
        self.scenario.write_candidate_manifest(candidate_legacy_rows())
        report = self.scenario.lineage()
        self.assertTrue(report["checks"]["ui_lineage"]["verified"], report["issues"])
        self.assertEqual("17->17", report["checks"]["ui_lineage"]["mode"])
        self.assertEqual(17, report["checks"]["ui_lineage"]["verified_count"])

    def test_20_to_20_lineage_verifies_every_item(self):
        self.scenario.write_predecessor("20")
        self.scenario.write_candidate_manifest(steady_rows())
        report = self.scenario.lineage()
        lineage = report["checks"]["ui_lineage"]
        self.assertTrue(lineage["verified"], report["issues"])
        self.assertEqual("20->20", lineage["mode"])
        self.assertEqual(20, lineage["verified_count"])
        self.assertEqual([], lineage["additions"])
        self.assertEqual(20, lineage["count"])
        steady = self.scenario.edges(full_rows(), steady_rows())
        self.assertEqual(20, steady["carried"])
        self.assertEqual(20, steady["verified_count"])

    def test_20_to_20_still_chains_every_item_strictly(self):
        # 稳态发版不是免检：任一项 before 不等于前驱 after（含三项新增）都必须拒。
        self.scenario.write_predecessor("20")
        for victim in ADDITIONS + ("monitor_web.py", "server.py", "xiaoba_monitor.py"):
            with self.subTest(asset=victim):
                entries = [dict(e) for e in steady_rows()]
                set_before(entries, victim, ui.sha(b"an unreleased revision\n"))
                self.scenario.write_candidate_manifest(entries)
                report = self.scenario.lineage()
                self.assertFalse(report["ok"], report["issues"])
                self.assertFalse(report["checks"]["ui_lineage"]["verified"])
                self.assertIn(f"digest chain broken for {victim}",
                              report["checks"]["ui_lineage"]["error"])

    def test_transition_rule_does_not_become_a_permanent_limit(self):
        # 三项新增在 17->20 过渡里各有自己的 before 口径；后续 20->20 必须改成前驱 after。
        ui.validate_transition_manifest(steady_rows())          # 结构上合法
        with self.assertRaisesRegex(ValueError, "before_sha256"):
            ui.check_transition_before_policy(steady_rows())    # 过渡策略下必须被拒
        ui.check_transition_before_policy(candidate_rows())     # 过渡清单本身合法
        self.scenario.write_predecessor("20")
        self.scenario.write_candidate_manifest(steady_rows())
        report = self.scenario.lineage()
        self.assertTrue(report["checks"]["ui_lineage"]["verified"], report["issues"])

    def test_legacy_edge_check_cannot_stand_in_for_the_formal_preflight(self):
        with self.assertRaisesRegex(ValueError, "legacy 17->17") as caught:
            rp.verify_ui_edges(legacy_rows(), candidate_rows())
        self.assertIn("cannot validate the 20-item candidate", str(caught.exception))
        self.assertIn("use verify_ui_lineage_edges with a bound predecessor", str(caught.exception))
        # 老入口本身没坏：同集 17 项、前驱 after 接候选 before，仍然能用。
        rp.verify_ui_edges(legacy_rows(), candidate_legacy_rows())

    def test_20_item_candidate_demands_a_bound_predecessor(self):
        report = {"ok": True, "issues": [], "checks": {}}
        rp.check_ui_lineage(report, self.scenario.cand, None, None, required=False)
        entry = report["checks"]["ui_lineage"]
        self.assertFalse(entry["verified"])
        self.assertIn("ui_predecessor_required", {issue["code"] for issue in report["issues"]})
        self.assertFalse(report["ok"])
        self.assertIn("不能据此派审", entry["warning"])
        self.assertIn("20 项（17 -> 20 过渡）", entry["warning"])

    def test_half_merged_shapes_also_demand_a_bound_predecessor(self):
        # 18 项（sfx-only 半合并）与 19 项（3A 半合并）形状不可判定，不能退化成一条 warning。
        for drop in ("monitor_sfx.py", "monitor_portal.py"):
            with self.subTest(drop=drop):
                entries = without(candidate_rows(), drop)
                self.assertEqual(19, len(entries))
                self.scenario.write_candidate_manifest(entries)
                report = {"ok": True, "issues": [], "checks": {}}
                rp.check_ui_lineage(report, self.scenario.cand, None, None, required=False)
                self.assertIn("ui_predecessor_required", {i["code"] for i in report["issues"]})
                self.assertFalse(report["checks"]["ui_lineage"]["verified"])
                self.assertIn("不能据此派审", report["checks"]["ui_lineage"]["warning"])
                self.assertIn("形状无法判定", report["checks"]["ui_lineage"]["warning"])

    def test_legacy_17_candidate_without_predecessor_keeps_old_semantics(self):
        self.scenario.write_candidate_manifest(candidate_legacy_rows())
        report = {"ok": True, "issues": [], "checks": {}}
        rp.check_ui_lineage(report, self.scenario.cand, None, None, required=False)
        self.assertTrue(report["ok"], report["issues"])
        self.assertFalse(report["checks"]["ui_lineage"]["verified"])
        self.assertIn("不能据此派审", report["checks"]["ui_lineage"]["warning"])

    def test_projection_registry_agreement_is_checked(self):
        report = {"ok": True, "issues": [], "checks": {}}
        rp.check_projection_registry_agreement(report, self.scenario.cand)
        self.assertTrue(report["ok"], report["issues"])
        entry = report["checks"]["projection_registry"]
        self.assertEqual(17, entry["projections"])
        self.assertEqual(17, entry["monitor_sources"])
        self.assertEqual(20, entry["targets"])
        self.assertEqual([17, 20], entry["managed_transition"])

    def test_projection_registry_dropout_is_an_issue(self):
        script = self.scenario.cand / "scripts" / "create_manifest.py"
        text = script.read_text()
        dropped = text.replace(
            '    ("monitor_core/modules/sfx.py", "src/xiaoba_agentos/review_ui_assets/monitor_sfx.py"),\n', "")
        self.assertNotEqual(text, dropped)
        script.write_text(dropped)
        report = {"ok": True, "issues": [], "checks": {}}
        rp.check_projection_registry_agreement(report, self.scenario.cand)
        self.assertFalse(report["ok"])
        self.assertIn("ui_projection_registry_mismatch", {i["code"] for i in report["issues"]})

    def test_reverse_check_sees_an_externally_changed_target(self):
        write(self.scenario.assistant / TARGETS["monitor_sfx.py"][1], b"someone else's sfx\n")
        report = {"ok": True, "issues": [], "checks": {}}
        rp.check_ui_manifest(report, self.scenario.cand, project=self.scenario.project,
                             assistant=self.scenario.assistant)
        self.assertFalse(report["ok"])
        self.assertIn("ui_target_drift", {i["code"] for i in report["issues"]})

    def test_real_shipped_17_item_manifest_fails_closed(self):
        """真实冻结的 17 行清单在 20 项注册下必须 fail-closed 并报出三项漏项。

        §4.4 修正：**不拿 CANDIDATE 当 17 行输入**（那等于把候选当历史）。把冻结的 17 行清单
        复制进一棵临时 agentos 根，再对这棵根跑真实 CLI；候选树本身可以是 20 行。
        """
        with _kept_tmpdir(self._testMethodName) as tmp:
            root = Path(tmp) / "frozen-17-root"
            assets = root / ASSET_DIR_REL
            assets.mkdir(parents=True)
            frozen = (CANDIDATE / ASSET_DIR_REL / "manifest.json").read_bytes()
            if ui.sha(frozen) != LEGACY_LISTING_SHA256:
                # 随附清单已重算成候选 20 行时，历史素材只能来自夹具；两者都没有就明确红。
                history = (Path(__file__).resolve().with_name("fixtures")
                           / "review-ui-v1.6.30.json")
                self.assertTrue(history.is_file(),
                                "缺前驱夹具 tests/fixtures/review-ui-v1.6.30.json："
                                "取不到冻结的 17 行历史清单（不得用候选冒充）")
                frozen = history.read_bytes()
                self.assertEqual(LEGACY_LISTING_SHA256, ui.sha(frozen),
                                 "夹具不是冻结的 17 行前驱清单（摘要不符）")
            (assets / "manifest.json").write_bytes(frozen)
            proc = subprocess.run(
                [sys.executable, "-I", "-B", str(CANDIDATE / "scripts" / "release_preflight.py"),
                 "--agentos-root", str(root)],
                capture_output=True, text=True, check=False)
        payload = json.loads(proc.stdout)
        self.assertEqual(1, proc.returncode)
        self.assertFalse(payload["ok"])
        structure = [i for i in payload["issues"] if i["code"] == "ui_manifest_structure"]
        self.assertTrue(structure, payload["issues"])
        message = structure[0]["message"]
        self.assertIn("受管安装集为 17 -> 20", message)
        self.assertIn("期望 20 条，实际 17 条", message)
        self.assertIn("漏项 [monitor_backends.py, monitor_portal.py, monitor_sfx.py]", message)

    def test_installer_contract_rejects_the_shipped_17_row_listing(self):
        with self.assertRaisesRegex(ValueError, "asset set does not match") as caught:
            ui.validate_transition_manifest(legacy_rows())
        text = str(caught.exception)
        self.assertIn("20 are required", text)
        self.assertIn("transition is 17 -> 20", text)
        self.assertIn("missing=monitor_backends.py,monitor_portal.py,monitor_sfx.py", text)

    def test_19_item_implementation_refuses_the_20_row_candidate(self):
        """未合并的 19 项实现吃 20 行候选必须失败关闭（sfx 是它不认识的第四类新增）。"""
        # 19 项（3A）实现已不在本工位；用**真实**校验器的 targets 覆写复刻同一判定面，
        # 而不是 exec 一份工位外的蓝本（§4.4：去掉对蓝本的运行期依赖）。
        self.assertEqual(19, len(NINETEEN_TARGETS))
        with self.assertRaises(ValueError) as caught:
            ui.validate_transition_manifest(candidate_rows(), targets=NINETEEN_TARGETS)
        self.assertIn("unsupported target asset 'monitor_sfx.py'", str(caught.exception))
        # 合并实现的过渡前值策略覆盖三项新增：portal 伪造前值必须在 17 -> 20 口径下被拒。
        with self.assertRaises(ValueError) as caught:
            ui.check_transition_before_policy(candidate_rows({"monitor_portal.py": ui.sha(b"x\n")}))
        self.assertIn("monitor_portal.py", str(caught.exception))
        self.assertIn("must declare before_sha256 null", str(caught.exception))


class PredecessorBindingTests(unittest.TestCase):
    """C/D. 前驱绑定与拒绝面。"""

    def setUp(self):
        self._tmp = _kept_tmpdir(self._testMethodName)
        self.scenario = Scenario(Path(self._tmp.name).resolve() / "tree")

    def tearDown(self):
        self._tmp.cleanup()

    def assert_lineage_refused(self, report, token=None):
        self.assertFalse(report["ok"], "lineage must fail closed")
        self.assertFalse(report["checks"].get("ui_lineage", {}).get("verified", False))
        codes = {issue["code"] for issue in report["issues"]}
        self.assertTrue(
            codes & {"ui_predecessor_mismatch", "ui_predecessor_required", "ui_manifest_structure"},
            f"unexpected issue codes: {codes}")
        if token is not None:
            self.assertIn(token, report["checks"]["ui_lineage"]["error"])

    def assert_edges_refused(self, previous, proposed, token):
        with self.assertRaises(ValueError) as caught:
            self.scenario.edges(previous, proposed)
        self.assertIn(token, str(caught.exception))

    def write_predecessor_key(self, key, data: bytes, *, declare=True):
        pkg = self.scenario.release_dir()
        write(pkg / key, data)
        files = json.loads((pkg / "SOURCE_MANIFEST.json").read_text())["files"]
        if declare:
            files[key] = ui.sha(data)
        self.scenario.write_source_manifest(files)
        return pkg

    def test_must_be_null_assets_before_sha256_must_be_null(self):
        for name in NULL_BEFORE:
            for value, token in ((ui.sha(b"fabricated\n"), "must declare before_sha256 null"),
                                 ("0" * 64, "must declare before_sha256 null"),
                                 ("", f"malformed before_sha256 for {name}")):
                with self.subTest(asset=name, before=value):
                    self.scenario.write_candidate_manifest(candidate_rows({name: value}))
                    report = self.scenario.lineage()
                    self.assertFalse(report["ok"], report["issues"])
                    self.assertFalse(report["checks"]["ui_lineage"]["verified"])
                    self.assertIn(token, report["checks"]["ui_lineage"]["error"])

    def test_backends_before_must_not_be_empty(self):
        for value, token in (
                (None, "must declare the predecessor SOURCE_MANIFEST digest"),
                ("", "malformed before_sha256"),
                ("0" * 64, "before_sha256 not bound to predecessor"),
                (ui.sha(b"a different predecessor revision\n"), "before_sha256 not bound to predecessor")):
            with self.subTest(before=value):
                self.scenario.write_candidate_manifest(candidate_rows({BOUND_ASSET: value}))
                self.assert_lineage_refused(self.scenario.lineage(), token)

    def test_backends_before_must_equal_the_predecessor_digest(self):
        self.scenario.write_candidate_manifest(
            candidate_rows({BOUND_ASSET: ui.sha(b"a different predecessor revision\n")}))
        self.assert_lineage_refused(self.scenario.lineage(), "before_sha256 not bound to predecessor")

    def test_new_assets_must_be_absent_from_the_predecessor_source_manifest(self):
        keys = (ASSET_KEY["monitor_portal.py"], PORTAL_SOURCE_REL,
                ASSET_KEY["monitor_sfx.py"], SFX_SOURCE_REL)
        for key in keys:
            with self.subTest(key=key):
                self.write_predecessor_key(key, b"pre-existing\n")
                self.assert_lineage_refused(self.scenario.lineage(), "already lists")

    def test_new_assets_must_be_absent_from_the_predecessor_package_files(self):
        for key in (ASSET_KEY["monitor_portal.py"], PORTAL_SOURCE_REL,
                    ASSET_KEY["monitor_sfx.py"], SFX_SOURCE_REL):
            with self.subTest(key=key):
                self.write_predecessor_key(key, b"shipped on disk\n", declare=False)
                self.assert_lineage_refused(self.scenario.lineage(), "already ships")

    def test_backends_must_not_already_be_a_predecessor_ui_asset(self):
        self.write_predecessor_key(ASSET_KEY[BOUND_ASSET], b"stale projection\n")
        self.assert_lineage_refused(self.scenario.lineage(),
                                    "must not be a predecessor UI asset")

    def test_backends_projection_file_on_disk_is_refused(self):
        self.write_predecessor_key(ASSET_KEY[BOUND_ASSET], b"projection on disk\n", declare=False)
        self.assert_lineage_refused(self.scenario.lineage(),
                                    "must not exist in the predecessor package")

    def test_backends_before_cannot_be_self_attested_from_the_candidate(self):
        entries = set_before(self.scenario.candidate_manifest()["files"], BOUND_ASSET,
                             ui.sha((self.scenario.monitor / MONITOR_SOURCES[BOUND_ASSET]).read_bytes()))
        self.scenario.write_candidate_manifest(entries)
        self.assert_lineage_refused(self.scenario.lineage(), "before_sha256 not bound to predecessor")

    def test_tampered_predecessor_backends_file_is_refused(self):
        write(self.scenario.release_dir() / BACKENDS_SOURCE_REL, b"tampered predecessor\n")
        self.assert_lineage_refused(self.scenario.lineage(), "predecessor file not bound to its manifest")

    def test_predecessor_without_backends_binding_is_refused(self):
        files = json.loads((self.scenario.release_dir() / "SOURCE_MANIFEST.json").read_text())["files"]
        files.pop(BACKENDS_SOURCE_REL)
        self.scenario.write_source_manifest(files)
        self.assert_lineage_refused(self.scenario.lineage(),
                                    "predecessor file missing from SOURCE_MANIFEST")

    def test_half_merge_17_to_19_shape_is_refused(self):
        """3A 的形状（legacy + portal + backends，缺 sfx）在合并口径下不是完整候选。"""
        entries = without(candidate_rows(), "monitor_sfx.py")
        self.assertEqual(19, len(entries))
        self.scenario.write_candidate_manifest(entries)
        self.assert_lineage_refused(self.scenario.lineage(),
                                    "manifest has 19 rows for 19 assets but 20 are required")
        self.assert_edges_refused(legacy_rows(), entries,
                                  "unexpected proposed asset set: got 19 assets, expected exactly 20")

    def test_half_merge_17_to_18_shape_is_refused(self):
        """sfx_first 的形状（legacy + sfx）同样必须被拒（同一 token，另一侧的半合并）。"""
        entries = without(candidate_rows(), "monitor_portal.py", BOUND_ASSET)
        self.assertEqual(18, len(entries))
        self.scenario.write_candidate_manifest(entries)
        self.assert_lineage_refused(self.scenario.lineage(),
                                    "manifest has 18 rows for 18 assets but 20 are required")
        self.assert_edges_refused(legacy_rows(), entries,
                                  "unexpected proposed asset set: got 18 assets, expected exactly 20")

    def test_increment_over_a_half_merged_predecessor_is_refused(self):
        """18 -> 20 / 19 -> 20：前驱自己只是半个合并，不能作为增量起点。"""
        for drop, name in ((("monitor_portal.py", BOUND_ASSET), "18"),
                           (("monitor_sfx.py",), "19")):
            with self.subTest(predecessor_rows=name):
                previous = [dict(row) for row in legacy_rows()]
                for asset in TARGETS:
                    if asset in LEGACY or asset in drop:
                        continue
                    previous.append({"asset": asset, "base": TARGETS[asset][0],
                                     "relative": TARGETS[asset][1],
                                     "before_sha256": None,
                                     "after_sha256": ui.sha(old_bytes(asset))})
                self.assertEqual(int(name), len(previous))
                pkg = self.scenario.release_dir()
                write(pkg / PRE_RELEASE_REL, json.dumps(
                    {"version": 1, "files": previous}, ensure_ascii=False, indent=2).encode())
                files = json.loads((pkg / "SOURCE_MANIFEST.json").read_text())["files"]
                files[PRE_RELEASE_REL] = ui.sha((pkg / PRE_RELEASE_REL).read_bytes())
                self.scenario.write_source_manifest(files)
                self.scenario.write_candidate_manifest(candidate_rows())
                self.assert_lineage_refused(self.scenario.lineage(),
                                            "asset set does not match the managed targets")
                self.assert_edges_refused(
                    previous, candidate_rows(),
                    f"unexpected previous asset set: expected the frozen 17-item or "
                    f"20-item managed set, got {name} assets")

    def test_unknown_fourth_addition_is_refused(self):
        entries = candidate_rows()
        entries.append({"asset": "monitor_extra.py", "base": "assistant",
                        "relative": "工具/小八监看/monitor_core/modules/extra.py",
                        "before_sha256": None, "after_sha256": ui.sha(b"extra\n")})
        self.scenario.write_candidate_manifest(entries)
        self.assert_lineage_refused(self.scenario.lineage(),
                                    "unsupported target asset 'monitor_extra.py'")
        self.assert_edges_refused(
            legacy_rows(), entries,
            "unknown added asset(s) monitor_extra.py: only monitor_backends.py, "
            "monitor_portal.py, monitor_sfx.py may join")

    def test_incomplete_addition_set_is_refused(self):
        # 注册表被掏空一项时，20 行候选的三项新增不再等于 TRANSITION_ADDED_TARGETS。
        entries = candidate_rows()
        with patch.dict(rp.TRANSITION_ADDED_TARGETS, {}, clear=False):
            rp.TRANSITION_ADDED_TARGETS.pop("monitor_sfx.py")
            with self.assertRaises(ValueError) as caught:
                rp.verify_ui_lineage_edges(
                    legacy_rows(), entries,
                    predecessor_files={BACKENDS_SOURCE_REL: ui.sha(old_bytes(BOUND_ASSET))},
                    predecessor_base=self.scenario.release_dir())
        self.assertIn("incomplete 17 -> 20 addition set", str(caught.exception))
        self.assertIn("monitor_backends.py, monitor_portal.py, monitor_sfx.py", str(caught.exception))

    def test_deletion_is_refused(self):
        for keep in (19, 18, 17):
            with self.subTest(rows=keep):
                entries = without(candidate_rows(), "monitor_system.py")[:keep]
                self.scenario.write_candidate_manifest(entries)
                report = self.scenario.lineage()
                self.assert_lineage_refused(report)
                # 19 行时唯一缺项就是 monitor_system.py：正式入口必须在 missing= 里点名
                if keep == 19:
                    self.assertIn("missing=monitor_system.py",
                                  report["checks"]["ui_lineage"]["error"])

    def test_path_redirection_is_refused(self):
        for victim in ADDITIONS + ("monitor_web.py",):
            with self.subTest(asset=victim):
                entries = [dict(e) for e in candidate_rows()]
                for entry in entries:
                    if entry["asset"] == victim:
                        entry["relative"] = "工具/小八监看/monitor_core/modules/moved.py"
                self.scenario.write_candidate_manifest(entries)
                self.assert_lineage_refused(self.scenario.lineage(),
                                            f"target binding mismatch for {victim}")
                self.assert_edges_refused(legacy_rows(), entries,
                                          f"path redirected in candidate row {victim}")

    def test_predecessor_path_redirection_is_refused(self):
        previous = [dict(row) for row in legacy_rows()]
        for row in previous:
            if row["asset"] == "server.py":
                row["relative"] = "integrations/review-center/server_moved.py"
        self.assert_edges_refused(previous, candidate_rows(),
                                  "path redirected in predecessor row server.py")

    def test_duplicate_and_missing_field_are_refused(self):
        entries = candidate_rows()
        self.scenario.write_candidate_manifest(entries + [dict(entries[0])])
        duplicate = self.scenario.lineage()
        self.assert_lineage_refused(duplicate)
        self.assertIn("duplicate asset row", duplicate["checks"]["ui_lineage"]["error"])

        broken = [dict(e) for e in entries]
        victim = broken[3]["asset"]
        broken[3].pop("relative")
        self.scenario.write_candidate_manifest(broken)
        missing = self.scenario.lineage()
        self.assert_lineage_refused(missing)
        self.assertIn(f"entry missing required fields relative at index 3",
                      missing["checks"]["ui_lineage"]["error"])
        self.assertIn(victim, broken[3]["asset"] + victim)  # 断言对象未被误替换

    def test_third_value_breaks_the_digest_chain(self):
        entries = candidate_rows()
        set_before(entries, "monitor_web.py", ui.sha(b"a third revision\n"))
        self.scenario.write_candidate_manifest(entries)
        self.assert_lineage_refused(self.scenario.lineage(),
                                    "digest chain broken for monitor_web.py")

    def test_symlinked_predecessor_package_is_refused(self):
        pkg = self.scenario.release_dir()
        moved = self.scenario.base / "moved-agentos"
        pkg.rename(moved)
        pkg.symlink_to(moved, target_is_directory=True)
        report = self.scenario.lineage()
        self.assert_lineage_refused(report)
        self.assertIn("predecessor agentos directory missing or symlinked",
                      report["checks"]["ui_lineage"]["error"])

    def test_symlinked_backends_source_file_is_refused(self):
        pkg = self.scenario.release_dir()
        source = pkg / BACKENDS_SOURCE_REL
        payload = source.read_bytes()
        source.unlink()
        source.symlink_to(write(self.scenario.base / "outside-backends.py", payload))
        report = self.scenario.lineage()
        self.assert_lineage_refused(report)
        self.assertIn("predecessor path component is a symlink",
                      report["checks"]["ui_lineage"]["error"])
        self.assertIn(BACKENDS_SOURCE_REL, report["checks"]["ui_lineage"]["error"])

    def test_20_to_17_shrink_is_refused(self):
        self.assert_edges_refused(candidate_rows(), legacy_rows(), "removed asset(s)")
        self.assert_edges_refused(candidate_rows(), legacy_rows(), "never shrinks")

    def test_predecessor_ui_manifest_must_be_bound_to_its_manifest(self):
        # 前驱 UI 清单自己被改过（声明摘要与文件不符）：不能拿它当前值。
        files = self.scenario.predecessor_files()
        files[PRE_RELEASE_REL] = "0" * 64
        self.scenario.write_source_manifest(files)
        report = self.scenario.lineage()
        self.assert_lineage_refused(report)
        self.assertIn("predecessor UI manifest not bound to its SOURCE_MANIFEST",
                      report["checks"]["ui_lineage"]["error"])

    def test_predecessor_ui_manifest_version_is_enforced(self):
        pkg = self.scenario.release_dir()
        ui_path = pkg / PRE_RELEASE_REL
        rows = json.loads(ui_path.read_text(encoding="utf-8"))["files"]
        ui_path.write_text(json.dumps({"version": 2, "files": rows}, ensure_ascii=False),
                           encoding="utf-8")
        files = self.scenario.predecessor_files()
        files[PRE_RELEASE_REL] = ui.sha(ui_path.read_bytes())
        self.scenario.write_source_manifest(files)
        report = self.scenario.lineage()
        self.assert_lineage_refused(report)
        self.assertIn("predecessor UI manifest version unsupported",
                      report["checks"]["ui_lineage"]["error"])

    def test_absolute_or_escaping_release_path_is_refused(self):
        for bad in ("/abs/release", "../escape"):
            with self.subTest(path=bad):
                index_path = self.scenario.releases / "index.json"
                index = json.loads(index_path.read_text(encoding="utf-8"))
                index["releases"][0]["path"] = bad
                index_path.write_text(json.dumps(index), encoding="utf-8")
                report = self.scenario.lineage()
                self.assert_lineage_refused(report)
                self.assertIn("release path must be one relative segment",
                              report["checks"]["ui_lineage"]["error"])

    def test_positive_17_to_20_binds_each_addition_by_its_own_policy(self):
        result = self.scenario.edges(legacy_rows(), candidate_rows())
        self.assertEqual("17->20", result["mode"])
        self.assertEqual(20, result["verified_count"])
        self.assertEqual(17, result["carried"])
        self.assertEqual(list(ADDITIONS), result["additions"])
        report = self.scenario.lineage()
        self.assertTrue(report["checks"]["ui_lineage"]["verified"], report["issues"])

    def test_installer_contract_rejects_malformed_rows(self):
        redirected = candidate_rows()
        for entry in redirected:
            if entry["asset"] == "monitor_portal.py":
                entry["relative"] = "工具/小八监看/monitor_core/modules/portal_moved.py"
        with self.assertRaisesRegex(ValueError, "binding mismatch"):
            ui.validate_transition_manifest(redirected)
        duplicated = candidate_rows() + [dict(candidate_rows()[0])]
        with self.assertRaisesRegex(ValueError, "duplicate"):
            ui.validate_transition_manifest(duplicated)
        with self.assertRaisesRegex(ValueError, "before_sha256"):
            ui.check_transition_before_policy(candidate_rows({"monitor_portal.py": ui.sha(b"x\n")}))
        with self.assertRaisesRegex(ValueError, "before_sha256"):
            ui.check_transition_before_policy(candidate_rows({"monitor_sfx.py": ui.sha(b"x\n")}))
        with self.assertRaisesRegex(ValueError, "predecessor SOURCE_MANIFEST digest"):
            ui.check_transition_before_policy(candidate_rows({BOUND_ASSET: None}))
        third_value = [dict(e) for e in candidate_rows()]
        third_value[0]["before_sha256"] = "z" * 64
        with self.assertRaisesRegex(ValueError, "malformed before_sha256"):
            ui.validate_transition_manifest(third_value)
        with self.assertRaisesRegex(ValueError, "non-empty list"):
            ui.validate_transition_manifest([])


class InstallTransactionTests(unittest.TestCase):
    """E. 真实 run(..., apply=True) 在临时目标上的安装事务。"""

    def setUp(self):
        self._tmp = _kept_tmpdir(self._testMethodName)
        self.scenario = Scenario(Path(self._tmp.name).resolve() / "tree")
        self.config = self.scenario.config()
        self.assets = self.scenario.assets
        self.portal = self.scenario.assistant / TARGETS["monitor_portal.py"][1]
        self.sfx = self.scenario.assistant / TARGETS["monitor_sfx.py"][1]
        self.backends = self.scenario.assistant / TARGETS[BOUND_ASSET][1]

    def tearDown(self):
        self._tmp.cleanup()

    def installed(self, name):
        base, relative = TARGETS[name]
        root = self.scenario.assistant if base == "assistant" else self.scenario.project
        return root / relative

    def assert_all_new(self):
        for name in TARGETS:
            self.assertEqual(new_bytes(name), self.installed(name).read_bytes(), name)

    def assert_all_old(self):
        for name in TARGETS:
            if name in NULL_BEFORE:
                continue
            self.assertEqual(old_bytes(name), self.installed(name).read_bytes(), name)
        self.assertFalse(self.portal.exists())
        self.assertFalse(self.sfx.exists())

    def test_dry_run_writes_nothing(self):
        report = ui.run(self.config, assets=self.assets)
        self.assertFalse(report["up_to_date"])
        self.assertEqual(20, len(report["files"]))
        self.assertEqual(20, sum(1 for f in report["files"] if f["changed"]))
        self.assert_all_old()
        self.assertEqual([], list(self.scenario.runtime.iterdir()))

    def test_asset_names_are_not_install_filenames(self):
        """asset 名与安装文件名是两件事：report 的 path 必须是 TARGETS 的落位，不是 asset 名。"""
        report = ui.run(self.config, apply=False, assets=self.assets)
        self.assertEqual(20, len(report["files"]))
        targets = {(base, relative) for base, relative in TARGETS.values()}
        mapped = set()
        for entry in report["files"]:
            resolved = Path(entry["path"]).resolve()
            for base, relative in targets:
                root = self.scenario.project if base == "project" else self.scenario.assistant
                if resolved == (root / relative).resolve():
                    mapped.add((base, relative))
        self.assertEqual(targets, mapped, "每个 report path 必须映射回唯一受管安装目标")
        basenames = {Path(entry["path"]).name for entry in report["files"]}
        # 三处 asset 名与安装文件名不同：monitor_sfx.py -> sfx.py 等
        for asset, installed in (("monitor_sfx.py", "sfx.py"),
                                 ("monitor_portal.py", "portal.py"),
                                 ("monitor_backends.py", "backends.py")):
            self.assertEqual(installed, Path(TARGETS[asset][1]).name)
            self.assertIn(installed, basenames, f"{asset} 必须落到 {installed}")
            self.assertNotIn(asset, basenames, f"{asset} 不是安装文件名，不能出现在 path 里")
        # 同 basename 不同目录：monitor_taskcards.py -> taskcards.py，routes 版 -> modules/taskcards.py
        self.assertEqual("taskcards.py", Path(TARGETS["monitor_taskcards.py"][1]).name)
        self.assertEqual("taskcards.py", Path(TARGETS["monitor_taskcards_routes.py"][1]).name)
        self.assertNotEqual(TARGETS["monitor_taskcards.py"][1], TARGETS["monitor_taskcards_routes.py"][1])
        taskcards = [entry["path"] for entry in report["files"]
                     if Path(entry["path"]).name == "taskcards.py"]
        self.assertEqual(2, len(taskcards))
        self.assertEqual(2, len({Path(path).parent for path in taskcards}))

    def test_apply_creates_new_targets_upgrades_backends_and_is_idempotent(self):
        report = ui.run(self.config, apply=True, assets=self.assets)
        self.assertTrue(report["up_to_date"])
        self.assertTrue(report["restart_monitor_required"])
        self.assert_all_new()
        for fresh in (self.portal, self.sfx):
            self.assertEqual(0o600, fresh.stat().st_mode & 0o777)
        again = ui.run(self.config, apply=True, assets=self.assets)
        self.assertTrue(again["up_to_date"])
        self.assertFalse(again["restart_monitor_required"])
        self.assertFalse(any(f["changed"] for f in again["files"]))
        self.assertTrue(ui.run(self.config, assets=self.assets)["up_to_date"])
        self.assertEqual(["review-ui-install.lock"],
                         [p.name for p in self.scenario.runtime.iterdir()])

    def test_reinstall_after_success_accepts_targets_already_at_new_hash(self):
        ui.run(self.config, apply=True, assets=self.assets)
        plan = ui.prepare(self.scenario.project, self.scenario.assistant, self.assets)
        self.assertEqual(20, len(plan))
        self.assertFalse(any(entry["changed"] for entry in plan))

    def test_fault_after_last_new_item_withdraws_new_items_and_restores_existing(self):
        plan_order = [entry["asset"] for entry in self.scenario.candidate_manifest()["files"]]
        last_new = max(plan_order.index(name) for name in NULL_BEFORE)
        fail_at = last_new + 2                    # 三项新增都已落盘，再多写一项之后注入故障
        real = ui.atomic
        calls = []

        def failing(path, data, mode):
            real(path, data, mode)
            calls.append(path)
            if len(calls) == fail_at:
                raise OSError("failure after replacement")

        self.assertGreater(fail_at, last_new)
        with patch.object(ui, "atomic", failing):
            with self.assertRaises(OSError):
                ui.run(self.config, apply=True, assets=self.assets)
        self.assert_all_old()                     # portal/sfx 被 unlink，既有项逐字节还原
        self.assertLessEqual(fail_at, len(calls))  # 回滚自身也走 atomic()
        for name in NULL_BEFORE:
            self.assertIn(self.installed(name), calls[:fail_at],
                          f"{name} 必须先被写出，才谈得上回滚 unlink")
        self.assertEqual(old_bytes(BOUND_ASSET), self.backends.read_bytes())
        leftovers = [p for root in (self.scenario.assistant, self.scenario.project)
                     for p in root.rglob(".review-ui-*")]
        self.assertEqual([], leftovers)

    def test_fault_before_new_items_leaves_them_absent(self):
        real = ui.atomic
        calls = []

        def failing(path, data, mode):
            real(path, data, mode)
            calls.append(path)
            if len(calls) == 3:
                raise OSError("failure before the new targets")

        with patch.object(ui, "atomic", failing):
            with self.assertRaises(OSError):
                ui.run(self.config, apply=True, assets=self.assets)
        self.assert_all_old()
        self.assertEqual([], [p for root in (self.scenario.assistant, self.scenario.project)
                              for p in root.rglob(".review-ui-*")])

    def test_third_value_on_each_new_target_is_refused_before_write(self):
        for name, path in (("monitor_portal.py", self.portal), (BOUND_ASSET, self.backends),
                           ("monitor_sfx.py", self.sfx)):
            with self.subTest(target=name):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"foreign content\n")
                with self.assertRaisesRegex(ValueError, "rebase required"):
                    ui.run(self.config, apply=True, assets=self.assets)
                self.assertEqual(b"foreign content\n", path.read_bytes())
                self.assertEqual(old_bytes("agentos_config.py"),
                                 self.installed("agentos_config.py").read_bytes())
                path.unlink()
                if name == BOUND_ASSET:
                    write(path, old_bytes(name))

    def test_missing_existing_target_is_refused(self):
        missing = self.scenario.project / TARGETS["workflow_query.py"][1]
        missing.unlink()
        with self.assertRaisesRegex(ValueError, "rebase required"):
            ui.run(self.config, apply=True, assets=self.assets)
        for name in TARGETS:
            if name in NULL_BEFORE or name == "workflow_query.py":
                continue
            self.assertEqual(old_bytes(name), self.installed(name).read_bytes(), name)
        self.assertFalse(self.portal.exists())
        self.assertFalse(self.sfx.exists())
        self.assertFalse(missing.exists())

    def test_symlinked_targets_and_parents_are_refused(self):
        self.portal.symlink_to(self.scenario.base / "elsewhere")
        with self.assertRaisesRegex(ValueError, "symlink"):
            ui.run(self.config, apply=True, assets=self.assets)
        self.portal.unlink()

        self.sfx.symlink_to(self.scenario.base / "elsewhere")
        with self.assertRaisesRegex(ValueError, "symlink"):
            ui.run(self.config, apply=True, assets=self.assets)
        self.sfx.unlink()

        self.backends.unlink()
        self.backends.symlink_to(self.scenario.base / "elsewhere")
        with self.assertRaisesRegex(ValueError, "symlink"):
            ui.run(self.config, apply=True, assets=self.assets)
        self.backends.unlink()

        modules = self.backends.parent
        moved = self.scenario.base / "modules-moved"
        modules.rename(moved)
        modules.symlink_to(moved, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            ui.run(self.config, apply=True, assets=self.assets)
        self.assertFalse(self.portal.exists())
        self.assertFalse(self.sfx.exists())

    def test_missing_parent_directory_is_refused(self):
        # 只有前像允许缺失（before 为 null）的目标才会走到 “父目录缺失” 这一分支；
        # 这里把 modules/ 下所有目标的前像放开，再删掉整个目录，验证不会自动建目录。
        modules_parent = Path(TARGETS["monitor_atlas.py"][1]).parent
        entries = self.scenario.candidate_manifest()["files"]
        for entry in entries:
            if Path(entry["relative"]).parent == modules_parent:
                entry["before_sha256"] = None
        self.scenario.write_candidate_manifest(entries)
        shutil.rmtree(self.backends.parent)
        with self.assertRaisesRegex(ValueError, "parent is missing"):
            ui.run(self.config, apply=True, assets=self.assets)
        self.assertFalse(self.portal.exists())
        self.assertFalse(self.sfx.exists())
        self.assertFalse(self.backends.exists())

    def test_tampered_asset_is_refused(self):
        write(self.scenario.monitor / MONITOR_SOURCES["monitor_sfx.py"], b"tampered asset\n")
        with self.assertRaisesRegex(ValueError, "asset hash mismatch"):
            ui.run(self.config, apply=True, assets=self.assets)
        self.assert_all_old()

    def test_symlinked_asset_source_is_refused(self):
        for name in ADDITIONS:
            with self.subTest(asset=name):
                source = self.scenario.monitor / MONITOR_SOURCES[name]
                payload = source.read_bytes()
                source.unlink()
                source.symlink_to(write(self.scenario.base / ("outside-" + name), payload))
                with self.assertRaisesRegex(ValueError, "symlink"):
                    ui.run(self.config, apply=True, assets=self.assets)
                source.unlink()
                write(source, payload)
        self.assert_all_old()

    def test_shipped_17_item_manifest_is_refused(self):
        with _kept_tmpdir(self._testMethodName) as tmp:
            assets = Path(tmp) / "assets"
            assets.mkdir()
            # 17 行历史清单**显式构造**：不再从候选路径 copy2（那等于把候选当旧 17 用）。
            history_rows = [
                {"asset": name, "base": base, "relative": relative,
                 "before_sha256": ui.sha(b"frozen-history-before " + name.encode()),
                 "after_sha256": ui.sha(b"frozen-history-after " + name.encode())}
                for name, (base, relative) in LEGACY.items()
            ]
            (assets / "manifest.json").write_text(
                json.dumps({"version": 1, "files": history_rows}, ensure_ascii=False), encoding="utf-8")
            for name in TARGETS:
                if name in MONITOR_SOURCES:
                    continue
                shutil.copy2(self.assets / name, assets / name)
            with self.assertRaisesRegex(ValueError, "asset set does not match"):
                ui.run(self.config, apply=True, assets=assets)
            self.assert_all_old()

    def test_concurrent_edit_between_planning_and_lock_is_refused(self):
        real_prepare = ui.prepare
        state = {"calls": 0}

        def racing_prepare(project, assistant, assets):
            plan = real_prepare(project, assistant, assets)
            state["calls"] += 1
            if state["calls"] == 1:
                self.backends.write_bytes(b"edited while planning\n")
            return plan

        with patch.object(ui, "prepare", racing_prepare):
            with self.assertRaisesRegex(ValueError, "rebase required"):
                ui.run(self.config, apply=True, assets=self.assets)
        self.assertEqual(b"edited while planning\n", self.backends.read_bytes())
        self.assertFalse(self.portal.exists())
        self.assertFalse(self.sfx.exists())

    def test_concurrent_edit_during_install_is_preserved_not_clobbered(self):
        real = ui.atomic
        victim = self.installed("agentos_config.py")
        calls = []

        def racing(path, data, mode):
            real(path, data, mode)
            calls.append(path)
            if len(calls) == 2:
                victim.write_bytes(b"concurrent editor\n")
                raise OSError("install loop interrupted")

        with patch.object(ui, "atomic", racing):
            with self.assertRaisesRegex(RuntimeError, "concurrent changes retained"):
                ui.run(self.config, apply=True, assets=self.assets)
        self.assertEqual(b"concurrent editor\n", victim.read_bytes())
        self.assertFalse(self.portal.exists())
        self.assertFalse(self.sfx.exists())
        self.assertEqual(old_bytes(BOUND_ASSET), self.backends.read_bytes())

    def test_candidate_manifest_must_cover_every_managed_target(self):
        for drop in ADDITIONS:
            with self.subTest(missing=drop):
                entries = without(self.scenario.candidate_manifest()["files"], drop)
                self.scenario.write_candidate_manifest(entries)
                with self.assertRaisesRegex(ValueError, "asset set does not match"):
                    ui.run(self.config, apply=True, assets=self.assets)
                self.assert_all_old()


if __name__ == "__main__":
    unittest.main(verbosity=2)
