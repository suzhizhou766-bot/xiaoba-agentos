#!/usr/bin/env python3
"""SFX 补拉额度（restart budget）—— 可移植产品回归（从 bounded 套件抽取，去掉工位对照）。

唯一事实源：`bounded/SPEC.md`。被测实现按布局自动定位，零配置、零环境变量：
  1) 真实树：`<root>/monitor/tests/` + `<root>/monitor/monitor_core/modules/sfx.py`；
  2) 工位：`<station>/integration_tests/tests/` → `<station>/bounded/`。
两处都没有就直接报错：不猜、不接受任意路径覆盖、不在一个进程里加载第二份 sfx。

独立运行（仅标准库，不依赖 cwd / PYTHONPATH）：

    mkdir -p .scratch/integ/tmp
    TMPDIR=$PWD/.scratch/integ/tmp python3 -I -B integration_tests/tests/test_sfx_restart_budget.py

手法（SPEC §2「静态验证 + 合成测试」）：
  * `subprocess.Popen` 换成纯内存替身 → 全程零端口、零网络，spawn 次数就是补拉次数的物证；
  * `_listener_state` / `_probe_readyz` 换成脚本值 → 状态机由测试喂事实，不跑 lsof、不发 HTTP；
  * 时钟换成受控源（SPEC §1.7 的 `_now()` 注入点），「存活 181 秒」不必真等，退避排期由测试推进；
  * 看护线程冻在 `_action_lock` 外，测试直接驱动巡检，结果确定、不靠 sleep 猜；
  * 真实端口 9878/8799/8780/8890-8893 只允许以常量出现：socket 层 + `listener_pids` 层双绊线拦截；
  * 产物每轮唯一、落在 `tempfile.gettempdir()` 下（本工位把 TMPDIR 指到 `.scratch/integ/tmp`），
    **只新增，绝不删除或搬移**；不往任何源码树写文件（`sys.dont_write_bytecode = True`）。
"""
import ast
import contextlib
import importlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
ROOT = _HERE.parent                                  # 真实树：monitor/
STATION_DIR = _HERE.parents[1] if len(_HERE.parents) > 1 else ROOT
_CANDIDATES = [ROOT, STATION_DIR / "bounded"]
BOUNDED_DIR = next((base for base in _CANDIDATES
                    if (base / "monitor_core" / "modules" / "sfx.py").is_file()), None)
if BOUNDED_DIR is None:
    raise RuntimeError("找不到 monitor_core/modules/sfx.py：已查 %s"
                       % ", ".join(str(base) for base in _CANDIDATES))
BOUNDED_DIR = BOUNDED_DIR.resolve()
if str(BOUNDED_DIR) not in sys.path:
    sys.path.insert(0, str(BOUNDED_DIR))

RUN_STAMP = "%s-p%d-%s" % (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()), os.getpid(),
                           uuid.uuid4().hex[:8])
ARTIFACT_ROOT = Path(tempfile.gettempdir()) / ("sfx-budget-run-" + RUN_STAMP)
ARTIFACT_ROOT.mkdir(parents=True, exist_ok=True)          # 只新建，绝不覆盖/删除历史轮次
RUN_INDEX = {"started_at": time.time(), "cases": []}

# ---------------------------------------------------------------- SPEC 常量

FORBIDDEN_PORTS = (9878, 8799, 8780, 8890, 8891, 8892, 8893)   # 只做比较，绝不 connect
FAST_SECONDS = 180.0            # 背景缺陷阈值：存活 >= fast_failure_seconds 时旧 Breaker 会返还额度
LONG_LIFETIME = 181.0           # 「每次都慢退」的模拟寿命
MAX_RESTARTS_DEFAULT = 2        # SPEC §1.2 的默认补拉硬上限

BASE_KEYS = ("state", "ownership", "identity", "controllable", "mode", "manual_stop",
             "desired", "db_rows", "pid", "restarts", "circuit", "detail", "updated_at", "since")
NEW_KEYS = ("exits", "restart_quota_left")

# 实现没落盘时要**失败**，不能 skip 成「看起来没事」
try:
    import monitor_core.modules.sfx as sfx_mod
    from monitor_core.modules.sfx import SfxModule
    IMPORT_ERROR = None
except Exception as exc:                                     # noqa: BLE001 - 只用于报错文案
    sfx_mod = None
    SfxModule = None
    IMPORT_ERROR = "%r" % (exc,)

from monitor_core import logs as monitor_logs                # noqa: E402
from monitor_core import web as monitor_web                  # noqa: E402
from monitor_core.modules import portprobe                   # noqa: E402


# ---------------------------------------------------------------- 产物登记

def safe_label(label):
    return "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in str(label)).strip("_") or "case"


def allocate_case_dir(label):
    """本轮专属用例目录：不存在就建，存在就换下一个序号。绝不删除、绝不覆盖。"""
    sequence = 0
    while True:
        sequence += 1
        candidate = ARTIFACT_ROOT / ("case-%03d_%s" % (sequence, safe_label(label)[:110]))
        try:
            candidate.mkdir(parents=True, exist_ok=False)
            return candidate
        except FileExistsError:
            continue


def record_case(label, artifact_dir, scenario=None, mode=None, port=None,
                spawn_count=0, leaked_children=0):
    RUN_INDEX["cases"].append({
        "case": str(label),
        "scenario": scenario,
        "mode": mode,
        "port": None if port is None else int(port),
        "spawn_count": int(spawn_count or 0),
        "leaked_children": int(leaked_children or 0),
        "artifact_dir": str(artifact_dir),
    })


def write_run_index(result=None, outcome=None):
    payload = {
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(RUN_INDEX["started_at"])),
        "python": sys.version.split()[0],
        "full_version": sys.version,
        "executable": sys.executable,
        "argv": list(sys.argv),
        "spec": str(BOUNDED_DIR / "SPEC.md"),
        "impl": str(BOUNDED_DIR / "monitor_core" / "modules" / "sfx.py"),
        "cases": list(RUN_INDEX["cases"]),
        "tests_run": int(getattr(result, "testsRun", 0) or 0),
        "failures": len(getattr(result, "failures", []) or []),
        "errors": len(getattr(result, "errors", []) or []),
        "skipped": len(getattr(result, "skipped", []) or []),
        "result": outcome or ("OK" if (result is None or result.wasSuccessful()) else "FAILED"),
    }
    target = ARTIFACT_ROOT / "run.json"
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
                      encoding="utf-8")
    return target


# ---------------------------------------------------------------- 受控时钟

class FakeTime(object):
    """被测模块的时间源：`monotonic()`/`time()`/`sleep()` 全部由测试推进。"""

    def __init__(self, start=100000.0):
        self.now = float(start)
        self.sleeps = []

    def monotonic(self):
        return self.now

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(float(seconds))
        self.now += float(seconds)

    def advance(self, seconds):
        self.now += float(seconds)


# ---------------------------------------------------------------- 纯内存子进程

class FakePopen(object):
    """`poll()` 由测试控制；`stubborn=True` 表示 SIGTERM/SIGKILL 都收不掉。"""

    _pid_seq = 480000

    def __init__(self, argv, kwargs):
        FakePopen._pid_seq += 1
        self.pid = FakePopen._pid_seq
        self.argv = [str(item) for item in (argv if isinstance(argv, (list, tuple)) else [argv])]
        self.kwargs = dict(kwargs)
        self.code = None
        self.terminated = 0
        self.killed = 0
        self.stubborn = False

    def poll(self):
        return self.code

    def exit(self, code=1):
        self.code = code

    def terminate(self):
        self.terminated += 1
        if not self.stubborn and self.code is None:
            self.code = -15

    def kill(self):
        self.killed += 1
        if not self.stubborn and self.code is None:
            self.code = -9

    def wait(self, timeout=None):
        if self.code is None:
            raise subprocess.TimeoutExpired(self.argv, timeout)
        return self.code


class Spawner(object):
    """`subprocess.Popen` 替身：只记录不启动，因此全程零端口零网络。"""

    def __init__(self):
        self.created = []
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append(([str(item) for item in (argv if isinstance(argv, (list, tuple)) else [argv])],
                           dict(kwargs)))
        child = FakePopen(argv, kwargs)
        self.created.append(child)
        return child

    @property
    def count(self):
        return len(self.created)

    @property
    def alive(self):
        return [item for item in self.created if item.poll() is None]


# ---------------------------------------------------------------- 越界绊线

def port_of(address):
    try:
        return address[1]
    except (TypeError, IndexError, KeyError):
        return None


class PortTripwire(object):
    """socket 层 + `listener_pids` 层双绊线：真实端口集合一旦出现立刻炸。"""

    def __init__(self):
        self.hits = []
        self._patchers = []

    def check(self, port):
        try:
            value = int(port)
        except (TypeError, ValueError):
            return
        if value in FORBIDDEN_PORTS:
            self.hits.append(value)
            raise AssertionError("禁止接触真实端口：%d" % value)

    def install(self):
        wire = self
        real_connect = socket.socket.connect
        real_connect_ex = socket.socket.connect_ex
        real_create = socket.create_connection
        real_lookup = socket.getaddrinfo

        def connect(self, address, *args, **kwargs):
            wire.check(port_of(address))
            return real_connect(self, address, *args, **kwargs)

        def connect_ex(self, address, *args, **kwargs):
            wire.check(port_of(address))
            return real_connect_ex(self, address, *args, **kwargs)

        def create_connection(address, *args, **kwargs):
            wire.check(port_of(address))
            return real_create(address, *args, **kwargs)

        def getaddrinfo(host, port, *args, **kwargs):
            wire.check(port)
            return real_lookup(host, port, *args, **kwargs)

        for target, name, replacement in (
                (socket.socket, "connect", connect),
                (socket.socket, "connect_ex", connect_ex),
                (socket, "create_connection", create_connection),
                (socket, "getaddrinfo", getaddrinfo)):
            patcher = mock.patch.object(target, name, replacement)
            patcher.start()
            self._patchers.append(patcher)
        return self

    def uninstall(self):
        """撤掉绊线（只停 patch，不碰任何文件）。"""
        for patcher in reversed(self._patchers):
            patcher.stop()
        self._patchers = []


TRIPWIRE = PortTripwire()


def unique_subdir(parent, prefix):
    """在父目录下开一个没被占用的子目录（同一用例里跑多个场景时互不覆盖，也绝不删旧的）。"""
    index = 0
    while True:
        index += 1
        candidate = parent / ("%s-%02d" % (prefix, index))
        try:
            candidate.mkdir(parents=True, exist_ok=False)
            return candidate
        except FileExistsError:
            continue


def free_port():
    """随机回环高端口：bind(0) 拿到就放开，绝不落在真实端口集合里。"""
    for _attempt in range(20):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
        if port and port not in FORBIDDEN_PORTS:
            return port
    raise AssertionError("拿不到可用的随机回环端口")


# ---------------------------------------------------------------- 场景驱动

def _forbid_network(*_args, **_kwargs):
    raise AssertionError("测试里不允许发生真实 HTTP 探测（/readyz 必须由脚本喂）")


class Harness(object):
    """一个模块实例 + 受控时钟 + 纯内存子进程 + 脚本化探测结果。"""

    def __init__(self, tester, case_dir, module_class=None, namespace=None, mode="follow",
                 max_restarts=None, ready_timeout=10.0, restart_delays=(0.5,),
                 max_fast_failures=3, fast_failure_seconds=FAST_SECONDS, extra=None):
        self.tester = tester
        self.cls = module_class or SfxModule
        self.ns = namespace or sfx_mod
        self.port = free_port()
        self.ctx_port = free_port()
        self.spawner = Spawner()
        self.listener = (portprobe.CLEAR, [])
        self.ready = ("match", 3)
        self.listener_calls = []
        self.threads_before = set(threading.enumerate())
        self.patchers = []
        self.clock = None
        self.stopped = False

        base = unique_subdir(case_dir, "harness")      # 一个场景一个目录，绝不覆盖/删除
        root = base / "私人助理" / "工具" / "小八监看"
        root.mkdir(parents=True)
        python = base / "python_shim"
        python.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        python.chmod(0o755)
        script = base / "sfx_server.py"
        script.write_text('"""合成夹具：Popen 是内存替身，本文件不会被真的执行。"""\n', encoding="utf-8")
        self.base = base
        self.root, self.python, self.script = root, python, script

        injected = {"port": self.port, "mode": mode, "python": str(python), "script": str(script),
                    "ready_timeout": ready_timeout, "restart_delays": list(restart_delays),
                    "max_fast_failures": max_fast_failures,
                    "fast_failure_seconds": fast_failure_seconds,
                    "cache_ttl": 0.0, "probe_timeout": 0.2, "lsof_timeout": 0.2,
                    "terminate_timeout": 0.5}
        if max_restarts is not None:
            injected["max_restarts"] = max_restarts
        if extra:
            injected.update(extra)
        self.config = {"root": str(root), "sfx": injected}
        self.ctx = monitor_web.Context(self.config, monitor_logs.setup(None), self.ctx_port)
        self.app = monitor_web.App(self.ctx)

        self._start(mock.patch.object(self.ns.subprocess, "Popen", self.spawner))
        self._start(mock.patch.object(self.ns, "listener_pids", self._guarded_listener))
        # 用闭包而不是绑定方法：绑定方法当类属性会被实例再绑一次，参数就错位了
        self._start(mock.patch.object(self.cls, "_listener_state",
                                      lambda *_a, **_k: (self.listener[0], list(self.listener[1]))))
        self._start(mock.patch.object(self.cls, "_probe_readyz", lambda *_a, **_k: self.ready))
        self._start(mock.patch.object(self.cls, "_http_opener", _forbid_network))
        self.module = self.cls(self.ctx)
        self.app.register(self.module)

    def _start(self, patcher):
        patcher.start()
        self.patchers.append(patcher)

    # ---- 桩 ----
    def _guarded_listener(self, port, *args, **kwargs):
        TRIPWIRE.check(port)
        self.listener_calls.append((port, dict(kwargs)))
        return self.listener[0], list(self.listener[1]), ""

    # ---- 驱动 ----
    def tick(self, rounds=1):
        drive = getattr(self.module, "_tick_locked", None) or getattr(self.module, "_tick", None)
        self.tester.assertTrue(callable(drive), "找不到看护线程的巡检入口，无法确定性驱动")
        for _ in range(rounds):
            lock = getattr(self.module, "_action_lock", None)
            if lock is None:
                drive()
            else:
                with lock:
                    drive()

    def freeze(self, desired=True, manual_stop=False):
        with self.module._lock:
            self.module._desired = desired
            self.module._manual_stop = manual_stop

    def child(self):
        return self.module._child

    def spawn_count(self):
        return self.spawner.count

    def quota(self):
        value = self.module.settings.get("max_restarts") if isinstance(self.module.settings, dict) else None
        return value if isinstance(value, int) and not isinstance(value, bool) else MAX_RESTARTS_DEFAULT

    # ---- 接口 ----
    def dispatch(self, method, path, body=b"{}", headers=None):
        merged = {"Host": "127.0.0.1:%d" % self.ctx_port}
        merged.update(headers or {})
        if method == "POST":
            merged.setdefault("Sec-Fetch-Site", "same-origin")
            merged.setdefault("Origin", "http://127.0.0.1:%d" % self.ctx_port)
            merged.setdefault("X-Xiaoba-Token", self.ctx.page_token)
            merged.setdefault("Content-Type", "application/json")
            merged.setdefault("Content-Length", str(len(body)))
        raw = types.SimpleNamespace(command=method, path=path, headers=merged,
                                    rfile=types.SimpleNamespace(read=lambda n: body))
        response = self.app.dispatch(raw)
        if isinstance(response, monitor_web.Response):
            return response.code, json.loads(response.body.decode("utf-8") or "null")
        return response

    def status(self):
        code, payload = self.dispatch("GET", "/api/sfx/status")
        self.tester.assertEqual(code, 200, "status 应 200：%r" % (payload,))
        flat = payload.get("status") if isinstance(payload, dict) else None
        self.tester.assertIsInstance(flat, dict, "status 缺 status 对象：%r" % (payload,))
        return flat

    def action(self, name, body=b"{}", headers=None, path=None):
        return self.dispatch("POST", path or ("/api/sfx/" + name), body, headers)

    # ---- 收尾 ----
    def close(self):
        if self.stopped:
            return
        self.stopped = True
        try:
            self.module.stop()
        except Exception:
            pass
        for patcher in reversed(self.patchers):
            try:
                patcher.stop()
            except Exception:
                pass
        self.patchers = []
        for item in self.spawner.created:
            if item.poll() is None:
                item.exit(0)
        for thread in set(threading.enumerate()) - self.threads_before:
            if thread is not threading.current_thread() and thread.is_alive():
                thread.join(3.0)


# ---------------------------------------------------------------- 用例基类

class BoundedCase(unittest.TestCase):
    mode = "follow"
    max_restarts = None

    def setUp(self):
        # 线程基线：必须在本用例创建任何新线程之前取快照。teardown 直接依赖这份记录，
        # 不做「取不到就当空集合」的回落 —— 否则 keypool-watch 之类**先于用例存在**的
        # 线程会被算成本用例遗留（整套 600 例里 29 处 teardown 误报的根因）。
        self._threads = set(threading.enumerate())
        if SfxModule is None:
            self.fail("被测实现缺失：bounded/monitor_core/modules/sfx.py 还没落盘（%s）。"
                      "按 SPEC §3 写的用例必须红，不能 skip 成「看起来没事」。" % (IMPORT_ERROR,))
        if sfx_mod is not None:
            self._guard_no_leftover_patch()
        self.case = allocate_case_dir("%s_%s" % (type(self).__name__, self._testMethodName))
        self.harnesses = []
        self.addCleanup(self.teardown_case)

    def _guard_no_leftover_patch(self):
        """跨用例污染哨兵：上一个用例的时钟/桩必须已经复原。"""
        self.assertIs(type(sfx_mod.time), types.ModuleType,
                      "上一个用例把 sfx 模块的 time 换成了 %r，patch 没复原（跨用例污染）"
                      % (type(sfx_mod.time).__name__,))
        self.assertTrue(callable(sfx_mod._now), "_now 被替换成了非可调用对象：%r" % (sfx_mod._now,))
        self.assertFalse(isinstance(sfx_mod.subprocess.Popen, Spawner),
                         "subprocess.Popen 的替身没被撤掉（跨用例污染）")

    def open_scenario(self, module_class=None, namespace=None, **overrides):
        params = {"mode": self.mode}
        if self.max_restarts is not None:
            params["max_restarts"] = self.max_restarts
        params.update(overrides)
        harness = Harness(self, self.case, module_class=module_class, namespace=namespace, **params)
        self.addCleanup(harness.close)
        self.harnesses.append(harness)
        install_clock(self, harness.ns, FakeTime())
        harness.clock = getattr(self, "_clock", None)
        if harness.clock is None:
            raise AssertionError("受控时钟未装上：被测模块既没有 _now() 也没有 time 别名")
        return harness

    # 被 install_clock 回填
    def _set_clock(self, clock):
        self._clock = clock

    # ---- 断言助手 ----
    def assertShape(self, flat, label="status", harness=None):
        self.assertIsInstance(flat, dict, "%s 不是对象：%r" % (label, flat))
        for key in BASE_KEYS:
            self.assertIn(key, flat, "%s 缺旧字段 %s（SPEC §1.6 只增不改不删）：%r" % (label, key, sorted(flat)))
        total = harness.quota() if harness is not None else MAX_RESTARTS_DEFAULT
        for key in NEW_KEYS:
            self.assertIn(key, flat, "SPEC §1.4/§1.6 要求 %s 新增整数键 %s：%r" % (label, key, sorted(flat)))
            value = flat[key]
            self.assertIsInstance(value, int, "%s.%s 必须是整数，收到 %r" % (label, key, value))
            self.assertNotIsInstance(value, bool, "%s.%s 不得是布尔" % (label, key))
            self.assertGreaterEqual(value, 0, "%s.%s 不得为负：%r" % (label, key, value))
        quota_used = total - flat["restart_quota_left"]
        self.assertGreaterEqual(quota_used, 0,
                                "SPEC §1.4：restart_quota_left 不得超过 max_restarts（%d>%d）：%r"
                                % (total, total, flat))
        self.assertLessEqual(flat["restarts"], quota_used,
                             "SPEC §1.4 不变量 restarts <= quota_used：%r" % (flat,))
        self.assertLessEqual(quota_used, total,
                             "SPEC §1.4 不变量 quota_used <= max_restarts：%r" % (flat,))
        self.assertGreaterEqual(flat["exits"], flat["restarts"],
                                "SPEC §1.4 不变量 exits >= restarts：%r" % (flat,))
        self.assertNotIn("/", "".join(k for k in flat if isinstance(k, str) and k.startswith("/")),
                         "不应出现路径类字段")
        self.assertNotLeaky(flat, label)

    def assertNotLeaky(self, payload, label=""):
        joined = " | ".join(walk_strings(payload))
        for needle in (str(self.case), str(BOUNDED_DIR), "/Users/", "Traceback", 'File "',
                       str(Path.home())):
            if needle and needle in joined:
                self.fail("%s 泄漏了路径/原始错误 %r：%r" % (label, needle, joined[:220]))

    def drive_long_exits(self, harness, rounds=8, lifetime=LONG_LIFETIME, unblock=2.0):
        """反复「活 lifetime 秒 → 异常退出 → 越过退避 → 再巡检」。返回每轮后的快照。"""
        harness.freeze(desired=True, manual_stop=False)
        harness.tick()                                   # 首次自动启动（SPEC：不算补拉）
        snaps = []
        for _round in range(rounds):
            child = harness.child()
            if child is None or child.poll() is not None:
                snaps.append(harness.status())
                continue
            harness.clock.advance(lifetime)
            child.exit(1)
            harness.tick()                               # 记账 + 排期
            harness.clock.advance(unblock)
            harness.tick()                               # 有额度才真补拉
            snaps.append(harness.status())
        return snaps

    def teardown_case(self):
        leaked = 0
        for harness in self.harnesses:
            leaked += len(harness.spawner.alive)
        leftover = ["%s#%s" % (item.name, item.ident)
                    for item in (set(threading.enumerate()) - self._threads)
                    if item is not threading.current_thread() and item.is_alive()]
        record_case("%s.%s" % (type(self).__name__, self._testMethodName), self.case,
                    scenario=getattr(self, "scenario_name", self.mode), mode=self.mode,
                    port=self.harnesses[0].port if self.harnesses else None,
                    spawn_count=sum(item.spawner.count for item in self.harnesses),
                    leaked_children=leaked)
        self.assertEqual(0, leaked, "收尾后仍有存活子进程（只收自己登记的句柄）")
        self.assertEqual([], leftover, "收尾后仍有本用例遗留线程：%r" % (leftover,))


def install_clock(case, module_namespace, clock):
    """把被测模块的 `_now()` 与 `time` 别名一起换成同一个 FakeTime（时钟只有一个来源）。"""
    patchers = []
    if hasattr(module_namespace, "time"):
        patchers.append(mock.patch.object(module_namespace, "time", clock))
    if callable(getattr(module_namespace, "_now", None)):
        patchers.append(mock.patch.object(module_namespace, "_now", clock.monotonic))
    for patcher in patchers:
        patcher.start()
        case.addCleanup(patcher.stop)
    case._set_clock(clock)
    return clock


def walk_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                yield key
            for piece in walk_strings(item):
                yield piece
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            for piece in walk_strings(item):
                yield piece


# ================================================================ SPEC §3.1 + §3.10

class SlowExitCapTest(BoundedCase):
    """模拟时钟：每次都活 181 秒再退出，也必须被补拉硬上限拦住，且**不返还额度**。"""

    mode = "follow"

    def test_long_lived_crashes_are_capped_at_max_restarts(self):
        harness = self.open_scenario()
        self.assertEqual(harness.quota(), MAX_RESTARTS_DEFAULT,
                         "SPEC §1.2：默认 max_restarts 必须是 2，收到 %r" % (harness.quota(),))
        snaps = self.drive_long_exits(harness, rounds=8)
        final = snaps[-1]
        self.assertShape(final, "慢退后 status", harness)

        self.assertEqual(final["restarts"], harness.quota(),
                         "SPEC §1.4：restarts 只能等于实际补拉次数（%d）：%r" % (harness.quota(), final))
        self.assertEqual(final["exits"], harness.quota() + 1,
                         "SPEC §1.4：exits 记异常退出次数；额度耗尽后不该再有新退出：%r" % (final,))
        self.assertEqual(final["restart_quota_left"], 0, "SPEC §1.4：额度必须清零：%r" % (final,))
        self.assertEqual(final["state"], "failed",
                         "SPEC §3.1：第 %d 次退出后应报 failed：%r" % (harness.quota() + 1, final))
        self.assertIn("已达补拉上限", final["detail"],
                      "SPEC §1.4：detail 必须说明已达补拉上限：%r" % (final["detail"],))
        self.assertEqual(final["circuit"], "closed",
                         "SPEC §1.1：慢退不该开快速失败熔断（否则测不到新上限）：%r" % (final,))
        self.assertEqual(harness.spawner.count, harness.quota() + 1,
                         "总 spawn 次数 = 首次自动启动 + %d 次补拉：%d" % (harness.quota(), harness.spawner.count))

    def test_no_more_scheduling_after_quota_exhausted(self):
        harness = self.open_scenario()
        self.drive_long_exits(harness, rounds=4)
        before_spawns = harness.spawner.count
        before_restarts = harness.status()["restarts"]
        for _ in range(6):
            harness.clock.advance(3600.0)                 # 时间随便走，都不该再补拉
            harness.tick()
        self.assertEqual(harness.spawner.count, before_spawns, "额度耗尽后仍在 spawn（无限重启没拦住）")
        self.assertEqual(harness.status()["restarts"], before_restarts, "额度耗尽后 restarts 仍自增")

    def test_third_exit_does_not_claim_three_restarts(self):
        harness = self.open_scenario()
        snaps = self.drive_long_exits(harness, rounds=3)
        final = snaps[-1]
        self.assertLessEqual(final["restarts"], MAX_RESTARTS_DEFAULT,
                             "SPEC §1.4：第 3 次异常退出时不得显示「已重启 3 次」：%r" % (final,))
        self.assertNotIn("已重启 3 次", final["detail"],
                         "detail 不得把退出次数当补拉次数：%r" % (final["detail"],))
        self.assertLessEqual(harness.spawner.count, MAX_RESTARTS_DEFAULT + 1, "spawn 次数越界")

class MixedFastSlowTest(BoundedCase):
    """快慢混合：熔断计数与补拉额度互不覆盖，同一次退出只记一次账。"""

    mode = "follow"

    def test_two_fast_then_one_slow_keeps_both_counters(self):
        harness = self.open_scenario(max_fast_failures=3)
        harness.freeze(desired=True, manual_stop=False)
        harness.tick()
        for lifetime in (1.0, 1.0, LONG_LIFETIME):
            child = harness.child()
            self.assertIsNotNone(child, "该轮没有存活子进程，驱动方式失效")
            before = harness.status()["exits"]
            harness.clock.advance(lifetime)
            child.exit(1)
            harness.tick()
            after = harness.status()
            self.assertEqual(after["exits"], before + 1,
                             "SPEC §1.5：同一次退出必须恰好记一次 exits（%r→%r）" % (before, after))
            harness.clock.advance(2.0)
            harness.tick()
        final = harness.status()
        self.assertShape(final, "混合后 status", harness)
        self.assertEqual(final["exits"], 3, "三次退出应记三次：%r" % (final,))
        self.assertEqual(final["circuit"], "closed",
                         "慢退按 §1.1 清快速失败计数，不该误开熔断：%r" % (final,))
        self.assertEqual(final["restarts"], min(3, harness.quota()),
                         "补拉次数只按额度算，与熔断计数解耦：%r" % (final,))
        self.assertEqual(final["restart_quota_left"], 0, "额度应随补拉次数递减：%r" % (final,))
        self.assertEqual(harness.spawner.count, final["restarts"] + 1,
                         "spawn 次数 = 首次 + 实际补拉：%d vs %r" % (harness.spawner.count, final))


# ================================================================ SPEC §3.3

class FastFailureBreakerTest(BoundedCase):
    """原有快速失败熔断行为不变（回归）。"""

    mode = "follow"

    def test_consecutive_fast_failures_open_circuit(self):
        harness = self.open_scenario(max_fast_failures=3)
        harness.freeze(desired=True, manual_stop=False)
        harness.tick()
        for _round in range(3):
            child = harness.child()
            if child is None:
                break
            harness.clock.advance(1.0)                    # 远低于 fast_failure_seconds
            child.exit(2)
            harness.tick()
            harness.clock.advance(2.0)
            harness.tick()
        final = harness.status()
        self.assertShape(final, "熔断后 status", harness)
        self.assertEqual(final["circuit"], "open", "SPEC §1.1：连续快速失败必须熔断：%r" % (final,))
        self.assertEqual(final["state"], "failed", final)
        self.assertEqual(final["exits"], 3, "快速失败同样要记 exits：%r" % (final,))
        self.assertLessEqual(final["restarts"], harness.quota(),
                             "补拉硬上限同样生效，不因熔断而多拉：%r" % (final,))
        self.assertEqual(harness.module.health()["status"], "failed",
                         "SPEC §1.6：failed 映射到 health failed")
        before = harness.spawner.count
        for _round in range(4):
            harness.clock.advance(600.0)
            harness.tick()
        self.assertEqual(harness.spawner.count, before, "熔断/额度耗尽后仍在补拉")


# ================================================================ SPEC §3.4

class QuotaRecoveryTest(BoundedCase):
    """只有「有效」的显式启动恢复额度；被 409 拒绝的启动不恢复。"""

    mode = "follow"

    def test_valid_start_restores_quota(self):
        harness = self.open_scenario()
        self.drive_long_exits(harness, rounds=4)
        exhausted = harness.status()
        self.assertEqual(exhausted["restart_quota_left"], 0, exhausted)
        self.assertEqual(exhausted["state"], "failed", exhausted)

        code, payload = harness.action("start")
        self.assertEqual(code, 200, "有效 start 必须被接受：%r" % (payload,))
        harness.tick()
        after = harness.status()
        self.assertShape(after, "复位后 status", harness)
        self.assertEqual(after["restart_quota_left"], harness.quota(),
                         "SPEC §1.2：显式且有效的启动要恢复全部额度：%r" % (after,))
        self.assertEqual(after["restarts"], 0, "额度恢复后补拉计数清零：%r" % (after,))
        self.assertEqual(after["circuit"], "closed", after)

        child = harness.child()
        self.assertIsNotNone(child, "有效 start 之后应有本实例存活子进程")
        spawned_after_restart = harness.spawner.count
        harness.clock.advance(LONG_LIFETIME)
        child.exit(1)
        harness.tick()
        harness.clock.advance(2.0)
        harness.tick()
        self.assertGreater(harness.spawner.count, spawned_after_restart,
                           "额度已恢复，慢退后应能再补拉一次")

    def test_rejected_start_does_not_restore_quota(self):
        harness = self.open_scenario()
        self.drive_long_exits(harness, rounds=4)
        self.assertEqual(harness.status()["restart_quota_left"], 0)
        harness.listener = (portprobe.LISTENING, [999999])     # 外部 pid，不是本实例的
        harness.ready = ("match", 42)
        code, payload = harness.action("start")
        self.assertEqual(code, 409, "external 下 start 必须 409：%r" % (payload,))
        self.assertFalse(payload.get("ok"), payload)
        after = harness.status()
        self.assertShape(after, "409 后 status", harness)
        self.assertEqual(after["restart_quota_left"], 0,
                         "SPEC §1.2：被 409 拒绝的 start 不得恢复额度：%r" % (after,))
        self.assertEqual(after["restarts"], harness.quota(), after)
        self.assertEqual(after["ownership"], "external", after)
        self.assertFalse(after["controllable"], "外部实例必须禁操控")


# ================================================================ SPEC §3.5

class NoQuotaChangeOnRepeatTest(BoundedCase):
    """重复 `module.start()` / 对 running 实例重复点启动 / 轮询刷新，都不动额度与计数。"""

    mode = "follow"

    def test_repeated_module_start_is_idempotent(self):
        harness = self.open_scenario()
        harness.module.start()
        harness.tick()
        baseline = harness.status()
        self.assertShape(baseline, "启动后 status", harness)
        for _round in range(3):
            harness.module.start()                        # 中心重复调用（必须幂等）
        code, payload = harness.action("start")           # 页面对 running 实例再点一次
        self.assertEqual(code, 200, payload)
        for _round in range(5):
            harness.status()                              # 刷新 / 轮询
        after = harness.status()
        self.assertEqual(after["restarts"], baseline["restarts"],
                         "重复 start/轮询改变了 restarts：%r → %r" % (baseline, after))
        self.assertEqual(after["exits"], baseline["exits"], "重复 start/轮询改变了 exits")
        self.assertEqual(after["restart_quota_left"], baseline["restart_quota_left"],
                         "重复 start/轮询改变了额度")
        self.assertEqual(harness.spawner.count, 1, "重复启动不得 spawn 第二个进程")

    def test_status_polling_never_mutates(self):
        harness = self.open_scenario()
        harness.freeze(desired=True, manual_stop=False)
        harness.tick()
        harness.clock.advance(LONG_LIFETIME)
        harness.child().exit(1)
        harness.tick()
        before = harness.status()
        for _round in range(8):
            polled = harness.status()
            self.assertEqual(polled["restarts"], before["restarts"], "轮询改变了 restarts")
            self.assertEqual(polled["exits"], before["exits"], "轮询改变了 exits")
            self.assertEqual(polled["restart_quota_left"], before["restart_quota_left"], "轮询改变了额度")


# ================================================================ SPEC §3.6

class NonQuotaScenariosTest(BoundedCase):
    """external / conflict / unknown / empty / 手动停止 —— 都不扣额度。"""

    mode = "follow"

    def assertQuotaUntouched(self, harness, label):
        flat = harness.status()
        self.assertShape(flat, label, harness)
        self.assertEqual(flat["restarts"], 0, "%s 不该计补拉：%r" % (label, flat))
        self.assertEqual(flat["exits"], 0, "%s 不该计异常退出：%r" % (label, flat))
        self.assertEqual(flat["restart_quota_left"], harness.quota(), "%s 不该扣额度：%r" % (label, flat))
        return flat

    def test_external_listener_does_not_consume_quota(self):
        harness = self.open_scenario()
        harness.listener = (portprobe.LISTENING, [999998])
        harness.ready = ("match", 17)
        harness.freeze(desired=True, manual_stop=False)
        harness.tick()
        flat = self.assertQuotaUntouched(harness, "external")
        self.assertEqual(flat["state"], "external", flat)
        self.assertEqual(flat["ownership"], "external", flat)
        self.assertEqual(flat["db_rows"], 17, "外部实例只读展示条数：%r" % (flat,))
        self.assertEqual(harness.spawner.count, 0, "外部已启不得再 spawn")
        self.assertFalse(flat["controllable"])

    def test_conflict_does_not_consume_quota(self):
        harness = self.open_scenario()
        harness.listener = (portprobe.LISTENING, [999997])
        harness.ready = ("foreign", None)
        harness.freeze(desired=True, manual_stop=False)
        harness.tick()
        flat = self.assertQuotaUntouched(harness, "conflict")
        self.assertEqual(flat["state"], "conflict", flat)
        self.assertEqual(flat["identity"], "foreign", flat)
        self.assertEqual(harness.spawner.count, 0)

    def test_unknown_probe_does_not_consume_quota(self):
        harness = self.open_scenario()
        harness.listener = (portprobe.UNAVAILABLE, [])
        harness.freeze(desired=True, manual_stop=False)
        harness.tick()
        flat = self.assertQuotaUntouched(harness, "unknown")
        self.assertEqual(flat["state"], "unknown", flat)
        self.assertEqual(harness.spawner.count, 0, "归属拿不准时不得 spawn")

    def test_empty_index_does_not_consume_quota(self):
        harness = self.open_scenario()
        harness.freeze(desired=True, manual_stop=False)
        harness.tick()
        child = harness.child()
        self.assertIsNotNone(child)
        # 归属核对必须把这个 pid 认成"我们的"，否则会被折成 external 而不是 empty
        harness.listener = (portprobe.LISTENING, [child.pid])
        harness.ready = ("empty", 0)                      # 已就绪但索引为空
        harness.clock.advance(5.0)
        harness.tick()
        flat = harness.status()
        self.assertShape(flat, "empty", harness)
        self.assertEqual(flat["state"], "empty", flat)
        self.assertEqual(flat["db_rows"], 0, flat)
        self.assertEqual(flat["exits"], 0, "空索引不是异常退出：%r" % (flat,))
        self.assertEqual(flat["restarts"], 0, "空索引不得触发补拉：%r" % (flat,))
        self.assertEqual(flat["restart_quota_left"], harness.quota(), flat)
        self.assertEqual(flat["ownership"], "self", flat)

    def test_manual_stop_never_restarts(self):
        harness = self.open_scenario()
        harness.freeze(desired=True, manual_stop=False)
        harness.tick()
        child = harness.child()
        self.assertIsNotNone(child)
        code, payload = harness.action("stop")
        self.assertEqual(code, 200, payload)
        self.assertIsNotNone(child.poll(), "停止后本实例子进程仍存活")
        stopped = harness.status()
        self.assertShape(stopped, "stopped", harness)
        self.assertEqual(stopped["state"], "stopped", stopped)
        self.assertTrue(stopped["manual_stop"], "SPEC §1.3：stop-latch 必须置位")
        self.assertEqual(stopped["restart_quota_left"], harness.quota(),
                         "用户手动停止不扣额度：%r" % (stopped,))
        before = harness.spawner.count
        for _round in range(6):
            harness.clock.advance(600.0)
            harness.tick()
        self.assertEqual(harness.spawner.count, before, "手动停止后仍被自动拉起")


# ================================================================ SPEC §3.7 + §3.8

class UnkillableChildTest(BoundedCase):
    """杀不掉的进程：不算补拉、不扣额度、不得谎报 stopped、stop 必须 409。"""

    mode = "follow"

    def test_stubborn_child_keeps_handle_and_quota(self):
        harness = self.open_scenario()
        harness.freeze(desired=True, manual_stop=False)
        harness.tick()
        child = harness.child()
        self.assertIsNotNone(child)
        child.stubborn = True                             # SIGTERM/SIGKILL 都收不掉

        code, payload = harness.action("stop")
        self.assertEqual(code, 409, "杀不掉时不得声称已停止：%r" % (payload,))
        self.assertIs(harness.module._child, child, "仍存活的自有句柄必须保留")
        self.assertGreaterEqual(child.terminated, 1, "应走过 terminate")
        self.assertGreaterEqual(child.killed, 1, "应升级到 kill")
        flat = harness.status()
        self.assertShape(flat, "stubborn", harness)
        self.assertNotEqual(flat["state"], "stopped", "进程还在，绝不回报 stopped：%r" % (flat,))
        self.assertEqual(flat["exits"], 0, "杀不掉不算异常退出：%r" % (flat,))
        self.assertEqual(flat["restarts"], 0, "杀不掉不算补拉：%r" % (flat,))
        self.assertEqual(flat["restart_quota_left"], harness.quota(), "杀不掉不扣额度：%r" % (flat,))
        self.assertEqual(flat["ownership"], "self", flat)
        self.assertIsInstance(flat["pid"], int, "自有活句柄必须暴露 pid")
        self.assertTrue(flat["controllable"], "自有句柄可停")
        before = harness.spawner.count
        for _round in range(4):
            harness.clock.advance(600.0)
            harness.tick()
        self.assertEqual(harness.spawner.count, before, "杀不掉的进程不该再补拉新进程")

    def test_ready_timeout_counts_one_exit_and_consumes_one_quota(self):
        harness = self.open_scenario(ready_timeout=5.0)
        harness.freeze(desired=True, manual_stop=False)
        harness.tick()
        child = harness.child()
        self.assertIsNotNone(child)
        harness.ready = ("pending", None)                 # 一直不 ready
        harness.clock.advance(harness.module.settings["ready_timeout"] + 1.0)
        harness.tick()
        # 超时把可杀掉的进程收掉了；此刻退出已记账，但还没真的再拉一次
        self.assertIsNot(child, harness.child(), "可杀掉的进程在超时后应被收掉")
        mid = harness.status()
        self.assertShape(mid, "ready 超时后", harness)
        self.assertEqual(mid["exits"], 1, "就绪超时应恰好记一次退出：%r" % (mid,))
        self.assertEqual(mid["restart_quota_left"], harness.quota() - 1,
                         "SPEC §1.4 修订：额度在「退出记账 + 排期」同一临界区扣，当场就该减 1：%r" % (mid,))
        self.assertEqual(mid["restarts"], 0,
                         "SPEC §1.4 修订：补拉还没真的 Popen 成功，restarts 必须是 0：%r" % (mid,))
        harness.clock.advance(2.0)                        # 越过退避间隔
        harness.tick()
        flat = harness.status()
        self.assertShape(flat, "ready 超时补拉后", harness)
        self.assertEqual(flat["exits"], 1, "同一次退出不该被记两次：%r" % (flat,))
        self.assertEqual(flat["restarts"], 1, "补拉真的发出后应计一次：%r" % (flat,))
        self.assertEqual(flat["restart_quota_left"], harness.quota() - 1, "额度不该被扣两次：%r" % (flat,))
        self.assertEqual(flat["circuit"], "closed", "一次超时不该误开熔断：%r" % (flat,))

    def test_quota_spent_but_external_steals_port_before_restart(self):
        """额度已扣、补拉还没发出时端口被别人抢走：restarts 不增、额度不返还、不再自动拉起。"""
        harness = self.open_scenario(ready_timeout=5.0)
        harness.freeze(desired=True, manual_stop=False)
        harness.tick()
        child = harness.child()
        self.assertIsNotNone(child)
        harness.ready = ("pending", None)
        harness.clock.advance(harness.module.settings["ready_timeout"] + 1.0)
        harness.tick()                                    # 退出记账 + 排期（额度 -1）
        spent = harness.status()
        self.assertEqual(spent["restart_quota_left"], harness.quota() - 1, spent)
        self.assertEqual(spent["restarts"], 0, spent)
        # 补拉还没发出，端口就被外部同名服务抢走
        harness.listener = (portprobe.LISTENING, [777777])
        harness.ready = ("match", 21)
        harness.clock.advance(2.0)
        harness.tick()
        after = harness.status()
        self.assertShape(after, "被外部抢口后", harness)
        self.assertEqual(after["state"], "external", after)
        self.assertEqual(after["ownership"], "external", after)
        self.assertEqual(after["restarts"], 0, "补拉没真的发出，restarts 不该 +1：%r" % (after,))
        self.assertEqual(after["restart_quota_left"], harness.quota() - 1,
                         "SPEC §1.4：额度在排期时就扣掉了，被外部抢口**不返还**：%r" % (after,))
        before = harness.spawner.count
        for _round in range(4):
            harness.clock.advance(600.0)
            harness.tick()
        self.assertEqual(harness.spawner.count, before, "外部已占口后不该再自己抢着补拉")

    def test_ready_timeout_on_stubborn_child_keeps_handle(self):
        harness = self.open_scenario(ready_timeout=5.0)
        harness.freeze(desired=True, manual_stop=False)
        harness.tick()
        child = harness.child()
        child.stubborn = True
        harness.ready = ("pending", None)
        harness.clock.advance(harness.module.settings["ready_timeout"] + 1.0)
        harness.tick()
        self.assertIs(harness.module._child, child, "杀不掉时不得丢句柄")
        flat = harness.status()
        self.assertNotEqual(flat["state"], "stopped", flat)


# ================================================================ SPEC §3.9

class QuotaInvariantsTest(BoundedCase):
    """SPEC §1.4 不变量：任何驱动序列下 `restarts <= quota_used <= max_restarts`、`exits >= restarts`。"""

    mode = "follow"

    def _run_sequence(self, lifetimes, quota):
        harness = self.open_scenario(max_restarts=quota, max_fast_failures=99)
        harness.freeze(desired=True, manual_stop=False)
        harness.tick()
        seen = []
        for lifetime in lifetimes:
            child = harness.child()
            if child is None:
                break
            harness.clock.advance(lifetime)
            child.exit(1)
            harness.tick()
            harness.clock.advance(2.0)
            harness.tick()
            flat = harness.status()
            self.assertShape(flat, "序列 %r 中途" % (lifetimes,), harness)
            seen.append(flat)
        return harness, seen

    def test_invariants_hold_for_slow_only_sequence(self):
        _harness, seen = self._run_sequence([LONG_LIFETIME] * 6, MAX_RESTARTS_DEFAULT)
        self.assertTrue(seen)
        final = seen[-1]
        self.assertEqual(final["state"], "failed", final)
        self.assertEqual(final["restart_quota_left"], 0, final)
        self.assertEqual(final["restarts"], MAX_RESTARTS_DEFAULT, final)

    def test_invariants_hold_for_mixed_sequence(self):
        _harness, seen = self._run_sequence([1.0, LONG_LIFETIME, 1.0, LONG_LIFETIME, 3600.0],
                                           MAX_RESTARTS_DEFAULT)
        self.assertTrue(seen)
        for flat in seen:
            quota_used = MAX_RESTARTS_DEFAULT - flat["restart_quota_left"]
            self.assertTrue(0 <= flat["restarts"] <= quota_used <= MAX_RESTARTS_DEFAULT,
                            "不变量被破坏：%r" % (flat,))
            self.assertGreaterEqual(flat["exits"], flat["restarts"], "exits >= restarts：%r" % (flat,))

    def test_invariants_hold_for_zero_quota(self):
        harness, seen = self._run_sequence([LONG_LIFETIME, LONG_LIFETIME], 0)
        self.assertEqual(harness.quota(), 0, "注入 max_restarts=0 必须允许（一次都不补拉）")
        self.assertEqual(harness.spawner.count, 1, "额度 0 时只允许首次自动启动：%d" % harness.spawner.count)
        final = harness.status()
        self.assertEqual(final["restarts"], 0, final)
        self.assertEqual(final["restart_quota_left"], 0, final)
        self.assertEqual(final["state"], "failed", final)


class ConcurrencyTest(BoundedCase):
    """并发：多线程 api_start + 看护巡检同时跑，也只能有一个进程、一次记账。"""

    mode = "follow"

    def test_concurrent_start_and_tick_spawn_exactly_one(self):
        harness = self.open_scenario()
        harness.freeze(desired=True, manual_stop=False)
        gate = threading.Event()
        errors = []

        def worker():
            gate.wait(5.0)
            try:
                harness.action("start")
            except Exception as exc:                       # noqa: BLE001
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker, name="start-%d" % index) for index in range(6)]

        def driver():
            gate.wait(5.0)
            for _round in range(12):
                try:
                    harness.tick()
                except Exception as exc:                   # noqa: BLE001
                    errors.append(repr(exc))
                time.sleep(0.01)

        drive = threading.Thread(target=driver, name="tick-driver")
        for thread in threads:
            thread.start()
        drive.start()
        gate.set()
        for thread in threads + [drive]:
            thread.join(20.0)
            self.assertFalse(thread.is_alive(), "线程未在限时间内结束：%s" % thread.name)
        self.assertEqual(errors, [], "并发期间抛出异常：%r" % (errors[:3],))

        self.assertEqual(harness.spawner.count, 1,
                         "SPEC §1.5：api_start 与巡检并发只允许 spawn 一个，实际 %d" % harness.spawner.count)
        flat = harness.status()
        self.assertShape(flat, "并发后 status", harness)
        self.assertEqual(flat["restarts"], 0, "没有真实退出就不该有补拉计数：%r" % (flat,))
        self.assertEqual(flat["exits"], 0, "不该凭空记退出：%r" % (flat,))
        self.assertEqual(flat["restart_quota_left"], harness.quota(), flat)


# ================================================================ SPEC §1.6 接口不变

class InterfaceShapeTest(BoundedCase):
    """路由/门禁只增不改不删；新键整数；旧键语义与写门禁不变。"""

    mode = "follow"

    def test_four_routes_with_contract_guards(self):
        probe = SfxModule(monitor_web.Context({"root": str(self.case),
                                               "sfx": {"port": free_port(), "mode": self.mode}},
                                              monitor_logs.setup(None), free_port()))
        routes = {(route.method, route.path): route.guard for route in probe.routes()}
        self.assertEqual(routes, {("GET", "/monitor-sfx.js"): "page",
                                  ("GET", "/api/sfx/status"): "read",
                                  ("POST", "/api/sfx/start"): "write",
                                  ("POST", "/api/sfx/stop"): "write"},
                         "SPEC §1.6：路径与门禁必须逐字不变：%r" % (routes,))

    def test_action_body_accepts_only_empty_object(self):
        harness = self.open_scenario()
        for body in (b"[]", b"null", b"false", b"0", b'""', b'"{}"', b'{"port": 9878}', b"[{}]", b""):
            for path in ("/api/sfx/start", "/api/sfx/stop"):
                code, payload = harness.action(path.rsplit("/", 1)[1], body, path=path)
                self.assertEqual(code, 400, "%s 收到非法体 %r 却没 400：%r" % (path, body, payload))
        code, payload = harness.action("start", b"{}")
        self.assertIn(code, (200, 409), "空对象必须被接受（409 只应因状态而拒）：%r" % (payload,))
        code, payload = harness.action("start", b"{}", path="/api/sfx/start?port=9878")
        self.assertEqual(code, 400, "带查询串必须 400：%r" % (payload,))

    def test_write_guard_still_enforced(self):
        harness = self.open_scenario()
        code, _payload = harness.action("start", b"{}", headers={"X-Xiaoba-Token": "wrong"})
        self.assertEqual(code, 403, "缺正确页面令牌必须 403")
        code, _payload = harness.action("start", b"{}", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(code, 403, "跨站必须 403")
        code, _payload = harness.dispatch("GET", "/api/sfx/status", b"", headers={"Host": "127.0.0.1:1"})
        self.assertEqual(code, 403, "非本机 Host 必须 403")

    def test_health_mapping_after_quota_exhausted(self):
        harness = self.open_scenario()
        self.drive_long_exits(harness, rounds=4)
        health = harness.module.health()
        self.assertEqual(health["status"], "failed",
                         "SPEC §1.6：额度耗尽 → failed → health failed：%r" % (health,))
        self.assertTrue((health.get("detail") or "").strip(), health)


# ================================================================ SPEC §1.7 注入点与配置

class InjectionTest(BoundedCase):
    """`max_restarts` 注入：合法值生效，非法值回落默认 2，绝不抛。"""

    mode = "follow"

    def test_max_restarts_injection_is_honoured(self):
        harness = self.open_scenario(max_restarts=1)
        self.assertEqual(harness.quota(), 1,
                         "SPEC §1.7：max_restarts 必须可注入：%r" % (harness.module.settings,))
        snaps = self.drive_long_exits(harness, rounds=5)
        final = snaps[-1]
        self.assertEqual(final["restarts"], 1, final)
        self.assertEqual(final["restart_quota_left"], 0, final)
        self.assertEqual(final["state"], "failed", final)
        self.assertEqual(harness.spawner.count, 2, "注入额度 1 → 总共只 spawn 2 次")

    def test_invalid_max_restarts_falls_back_to_default(self):
        for bad in (-1, 99, "2", True, 2.0, [], {}, None):
            harness = self.open_scenario(max_restarts=bad)
            self.assertEqual(harness.quota(), MAX_RESTARTS_DEFAULT,
                             "SPEC §1.7：非法 max_restarts %r 应回落默认 2，收到 %r"
                             % (bad, harness.module.settings.get("max_restarts")))
            self.assertEqual(harness.status()["restart_quota_left"], MAX_RESTARTS_DEFAULT)

    def test_now_hook_exists(self):
        self.assertTrue(callable(getattr(sfx_mod, "_now", None)),
                        "SPEC §1.7：模块必须提供 _now() 作为唯一寿命/超时/排期时钟入口")
        self.assertIsInstance(sfx_mod._now(), (int, float), "_now() 必须返回数值")


# ================================================================ 静态守卫

class StaticGuardTest(unittest.TestCase):
    """不建夹具也能跑的静态断言：回落面、真实端口形态、产物不得被自身删除。"""

    def test_no_fallback_to_other_interpreters(self):
        source = (BOUNDED_DIR / "monitor_core" / "modules" / "sfx.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        docstring_ids = set()
        for node in ast.walk(tree):
            body = getattr(node, "body", None)
            if isinstance(body, list) and body and isinstance(body[0], ast.Expr) \
                    and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                docstring_ids.add(id(body[0].value))
        # 只看代码里的字符串常量（注释与 docstring 里写「绝不回落 sfx_python」不算违规）
        code_strings = [node.value for node in ast.walk(tree)
                        if isinstance(node, ast.Constant) and isinstance(node.value, str)
                        and id(node) not in docstring_ids]
        joined = " ".join(code_strings)
        for needle in ("sfx_python", "sfx_match_v3_gateway"):
            hit = [text[:80] for text in code_strings if needle in text]
            self.assertFalse(needle in joined,
                             "代码常量里出现虚构名 %r（出现在 %d 处，样例 %r）" % (needle, len(hit), hit[:1]))
        imported = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                imported.update(item.name.split(".")[0] for item in node.names)
        self.assertNotIn("sys", imported, "sfx.py 不得 import sys（因此不可能回落 sys.executable）")

    def test_real_ports_only_as_constants(self):
        source = Path(__file__).read_text(encoding="utf-8")
        for port in (8799, 8780, 8890, 8891, 8892, 8893):
            self.assertNotIn(":%d" % port, source, "测试里出现真实端口连接形态 :%d" % port)

    def test_suite_never_deletes_artifacts(self):
        tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
        banned = {"rmtree", "removedirs", "unlink", "rmdir", "move"}
        hits = [node.lineno for node in ast.walk(tree)
                if isinstance(node, ast.Attribute) and node.attr in banned]
        self.assertEqual([], hits, "测试自身不得删除/搬移产物（命中行号 %r）" % (hits,))


def build_suite(argv):
    """支持 `python -I -B integration_tests/tests/test_sfx_restart_budget.py [类名或类.方法 …]`，默认跑全量。"""
    names = [item for item in argv[1:] if not item.startswith("-")]
    loader = unittest.defaultTestLoader
    if names:
        return loader.loadTestsFromNames(names, sys.modules[__name__])
    return loader.loadTestsFromModule(sys.modules[__name__])


def main():
    TRIPWIRE.install()
    suite = build_suite(sys.argv)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    index_path = write_run_index(result, "OK" if result.wasSuccessful() else "FAILED")
    print("ARTIFACT_ROOT=%s" % ARTIFACT_ROOT)
    print("RUN_INDEX=%s" % index_path)
    TRIPWIRE.uninstall()
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
