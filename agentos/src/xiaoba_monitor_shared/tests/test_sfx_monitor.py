#!/usr/bin/env python3
"""SFX（音效匹配 · 9878）—— 可移植接入回归（从冻结 result 套件完整迁移 + 补拉额度新语义）。

被测内核的装配是可移植的：基座 `monitor_core`（web/logs/supervise/modules/portprobe）取自交付树
被测树 `monitor_core.modules.sfx` 按布局自动定位：真实树取 `tests/` 的上一级（`monitor/`），
工位内取 `bounded/`；零配置、零环境变量，绝不回落到任何真实生产路径。
夹具与产物一律落在 `tempfile.gettempdir()` 下的唯一目录，永不删除、永不搬移，也不写进任何源码树。

独立运行（只用标准库，不依赖 cwd / PYTHONPATH）：

    mkdir -p .scratch/integ/tmp
    TMPDIR=$PWD/.scratch/integ/tmp python3 -I -B integration_tests/tests/test_sfx_monitor.py -v

唯一事实源是 `_contract.md`。本文件只按契约的字段、状态、门禁与语义断言，
不读后端实现来迁就它 —— 实现与契约不一致时，这里应当失败，把证据留给 lead。

边界（契约 §0）：
  * 只用 `bind(("127.0.0.1", 0))` 取到的随机回环高端口；绝不接触 9878/8799/8780/8890-8893；
    越界端口注入本身就是安全用例：显式非法端口**不回落**真实端口，只报 unconfigured。
  * 不起真实监看中心 HTTP 服务：全部经 `monitor_core.web.App.dispatch` 走内核门禁。
  * 不扫描系统进程列表，不向自己 Popen 之外的任何 pid 发信号（连信号 0 都不用）；
    子进程是否收口，改用「端口重新可 bind」与「夹具自己写下的 SIGTERM 标记」判定。
  * 端口归属用 `unittest.mock.patch` 注入 portprobe 三态，不真跑 lsof。
  * 每个用例的夹具、线程与子进程都在 tearDown/addCleanup 里收尾，不留常驻进程；
    产物目录只新增、不删除（`PYTHONDONTWRITEBYTECODE`/`-B`，不在源码树里落缓存）。
"""
import io
import json
import os
import ast
import contextlib
import difflib
import hashlib
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True          # 绝不在任何源码树里写 __pycache__

_HERE = Path(__file__).resolve().parent
ROOT = _HERE.parent                     # 真实树：monitor/（tests/ 的上一级）
STATION_DIR = _HERE.parents[1] if len(_HERE.parents) > 1 else ROOT


def _has_sfx(base):
    return (base / "monitor_core" / "modules" / "sfx.py").is_file()


def _locate_tree():
    """只在两种已知布局里找被测树，零配置、零环境变量、绝不回落到任何真实生产路径。

    1) 真实树：`<root>/monitor/tests/` + `<root>/monitor/monitor_core/modules/sfx.py` → ROOT；
    2) 工位：`<station>/integration_tests/tests/` + `<station>/bounded/…` → 本工位被测树。
    两处都没有就直接报错（不猜、不找兄弟工位、不接受任意路径覆盖）。
    """
    for base in (ROOT, STATION_DIR / "bounded"):
        if _has_sfx(base):
            return base.resolve()
    raise RuntimeError(
        "找不到 monitor_core.modules.sfx：已查真实树 %s 与本工位 %s/bounded；"
        "请把测试放进真实 monitor/tests/ 或本工位" % (ROOT, STATION_DIR))


TREE_DIR = _locate_tree()
TREE_SFX = TREE_DIR / "monitor_core" / "modules" / "sfx.py"
RESULT_DIR = next((base.resolve() for base in (STATION_DIR / "result", ROOT)
                   if (base / "monitor_core").is_dir()), TREE_DIR)

# 一个进程只 import 一个 sfx：把被测树放到 sys.path 首位后普通 import，
# 绝不用 importlib.reload / spec_from_file_location 再塞 sys.modules（那会双模块、断 patch）。
if str(TREE_DIR) not in sys.path:
    sys.path.insert(0, str(TREE_DIR))

from monitor_core import logs as monitor_logs            # noqa: E402
from monitor_core import web as monitor_web              # noqa: E402
from monitor_core.modules import Module as MonitorModule    # noqa: E402
from monitor_core.modules import portprobe               # noqa: E402
from monitor_core.web import Route as MonitorRoute        # noqa: E402
from monitor_core.modules.sfx import SfxModule           # noqa: E402

assert Path(sys.modules["monitor_core.modules.sfx"].__file__).resolve() == TREE_SFX.resolve(), \
    "被测 sfx 必须来自 %s，实际 %s" % (TREE_SFX, sys.modules["monitor_core.modules.sfx"].__file__)


def _locate_html_dir():
    for base in (TREE_DIR, ROOT, STATION_DIR / "result", STATION_DIR / "bounded"):
        if (base / "xiaoba-monitor.html").is_file():
            return base.resolve()
    return TREE_DIR


HTML_DIR = _locate_html_dir()


def _locate_reference_dir():
    for base in (STATION_DIR / "src_input", ROOT / "src_input", HTML_DIR.parent / "src_input"):
        if (base / "xiaoba-monitor.html").is_file():
            return base.resolve()
    return STATION_DIR / "src_input"


# ---------------------------------------------------------------- 本轮产物（每轮唯一、保留、不删移）

TMP_BASE = Path(tempfile.gettempdir())                 # 尊重调用方给的 TMPDIR
RUN_STAMP = "%s-p%d-%s" % (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()), os.getpid(),
                           uuid.uuid4().hex[:8])       # 每轮唯一，绝不覆盖历史
ARTIFACT_ROOT = Path(tempfile.mkdtemp(prefix="sfx-integ-run-", dir=str(TMP_BASE)))
# 只新建，绝不删除/搬移：本轮结束后 run-*/case-* 全部留在 TMPDIR 供独立复核
RUN_INDEX = {"started_at": time.time(), "cases": []}


def _sha256_file(path):
    """给 run.json 留一条被测实现的指纹，便于事后判定跑的是哪一版。"""
    try:
        digest = hashlib.sha256()
        with open(str(path), "rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return ""


def allocate_case_dir(label):
    """给一个用例分配本轮专属子目录：不存在就建，存在就换新序号，绝不 rmtree/删除/搬移。"""
    safe = re.sub(r"[^0-9A-Za-z._-]+", "_", str(label)).strip("_") or "case"
    sequence = 0
    while True:
        sequence += 1
        candidate = ARTIFACT_ROOT / ("case-%03d_%s" % (sequence, safe[:110]))
        try:
            candidate.mkdir(parents=True, exist_ok=False)
            return candidate
        except FileExistsError:
            continue


def record_case(label, artifact_dir, scenario=None, mode=None, port=None,
                spawn_count=0, leaked_children=0):
    """把本轮一个用例的产物位置与收尾结果记进 run.json（文件留、活物不留）。

    `leaked_children` 是**整数计数**：跑完仍未收掉的子进程数量，正常必须是 0。
    """
    RUN_INDEX["cases"].append({
        "case": str(label),
        "scenario": scenario,
        "mode": mode,
        "port": None if port is None else int(port),
        "spawn_count": int(spawn_count or 0),
        "leaked_children": int(leaked_children or 0),
    })


def write_run_index(result=None, outcome=None):
    """落一轮产物索引：run.json。历史文件只读不改，每轮写到自己的 run-* 目录里。"""
    payload = {
        # 顶层字段固定这 8 个（lead 口径）：started_at 是 UTC ISO8601 字符串
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(RUN_INDEX["started_at"])),
        "python": sys.version,
        "executable": sys.executable,
        "argv": list(sys.argv),
        "kernel_dir": str(TREE_DIR),
        "sfx_tree": str(TREE_DIR),
        "sfx_file": str(TREE_SFX),
        "sfx_sha256": _sha256_file(TREE_SFX),
        "cases": list(RUN_INDEX["cases"]),
        "tests_run": int(getattr(result, "testsRun", 0) or 0),
        "result": "OK" if outcome == "OK" or (result is None or result.wasSuccessful()) else "FAILED",
    }
    target = ARTIFACT_ROOT / "run.json"
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
                      encoding="utf-8")
    return target


# ---------------------------------------------------------------- 契约常量

FORBIDDEN_PORTS = (9878, 8799, 8780, 8890, 8891, 8892, 8893)   # 只做断言，绝不 connect
STATES = ("stopped", "starting", "running", "empty", "external", "conflict", "unknown",
            "unconfigured", "failed")
OWNERSHIPS = ("self", "external", "none", "unknown")
IDENTITIES = ("match", "foreign", "unreachable", "none")
STATUS_KEYS = ("state", "ownership", "identity", "controllable", "mode", "manual_stop",
               "desired", "db_rows", "pid", "restarts", "circuit", "detail", "updated_at", "since")
_ABSENT = object()                            # 「这个键完全没给」与「显式给了 null」是两件事
FAKE_SECRET = "SX-FAKE-CREDENTIAL-DO-NOT-INHERIT"
_REAL_OS_KILL = os.kill                       # 绊线放行本实例子进程时用的真函数
FAKE_PROXY = "http://127.0.0.1:1"
HEALTH_MAP = {                                              # 契约 §1.3 health() 映射
    "running": "ok", "starting": "starting", "stopped": "ok", "empty": "warn",
    "external": "warn", "conflict": "warn", "unknown": "warn", "unconfigured": "warn",
    "failed": "failed",
}

# ---------------------------------------------------------------- 假服务夹具

FAKE_SERVER = '''#!/usr/bin/env python3
"""合成 SFX 服务夹具：只实现 GET /readyz，并记录 argv / sys.flags / 环境 / 每个被请求的路径。

场景在生成时写死成 SCENARIO 常量；夹具不读任何环境变量（-I 下也不该有人给）。
/match、/feedback 等其它路径只会被记录，不会命中任何场景分支。
"""
import json
import os
import signal
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCENARIO = __SCENARIO__
PID_FILE = HERE / "child.pid"
CRASH_FLAG = HERE / "crash.flag"
LOG = HERE / "requests.log"
ARGV_FILE = HERE / "argv.json"
ENV_FILE = HERE / "env.json"
SPAWN_LOG = HERE / "spawn.log"
FLAG = HERE / "healthy.flag"
STARTED = time.time()
SERVICE_ID = "sfx-match-v3"
OK_BODY = {"service": SERVICE_ID, "ready": True, "db_rows": 3}


def note(text):
    with open(SPAWN_LOG, "a", encoding="utf-8") as fh:
        fh.write(text + "\\n")
        fh.flush()


def record(path):
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"path": path, "at": round(time.time() - STARTED, 3)}) + "\\n")
        fh.flush()


def parse_port(argv):
    for index, item in enumerate(argv):
        if item == "--port" and index + 1 < len(argv):
            try:
                return int(argv[index + 1])
            except ValueError:
                return 0
    return 0


note("start")
with open(PID_FILE, "w", encoding="utf-8") as _fh:      # 夹具自己记 pid：等价于 Popen 的 pid
    _fh.write(str(os.getpid()))
if SCENARIO == "crash" or (SCENARIO == "recover" and not FLAG.exists()):
    note("exit")
    sys.exit(3)

PORT = parse_port(sys.argv[1:])
with open(ARGV_FILE, "w", encoding="utf-8") as fh:
    json.dump({"argv": list(sys.argv), "executable": sys.executable, "port": PORT,
               "isolated": bool(getattr(sys.flags, "isolated", 0)),
               "no_user_site": bool(getattr(sys.flags, "no_user_site", 0)),
               "ignore_environment": bool(getattr(sys.flags, "ignore_environment", 0)),
               "dont_write_bytecode": bool(getattr(sys.flags, "dont_write_bytecode", 0))}, fh)
with open(ENV_FILE, "w", encoding="utf-8") as fh:
    json.dump(dict(os.environ), fh, ensure_ascii=False, sort_keys=True)


def ready_response():
    """返回 (status, payload, extra_headers)；payload=None 表示无正文。"""
    if SCENARIO in ("ok", "recover", "hang", "stubborn", "late_exit"):
        return 200, OK_BODY, {}
    if SCENARIO == "empty":
        return 200, {"service": SERVICE_ID, "ready": True, "db_rows": 0}, {}
    if SCENARIO == "rows_bool":
        return 200, {"service": SERVICE_ID, "ready": True, "db_rows": True}, {}
    if SCENARIO == "rows_str":
        return 200, {"service": SERVICE_ID, "ready": True, "db_rows": "3"}, {}
    if SCENARIO == "rows_negative":
        return 200, {"service": SERVICE_ID, "ready": True, "db_rows": -4}, {}
    if SCENARIO == "wrong_service":
        return 200, {"service": "some-other-service", "ready": True, "db_rows": 2}, {}
    if SCENARIO == "not_ready":
        return 200, {"service": SERVICE_ID, "ready": False, "db_rows": 2}, {}
    if SCENARIO == "stubborn_pending":
        # 身份正确但永远不 ready，配合忽略 SIGTERM：就绪超时也必须保住句柄
        return 200, {"service": SERVICE_ID, "ready": False, "db_rows": 0}, {}
    if SCENARIO == "redirect":
        return 302, None, {"Location": "/readyz"}
    if SCENARIO == "oversize":
        return 200, {"service": SERVICE_ID, "ready": True, "db_rows": 3, "pad": "x" * 20000}, {}
    if SCENARIO == "late_ready":
        if time.time() - STARTED < 0.5:
            return 503, {"service": SERVICE_ID, "ready": False, "db_rows": 0}, {}
        return 200, OK_BODY, {}
    if SCENARIO == "error500":
        return 500, {"service": SERVICE_ID, "ready": True, "db_rows": 3}, {}
    return 404, {"service": "none"}, {}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *args):
        pass

    def _respond(self):
        record(self.path.split("?")[0])
        if SCENARIO == "hang":
            time.sleep(30.0)              # 探测必须靠自己的短超时脱身
        code, payload, headers = ready_response()
        data = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        if data:
            self.wfile.write(data)

    do_GET = _respond
    do_POST = _respond


def _terminate(_signum, _frame):
    if SCENARIO in ("stubborn", "stubborn_pending"):
        return          # 赖着不走的服务：只有 SIGKILL 收得掉，用来验证 terminate→kill 升级
    note("stop")
    os._exit(0)


signal.signal(signal.SIGTERM, _terminate)
if PORT <= 0:
    sys.exit(2)
server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
server.daemon_threads = True


def _watch_crash():
    """late_exit：服务正常起来后，等测试放 crash.flag 再自行崩溃（复现"崩溃后重启被卡住"）。"""
    while True:
        time.sleep(0.05)
        if CRASH_FLAG.exists():
            note("crash")
            os._exit(7)


if SCENARIO == "late_exit":
    import threading as _threading
    _threading.Thread(target=_watch_crash, daemon=True).start()
note("listening")
server.serve_forever()
'''

# ---------------------------------------------------------------- 夹具助手


def free_port():
    """随机回环高端口：拿到就放开，交给被测模块/夹具去占。绝不落在真实端口集合里。"""
    for _attempt in range(20):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
        if port and port not in FORBIDDEN_PORTS:
            return port
    raise AssertionError("拿不到可用的随机回环端口")


def walk_strings(value):
    """递归取出 JSON 里所有字符串（含键名），用于泄漏检查。"""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                yield key
            for text in walk_strings(item):
                yield text
    elif isinstance(value, (list, tuple)):
        for item in value:
            for text in walk_strings(item):
                yield text


class ProbePatch(object):
    """把 portprobe.listener_pids 换成可控三态。

    兼容两种写法：`from . import portprobe`（打 portprobe 上的函数）与
    `from .portprobe import listener_pids`（打 sfx 模块里的同名引用）。
    """

    def __init__(self, state=portprobe.CLEAR, pids=(), detail="", func=None, trips=None):
        self.state, self.pids, self.detail, self.func = state, list(pids), detail, func
        self.trips = trips if trips is not None else []
        self.calls = []            # [(port, args, kwargs)]
        self.mark_start = False    # 用例置位：是否处在 start()/请求的同步栈里
        self.on_sync_stack = False
        self._patchers = []

    def timeouts(self):
        found = []
        for _port, args, kwargs in self.calls:
            value = kwargs.get("timeout", args[0] if args else None)
            if value is not None:
                found.append(value)
        return found

    def __call__(self, port, *args, **kwargs):
        self.calls.append((port, tuple(args), dict(kwargs)))
        try:
            if int(port) in FORBIDDEN_PORTS:
                self.trips.append(int(port))
                raise AssertionError("绊线：端口归属探测被问到真实端口 %s" % port)
        except (TypeError, ValueError):
            pass
        if self.mark_start:
            self.on_sync_stack = True
        if self.func is not None:
            return self.func(port, *args, **kwargs)
        return self.state, list(self.pids), self.detail

    def install(self):
        sfx_module = sys.modules.get("monitor_core.modules.sfx")
        self._patchers.append(mock.patch.object(portprobe, "listener_pids", self))
        if sfx_module is not None and getattr(sfx_module, "listener_pids", None) is not None:
            self._patchers.append(mock.patch.object(sfx_module, "listener_pids", self))
        for patcher in self._patchers:
            patcher.start()
        return self

    def remove(self):
        for patcher in reversed(self._patchers):
            patcher.stop()
        self._patchers = []


class FakePopen(object):
    """纯内存假进程：`poll()` 恒 None、`wait()` 抛 TimeoutExpired，用来复现「SIGKILL 都收不掉」。

    只在内存里记 terminate/kill 次数，不创建真实进程、不占端口、不发任何信号。
    """

    def __init__(self, pid=424242, code=None):
        self.pid = pid
        self.code = code
        self.terminates = 0
        self.kills = 0
        self.waited = []

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        self.waited.append(timeout)
        if self.code is not None:
            return self.code
        raise subprocess.TimeoutExpired(["fake-sfx-child"], timeout)

    def terminate(self):
        self.terminates += 1

    def kill(self):
        self.kills += 1


class SocketTripwire(object):
    """合规绊线：任何指向真实端口集合（9878/8799/8780/8890-8893）的连接立刻炸。

    装在最底层的 socket 上，因此与实现内部的函数命名无关：端口归属探测、/readyz 探测、
    任何第三方代码想碰真实端口都会被拦下，测试自己也不会漏。
    """

    def __init__(self, log):
        self.log = log
        self._patchers = []

    def check(self, address):
        try:
            port = int(address[1])
        except (TypeError, ValueError, IndexError, KeyError):
            return
        if port in FORBIDDEN_PORTS:
            self.log.append(port)
            raise AssertionError("绊线：测试不得接触真实端口 %d（9878 只能作为常量比较）" % port)

    def install(self):
        real_connect = socket.socket.connect
        real_connect_ex = socket.socket.connect_ex
        real_create = socket.create_connection
        outer = self

        def connect(sock_self, address, *args, **kwargs):
            outer.check(address)
            return real_connect(sock_self, address, *args, **kwargs)

        def connect_ex(sock_self, address, *args, **kwargs):
            outer.check(address)
            return real_connect_ex(sock_self, address, *args, **kwargs)

        def create(address, *args, **kwargs):
            outer.check(address)
            return real_create(address, *args, **kwargs)

        self._patchers = [mock.patch.object(socket.socket, "connect", connect),
                          mock.patch.object(socket.socket, "connect_ex", connect_ex),
                          mock.patch.object(socket, "create_connection", create)]
        for patcher in self._patchers:
            patcher.start()
        return self

    def remove(self):
        for patcher in reversed(self._patchers):
            patcher.stop()
        self._patchers = []


class ExternalListener(object):
    """同进程内的「外部同名服务 / 陌生服务」：占住端口应答 /readyz，用来验证不接管、不关闭。"""

    def __init__(self, payload, code=200):
        self.payload, self.code = payload, code
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *args):
                pass

            def _respond(self):
                data = json.dumps(outer.payload, ensure_ascii=False).encode("utf-8")
                self.send_response(outer.code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = _respond
            do_POST = _respond

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self.httpd.server_address[1])
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def still_listening(self):
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=1.0):
                return True
        except OSError:
            return False

    def answers_readyz(self):
        """自己裸读一次 /readyz，证明外部服务没被被测模块替换或关闭。"""
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=1.5) as sock:
                sock.sendall(b"GET /readyz HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
                raw = b""
                while len(raw) < 65536:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    raw += chunk
                return b"HTTP/1.0 200" in raw and b"service" in raw
        except OSError:
            return False

    def close(self):
        try:
            self.httpd.shutdown()
        except Exception:
            pass
        try:
            self.httpd.server_close()
        except Exception:
            pass
        self.thread.join(5)


# ---------------------------------------------------------------- 用例基类


class SfxCase(unittest.TestCase):
    """公共夹具：假私人助理树 + 随机端口 + 真实 Context/App 门禁分发。"""

    scenario = "ok"
    mode = "follow"

    # ---- 搭建 ----
    def setUp(self):
        # 产物每轮唯一且保留：目录不存在就建，存在就换新序号；
        # 夹具文件一律新建，不 rmtree、不 unlink、不搬移（用户 2026-12-16 19:00 指令）
        self.tmp = allocate_case_dir("%s_%s" % (type(self).__name__, self._testMethodName))
        assistant = self.tmp / "私人助理"
        self.assistant = assistant
        self.root = assistant / "工具" / "小八监看"          # ctx.config["root"] 的形状
        self.root.mkdir(parents=True)
        self.script_dir = assistant / "AI视频管线" / "scripts"
        self.script_dir.mkdir(parents=True)
        self.script = self.script_dir / "sfx_server.py"
        self.write_scenario(self.scenario)
        venv_bin = assistant / ".runtime" / "venvs" / "core" / "bin"
        venv_bin.mkdir(parents=True)
        self.python = venv_bin / "python"                   # 与生产同名路径
        if getattr(self, "python_kind", "symlink") == "file":
            # 存在、可读、**没有执行位**：只写文件 + chmod，不删除任何东西
            self.python.write_text("#!/bin/sh" + chr(10) + "exit 0" + chr(10), encoding="utf-8")
            self.python.chmod(0o600)
        else:
            os.symlink(sys.executable, str(self.python))    # 真 venv 形状：指向解释器的符号链接
        self.port = free_port()
        self.ctx_port = free_port()
        self.assertNotIn(self.port, FORBIDDEN_PORTS)
        self.assertNotIn(self.ctx_port, FORBIDDEN_PORTS)
        self.trips = []                                              # 真实端口绊线命中记录
        self.tripwire = SocketTripwire(self.trips).install()
        self.addCleanup(self.tripwire.remove)
        # 默认：端口归属探测按真实监听状况反射（冻结成 CLEAR 会让本实例子进程永远认领不上）
        self.probe = ProbePatch(func=self._reflect_probe, trips=self.trips).install()
        self.addCleanup(self.probe.remove)
        self.threads_before = set(threading.enumerate())
        # 假凭据/代理：出现在子进程环境里就算越权继承
        self._saved_env = {}
        for key, value in (("XIAOBA_TEST_SECRET", FAKE_SECRET), ("HTTP_PROXY", FAKE_PROXY),
                           ("HTTPS_PROXY", FAKE_PROXY), ("ALL_PROXY", FAKE_PROXY)):
            self._saved_env[key] = os.environ.get(key)
            os.environ[key] = value
        self.modules = []
        self.popen_objects = []      # 本用例期间创建的全部子进程（含模块拉起的），tearDown 兜底回收
        self.app = None
        self.ctx = None

    def tearDown(self):
        for module in reversed(self.modules):
            try:
                module.stop()
            except Exception as exc:                         # noqa: BLE001 - 收尾失败留痕不翻红
                sys.stderr.write("cleanup: module.stop() raised %r\n" % (exc,))
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        leaked = self._reap_children()
        case_dir = getattr(self, "tmp", None)
        record_case(case_dir.name.replace("case-", "", 1) if case_dir is not None
                    else "%s_%s" % (type(self).__name__, self._testMethodName),
                    case_dir, scenario=getattr(self, "scenario", None),
                    mode=getattr(self, "mode", None), port=getattr(self, "port", None),
                    spawn_count=self.spawn_count() if hasattr(self, "script_dir") else 0,
                    leaked_children=len(leaked or []))

    def _reap_children(self):
        """兜底回收：模块 stop() 没收干净的子进程由测试自己收，且把泄漏显式写出来。

        只 terminate/kill 本用例登记过的 Popen 对象（自己创建的孩子），不查进程列表、
        不按端口或名字杀进程。
        """
        leaked = [item for item in self.popen_objects if item.poll() is None]
        leaked_pids = [item.pid for item in leaked]
        for item in leaked:
            sys.stderr.write("LEAK: 模块 stop() 之后仍有存活子进程 pid=%s\n" % item.pid)
            try:
                item.terminate()
            except OSError:
                pass
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and any(item.poll() is None for item in leaked):
            time.sleep(0.05)
        for item in leaked:
            if item.poll() is None:
                try:
                    item.kill()
                except OSError:
                    pass
        for item in self.popen_objects:
            try:
                item.wait(2)
            except Exception:
                pass
        time.sleep(0.05)
        return leaked_pids

    def write_scenario(self, scenario):
        self.script.write_text(FAKE_SERVER.replace("__SCENARIO__", json.dumps(scenario)),
                               encoding="utf-8")

    def rebind_port(self):
        self.port = free_port()
        return self.port

    def constant(self, name):
        """契约 §1.1 的常量：类属性或模块级常量都应可读（契约未规定放哪一层）。"""
        sfx_module = sys.modules["monitor_core.modules.sfx"]
        value = getattr(SfxModule, name, None)
        if value is None:
            value = getattr(sfx_module, name, None)
        self.assertIsNotNone(value, "契约 §1.1 的常量 %s 缺失" % name)
        return value

    def _fixture_child_pid(self):
        """夹具子进程自己写下的 pid（shim 用 exec，不会换进程号）。"""
        path = self.script_dir / "child.pid"
        for _attempt in range(3):
            try:
                text = path.read_text(encoding="utf-8").strip()
                if text:
                    return int(text)
            except (OSError, ValueError):
                pass
            time.sleep(0.01)
        return None

    def _reflect_probe(self, port, *args, **kwargs):
        """真实归属语义：端口有人在听就 LISTENING，并带上本实例子进程的 pid；否则 CLEAR。

        冻结成 CLEAR 会让"模块自己拉起的子进程"永远无法被认领（状态卡在 starting），
        那是测试桩失真。这里只连注入的随机回环端口，不读实现私有状态。
        """
        try:
            with socket.socket() as sock:
                sock.settimeout(0.2)
                listening = sock.connect_ex(("127.0.0.1", int(port))) == 0
        except (OSError, TypeError, ValueError):
            return portprobe.CLEAR, [], ""
        if not listening:
            return portprobe.CLEAR, [], ""
        pid = self._fixture_child_pid()
        return portprobe.LISTENING, ([pid] if pid else []), ""

    def use_probe(self, state=portprobe.CLEAR, pids=(), detail="", func=None):
        """换掉端口归属探测：既不真跑 lsof，又能观测调用点与超时参数。"""
        self.probe.remove()
        self.probe = ProbePatch(state, pids, detail, func, self.trips).install()
        self.addCleanup(self.probe.remove)
        return self.probe

    def spy_popen(self):
        """拦下交付树里所有 subprocess.Popen，记录 argv（行为不变），用于断言"绝不 spawn / 绝不回落"。"""
        calls = []
        objects = self.popen_objects      # 与 setUp 的登记表共用，tearDown 兜底回收
        real = subprocess.Popen

        class Spy(real):
            def __init__(self, argv, *args, **kwargs):
                sequence = argv if isinstance(argv, (list, tuple)) else [argv]
                calls.append([str(item) for item in sequence])
                real.__init__(self, argv, *args, **kwargs)
                objects.append(self)

        patcher = mock.patch.object(subprocess, "Popen", Spy)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    @contextlib.contextmanager
    def forbid_signals(self, allowed_pids=()):
        """窗口内向白名单外 pid 发信号即为越权：直接炸给用例看（默认谁都不许）。"""
        allowed = set(int(pid) for pid in allowed_pids if pid)

        def refusal(pid, sig, *args, **kwargs):
            if int(pid) in allowed:
                return _REAL_OS_KILL(pid, sig, *args, **kwargs)
            raise AssertionError("不该向 pid=%r 发信号 %r（只允许收本实例自己的子进程）" % (pid, sig))
        patcher = mock.patch.object(os, "kill", refusal)
        patcher.start()
        try:
            yield
        finally:
            patcher.stop()

    # ---- 模块 / App ----
    def make_module(self, **overrides):
        sfx = {"mode": overrides.pop("mode", self.mode), "port": overrides.pop("port", self.port),
               "ready_timeout": overrides.pop("ready_timeout", 4.0),
               "probe_timeout": overrides.pop("probe_timeout", 0.6),
               "cache_ttl": overrides.pop("cache_ttl", 0.01),
               "restart_delays": overrides.pop("restart_delays", (0.05, 0.05, 0.05)),
               "max_fast_failures": overrides.pop("max_fast_failures", 2),
               "fast_failure_seconds": overrides.pop("fast_failure_seconds", 30.0),
               "terminate_timeout": overrides.pop("terminate_timeout", 1.0),
               "max_health_bytes": overrides.pop("max_health_bytes", 8192)}
        sfx.update(overrides)
        self.config = {"root": str(self.root), "sfx": sfx}
        self.ctx = monitor_web.Context(self.config, monitor_logs.setup(None), self.ctx_port)
        module = SfxModule(self.ctx)
        self.app = monitor_web.App(self.ctx)
        self.app.register(module)
        self.modules.append(module)
        return module, self.app

    # ---- HTTP 分发（沿用内核门禁，不起服务）----
    def _raw(self, method, path, body=b"", headers=None):
        merged = {"Host": "127.0.0.1:%d" % self.ctx_port}
        if method == "POST":
            # 真 BaseHTTPRequestHandler 一定带 Content-Length；漏了内核会当成空体读。
            merged["Content-Length"] = str(len(body))
        merged.update(headers or {})
        return types.SimpleNamespace(command=method, path=path, headers=merged, rfile=io.BytesIO(body))

    def call(self, method, path, body=b"", headers=None):
        response = self.app.dispatch(self._raw(method, path, body, headers))
        try:
            payload = json.loads(response.body.decode("utf-8"))
        except ValueError:
            payload = {"raw": response.body[:200].decode("utf-8", "replace")}
        return response.code, payload

    def write_headers(self, **overrides):
        headers = {"Origin": "http://127.0.0.1:%d" % self.ctx_port,
                   "X-Xiaoba-Token": self.ctx.page_token,
                   "Content-Type": "application/json"}
        headers.update(overrides)
        return {key: value for key, value in headers.items() if value is not None}

    def act(self, action, body=b"{}", headers=None):
        """headers=None 用合法的页面写头；显式传 headers 时按原样发（否则删掉的令牌又被加上）。"""
        return self.call("POST", action, body, self.write_headers() if headers is None else headers)

    def status(self):
        code, payload = self.call("GET", "/api/sfx/status")
        self.assertEqual(code, 200, "GET /api/sfx/status 应 200，实际 %r %r" % (code, payload))
        flat = payload.get("status") if isinstance(payload.get("status"), dict) else payload
        self.assertShape(flat)
        return flat

    def wait_until(self, predicate, timeout=8.0, interval=0.05):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(interval)
        return False

    def wait_status(self, predicate, timeout=3.0, interval=0.05):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            last = self.status()
            if predicate(last):
                return last
            time.sleep(interval)
        self.fail("等待状态条件超时（%.1fs），最后状态：%r" % (timeout, last))

    def bring_up(self, **overrides):
        module, _app = self.make_module(**overrides)
        module.start()
        return module

    # ---- 断言 ----
    def assertShape(self, flat):
        for key in STATUS_KEYS:
            self.assertIn(key, flat, "状态缺少契约字段 %s：%r" % (key, sorted(flat)))
        self.assertIn(flat["state"], STATES, "未知 state：%r" % (flat["state"],))
        self.assertIn(flat["ownership"], OWNERSHIPS)
        self.assertIn(flat["identity"], IDENTITIES)
        self.assertIn(flat["mode"], ("follow", "manual"))
        self.assertIn(flat["circuit"], ("closed", "open"))
        self.assertIsInstance(flat["controllable"], bool)
        self.assertIsInstance(flat["manual_stop"], bool)
        self.assertIsInstance(flat["desired"], bool)
        self.assertIsInstance(flat["detail"], str)
        self.assertIsInstance(flat["restarts"], int)
        self.assertNotIsInstance(flat["restarts"], bool)
        for key in ("updated_at", "since"):
            self.assertIsInstance(flat[key], (int, float))
        if "ok" in flat:
            self.assertIsInstance(flat["ok"], bool)
        if flat["db_rows"] is not None:
            self.assertIsInstance(flat["db_rows"], int)
            self.assertNotIsInstance(flat["db_rows"], bool, "db_rows 不得是布尔")
        if flat["pid"] is not None:
            self.assertIsInstance(flat["pid"], int)
        if flat["ownership"] != "self":
            self.assertIsNone(flat["pid"], "只有本实例自己拉起的存活子进程才可暴露 pid：%r" % (flat,))
        self.assertNotLeaky(flat)

    def assertNotLeaky(self, payload):
        joined = " | ".join(walk_strings(payload))
        home = os.path.expanduser("~")
        for needle in (str(self.tmp), os.path.realpath(str(self.tmp)), "/Users/", str(self.root),
                       str(self.script), str(self.python), "Traceback", 'File "', FAKE_SECRET,
                       FAKE_PROXY, "XIAOBA_TEST_SECRET", home):
            if not needle:
                continue
            self.assertNotIn(needle, joined, "响应泄漏了 %r：%r" % (needle, joined))

    def assertHealthMatches(self, module, state):
        health = module.health()
        self.assertIsInstance(health, dict)
        self.assertEqual(health.get("status"), HEALTH_MAP[state],
                         "%s 的 health() 应映射成 %s：%r" % (state, HEALTH_MAP[state], health))
        return health

    # ---- 夹具侧观测 ----
    def _lines(self, name):
        path = self.script_dir / name
        if not path.is_file():
            return []
        return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def spawn_count(self):
        return len([line for line in self._lines("spawn.log") if line == "start"])

    def fixture_received_term(self):
        return "stop" in self._lines("spawn.log")

    def requested_paths(self):
        paths = []
        for line in self._lines("requests.log"):
            try:
                paths.append(json.loads(line)["path"])
            except (ValueError, KeyError):
                continue
        return paths

    def child_info(self):
        path = self.script_dir / "argv.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    def child_env(self):
        path = self.script_dir / "env.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    def port_is_free(self, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with socket.socket() as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    sock.bind(("127.0.0.1", self.port))
                    return True
                except OSError:
                    time.sleep(0.1)
        return False

    def wait_child_gone(self, timeout=6.0):
        return self.wait_until(lambda: self.port_is_free(0.2), timeout)


# ---------------------------------------------------------------- 1. 身份、路由与门禁


class RouteAndGuardTest(SfxCase):
    mode = "manual"

    def test_module_identity_and_constants(self):
        self.assertEqual(SfxModule.id, "sfx")
        self.assertEqual(SfxModule.title, "音效匹配")
        self.assertEqual(SfxModule.kind, "service")
        self.assertEqual(self.constant("SERVICE_ID"), "sfx-match-v3")
        self.assertEqual(self.constant("DEFAULT_PORT"), 9878, "生产默认端口按契约只能是 9878")
        self.assertEqual(self.constant("HOST"), "127.0.0.1", "HOST 固定回环，永不来自请求")

    def test_declares_four_routes_with_contract_guards(self):
        module, app = self.make_module()
        routes = {(route.method, route.path): route.guard for route in module.routes()}
        self.assertEqual(routes, {("GET", "/monitor-sfx.js"): "page",
                                  ("GET", "/api/sfx/status"): "read",
                                  ("POST", "/api/sfx/start"): "write",
                                  ("POST", "/api/sfx/stop"): "write"})
        self.assertEqual(sorted(app.routes), sorted(routes), "注册进 App 的路由必须与声明一致")

    def test_status_is_get_only(self):
        self.make_module()
        code, payload = self.act("/api/sfx/status")
        self.assertEqual(code, 404, "status 不该接受 POST：%r" % (payload,))

    def test_status_rejects_foreign_host(self):
        self.make_module()
        code, payload = self.call("GET", "/api/sfx/status", headers={"Host": "evil.example:65001"})
        self.assertEqual(code, 403, payload)
        self.assertFalse(payload.get("ok"))

    def test_status_rejects_cross_site(self):
        self.make_module()
        for value in ("cross-site", "same-site"):
            code, payload = self.call("GET", "/api/sfx/status", headers={"Sec-Fetch-Site": value})
            self.assertEqual(code, 403, "Sec-Fetch-Site=%s 应被拒：%r" % (value, payload))

    def test_status_allows_plain_local_navigation(self):
        self.make_module()
        code, _payload = self.call("GET", "/api/sfx/status", headers={"Sec-Fetch-Site": "none"})
        self.assertEqual(code, 200)

    def test_write_requires_same_origin(self):
        self.make_module()
        for origin in (None, "http://evil.example", "null", "http://127.0.0.1:%d" % self.port):
            code, payload = self.act("/api/sfx/start", headers=self.write_headers(Origin=origin))
            self.assertEqual(code, 403, "Origin=%r 应被拒：%r" % (origin, payload))
        self.assertEqual(self.spawn_count(), 0, "被门禁挡下的请求不得有副作用")

    def test_write_requires_page_token(self):
        self.make_module()
        for token in (None, "", "wrong-token", self.ctx.page_token + "x"):
            code, payload = self.act("/api/sfx/start",
                                     headers=self.write_headers(**{"X-Xiaoba-Token": token}))
            self.assertEqual(code, 403, "token=%r 应被拒：%r" % (token, payload))
        self.assertEqual(self.spawn_count(), 0)

    def test_write_requires_json_content_type(self):
        self.make_module()
        for ctype in ("text/plain", "application/x-www-form-urlencoded", "", None):
            code, payload = self.act("/api/sfx/start",
                                     headers=self.write_headers(**{"Content-Type": ctype}))
            self.assertEqual(code, 403, "Content-Type=%r 应被拒：%r" % (ctype, payload))
        self.assertEqual(self.spawn_count(), 0)

    def test_json_content_type_with_charset_is_accepted(self):
        module = self.bring_up()
        code, payload = self.act("/api/sfx/start",
                                 headers=self.write_headers(
                                     **{"Content-Type": "application/json; charset=utf-8"}))
        self.assertEqual(code, 200, payload)
        self.assertTrue(self.wait_until(lambda: self.spawn_count() >= 1))

    def test_rejects_malformed_or_non_object_body(self):
        self.bring_up()
        for body in (b"not json", b"", b"[]", b"42", b"null", b'{"a": 1,}',
                     b"false", b"true", b"0", b'""', b'"{}"', b"[{}]",
                     b'{"port": 9878}'):
            code, _payload = self.act("/api/sfx/start", body)
            self.assertEqual(code, 400, "body=%r 应 400" % (body,))
            code, _payload = self.act("/api/sfx/stop", body)
            self.assertEqual(code, 400, "stop body=%r 应 400" % (body,))
        self.assertEqual(self.spawn_count(), 0, "非法请求体不得拉起进程")

    def test_rejects_unknown_parameters(self):
        self.bring_up()
        for action in ("/api/sfx/start", "/api/sfx/stop"):
            for body in (b'{"port": 65123}', b'{"path": "/tmp/x.py"}', b'{"force": true}',
                         b'{"python": "/bin/sh"}', b'{"url": "http://127.0.0.1:65124/readyz"}',
                         b'{"mode": "manual"}', b'{"reset": 1}'):
                code, payload = self.act(action, body)
                self.assertEqual(code, 400, "%s %r 应 400：%r" % (action, body, payload))
        self.assertEqual(self.spawn_count(), 0, "未知参数请求不得产生任何 spawn 副作用")

    def test_rejects_query_string_on_actions(self):
        self.bring_up()
        for action in ("/api/sfx/start", "/api/sfx/stop"):
            for path in (action + "?port=65123", action + "?mode=manual", action + "?x=1"):
                code, payload = self.act(path)
                self.assertEqual(code, 400, "%s 带查询串应 400：%r" % (path, payload))
        self.assertEqual(self.spawn_count(), 0)

    def test_accepts_empty_object_body(self):
        self.bring_up()
        code, payload = self.act("/api/sfx/start", b"{}")
        self.assertEqual(code, 200, payload)
        self.assertTrue(payload.get("ok"), payload)
        self.assertIsInstance(payload.get("status"), dict)
        self.assertShape(payload["status"])

    def test_actions_reject_oversized_body(self):
        self.bring_up()
        code, _payload = self.act("/api/sfx/start", b"{" + b'"a": 1,' * 40000 + b'"b": 2}')
        self.assertIn(code, (400, 403, 413), "超大请求体应被拒，实际 %r" % (code,))


# ---------------------------------------------------------------- 2. 健康严格判定


class RunningStateTest(SfxCase):
    scenario = "ok"

    def test_reaches_running_with_strict_identity(self):
        self.bring_up()
        flat = self.wait_status(lambda item: item["state"] == "running")
        self.assertEqual(flat["ownership"], "self")
        self.assertEqual(flat["identity"], "match")
        self.assertEqual(flat["db_rows"], 3)
        self.assertTrue(flat["controllable"])
        self.assertEqual(flat["circuit"], "closed")
        self.assertEqual(flat["mode"], "follow")
        self.assertFalse(flat["manual_stop"])
        self.assertTrue(flat["desired"])
        self.assertIsInstance(flat["pid"], int)
        self.assertGreater(flat["pid"], 0)
        self.assertEqual(flat["restarts"], 0)
        self.assertEqual(self.status()["state"], "running", "状态应稳定，不抖动")

    def test_health_maps_running_to_ok(self):
        module = self.bring_up()
        self.wait_status(lambda item: item["state"] == "running")
        health = self.assertHealthMatches(module, "running")
        self.assertNotIn("warning", health, "running 不该带页面告警：%r" % (health,))

    def test_argv_uses_dash_I_dash_B_and_derived_script_path(self):
        self.bring_up()
        self.assertTrue(self.wait_until(lambda: self.child_info() is not None, 8.0),
                        "假服务没被拉起来，拿不到 argv")
        info = self.child_info()
        self.assertEqual([os.path.realpath(part) for part in info["argv"]],
                         [os.path.realpath(part) for part in
                          (str(self.script), "--host", "127.0.0.1", "--port", str(self.port))],
                         "契约 §1.1：python -I -B <root 推导出的 script> --host 127.0.0.1 --port <port>")
        self.assertTrue(info["isolated"], "子进程必须以 -I（isolated）运行")
        self.assertTrue(info["no_user_site"], "-I 应同时关掉 user site")
        self.assertTrue(info["ignore_environment"], "-I 应同时忽略 PYTHON* 环境变量")
        self.assertTrue(info["dont_write_bytecode"], "子进程必须以 -B 运行")
        self.assertEqual(info["port"], self.port)


class WrongServiceTest(SfxCase):
    """端口在听但 /readyz 身份不符 → conflict，与进程归属解耦（lead 裁决）。

    自己的子进程答错 service 也算 conflict（ownership="self"），看护线程不得记账重启，
    否则就是启动风暴 + 误熔断；但中心 stop() 仍要收掉自己的子进程（生命周期清理不算操控）。
    """

    scenario = "wrong_service"

    def test_wrong_service_is_conflict_without_restart_storm(self):
        module = self.bring_up()
        with mock.patch.object(type(module), "RECHECK_OTHER", 0.2), \
                mock.patch.object(type(module), "RECHECK_UNKNOWN", 0.2):
            flat = self.wait_status(lambda item: item["state"] == "conflict")
            self.assertEqual(flat["identity"], "foreign")
            self.assertEqual(flat["ownership"], "self",
                             "自己的子进程答错 service 也算 conflict，归属仍是 self：%r" % (flat,))
            self.assertTrue(flat["controllable"],
                            "自有句柄优先：自己的子进程答错身份也必须能停（§1.5）")
            self.assertHealthMatches(module, "conflict")
            self.assertEqual(flat["restarts"], 0, "PROBE_FOREIGN 不得记退出账/重启")
            self.assertEqual(flat["circuit"], "closed", "身份不符不得打开熔断")
            spawns = self.spawn_count()
            time.sleep(0.9)                                   # ≥ 2 个复查周期
            self.assertEqual(self.spawn_count(), spawns, "慢复查不得触发重启（启动风暴）")
            again = self.status()
            self.assertEqual(again["restarts"], 0)
            self.assertEqual(again["circuit"], "closed")
            self.assertEqual(again["state"], "conflict")
            # 页面「停止」必须真的收掉自己拉起的那个进程（§1.5：不得 409 留活口）
            code, payload = self.act("/api/sfx/stop")
            self.assertEqual(code, 200, "自有句柄必须能停：%r" % (payload,))
            self.assertTrue(self.wait_child_gone(6.0), "自有句柄必须真的被 terminate 掉")
            self.assertEqual(self.spawn_count(), spawns, "停止之后不得再自动拉起")
        # 生命周期清理不算操控：中心 stop() 仍必须收掉自己的子进程
        module.stop()
        self.assertTrue(self.wait_child_gone(6.0), "中心 stop() 必须收掉自己的子进程")
        self.assertEqual(self.spawn_count(), spawns, "收尾之后不得再自动拉起")
        self.assertEqual(self.status()["state"], "stopped")


class NotReadyTest(SfxCase):
    scenario = "not_ready"

    def test_ready_false_is_starting_not_running(self):
        module = self.bring_up()
        flat = self.wait_status(lambda item: item["state"] in ("starting", "failed"))
        self.assertEqual(flat["state"], "starting", "ready=false 只能是 starting：%r" % (flat,))
        self.assertNotEqual(flat["identity"], "match")
        self.assertNotEqual(flat["state"], "running")
        self.assertHealthMatches(module, "starting")


class EmptyIndexTest(SfxCase):
    scenario = "empty"

    def test_zero_rows_is_empty_not_failure(self):
        module = self.bring_up()
        flat = self.wait_status(lambda item: item["state"] == "empty")
        self.assertEqual(flat["db_rows"], 0)
        self.assertEqual(flat["identity"], "match")
        self.assertEqual(flat["ownership"], "self")
        self.assertTrue(flat["controllable"], "本实例拉起的空索引进程仍可停")
        health = self.assertHealthMatches(module, "empty")
        self.assertNotEqual(health.get("status"), "failed")

    def test_empty_index_does_not_trigger_restart_storm(self):
        self.bring_up()
        self.wait_status(lambda item: item["state"] == "empty")
        time.sleep(1.2)                                     # 远超 restart_delays
        self.assertEqual(self.spawn_count(), 1, "空索引不得反复重启（启动风暴）")
        self.assertEqual(self.status()["restarts"], 0)


class InvalidRowsTest(SfxCase):
    """db_rows 类型/取值不合严格判定的三种情形，各起一个子进程验证。"""

    def check(self, scenario):
        self.write_scenario(scenario)
        self.rebind_port()
        module = self.bring_up()
        flat = self.wait_status(lambda item: item["state"] in ("conflict", "failed"))
        self.assertEqual(flat["state"], "conflict", "%s → conflict：%r" % (scenario, flat))
        self.assertNotEqual(flat["identity"], "match")
        # §1.5 自有句柄优先：答错身份的正是本实例拉起的子进程，页面必须还能把它停掉
        self.assertEqual(flat["ownership"], "self", "%s 应归属本实例：%r" % (scenario, flat))
        self.assertIsInstance(flat["pid"], int)
        self.assertTrue(flat["controllable"],
                        "%s：自有子进程答错身份也必须允许停止（§1.5）" % scenario)
        self.assertEqual(flat["restarts"], 0, "身份不符不得记退出账")
        self.assertEqual(flat["circuit"], "closed", "身份不符不得熔断")
        return module, flat

    def test_bool_rows_rejected(self):
        self.check("rows_bool")

    def test_string_rows_rejected(self):
        self.check("rows_str")

    def test_negative_rows_rejected(self):
        self.check("rows_negative")

    def test_zero_rows_is_the_only_empty_bucket(self):
        """0 才是 empty：与上面三个负例区分开（契约 §1.2）。"""
        self.write_scenario("empty")
        self.rebind_port()
        self.bring_up()
        flat = self.wait_status(lambda item: item["state"] == "empty")
        self.assertEqual(flat["db_rows"], 0)


class RedirectAndSizeTest(SfxCase):
    def test_redirect_is_not_followed(self):
        self.write_scenario("redirect")
        self.rebind_port()
        module = self.bring_up()
        flat = self.wait_status(lambda item: item["state"] in ("conflict", "failed"), timeout=10.0)
        self.assertEqual(flat["state"], "conflict", "302 必须拒绝跟随并判 conflict：%r" % (flat,))
        self.assertEqual(flat["identity"], "foreign")
        self.assertEqual(flat["ownership"], "self")
        self.assertTrue(flat["controllable"], "自有子进程答错身份仍可停（§1.5）")
        self.assertHealthMatches(module, "conflict")
        self.assertNotEqual(flat["identity"], "match")

    def test_oversized_response_is_rejected(self):
        self.write_scenario("oversize")
        self.rebind_port()
        module = self.bring_up(max_health_bytes=512)
        flat = self.wait_status(lambda item: item["state"] in ("conflict", "failed"), timeout=10.0)
        self.assertEqual(flat["state"], "conflict", "超过 max_health_bytes 的响应不可信：%r" % (flat,))
        self.assertNotEqual(flat["identity"], "match")
        self.assertEqual(flat["ownership"], "self")
        self.assertTrue(flat["controllable"], "自有子进程答错身份仍可停（§1.5）")
        self.assertHealthMatches(module, "conflict")

    def test_non_200_is_not_running(self):
        self.write_scenario("error500")
        self.rebind_port()
        self.bring_up()
        flat = self.wait_status(lambda item: item["state"] in ("conflict", "failed"))
        self.assertEqual(flat["state"], "conflict", "非 200 → conflict：%r" % (flat,))


# ---------------------------------------------------------------- 3. 生命周期：follow / manual / 幂等


class ModeTest(SfxCase):
    def test_manual_mode_does_not_autostart(self):
        module, _app = self.make_module(mode="manual")
        module.start()
        self.assertEqual(self.spawn_count(), 0, "manual 模式中心启动时不得拉起服务")
        flat = self.status()
        self.assertEqual(flat["mode"], "manual")
        self.assertEqual(flat["state"], "stopped")
        self.assertFalse(flat["desired"])
        self.assertFalse(flat["manual_stop"])
        self.assertEqual(flat["ownership"], "none")
        self.assertEqual(flat["identity"], "none")
        self.assertTrue(flat["controllable"])
        self.assertIsNone(flat["pid"])

    def test_follow_mode_autostarts_once(self):
        module, _app = self.make_module(mode="follow")
        module.start()
        self.assertTrue(self.wait_until(lambda: self.spawn_count() >= 1))
        self.wait_status(lambda item: item["state"] == "running")
        self.assertEqual(self.spawn_count(), 1, "中心启动只拉起一次")

    def test_default_mode_is_follow(self):
        self.write_scenario("ok")
        ctx = monitor_web.Context({"root": str(self.root), "sfx": {"port": self.port}},
                                  monitor_logs.setup(None), self.ctx_port)
        module = SfxModule(ctx)
        app = monitor_web.App(ctx)
        app.register(module)
        self.modules.append(module)
        self.app, self.ctx = app, ctx
        self.assertEqual(self.spawn_count(), 0, "只构造不 start 不得 spawn")
        self.assertEqual(self.status()["mode"], "follow", "默认值按契约暂取 follow")

    def test_health_never_spawns(self):
        module, _app = self.make_module(mode="follow")
        for _round in range(3):
            self.assertHealthMatches(module, "stopped")
        self.assertEqual(self.spawn_count(), 0, "health() 绝不 spawn（--selftest 会调它）")

    def test_invalid_injections_fall_back_without_crashing(self):
        """非法注入（mode 非白名单、bool 冒充 int、字符串冒充数值）回落默认，不报错、不乱 spawn。"""
        self.write_scenario("ok")
        module, _app = self.make_module(mode="sideways", ready_timeout=True, cache_ttl="abc",
                                        probe_timeout=None)
        module.start()
        flat = self.status()
        self.assertIn(flat["mode"], ("follow", "manual"), "非法 mode 必须回落白名单值：%r" % (flat,))
        self.assertIn(flat["state"], STATES)
        self.assertTrue(self.wait_until(lambda: self.spawn_count() >= 1),
                        "mode 回落默认 follow 后中心启动应拉起一次")
        self.assertEqual(self.spawn_count(), 1, "回落过程不得重复 spawn")

    def test_manual_start_works_in_manual_mode(self):
        module, _app = self.make_module(mode="manual")
        module.start()
        code, payload = self.act("/api/sfx/start")
        self.assertEqual(code, 200, payload)
        self.assertTrue(self.wait_until(lambda: self.spawn_count() >= 1, 10.0),
                        "manual 模式下页面按钮应拉起服务")
        self.wait_status(lambda item: item["state"] == "running", timeout=10.0)
        self.assertEqual(self.spawn_count(), 1, "只应拉起一个子进程")

    def test_follow_start_hook_returns_at_once_and_watchdog_takes_over(self):
        """契约 §1.4：App.start() 同步逐个调，start() 必须 O(1) 返回，spawn 交给看护线程。"""
        module, _app = self.make_module(mode="follow")
        started = time.monotonic()
        module.start()
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 0.2, "start() 必须立即返回（实测 %.3fs）" % elapsed)
        self.assertTrue(self.wait_until(lambda: self.spawn_count() == 1),
                        "看护线程应在 start() 返回后接过预检与 spawn")
        self.wait_status(lambda item: item["state"] == "running")

    def test_slow_portprobe_never_blocks_start_or_requests(self):
        """portprobe 默认 5 秒：start() 同步等它会拖慢整个中心（契约 §1.4，v1.6.30 的实测教训）。

        桩按调用方声明的 timeout 配合（真 lsof 就是这个行为）：没传短超时就会睡到上限。
        """
        def slow_probe(port, *args, **kwargs):
            declared = kwargs.get("timeout", args[0] if args else 5.0)
            try:
                wait = min(2.0, float(declared))
            except (TypeError, ValueError):
                wait = 2.0
            time.sleep(wait)
            return portprobe.CLEAR, [], ""

        self.use_probe(func=slow_probe)
        module, _app = self.make_module(mode="follow", probe_timeout=0.4, cache_ttl=0.0)
        started = time.monotonic()
        module.start()
        self.assertLess(time.monotonic() - started, 0.2,
                        "start() 必须 O(1) 返回，portprobe 交给看护线程")
        started = time.monotonic()
        code, _payload = self.call("GET", "/api/sfx/status")
        self.assertEqual(code, 200)
        self.assertLess(time.monotonic() - started, 1.2,
                        "GET 阻塞了 %.2fs：同步探测没传短超时（契约：不超过一次探测超时）"
                        % (time.monotonic() - started))
        started = time.monotonic()
        code, _payload = self.act("/api/sfx/start")
        self.assertIn(code, (200, 409))
        self.assertLess(time.monotonic() - started, 1.2,
                        "POST 阻塞了 %.2fs：动作路径同步等了没有短超时的探测" % (time.monotonic() - started))

    def test_probe_calls_use_explicit_short_timeout(self):
        """每一次 portprobe 调用都要显式带上 ≤1.0s 的超时（注入的 probe_timeout）。"""
        module, _app = self.make_module(mode="follow", probe_timeout=0.4)
        self.probe.mark_start = True
        try:
            module.start()
        finally:
            self.probe.mark_start = False
        self.assertTrue(self.wait_until(lambda: len(self.probe.calls) >= 1, 10.0), "看护线程没做端口预检")
        self.status()
        self.act("/api/sfx/start")
        values = self.probe.timeouts()
        self.assertEqual(len(values), len(self.probe.calls),
                         "有 %d 次 portprobe 调用没显式传 timeout（默认 5s 会拖住中心）"
                         % (len(self.probe.calls) - len(values)))
        for value in values:
            self.assertLessEqual(float(value), 1.0,
                                 "portprobe 超时 %r 超过契约短超时上限（probe_timeout 默认 0.8s）" % (value,))


class IdempotencyTest(SfxCase):
    mode = "manual"

    def test_repeated_start_spawns_once(self):
        self.bring_up()
        for _round in range(3):
            code, payload = self.act("/api/sfx/start")
            self.assertEqual(code, 200, payload)
            self.assertTrue(payload.get("ok"), payload)
        self.assertTrue(self.wait_until(lambda: self.spawn_count() >= 1))
        self.wait_status(lambda item: item["state"] == "running")
        self.assertEqual(self.spawn_count(), 1, "重复 start 只允许一个子进程")

    def test_repeated_stop_is_harmless(self):
        self.bring_up()
        self.act("/api/sfx/start")
        self.wait_status(lambda item: item["state"] == "running")
        for _round in range(3):
            code, payload = self.act("/api/sfx/stop")
            self.assertEqual(code, 200, payload)
            self.assertTrue(payload.get("ok"), payload)
        self.assertEqual(self.status()["state"], "stopped")
        self.assertEqual(self.spawn_count(), 1, "stop 不该引发再次 spawn")
        self.assertTrue(self.wait_child_gone(), "停止后端口应释放（子进程已退出）")

    def test_stop_when_stopped_has_no_side_effect(self):
        self.bring_up()
        code, payload = self.act("/api/sfx/stop")
        self.assertEqual(code, 200, payload)
        self.assertEqual(self.spawn_count(), 0)
        self.assertEqual(self.status()["state"], "stopped")
        self.assertFalse(self.fixture_received_term(), "没有子进程时不该发出终止")

    def test_manual_stop_is_not_auto_restarted_in_this_center_lifetime(self):
        self.bring_up()
        self.act("/api/sfx/start")
        self.wait_status(lambda item: item["state"] == "running")
        code, payload = self.act("/api/sfx/stop")
        self.assertEqual(code, 200, payload)
        flat = self.status()
        self.assertTrue(flat["manual_stop"], "用户按停止后要记住 manual_stop")
        self.assertFalse(flat["desired"])
        time.sleep(1.5)                                     # 远超退避与熔断窗口
        self.assertEqual(self.spawn_count(), 1, "本次中心生命周期内不得自动重启")
        self.assertEqual(self.status()["state"], "stopped")

    def test_start_after_manual_stop_clears_the_flag(self):
        self.bring_up()
        self.act("/api/sfx/start")
        self.wait_status(lambda item: item["state"] == "running")
        self.act("/api/sfx/stop")
        code, payload = self.act("/api/sfx/start")
        self.assertEqual(code, 200, payload)
        self.assertTrue(self.wait_until(lambda: self.spawn_count() == 2))
        flat = self.wait_status(lambda item: item["state"] == "running")
        self.assertFalse(flat["manual_stop"])
        self.assertTrue(flat["desired"])


class StopLatchTest(SfxCase):
    scenario = "stubborn"

    def test_stop_latch_survives_sigkill_escalation(self):
        """页面停止写本生命周期 stop-latch：子进程随后退出（kill 升级）也不得自动重启。"""
        module, _app = self.make_module(mode="follow", terminate_timeout=0.4,
                                        restart_delays=(0.05, 0.05, 0.05))
        module.start()
        self.wait_status(lambda item: item["state"] == "running")
        self.assertEqual(self.spawn_count(), 1)
        code, payload = self.act("/api/sfx/stop")
        self.assertEqual(code, 200, payload)
        self.assertTrue(self.wait_child_gone(8.0),
                        "SIGTERM 被忽略时必须升级到 SIGKILL（只针对本实例自己的 Popen）")
        flat = self.status()
        self.assertTrue(flat["manual_stop"], "页面停止应写本生命周期 stop-latch")
        self.assertFalse(flat["desired"])
        self.assertEqual(flat["state"], "stopped")
        time.sleep(1.2)                                        # 超过一个退避周期
        self.assertEqual(self.spawn_count(), 1, "子进程在 stop 之后退出，绝不能触发自动重启")
        self.assertEqual(self.status()["manual_stop"], True)


class StopRaceTest(SfxCase):
    """api_stop 的动作锁超时竞态（lead 指定回归，契约 §1.4）。"""

    scenario = "late_exit"

    def test_stop_wins_while_restart_is_blocked(self):
        module, _app = self.make_module(mode="follow", terminate_timeout=1.0,
                                        restart_delays=(0.05, 0.05, 0.05))
        self.assertTrue(hasattr(type(module), "_spawn_locked"),
                        "契约 §1.4 要求实现提供 _spawn_locked 作为 spawn 关键段")
        module.start()
        self.wait_status(lambda item: item["state"] == "running", timeout=8.0)
        self.assertEqual(self.spawn_count(), 1)
        # 外部同名服务：全程不得被接管/关闭/发信号
        listener = ExternalListener({"service": "sfx-match-v3", "ready": True, "db_rows": 4})
        self.addCleanup(listener.close)
        entered, gate = threading.Event(), threading.Event()
        original = type(module)._spawn_locked

        def blocked(self_):
            entered.set()
            gate.wait(15)
            return original(self_)

        with mock.patch.object(type(module), "_spawn_locked", blocked):
            (self.script_dir / "crash.flag").write_text("1", encoding="utf-8")   # 让子进程自己崩掉
            self.assertTrue(entered.wait(10), "子进程崩溃后看护线程没进入 spawn 关键段")
            started = time.monotonic()
            code, payload = self.act("/api/sfx/stop")          # 等动作锁超时
            elapsed = time.monotonic() - started
            self.assertIn(code, (200, 409), "stop 应返回可判定结果：%r" % (payload,))
            self.assertLess(elapsed, 8.0, "stop 必须等锁超时后返回，不能把中心挂住（实测 %.2fs）" % elapsed)
            gate.set()                                          # 释放被卡住的 spawn
        flat = self.wait_status(lambda item: item["state"] == "stopped", timeout=10.0)
        self.assertTrue(flat["manual_stop"], "stop 之后必须写本生命周期 stop-latch")
        self.assertFalse(flat["desired"])
        self.assertTrue(self.wait_child_gone(8.0), "本实例 Popen 必须已被终止")
        spawns = self.spawn_count()
        time.sleep(1.3)                                         # 超过一个退避周期
        self.assertEqual(self.spawn_count(), spawns, "释放阻塞后不得再自动拉起")
        self.assertEqual(self.status()["state"], "stopped")
        self.assertLessEqual(spawns, 3, "竞态期间 spawn 必须有限：%d" % spawns)
        self.assertTrue(listener.still_listening(), "外部监听进程不得收到任何信号")
        self.assertTrue(listener.answers_readyz(), "外部服务必须仍在正常应答")


class CenterStopTest(SfxCase):
    scenario = "ok"

    def test_center_stop_only_kills_own_child(self):
        module = self.bring_up()
        self.wait_status(lambda item: item["state"] == "running")
        self.assertEqual(self.spawn_count(), 1)
        module.stop()
        self.assertTrue(self.wait_child_gone(), "中心 stop() 必须收掉自己拉起的子进程")
        self.assertTrue(self.fixture_received_term() or self.port_is_free(),
                        "子进程应收到本实例发出的终止")
        self.assertEqual(self.status()["state"], "stopped")
        self.assertEqual(self.spawn_count(), 1, "stop 之后不得再自动拉起")

    def test_module_level_stop_is_idempotent(self):
        module = self.bring_up()
        self.wait_status(lambda item: item["state"] == "running")
        module.stop()
        module.stop()
        self.assertEqual(self.spawn_count(), 1)


# ---------------------------------------------------------------- 4. 异常：spawn 失败 / 超时 / 崩溃 / 熔断 / 恢复


class SpawnFailureTest(SfxCase):
    """spawn 抛 OSError → failed 并熔断（契约 §1.2 最后一条）。

    路径缺失是 unconfigured（见 UnconfiguredTest），两者必须区分开：
    这里解释器文件存在、有执行位，但 shebang 指向不存在的程序，于是 Popen 直接 OSError。
    """

    mode = "manual"

    def make_broken(self):
        broken = self.tmp / "broken-python"
        broken.write_text("#!/nonexistent/interpreter-for-sfx-test\nexit 1\n", encoding="utf-8")
        broken.chmod(0o755)
        self.broken_python = broken
        return self.make_module(python=str(broken), max_fast_failures=1, restart_delays=(0.05,))

    def test_popen_oserror_reaches_failed(self):
        module, _app = self.make_broken()
        self.popen_calls = self.spy_popen()
        module.start()
        code, payload = self.act("/api/sfx/start")
        self.assertIn(code, (200, 409), payload)
        flat = self.wait_status(lambda item: item["state"] == "failed")
        self.assertEqual(flat["circuit"], "open")
        self.assertTrue(flat["controllable"], "failed 要允许人工再 start（前端按钮启用）")
        self.assertTrue(flat["detail"], "failed 必须有中文说明")
        self.assertHealthMatches(module, "failed")
        self.assertTrue(self.popen_calls, "应真的尝试过 Popen（不是当成环境缺失）")
        for argv in self.popen_calls:
            self.assertEqual(os.path.realpath(argv[0]), os.path.realpath(str(self.broken_python)),
                             "spawn 必须用注入的解释器，绝不回落其它解释器：%r" % (argv,))

    def test_failed_state_keeps_port_free_and_pid_null(self):
        module, _app = self.make_broken()
        self.spy_popen()
        module.start()
        self.act("/api/sfx/start")
        self.wait_status(lambda item: item["state"] == "failed")
        self.assertTrue(self.port_is_free(), "spawn 失败不该占住端口")
        self.assertIsNone(self.status()["pid"])

    def test_spawn_failures_are_bounded(self):
        module, _app = self.make_broken()
        calls = self.spy_popen()
        module.start()
        self.act("/api/sfx/start")
        self.wait_status(lambda item: item["state"] == "failed")
        time.sleep(0.8)
        self.assertLessEqual(len(calls), 3, "spawn 失败也必须有限尝试，不得风暴")
        self.assertGreaterEqual(len(calls), 1)


class ReadyTimeoutTest(SfxCase):
    def setUp(self):
        super(ReadyTimeoutTest, self).setUp()
        self.write_scenario("hang")

    def test_hanging_service_times_out_then_opens_breaker(self):
        self.rebind_port()
        module = self.bring_up(ready_timeout=0.6, probe_timeout=0.2,
                               max_fast_failures=1, restart_delays=(0.05,))
        # starting 只是过渡态：必须等它落到终态再判，否则谓词会被第一帧 starting 命中
        flat = self.wait_status(lambda item: item["state"] == "failed", timeout=10.0)
        self.assertEqual(flat["circuit"], "open", "就绪超时应计入快速失败并打开熔断（契约 §1.2）")
        # 熔断在第一次退出就开路：这一次退出只记账、没有发出补拉，所以 restarts 必须还是 0
        self.assertEqual(flat["exits"], 1, "就绪超时应恰好记一次异常退出：%r" % (flat,))
        self.assertEqual(flat["restarts"], 0, "熔断已开路时不得再补拉：%r" % (flat,))
        self.assertTrue(self.wait_child_gone(), "超时未就绪的子进程要被本实例收掉")

    def test_get_never_blocks_longer_than_one_probe(self):
        self.rebind_port()
        module = self.bring_up(ready_timeout=3.0, probe_timeout=0.3, cache_ttl=0.0,
                               max_fast_failures=3)
        slowest = 0.0
        for _round in range(4):
            started = time.monotonic()
            code, _payload = self.call("GET", "/api/sfx/status")
            slowest = max(slowest, time.monotonic() - started)
            self.assertEqual(code, 200)
        self.assertLess(slowest, 2.5, "GET 不得阻塞超过一次探测超时的量级（实测 %.2fs）" % slowest)


class LateReadyTest(SfxCase):
    scenario = "late_ready"

    def test_late_ready_recovers_to_running_without_extra_spawn(self):
        module = self.bring_up(ready_timeout=3.0, probe_timeout=0.3)
        early = self.status()
        self.assertIn(early["state"], ("starting", "running"), "迟就绪初期只能这两态：%r" % (early,))
        flat = self.wait_status(lambda item: item["state"] == "running", timeout=6.0)
        self.assertEqual(flat["db_rows"], 3)
        self.assertEqual(self.spawn_count(), 1, "迟就绪不该被当成故障重启")
        self.assertEqual(flat["restarts"], 0)


class CrashRestartTest(SfxCase):
    """崩溃 → 退避重启 → 熔断 → 人工复位。按新裁决，看护重启只属于 follow 模式。

    manual 模式下子进程掉线只报 stopped、不记熔断，那是 ManualModeRestartTest 的领地。
    """

    def test_crash_backoff_breaker_then_manual_reset_recovers(self):
        self.write_scenario("recover")
        module, _app = self.make_module(mode="follow", max_fast_failures=2,
                                        restart_delays=(0.05, 0.05, 0.05),
                                        fast_failure_seconds=60.0)
        module.start()                                  # follow：中心启动即拉起
        self.wait_status(lambda item: item["state"] in ("starting", "running", "failed"), timeout=10.0)
        flat = self.wait_status(lambda item: item["state"] == "failed", timeout=15.0)
        self.assertEqual(flat["circuit"], "open")
        self.assertGreaterEqual(flat["restarts"], 1, "快速失败期间应有退避重启计数")
        spawns = self.spawn_count()
        self.assertGreaterEqual(spawns, 2, "应有过退避重启")
        self.assertLessEqual(spawns, 4, "熔断前 spawn 次数必须有限")
        time.sleep(0.8)
        self.assertEqual(self.spawn_count(), spawns, "熔断后不得再自动重启（避免启动风暴）")
        self.assertHealthMatches(module, "failed")
        # 人工复位：修好根因（假服务改为可起）后显式 start
        (self.script_dir / "healthy.flag").write_text("ok", encoding="utf-8")
        code, payload = self.act("/api/sfx/start")
        self.assertEqual(code, 200, payload)
        recovered = self.wait_status(lambda item: item["state"] == "running", timeout=12.0)
        self.assertEqual(recovered["circuit"], "closed", "人工 start 视为复位熔断")
        self.assertLessEqual(self.spawn_count(), spawns + 2)


# ---------------------------------------------------------------- 5. 归属：外部实例 / 陌生服务 / 探测不可用


class ExternalInstanceTest(SfxCase):
    """外部已启动的同名服务：只读展示，绝不接管、绝不结束。"""

    def attach(self, payload, code=200, pids=(424242,)):
        listener = ExternalListener(payload)
        self.addCleanup(listener.close)
        self.assertNotIn(listener.port, FORBIDDEN_PORTS)
        self.use_probe(portprobe.LISTENING, pids, "注入：端口上有监听")
        self.port = listener.port
        module = self.bring_up()
        return module, listener


class ExternalValidServiceTest(ExternalInstanceTest):
    def test_external_same_service_is_read_only(self):
        module, _listener = self.attach({"service": "sfx-match-v3", "ready": True, "db_rows": 7})
        flat = self.wait_status(lambda item: item["state"] == "external")
        self.assertEqual(flat["ownership"], "external")
        self.assertEqual(flat["identity"], "match")
        self.assertFalse(flat["controllable"], "外部实例禁操控")
        self.assertIsNone(flat["pid"])
        self.assertIn(flat["db_rows"], (7, None), "外部条数可展示，但不是契约硬要求")
        self.assertEqual(flat["mode"], "follow")
        self.assertHealthMatches(module, "external")
        self.assertEqual(self.spawn_count(), 0, "外部已启不得再 spawn")

    def test_start_and_stop_rejected_without_touching_it(self):
        module, listener = self.attach({"service": "sfx-match-v3", "ready": True, "db_rows": 7})
        self.wait_status(lambda item: item["state"] == "external")
        for action in ("/api/sfx/start", "/api/sfx/stop"):
            code, payload = self.act(action)
            self.assertEqual(code, 409, "%s 应 409：%r" % (action, payload))
            self.assertFalse(payload.get("ok"), payload)
            self.assertIsInstance(payload.get("error"), str)
            self.assertTrue((payload.get("error") or "").strip(), "409 要给中文说明")
            self.assertIsInstance(payload.get("status"), dict, "409 也要带回状态")
            self.assertIn(payload["status"].get("state"), STATES)
            self.assertNotLeaky(payload)
        self.assertEqual(self.spawn_count(), 0)
        self.assertTrue(listener.still_listening(), "外部服务必须仍在监听")
        self.assertTrue(listener.answers_readyz(), "外部服务必须仍能应答 /readyz（未被接管或关闭）")
        module.stop()
        self.assertTrue(listener.still_listening(), "中心 stop() 绝不结束外部同名服务")
        self.assertTrue(listener.answers_readyz())

    def test_no_signal_and_no_spawn_towards_foreign_listener(self):
        module, listener = self.attach({"service": "sfx-match-v3", "ready": True, "db_rows": 1})
        self.wait_status(lambda item: item["state"] == "external")
        self.act("/api/sfx/stop")
        module.stop()
        self.assertEqual(self.spawn_count(), 0, "本实例没有任何子进程，stop 不该 spawn 再杀")
        self.assertTrue(listener.still_listening(), "外部监听者（pid 注入为 424242）不得被发信号")


class ConflictOwnershipTest(ExternalInstanceTest):
    def test_foreign_service_holding_port_is_conflict(self):
        module, listener = self.attach({"service": "totally-other", "ready": True, "db_rows": 9})
        flat = self.wait_status(lambda item: item["state"] == "conflict")
        self.assertEqual(flat["identity"], "foreign")
        self.assertEqual(flat["ownership"], "external")
        self.assertFalse(flat["controllable"])
        code, payload = self.act("/api/sfx/start")
        self.assertEqual(code, 409, payload)
        self.assertEqual(self.spawn_count(), 0)
        self.assertTrue(listener.still_listening())
        self.assertHealthMatches(module, "conflict")

    def test_unresponsive_listener_is_conflict(self):
        listener = ExternalListener({"service": "sfx-match-v3", "ready": True, "db_rows": 1}, code=503)
        self.addCleanup(listener.close)
        self.use_probe(portprobe.LISTENING, (424242,), "")
        self.port = listener.port
        module = self.bring_up()
        flat = self.wait_status(lambda item: item["state"] in ("conflict", "failed"))
        self.assertEqual(flat["state"], "conflict", "非 200 的监听者应 conflict：%r" % (flat,))
        self.assertFalse(flat["controllable"])
        self.assertEqual(self.spawn_count(), 0)

    def test_clear_port_is_stopped_not_conflict(self):
        """对照：端口确认空闲时是 stopped（可控），与 conflict 区分开。"""
        self.use_probe(portprobe.CLEAR)
        module, _app = self.make_module(mode="manual")
        module.start()
        flat = self.status()
        self.assertEqual(flat["state"], "stopped")
        self.assertEqual(flat["identity"], "none")
        self.assertTrue(flat["controllable"])


class ProbeUnavailableTest(SfxCase):
    def test_unavailable_probe_yields_unknown_and_warning(self):
        self.use_probe(portprobe.UNAVAILABLE, (), "lsof 无法执行（注入），监听检测不可用")
        module, _app = self.make_module()
        module.start()
        flat = self.status()
        self.assertEqual(flat["state"], "unknown", "探测不可用必须报 unknown，不能当成没人监听：%r" % (flat,))
        self.assertEqual(flat["ownership"], "unknown")
        self.assertIn(flat["identity"], ("none", "unreachable"))
        self.assertFalse(flat["controllable"], "unknown 禁操控")
        self.assertEqual(self.spawn_count(), 0, "探测不可用时不得 spawn")
        health = self.assertHealthMatches(module, "unknown")
        self.assertIsInstance(health.get("warning"), str)
        self.assertTrue((health.get("warning") or "").strip(), "unknown 要给页面正文告警")
        for action in ("/api/sfx/start", "/api/sfx/stop"):
            code, payload = self.act(action)
            self.assertEqual(code, 409, "%s 在 unknown 下应 409：%r" % (action, payload))
        self.assertEqual(self.spawn_count(), 0)

    def test_unknown_detail_does_not_leak_probe_internals(self):
        self.use_probe(portprobe.UNAVAILABLE, (), "/usr/sbin/lsof ENOEXEC timeout")
        module, _app = self.make_module()
        module.start()
        flat = self.status()
        joined = " ".join(walk_strings(flat)) + " " + " ".join(walk_strings(module.health()))
        for needle in ("lsof", "ENOEXEC", "/usr/sbin", str(self.tmp)):
            self.assertNotIn(needle, joined, "状态不得回显探测内部细节 %r" % needle)


# ---------------------------------------------------------------- 6. 并发


class ConcurrencyTest(SfxCase):
    mode = "manual"

    def hammer(self, action, threads=8, body=b"{}"):
        barrier = threading.Barrier(threads)
        results, errors = [], []
        lock = threading.Lock()

        def worker():
            try:
                barrier.wait(5)
                code, payload = self.act(action, body)
                with lock:
                    results.append((code, payload))
            except Exception as exc:                         # noqa: BLE001 - 任何异常都是缺陷
                with lock:
                    errors.append(repr(exc))

        pool = [threading.Thread(target=worker) for _index in range(threads)]
        for thread in pool:
            thread.start()
        for thread in pool:
            thread.join(25)
            self.assertFalse(thread.is_alive(), "并发请求线程卡死")
        return results, errors

    def test_parallel_start_spawns_exactly_one_child(self):
        self.bring_up()
        results, errors = self.hammer("/api/sfx/start")
        self.assertEqual(errors, [], "并发 start 抛出异常：%r" % (errors,))
        self.assertEqual(len(results), 8)
        self.assertEqual([code for code, _p in results], [200] * 8,
                         "并发 start 应全部幂等成功：%r" % ([c for c, _p in results],))
        self.assertTrue(self.wait_until(lambda: self.spawn_count() >= 1))
        self.wait_status(lambda item: item["state"] == "running")
        self.assertEqual(self.spawn_count(), 1, "并发 start 只能有一个子进程")

    def test_parallel_status_reads_never_amplify_spawns(self):
        self.bring_up()
        self.act("/api/sfx/start")
        self.wait_status(lambda item: item["state"] == "running")
        statuses, errors = [], []
        barrier = threading.Barrier(8)

        def reader():
            try:
                barrier.wait(5)
                statuses.append(self.status()["state"])
            except Exception as exc:                         # noqa: BLE001
                errors.append(repr(exc))

        pool = [threading.Thread(target=reader) for _index in range(8)]
        for thread in pool:
            thread.start()
        for thread in pool:
            thread.join(20)
            self.assertFalse(thread.is_alive(), "并发 status 卡死")
        self.assertEqual(errors, [], "并发 status 异常：%r" % (errors,))
        self.assertEqual(len(statuses), 8)
        for state in statuses:
            self.assertIn(state, STATES)
        self.assertEqual(self.spawn_count(), 1, "并发读不得放大成多次 spawn")

    def test_parallel_stop_is_safe_and_converges(self):
        self.bring_up()
        self.act("/api/sfx/start")
        self.wait_status(lambda item: item["state"] == "running")
        results, errors = self.hammer("/api/sfx/stop")
        self.assertEqual(errors, [], "并发 stop 异常：%r" % (errors,))
        self.assertEqual([code for code, _p in results], [200] * 8,
                         "并发 stop 应幂等成功：%r" % ([c for c, _p in results],))
        self.assertEqual(self.status()["state"], "stopped")
        self.assertTrue(self.wait_child_gone())
        time.sleep(0.6)
        self.assertEqual(self.spawn_count(), 1, "停止竞态不得复活子进程")

    def test_parallel_start_stop_mixed_is_race_free(self):
        self.bring_up()
        results, errors = [], []
        lock = threading.Lock()
        barrier = threading.Barrier(8)

        def worker(index):
            action = "/api/sfx/start" if index % 2 == 0 else "/api/sfx/stop"
            try:
                barrier.wait(5)
                code, payload = self.act(action)
                with lock:
                    results.append((action, code))
            except Exception as exc:                         # noqa: BLE001
                with lock:
                    errors.append(repr(exc))

        pool = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
        for thread in pool:
            thread.start()
        for thread in pool:
            thread.join(25)
        self.assertEqual(errors, [], "混合并发异常：%r" % (errors,))
        self.assertEqual(len(results), 8)
        for _action, code in results:
            self.assertIn(code, (200, 409), "混合并发只允许 200/409：%r" % (results,))
        self.assertTrue(self.wait_until(lambda: self.spawn_count() >= 1, 2.0) or
                        self.port_is_free(), "混合并发后端口状态必须自洽")
        time.sleep(0.5)
        self.assertLessEqual(self.spawn_count(), 8, "混合并发的 spawn 次数必须有界（≤ 动作数）")


class CacheTest(SfxCase):
    scenario = "ok"

    def test_status_cache_prevents_probe_amplification(self):
        module, _app = self.make_module(cache_ttl=1.5)
        module.start()
        self.wait_status(lambda item: item["state"] == "running")
        before = len(self.requested_paths())
        for _round in range(15):
            self.call("GET", "/api/sfx/status")
        extra = len(self.requested_paths()) - before
        self.assertLessEqual(extra, 2, "cache_ttl 内连续 GET 不该把探测放大到 %d 次" % extra)

    def test_no_cache_mode_still_fresh(self):
        module, _app = self.make_module(cache_ttl=0.0)
        module.start()
        self.wait_status(lambda item: item["state"] == "running")
        self.act("/api/sfx/stop")
        self.assertEqual(self.status()["state"], "stopped", "cache_ttl=0 时状态要即时")


# ---------------------------------------------------------------- 7. 卫生：只碰 /readyz、环境白名单、不泄漏


class HygieneTest(SfxCase):
    scenario = "ok"

    def test_only_readyz_is_ever_requested(self):
        module = self.bring_up()
        self.wait_status(lambda item: item["state"] == "running")
        self.act("/api/sfx/start")
        for _round in range(3):
            self.status()
            time.sleep(0.1)
        paths = self.requested_paths()
        self.assertTrue(paths, "夹具没收到任何请求，探测可疑")
        self.assertEqual(set(paths), {"/readyz"}, "只允许 GET /readyz，实际请求过：%r" % (sorted(set(paths)),))
        for forbidden in ("/match", "/feedback", "/healthz", "/", "/index", "/db", "/admin"):
            self.assertNotIn(forbidden, paths, "契约禁止调用 %s" % forbidden)

    def os_injected_keys(self):
        """macOS 在 exec 时会自己往子进程环境里塞变量（LC_CTYPE / __CF_USER_TEXT_ENCODING 等）。

        这些不是监看中心继承来的凭据，所以现场用同一份白名单起一个对照进程，把系统加出来的
        键名取回来当已知豁免，而不是在测试里写死平台差异。
        """
        probe = subprocess.run([sys.executable, "-I", "-B", "-c",
                                "import os,json;print(json.dumps(sorted(os.environ)))"],
                               capture_output=True, text=True, timeout=20,
                               env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8",
                                    "LC_ALL": "en_US.UTF-8", "PYTHONIOENCODING": "utf-8",
                                    "PYTHONUNBUFFERED": "1", "HOME": str(self.assistant)})
        self.assertEqual(probe.returncode, 0, probe.stderr[-200:])
        return set(json.loads(probe.stdout))

    def test_child_environment_is_whitelisted(self):
        allowed = {"PATH", "LANG", "LC_ALL", "PYTHONIOENCODING", "PYTHONUNBUFFERED", "HOME"}
        allowed |= self.os_injected_keys()
        self.bring_up()
        self.assertTrue(self.wait_until(lambda: self.child_env() is not None), "拿不到子进程环境快照")
        env = self.child_env()
        for key in ("XIAOBA_TEST_SECRET", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            self.assertNotIn(key, env, "父进程的 %s 泄漏进子进程：%r" % (key, sorted(env)))
        self.assertNotIn(FAKE_SECRET, json.dumps(env, ensure_ascii=False))
        self.assertNotIn(FAKE_PROXY, json.dumps(env, ensure_ascii=False))
        self.assertEqual(env.get("PYTHONUNBUFFERED"), "1")
        self.assertEqual(env.get("PYTHONIOENCODING"), "utf-8")
        self.assertEqual(env.get("PATH"), "/usr/bin:/bin:/usr/sbin:/sbin",
                         "PATH 必须是契约里的固定白名单值")
        self.assertTrue(env.get("HOME"), "HOME 应给明确值，而不是靠继承")
        for key in sorted(env):
            self.assertIn(key, allowed, "子进程环境出现白名单外的变量：%s" % key)

    def test_response_carries_no_paths_or_raw_errors(self):
        module = self.bring_up()
        flat = self.wait_status(lambda item: item["state"] == "running")
        self.assertNotLeaky(flat)
        self.assertNotLeaky(module.health())
        code, payload = self.act("/api/sfx/stop")
        self.assertEqual(code, 200)
        self.assertNotLeaky(payload)

    def test_failed_state_detail_is_safe(self):
        broken = self.tmp / "broken-python"                 # 存在且可执行，但 shebang 指向不存在的程序
        broken.write_text("#!/nonexistent/interpreter-for-sfx-test" + chr(10) + "exit 1" + chr(10),
                          encoding="utf-8")
        broken.chmod(0o755)
        module, _app = self.make_module(python=str(broken), max_fast_failures=1,
                                        restart_delays=(0.05,))
        module.start()
        self.act("/api/sfx/start")
        flat = self.wait_status(lambda item: item["state"] == "failed")
        self.assertTrue(flat["detail"], "failed 必须有中文说明而不是空串")
        self.assertNotLeaky(flat)
        self.assertNotLeaky(module.health())

    def test_module_source_has_no_other_real_port_literals(self):
        path = Path(sys.modules["monitor_core.modules.sfx"].__file__)
        self.assertTrue(str(path).startswith(str(TREE_DIR)), "被测模块必须来自被测树（SFX_TREE）：%s" % path)
        source = path.read_text(encoding="utf-8")
        for port in (8799, 8780, 8890, 8891, 8892, 8893):
            self.assertNotIn(str(port), source, "后端不该出现监看/控制器真实端口 %d" % port)
        self.assertIn(str(self.constant("DEFAULT_PORT")), source)
        self.assertNotIn("shell=True", source, "起子进程不得用 shell=True")
        self.assertNotIn("9878/", source, "不得把真实端口写进任何 URL")

    def test_no_side_effects_before_start(self):
        self.make_module()
        self.assertEqual(self.spawn_count(), 0, "构造阶段不得 spawn")
        self.assertTrue(self.port_is_free(), "构造阶段不得占住端口")

    def test_test_ports_never_collide_with_production_ports(self):
        self.assertNotIn(self.port, FORBIDDEN_PORTS)
        self.assertNotIn(self.ctx_port, FORBIDDEN_PORTS)
        for port, _args, _kwargs in self.probe.calls:
            if isinstance(port, int):
                self.assertNotIn(port, FORBIDDEN_PORTS, "portprobe 被问到真实端口 %d" % port)
        info = self.child_info()
        if info is not None:
            self.assertNotIn(info["port"], FORBIDDEN_PORTS)


# ---------------------------------------------------------------- 8. 生产路径缺失 → unconfigured（绝不回落）


class _UnconfiguredChecks(SfxCase):
    """契约 §1.1/§1.2：生产解释器或 sfx_server.py 缺失/不可执行 → unconfigured，只读禁控。

    同时守住"绝不回落"：不得改用 sys.executable、sfx_python 或任何虚构网关脚本。

    产物策略（用户 2026-12-16 19:00 指令）：所有场景都靠**新建**一棵"少一件"的生产树来构造，
    绝不 rmtree / unlink / 搬移任何夹具文件 —— 缺的就是"从未创建过的路径"，场景等价、产物完整。
    本基类没有 test_ 方法，不会被 unittest 收集。
    """

    mode = "follow"

    def build_tree(self, kind):
        """只用"新建"表达缺失形状：full=齐 · python=缺解释器 · script=缺脚本 · notexec=无执行位 · nothing=整棵树不存在。

        不删、不搬、不覆盖任何已有夹具文件，所以历史产物完整可审。
        """
        alt = self.tmp / ("tree-" + kind)
        assistant = alt / "私人助理"
        root = assistant / "工具" / "小八监看"
        stub = None
        if kind == "nothing":
            return root, None
        root.mkdir(parents=True)
        venv_bin = assistant / ".runtime" / "venvs" / "core" / "bin"
        scripts = assistant / "AI视频管线" / "scripts"
        if kind in ("full", "script", "notexec"):
            venv_bin.mkdir(parents=True)
            stub = venv_bin / "python"
            if kind == "notexec":
                stub.write_text("#!/bin/sh" + chr(10) + "exit 0" + chr(10), encoding="utf-8")
                stub.chmod(0o600)                   # 存在、可读、没有执行位（chmod 不算删除）
            else:
                os.symlink(sys.executable, str(stub))
        if kind in ("full", "python", "notexec"):
            scripts.mkdir(parents=True)
            (scripts / "sfx_server.py").write_text(
                FAKE_SERVER.replace("__SCENARIO__", json.dumps("ok")), encoding="utf-8")
        return root, stub

    def prepare(self, kind):
        root, stub = self.build_tree(kind)
        self.root = root                            # 只改配置指向，不动任何已存在的文件
        if kind == "python":
            self.assertFalse((root.parent.parent / ".runtime" / "venvs" / "core" / "bin" / "python").exists(),
                            "构造前提：这条解释器路径从未被创建")
        if kind == "script":
            self.assertFalse((root.parent.parent / "AI视频管线" / "scripts" / "sfx_server.py").exists(),
                            "构造前提：这个服务脚本从未被创建")
        self.stub = stub
        self.popen_calls = self.spy_popen()
        module, _app = self.make_module()
        module.start()
        return module

    def assert_unconfigured(self, module):
        flat = self.status()
        self.assertEqual(flat["state"], "unconfigured",
                         "生产路径缺失必须报 unconfigured，不能报 stopped/failed：%r" % (flat,))
        self.assertFalse(flat["controllable"], "unconfigured 禁启动")
        self.assertIn(flat["ownership"], ("none", "unknown"))
        self.assertIn(flat["identity"], ("none", "unreachable"))
        self.assertIsNone(flat["pid"])
        health = module.health()
        self.assertEqual(health.get("status"), "warn", health)
        self.assertTrue((health.get("warning") or "").strip(),
                        "unconfigured 必须给页面正文 warning：%r" % (health,))
        self.assertTrue(health.get("detail"), health)
        self.assertNotLeaky(health)
        for action in ("/api/sfx/start", "/api/sfx/stop"):
            code, payload = self.act(action)
            self.assertEqual(code, 409, "%s 在 unconfigured 下应 409：%r" % (action, payload))
            self.assertFalse(payload.get("ok"))
            self.assertIsInstance(payload.get("error"), str)
            self.assertNotLeaky(payload)
        self.assertEqual(self.spawn_count(), 0, "unconfigured 不得产生任何子进程")
        self.assertEqual(self.popen_calls, [], "拦截到意外 spawn：%r" % (self.popen_calls,))
        return flat


class UnconfiguredTest(_UnconfiguredChecks):
    def test_missing_interpreter(self):
        self.assert_unconfigured(self.prepare("python"))

    def test_missing_server_script(self):
        self.assert_unconfigured(self.prepare("script"))

    def test_missing_production_tree(self):
        self.assert_unconfigured(self.prepare("nothing"))

    def test_interpreter_not_executable(self):
        """解释器存在、可读、但没有执行位 → 同样是 unconfigured，且文件仍留在产物目录里。"""
        module = self.prepare("notexec")
        self.assertTrue(self.stub.is_file(), "无执行位的解释器文件必须留在产物目录里")
        self.assertFalse(os.access(str(self.stub), os.X_OK), "构造前提：没有执行位")
        self.assert_unconfigured(module)
        self.assertTrue(self.stub.is_file(), "断言之后产物仍在（不删除）")

    def test_never_falls_back_to_other_interpreters_or_gateway(self):
        """静态守住回落面：代码里不得出现替代解释器/虚构网关（注释里写"绝不"不算违规）。"""
        path = Path(sys.modules["monitor_core.modules.sfx"].__file__)
        self.assertTrue(str(path).startswith(str(TREE_DIR)), "被测模块必须来自被测树：%s" % path)
        source = path.read_text(encoding="utf-8")
        offenders = []
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                if (node.value.id, node.attr) in {("sys", "executable"), ("sys", "prefix"),
                                                  ("shutil", "which")}:
                    offenders.append("%s.%s@%d" % (node.value.id, node.attr, node.lineno))
        self.assertEqual(offenders, [], "生产路径缺失时不得回落到其它解释器：%r" % (offenders,))
        tree = ast.parse(source)
        docstrings = set()
        for node in ast.walk(tree):
            body = getattr(node, "body", None)
            if isinstance(body, list) and body and isinstance(body[0], ast.Expr) \
                    and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                docstrings.add(id(body[0].value))
        literals = "\n".join(str(node.value) for node in ast.walk(tree)
                             if isinstance(node, ast.Constant) and isinstance(node.value, str)
                             and id(node) not in docstrings)
        for needle in ("sfx_match_v3_gateway", "sfx_python"):
            self.assertNotIn(needle, literals, "不得引入虚构网关/替代解释器：%r" % needle)

    def test_unconfigured_is_distinguishable_from_stopped_and_failed(self):
        module = self.prepare("script")
        flat = self.assert_unconfigured(module)
        self.assertNotIn(flat["state"], ("stopped", "failed", "unknown", "conflict", "external"))
        self.assertEqual(flat["circuit"], "closed", "环境缺失不是熔断")
        self.assertEqual(flat["restarts"], 0, "环境缺失不得尝试重启")

    def test_unconfigured_then_complete_paths_recover(self):
        """路径补齐（新建一棵完整的树，不改不删旧的）后应能正常拉起：证明 unconfigured 不是死锁。"""
        broken = self.prepare("script")
        self.assertEqual(self.status()["state"], "unconfigured")
        broken.stop()
        self.modules.remove(broken)
        self.build_tree("full")                      # 再新建一棵两件都齐的树（不改动旧的）
        self.root = self.tmp / "tree-full" / "私人助理" / "工具" / "小八监看"
        self.assertTrue((self.root.parent.parent / ".runtime" / "venvs" / "core" / "bin" / "python").is_file())
        self.assertTrue((self.root.parent.parent / "AI视频管线" / "scripts" / "sfx_server.py").is_file())
        self.rebind_port()
        # 观测点跟着新树走：归属反射与 spawn 计数都读这棵树的夹具日志
        self.script_dir = self.tmp / "tree-full" / "私人助理" / "AI视频管线" / "scripts"
        module, _app = self.make_module(mode="follow", cache_ttl=0.0)
        module.start()
        flat = self.wait_status(lambda item: item["state"] == "running", timeout=12.0)
        self.assertTrue(flat["controllable"])
        self.assertEqual(self.spawn_count(), 1)


class RealPortTripwireTest(SfxCase):
    """合规硬要求：整个生命周期只问注入的随机端口，9878 只以常量形式出现。"""

    scenario = "ok"

    def test_full_lifecycle_never_touches_real_ports(self):
        module, _app = self.make_module(mode="follow")
        module.start()
        self.wait_status(lambda item: item["state"] == "running", timeout=10.0)
        self.act("/api/sfx/start")
        self.act("/api/sfx/stop")
        module.stop()
        self.assertEqual(self.trips, [], "接触了真实端口：%r" % (self.trips,))
        for port, _args, _kwargs in self.probe.calls:
            self.assertNotIn(port, FORBIDDEN_PORTS, "portprobe 被问到真实端口 %r" % (port,))
        self.assertEqual(self.constant("DEFAULT_PORT"), 9878, "9878 只允许以常量比较")
        info = self.child_info()
        if info is not None:
            self.assertNotIn(info["port"], FORBIDDEN_PORTS, "子进程被起了真实端口")

    def test_invalid_port_injection_never_asks_real_port(self):
        """显式注入非法端口不回落真实 9878：只报 unconfigured、禁启动禁探测（绊线已先装好）。"""
        module, _app = self.make_module(port=70000)        # 越界端口
        module.start()
        self.status()
        self.act("/api/sfx/start")
        self.status()
        self.assertEqual(self.trips, [],
                         "回落默认端口时真的接触了 9878：%r" % (self.trips,))
        self.assertIn(self.status()["state"], STATES)

    def test_unknown_mode_and_bad_timeouts_never_reach_real_ports(self):
        module, _app = self.make_module(mode="sideways", ready_timeout=True, cache_ttl="abc",
                                        probe_timeout=None)
        module.start()
        self.status()
        self.act("/api/sfx/start")
        self.assertEqual(self.trips, [], "非法注入回落过程接触了真实端口：%r" % (self.trips,))
        self.assertIn(self.status()["mode"], ("follow", "manual"))


class ManualModeRestartTest(SfxCase):
    """新裁决：manual 只管按钮启停，子进程掉了也不看护；follow 才自动重启。"""

    scenario = "ok"

    def tick_seconds(self, module):
        return float(getattr(type(module), "TICK", 0.2) or 0.2)

    def test_manual_crash_is_not_restarted_but_can_start_again(self):
        module, _app = self.make_module(mode="manual", restart_delays=(0.05, 0.05),
                                        max_fast_failures=3)
        self.spy_popen()
        module.start()
        code, payload = self.act("/api/sfx/start")
        self.assertEqual(code, 200, payload)
        self.wait_status(lambda item: item["state"] == "running", timeout=12.0)
        self.assertEqual(self.spawn_count(), 1)
        child = self.popen_objects[-1]
        self.assertTrue(child.poll() is None, "子进程应活着")
        with self.forbid_signals(allowed_pids=(child.pid,)):
            child.terminate()                            # 只收尾自己捕获到的本实例子进程
            self.assertTrue(self.wait_until(lambda: child.poll() is not None, 8.0),
                            "测试没能收掉自己捕获的子进程")
            time.sleep(max(1.0, 3 * self.tick_seconds(module) + 0.3))   # ≥3 个 TICK
            flat = self.status()
            self.assertEqual(self.spawn_count(), 1, "手动模式下崩溃不得自动重启")
            self.assertEqual(flat["state"], "stopped", flat)
            self.assertIn("手动模式不自动重启", flat["detail"],
                          "detail 要说明不重启的原因：%r" % (flat["detail"],))
            self.assertTrue(flat["controllable"], "手动模式崩溃后仍应允许人工再 start")
            self.assertEqual(flat["circuit"], "closed", "手动模式的崩溃不该记进熔断")
            code, payload = self.act("/api/sfx/start")
            self.assertEqual(code, 200, payload)
            self.assertTrue(self.wait_until(lambda: self.spawn_count() == 2, 12.0),
                            "人工再 start 应能重新拉起")
            self.wait_status(lambda item: item["state"] == "running", timeout=12.0)

    def test_follow_mode_crash_is_restarted(self):
        """对照：follow 模式同样崩溃必须按退避重启（否则跟随语义就失效了）。"""
        module, _app = self.make_module(mode="follow", restart_delays=(0.05, 0.05))
        self.spy_popen()
        module.start()
        self.wait_status(lambda item: item["state"] == "running", timeout=12.0)
        self.assertEqual(self.spawn_count(), 1)
        child = self.popen_objects[-1]
        child.terminate()
        self.assertTrue(self.wait_until(lambda: self.spawn_count() >= 2, 15.0),
                        "follow 模式下子进程崩溃应被看护线程重启")
        self.wait_status(lambda item: item["state"] == "running", timeout=15.0)
        self.assertTrue(self.wait_until(lambda: len(self.popen_objects) >= 2, 15.0))


class ActionLockRaceTest(SfxCase):
    """api_stop 的动作锁超时竞态（Codex 实测：3.52s 返回 200 但进程还活着）。"""

    scenario = "ok"

    def test_stop_while_action_lock_is_held(self):
        module, _app = self.make_module(mode="follow", terminate_timeout=1.0,
                                        restart_delays=(0.05, 0.05, 0.05))
        self.assertTrue(hasattr(module, "_action_lock"),
                        "契约 §1.4 要求实现用一把动作锁串行化 start/stop/刷新")
        self.spy_popen()
        module.start()
        self.wait_status(lambda item: item["state"] == "running", timeout=12.0)
        child = self.popen_objects[-1]
        spawns = self.spawn_count()
        listener = ExternalListener({"service": "sfx-match-v3", "ready": True, "db_rows": 5})
        self.addCleanup(listener.close)
        result = {}

        def poster():
            started = time.monotonic()
            code, payload = self.act("/api/sfx/stop")
            result.update(code=code, payload=payload, elapsed=time.monotonic() - started)

        self.assertTrue(module._action_lock.acquire(timeout=3.0), "拿不到动作锁，复现不了竞态")
        thread = threading.Thread(target=poster)
        try:
            thread.start()
            thread.join(20)
            self.assertFalse(thread.is_alive(), "锁被占用时 stop 请求永久挂死")
            self.assertIn("code", result, "stop 请求没有返回")
            self.assertIn(result["code"], (200, 409, 503), result)
            # (a) 锁还没释放，子进程必然活着：此时不得声称已停止
            self.assertFalse(result["payload"].get("status", {}).get("state") == "stopped"
                             and child.poll() is None,
                             "动作锁超时后谎报已停止：%r（poll=%r）" % (result["payload"].get("status"),
                                                                        child.poll()))
        finally:
            module._action_lock.release()
        # (b) 释放锁后 ≤3s 内本实例 Popen 真的终止
        self.assertTrue(self.wait_until(lambda: child.poll() is not None, 3.0),
                        "释放动作锁后 3 秒内必须真的收掉本实例子进程（实测 stop 用时 %.2fs）"
                        % result.get("elapsed", -1))
        # (c) stop-latch 落账，且之后不再自动拉起
        with self.forbid_signals(allowed_pids=(child.pid,)):
            flat = self.wait_status(lambda item: item["state"] == "stopped", timeout=6.0)
            self.assertTrue(flat["manual_stop"], "stop 竞态后仍要写本生命周期 stop-latch")
            time.sleep(max(1.0, 3 * float(getattr(type(module), "TICK", 0.2) or 0.2)))
            self.assertEqual(self.spawn_count(), spawns, "竞态结束后不得再自动拉起")
        # (d) 外部监听进程全程没被发过信号
        self.assertTrue(listener.still_listening(), "外部监听进程不得收到任何信号")
        self.assertTrue(listener.answers_readyz())
        # (e) 收尾：没有残留子进程与看护线程
        listener.close()
        module.stop()
        self.assertTrue(self.wait_until(lambda: child.poll() is not None, 5.0))
        time.sleep(0.5)
        leftover = [item for item in threading.enumerate()
                    if item not in self.threads_before and item.is_alive()]
        self.assertEqual([item.name for item in leftover], [], "残留线程：%r" % (leftover,))


class HealthSafetyTest(SfxCase):
    """契约 §1.3：health() 绝不 spawn、绝不发信号（--selftest 会调它）。"""

    def test_health_never_spawns_in_any_state(self):
        self.popen_calls = self.spy_popen()
        module, _app = self.make_module(mode="follow")
        for _round in range(3):
            self.assertHealthMatches(module, "stopped")
        self.assertEqual(self.spawn_count(), 0, "stopped 下 health() 不得 spawn")
        with self.forbid_signals():
            for _round in range(3):
                module.health()
        module.start()
        self.wait_status(lambda item: item["state"] == "running")
        for _round in range(3):
            self.assertHealthMatches(module, "running")
        self.assertEqual(self.spawn_count(), 1, "running 下 health() 不得再 spawn")
        self.assertEqual(len(self.popen_calls), 1, "health() 期间多出了 Popen：%r" % (self.popen_calls,))

    def test_health_never_signals_while_stopped(self):
        self.spy_popen()
        module, _app = self.make_module(mode="manual")
        self.act("/api/sfx/stop")                              # 无子进程时 stop 也不得发信号
        with self.forbid_signals():
            for _round in range(3):
                module.health()
        self.assertEqual(self.status()["state"], "stopped")


# ---------------------------------------------------------------- 9. canonical 白盒不变量


class _FakePopen(object):
    """仅内存进程桩：poll() 默认恒 None（SIGKILL 都收不掉），可切换成已退出。"""

    _next_pid = 760000

    def __init__(self, code=None):
        _FakePopen._next_pid += 1
        self.pid = _FakePopen._next_pid
        self.code = code
        self.terminated = 0
        self.killed = 0

    def poll(self):
        return self.code

    def terminate(self):
        self.terminated += 1

    def kill(self):
        self.killed += 1

    def wait(self, timeout=None):
        raise subprocess.TimeoutExpired(["fake"], timeout)


class _RawRequest(object):
    """App.dispatch 需要的最小请求壳（BaseHTTPRequestHandler 形状）。"""

    def __init__(self, method, path, headers, body):
        self.command, self.path, self.headers = method, path, headers
        self.rfile = types.SimpleNamespace(read=lambda _n: body)


class CanonicalStopInvariantTest(unittest.TestCase):
    """canonical 两条新不变量的白盒回归。

    1) 停止句柄：只有 `poll() is not None` 才允许清 `_child`；收不掉就 409、不谎报 stopped。
    2) manual 只看护启停、崩溃不自动重启、不占熔断；follow 才退避补拉。
    3) 非对象 `/readyz` → `foreign`，任何接口都不 500。

    全程仅内存：不 bind、不 connect、不 spawn 真进程、不读写任何真实工程文件。
    """

    PORT, CTX_PORT = 40101, 40102

    def setUp(self):
        # 产物每轮唯一、保留：只新建目录，绝不 rmtree（历史产物不删不搬）
        self.tmp = allocate_case_dir("CanonicalStopInvariantTest_%s" % self._testMethodName)
        self.addCleanup(record_case, self.tmp.name.replace("case-", "", 1),
                        self.tmp, None, "follow", self.PORT, 0, 0)
        p1 = mock.patch("os.path.isfile", return_value=True)
        p2 = mock.patch("os.access", return_value=True)
        p1.start(); p2.start()
        self.addCleanup(p2.stop); self.addCleanup(p1.stop)
        config = {"root": str(self.tmp / "私人助理" / "工具" / "小八监看"),
                  "sfx": {"port": self.PORT, "mode": "follow", "terminate_timeout": 0.05}}
        self.ctx = monitor_web.Context(config, monitor_logs.setup(None), self.CTX_PORT)
        self.module = SfxModule(self.ctx)
        self.app = monitor_web.App(self.ctx)
        self.app.register(self.module)
        self.child = _FakePopen()
        with self.module._lock:
            self.module._child = self.child
            self.module._desired = True
            self.module._first_launch = False   # 这是"已在跑"的实例，之后的拉起都算补拉
        self.p_listen = mock.patch.object(SfxModule, "_listener_state",
                                          return_value=(portprobe.LISTENING, [self.child.pid]))
        self.p_ready = mock.patch.object(SfxModule, "_probe_readyz", return_value=("match", 3))
        self.p_listen.start(); self.p_ready.start()
        self.addCleanup(self.p_ready.stop); self.addCleanup(self.p_listen.stop)

    def post(self, path, body=b"{}"):
        headers = {"Host": "127.0.0.1:%d" % self.CTX_PORT, "Sec-Fetch-Site": "same-origin",
                   "Origin": "http://127.0.0.1:%d" % self.CTX_PORT,
                   "X-Xiaoba-Token": self.ctx.page_token, "Content-Type": "application/json",
                   "Content-Length": str(len(body))}
        result = self.app.dispatch(_RawRequest("POST", path, headers, body))
        if isinstance(result, monitor_web.Response):
            return result.code, json.loads(result.body.decode("utf-8"))
        return result

    # ---- 1. 停止句柄 ----
    def test_stop_keeps_handle_when_child_survives_kill(self):
        self.assertFalse(self.module._stop_own_child_locked(), "进程没死，stop 不得返回 True")
        self.assertIs(self.module._child, self.child, "必须保留本实例 Popen 句柄")
        self.assertTrue(self.module._stop_failed)
        self.assertIsNone(self.module._last_exit, "没退出就不该编造退出码")
        self.assertGreaterEqual(self.child.terminated, 1)
        self.assertGreaterEqual(self.child.killed, 1)

    def test_page_stop_does_not_claim_success(self):
        code, payload = self.post("/api/sfx/stop")
        self.assertEqual(code, 409, "停止失败必须如实拒绝，不能 200 骗页面：%r" % (payload,))
        self.assertNotEqual(payload["status"]["state"], "stopped", "进程仍活着，绝不回报 stopped")
        self.assertEqual(payload["status"]["ownership"], "self")
        self.assertIn("未能在限定时间内停止", payload["error"])
        self.assertIs(self.module._child, self.child)

    def test_center_stop_keeps_handle(self):
        self.module.stop()
        self.assertIs(self.module._child, self.child, "中心卸载同样不得丢弃仍存活进程的句柄")
        snap = self.module._passive_snapshot()
        self.assertEqual(snap["ownership"], "self")
        self.assertNotEqual(snap["state"], "stopped")
        self.assertTrue(self.module._stop_failed)

    def test_reference_cleared_only_after_real_exit(self):
        self.child.code = 0                       # 现在它真的退出了
        self.module._stop_own_child_locked()
        self.assertIsNone(self.module._child, "确认退出后才清引用")
        self.assertEqual(self.module._last_exit, 0)
        self.assertFalse(self.module._stop_failed)

    # ---- 2. manual 不自动重启 ----
    def _crash_ticks(self, mode):
        self.module.settings["mode"] = mode
        self.child.code = 3                       # 子进程自己退出了
        spawned = []

        def fake_popen(*_a, **_k):
            spawned.append(_a)
            return _FakePopen()

        with mock.patch.object(subprocess, "Popen", fake_popen), \
                mock.patch.object(SfxModule, "_listener_state", return_value=(portprobe.CLEAR, [])):
            with self.module._action_lock:
                self.module._tick_locked()        # 第一轮：只记账 + 排退避
            first = len(spawned)
            self.module._restart_at = 0.0      # 清零 = 无待执行排期；monotonic 轴上不能用 time.time() 造到期
            with self.module._action_lock:
                self.module._tick_locked()        # 退避到点：follow 才补拉
        return first, len(spawned)

    def test_manual_crash_does_not_restart(self):
        first, second = self._crash_ticks("manual")
        self.assertEqual((first, second), (0, 0), "manual 模式崩溃后不得再 spawn")
        self.assertEqual(self.module._restarts, 0, "手动退出不占退避/熔断计数")
        self.assertFalse(self.module._breaker.open)
        self.assertTrue(self.module._manual_exit)
        self.assertFalse(self.module._desired)
        with mock.patch.object(SfxModule, "_listener_state", return_value=(portprobe.CLEAR, [])):
            snap = self.module._snapshot(force=True)
        self.assertEqual(snap["state"], "stopped")
        self.assertIn("手动模式不自动重启", snap["detail"])
        self.assertTrue(snap["controllable"], "可以再点启动")

    def test_follow_crash_restarts_after_backoff(self):
        first, second = self._crash_ticks("follow")
        self.assertEqual(first, 0, "退避未到不得 spawn")
        self.assertEqual(second, 1, "follow 模式退避到点必须补拉一次")
        self.assertEqual(self.module._restarts, 1)

    # ---- 3. 非对象 /readyz ----
    def _opener(self, body):
        class Resp(object):
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def read(self, _n):
                return body

        opener = mock.Mock()
        opener.open.return_value = Resp()
        return opener

    def test_non_dict_readyz_is_foreign(self):
        self.p_ready.stop()        # 本用例要测真实 _probe_readyz 的解析分支
        for body in (b"[1,2,3]", b'"sfx-match-v3"', b"42", b"null", b"true"):
            with self.subTest(body=body):
                with mock.patch.object(SfxModule, "_http_opener", return_value=self._opener(body)):
                    self.assertEqual(self.module._probe_readyz(), ("foreign", None))

    def test_non_dict_readyz_never_500(self):
        self.p_ready.stop()        # 同上：真实解析分支 + 接口层不得 500
        with mock.patch.object(SfxModule, "_http_opener", return_value=self._opener(b"[1,2,3]")), \
                mock.patch.object(SfxModule, "_listener_state",
                                 return_value=(portprobe.LISTENING, [424242])):
            self.assertIn(self.post("/api/sfx/stop")[0], (200, 409))
            self.assertIn(self.post("/api/sfx/start")[0], (200, 409))


# ---------------------------------------------------------------- 9. §1.5 自有句柄优先


class OwnHandlePriorityTest(SfxCase):
    """§1.5：自有存活句柄是确凿事实，优先于端口探测结论。"""

    def test_unknown_port_still_stops_own_handle(self):
        self.spy_popen()
        module, _app = self.make_module(mode="follow")
        module.start()
        self.wait_status(lambda item: item["state"] == "running", timeout=12.0)
        spawns = self.spawn_count()
        child = self.popen_objects[-1]
        self.assertIs(child.poll(), None)
        self.use_probe(portprobe.UNAVAILABLE, (), "注入：监听检测不可用")
        flat = self.wait_status(lambda item: item["state"] == "unknown", timeout=6.0)
        self.assertEqual(flat["ownership"], "self", "自有句柄优先于探测结论")
        self.assertIsInstance(flat["pid"], int)
        self.assertEqual(flat["pid"], child.pid)
        self.assertTrue(flat["controllable"], "自己拉起的进程必须还能停")
        with self.forbid_signals(allowed_pids=(child.pid,)):
            code, payload = self.act("/api/sfx/stop")
            self.assertEqual(code, 200, "unknown 但自有句柄：必须真的去停，不得 409 留活口：%r" % (payload,))
            self.assertTrue(self.wait_until(lambda: child.poll() is not None, 3.0),
                            "POST stop 之后 3 秒内本实例 Popen 必须真的终止")
            time.sleep(0.4)
            stopped = self.status()
            if stopped["state"] == "stopped":
                self.assertIsNotNone(child.poll(), "谎报 stopped 时进程仍活着")
        self.assertEqual(self.spawn_count(), spawns, "停止之后不得再自动拉起")
        self.assertTrue(self.wait_child_gone(3.0))

    def test_unknown_without_own_handle_is_locked(self):
        self.use_probe(portprobe.UNAVAILABLE, (), "注入")
        module, _app = self.make_module(mode="manual")
        module.start()
        flat = self.status()
        self.assertEqual(flat["state"], "unknown")
        self.assertFalse(flat["controllable"], "没有自有句柄的 unknown 禁操控")
        with self.forbid_signals():
            code, payload = self.act("/api/sfx/stop")
        self.assertEqual(code, 409, payload)
        self.assertEqual(self.spawn_count(), 0)

    def test_external_without_own_handle_is_locked_and_signal_free(self):
        listener = ExternalListener({"service": "sfx-match-v3", "ready": True, "db_rows": 3})
        self.addCleanup(listener.close)
        self.use_probe(portprobe.LISTENING, (987654,), "")
        self.port = listener.port
        module, _app = self.make_module(mode="manual")
        module.start()
        flat = self.status()
        self.assertEqual(flat["state"], "external")
        self.assertFalse(flat["controllable"])
        with self.forbid_signals():
            code, payload = self.act("/api/sfx/stop")
        self.assertEqual(code, 409, payload)
        self.assertTrue(listener.still_listening())
        self.assertNotIn(listener.port, self.trips)

    def test_foreign_service_without_own_handle_is_locked_and_signal_free(self):
        listener = ExternalListener({"service": "totally-other", "ready": True, "db_rows": 1})
        self.addCleanup(listener.close)
        self.use_probe(portprobe.LISTENING, (987655,), "")
        self.port = listener.port
        module, _app = self.make_module(mode="manual")
        module.start()
        flat = self.status()
        self.assertEqual(flat["state"], "conflict")
        self.assertEqual(flat["ownership"], "external")
        self.assertFalse(flat["controllable"])
        with self.forbid_signals():
            code, payload = self.act("/api/sfx/stop")
        self.assertEqual(code, 409, payload)
        self.assertTrue(listener.still_listening())


class StopHandleInvariantTest(SfxCase):
    """§1.5 + lead 裁决：SIGTERM/SIGKILL 都收不掉时，句柄必须留着，绝不假装停成功。"""

    mode = "manual"

    def prepare(self):
        module, _app = self.make_module(terminate_timeout=0.2)
        fake = FakePopen()
        with module._lock:
            module._child = fake
            module._child_started_at = time.monotonic()
            module._desired = True
        self.use_probe(portprobe.LISTENING, (fake.pid,), "注入：本实例子进程在监听")
        patcher = mock.patch.object(module, "_probe_readyz", lambda: ("unreachable", None))
        patcher.start()
        self.addCleanup(patcher.stop)
        return module, fake

    def test_stop_timeout_keeps_handle_and_reports_409(self):
        module, fake = self.prepare()
        self.assertFalse(module._stop_own_child_locked(), "收不掉就不能回报成功")
        self.assertIs(module._child, fake, "进程还活着：句柄必须留着")
        self.assertTrue(module._stop_failed)
        self.assertIsNone(module._last_exit)
        self.assertGreaterEqual(fake.terminates, 1, "必须先 SIGTERM")
        self.assertGreaterEqual(fake.kills, 1, "超时后必须升级 SIGKILL")
        with self.forbid_signals():
            code, payload = self.act("/api/sfx/stop")
        self.assertEqual(code, 409, "收不掉必须 409 + D_STOP_FAILED：%r" % (payload,))
        self.assertIn("未能在限定时间内停止", payload["error"])
        self.assertNotEqual(payload["status"]["state"], "stopped", "进程还活着时绝不报 stopped")
        self.assertIn("未能在限定时间内停止", payload["status"]["detail"])
        # 中心卸载同样保句柄
        module.stop()
        with module._lock:
            self.assertIs(module._child, fake, "中心卸载也不得丢句柄")
        self.assertNotEqual(module._passive_snapshot()["state"], "stopped")
        # 真退出之后才清引用
        fake.code = 0
        self.assertFalse(module._stop_own_child_locked())
        with module._lock:
            self.assertIsNone(module._child)
        self.assertEqual(module._last_exit, 0)
        self.assertFalse(module._stop_failed)
        self.assertFalse(module._passive_snapshot()["state"] == "running")

    def test_handle_is_kept_but_not_signalled_on_foreign_pids(self):
        module, fake = self.prepare()
        with self.forbid_signals():
            self.assertFalse(module._stop_own_child_locked())
        self.assertIs(module._child, fake)
        fake.code = 0
        module._stop_own_child_locked()
        self.assertIsNone(module._child)


class ReadyTimeoutHandleTest(SfxCase):
    """§1.5：就绪超时且杀不掉时不得丢句柄、不得记退出账、不得熔断。"""

    mode = "follow"

    def test_ready_timeout_with_stubborn_child_keeps_handle(self):
        module, _app = self.make_module(mode="follow", ready_timeout=0.2, terminate_timeout=0.2)
        fake = FakePopen(pid=424243)
        with module._lock:
            module._child = fake
            module._child_started_at = time.monotonic() - 10.0     # 早已超过 ready_timeout
            module._desired = True
            module._ready_seen = False
        with mock.patch.object(module, "_probe_readyz", lambda: ("pending", None)):
            wait = module._watch_child(fake)
        self.assertEqual(wait, type(module).RECHECK_OTHER, "杀不掉时按 RECHECK_OTHER 慢复查")
        with module._lock:
            self.assertIs(module._child, fake, "就绪超时且杀不掉时不得丢句柄")
        self.assertTrue(module._stop_failed)
        self.assertEqual(module._restarts, 0, "没杀掉就不得记退出账")
        self.assertIsNone(module._last_exit)
        self.assertFalse(module._breaker.open, "不得误熔断")
        self.assertEqual(self.spawn_count(), 0, "不得再 spawn 第二个")
        # 真退出之后才记账/清引用
        fake.code = 1
        module._settle_exit_locked()
        with module._lock:
            self.assertIsNone(module._child)
        self.assertEqual(module._exits, 1, "真退出后才记一次异常退出")
        self.assertEqual(module._quota_used, 1, "退出记账时在同一临界区扣一次额度")
        self.assertEqual(module._restarts, 0, "还没真正补拉，restarts 不得抢跑")
        self.assertEqual(module._last_exit, 1)


# ---------------------------------------------------------------- 10. 注入严格性


class InjectionStrictnessTest(SfxCase):
    def test_float_port_equal_to_real_port_is_rejected_not_fallback(self):
        module, _app = self.make_module(port=9878.0)          # 数值相等但类型非法
        flat = self.status()
        self.assertEqual(flat["state"], "unconfigured")
        self.assertIn("端口", flat["detail"])
        self.assertFalse(flat["controllable"])
        code, _payload = self.act("/api/sfx/start")
        self.assertEqual(code, 409, "端口配置非法时禁启动")
        self.assertEqual(self.trips, [], "9878.0 不得回落真实端口去探测")
        self.assertEqual(self.spawn_count(), 0)

    def test_string_port_is_rejected(self):
        module, _app = self.make_module(port="9878")
        flat = self.status()
        self.assertEqual(flat["state"], "unconfigured")
        self.assertFalse(flat["controllable"])
        self.assertEqual(self.trips, [])
        self.assertEqual(self.spawn_count(), 0)

    def test_every_non_int_port_is_rejected_without_probing(self):
        """显式非法端口一律 unconfigured（"配置无效"）：值对型错也不放行，且零探测零 spawn。"""
        for bad in (None, 9878.0, "9878", True, False, 0, -1, 70000, "65000"):
            with self.subTest(port=bad):
                self.rebind_port()
                module, _app = self.make_module(port=bad)
                self.assertTrue(module.settings["port_invalid"], "port=%r 必须判为非法" % (bad,))
                flat = self.status()
                self.assertEqual(flat["state"], "unconfigured", "port=%r → %r" % (bad, flat))
                self.assertIn("配置无效", flat["detail"], "detail 要说清是配置问题：%r" % (flat["detail"],))
                self.assertFalse(flat["controllable"])
                self.assertIsNone(flat["pid"])
                code, _payload = self.act("/api/sfx/start")
                self.assertEqual(code, 409, "port=%r 时 start 必须被拒" % (bad,))
                code, _payload = self.act("/api/sfx/stop")
                self.assertEqual(code, 409, "port=%r 时 stop 也必须被拒" % (bad,))
                health = module.health()
                self.assertEqual(health["status"], "warn", health)
                self.assertTrue((health.get("warning") or "").strip(), health)
                self.assertEqual(self.trips, [], "port=%r 竟接触了真实端口" % (bad,))
                self.assertEqual(self.spawn_count(), 0, "port=%r 竟 spawn 了" % (bad,))
                module.stop()

    def test_explicit_null_port_is_rejected_not_defaulted(self):
        """显式 `port=null` 与 `9878.0` 同类：值对型错，直接 unconfigured，不回落真实端口。"""
        module, _app = self.make_module(port=None)
        flat = self.status()
        self.assertEqual(flat["state"], "unconfigured")
        self.assertFalse(flat["controllable"])
        code, _payload = self.act("/api/sfx/start")
        self.assertEqual(code, 409)
        self.assertEqual(self.trips, [], "显式 null 也不得回落真实端口去探测")
        self.assertEqual(self.spawn_count(), 0)

    def test_absent_port_key_means_default_and_is_never_probed(self):
        """缺 port 键才是「缺省」：缺省端口是真实 9878，所以只查内存配置，绝不调 status/start。"""
        ctx = monitor_web.Context({"root": str(self.root), "sfx": {"mode": "manual"}},
                                  monitor_logs.setup(None), self.ctx_port)
        module = SfxModule(ctx)
        app = monitor_web.App(ctx)
        app.register(module)
        self.modules.append(module)
        self.assertEqual(module.settings["port"], self.constant("DEFAULT_PORT"))
        self.assertFalse(module.settings["port_invalid"])
        self.assertEqual(self.trips, [], "缺省端口不得被探测")

    def test_unhashable_mode_does_not_raise(self):
        for bad in (["follow"], {}, set()):
            module, _app = self.make_module(mode=bad)
            module.start()
            flat = self.status()
            self.assertIn(flat["mode"], ("follow", "manual"), "非法 mode 必须回落：%r" % (bad,))
            self.assertIn(flat["state"], STATES)
            self.assertEqual(self.trips, [])
            module.stop()

    def raw_module(self, sfx_value):
        config = {"root": str(self.root)}
        if sfx_value is not _ABSENT:
            config["sfx"] = sfx_value
        ctx = monitor_web.Context(config, monitor_logs.setup(None), self.ctx_port)
        module = SfxModule(ctx)
        app = monitor_web.App(ctx)
        app.register(module)
        self.modules.append(module)
        self.app, self.ctx = app, ctx
        return module

    def test_non_object_sfx_section_is_rejected_not_defaulted(self):
        """给了 `sfx` 但不是对象 → sfx_shape_invalid → unconfigured + D_BAD_CONFIG，零探测。"""
        for bad in (["follow"], "x", [], 5, True, 3.5):
            with self.subTest(sfx=bad):
                module = self.raw_module(bad)
                self.assertTrue(module.settings["sfx_shape_invalid"], "sfx=%r 必须判为形状非法" % (bad,))
                flat = self.status()
                self.assertEqual(flat["state"], "unconfigured", "sfx=%r → %r" % (bad, flat))
                self.assertIn("配置无效", flat["detail"])
                self.assertIn("sfx", flat["detail"])
                self.assertFalse(flat["controllable"])
                code, _payload = self.act("/api/sfx/start")
                self.assertEqual(code, 409, "sfx=%r 时 start 必须被拒" % (bad,))
                health = module.health()
                self.assertEqual(health["status"], "warn", health)
                self.assertTrue((health.get("warning") or "").strip(), health)
                self.assertEqual(self.trips, [], "sfx=%r 竟接触了真实端口" % (bad,))
                self.assertEqual(self.spawn_count(), 0, "sfx=%r 竟 spawn 了" % (bad,))
                module.stop()

    def test_absent_sfx_section_uses_production_defaults(self):
        """对照：完全没给 `sfx` 键 → 走生产缺省（follow + 缺省端口），且不得被误判为非法。"""
        module = self.raw_module(_ABSENT)
        self.assertFalse(module.settings.get("sfx_shape_invalid"))
        self.assertFalse(module.settings.get("port_invalid"))
        self.assertEqual(module.settings["mode"], "follow", "生产缺省按 follow")
        self.assertEqual(module.settings["port"], self.constant("DEFAULT_PORT"))
        self.assertEqual(self.trips, [], "只构造不得探测真实端口")
        self.assertEqual(self.spawn_count(), 0)


# ---------------------------------------------------------------- 11. 静态资源、CSP 与注册唯一性


class MonitorJsRouteTest(SfxCase):
    mode = "manual"

    def test_route_exists_with_page_guard_and_javascript_type(self):
        module, _app = self.make_module()
        routes = [route for route in module.routes() if route.path == "/monitor-sfx.js"]
        self.assertEqual(len(routes), 1, "GET /monitor-sfx.js 必须存在且只声明一次")
        self.assertEqual(routes[0].method, "GET")
        self.assertEqual(routes[0].guard, "page", "与 /monitor-keypool.js 同类门禁")
        response = self.app.dispatch(self._raw("GET", "/monitor-sfx.js"))
        self.assertEqual(response.code, 200)
        self.assertEqual(response.ctype, "application/javascript; charset=utf-8")
        self.assertTrue(response.body.strip(), "脚本正文不得为空")
        denied = self.app.dispatch(self._raw("GET", "/monitor-sfx.js",
                                             headers={"Host": "evil.example:65001"}))
        self.assertEqual(denied.code, 403, "page 门禁仍要求本机 Host")

    def test_script_body_is_safe_and_api_only(self):
        self.make_module()
        body = self.app.dispatch(self._raw("GET", "/monitor-sfx.js")).body.decode("utf-8")
        for needle in ("window.", "import ", "eval(", "new Function", ":9878",
                       "/match", "/feedback", "console.", "localStorage", "sessionStorage"):
            self.assertNotIn(needle, body, "脚本正文不得出现 %r" % needle)
        for needle in ("/Users/", "/private/", os.path.expanduser("~")):
            self.assertNotIn(needle, body, "脚本正文不得出现绝对路径 %r" % needle)
        self.assertIn("api/sfx/status", body, "状态必须走监看中心自己的接口")
        self.assertIn('"api/sfx/" + kind', body, "动作必须拼在监看中心自己的 api/sfx/ 下")
        self.assertIn("X-Xiaoba-Token", body, "令牌只经请求头")

    def test_token_is_captured_before_domcontentloaded(self):
        self.make_module()
        body = self.app.dispatch(self._raw("GET", "/monitor-sfx.js")).body.decode("utf-8")
        capture = body.find("querySelector")
        self.assertNotEqual(capture, -1, "必须在解析期抓页面令牌")
        self.assertIn("xiaoba-page-token", body)
        register = -1
        for pattern in ('addEventListener("DOMContentLoaded"', "addEventListener('DOMContentLoaded'"):
            register = body.find(pattern)
            if register != -1:
                break
        self.assertNotEqual(register, -1, "初始化必须挂在 DOMContentLoaded 上")
        self.assertLess(capture, register,
                        "令牌必须在 DOMContentLoaded 注册之前捕获（外链会移除 meta）")


class SystemCspAndRegistrationTest(SfxCase):
    mode = "manual"

    def system_module(self):
        """交付树没有 monitor_core.config（前驱未提供），这里只注入最小 cfg.resolve 桩。"""
        import monitor_core
        stub = types.ModuleType("monitor_core.config")

        def resolve(config, value):
            candidate = Path(str(value))
            return candidate if candidate.is_absolute() else Path(str(config["root"])) / candidate

        stub.resolve = resolve
        had_stub = "monitor_core.config" in sys.modules
        had_attr = hasattr(monitor_core, "config")
        previous = sys.modules.get("monitor_core.config")
        sys.modules["monitor_core.config"] = stub
        monitor_core.config = stub

        def restore():
            if had_stub and previous is not None:
                sys.modules["monitor_core.config"] = previous
            else:
                sys.modules.pop("monitor_core.config", None)
            if had_attr:
                monitor_core.config = previous
            else:
                try:
                    del monitor_core.config
                except AttributeError:
                    pass

        self.addCleanup(restore)
        try:
            from monitor_core.modules import system as system_module
        except ImportError:
            self.skipTest("本树未包含 monitor_core/modules/system.py（工位增量树只带基座模块）；"
                          "完整树会跑这条 CSP allowlist 断言 —— 跳过不等于通过")
        return system_module

    def test_csp_allows_monitor_sfx_js_and_page_scripts_stay_unchanged(self):
        system_module = self.system_module()
        self.assertEqual(system_module._PAGE_SCRIPTS,
                         ("monitor-keypool.js", "monitor-review-center.js"),
                         "monitor-sfx.js 不得进 _PAGE_SCRIPTS，否则重复注册")
        self.assertNotIn("monitor-sfx.js", system_module._PAGE_SCRIPTS)
        config = {"root": str(self.root), "page_file": "xiaoba-monitor.html"}
        ctx = monitor_web.Context(config, monitor_logs.setup(None), self.ctx_port)
        with mock.patch.object(system_module.SystemModule, "_revision", return_value=None):
            module = system_module.SystemModule(ctx)
        own = "http://127.0.0.1:%d/monitor-sfx.js" % self.ctx_port
        self.assertIn(own, module.csp, "CSP script-src 必须放行模块自己的静态脚本")
        script_src = [part for part in module.csp.split(";") if part.strip().startswith("script-src")]
        self.assertTrue(script_src and own in script_src[0], "放行项必须在 script-src 里")

    def test_monitor_js_route_is_registered_only_once(self):
        module, app = self.make_module()
        declared = [route.path for route in module.routes() if route.path == "/monitor-sfx.js"]
        self.assertEqual(len(declared), 1)

        class Duplicate(MonitorModule):
            id, title, kind = "sfx-duplicate", "重复路由", "service"

            def routes(self):
                return [MonitorRoute("GET", "/monitor-sfx.js", lambda req: (200, {}), "page")]

        with self.assertRaises(ValueError):
            app.register(Duplicate(self.ctx))
        paths = [key[1] for key in app.routes]
        self.assertEqual(paths.count("/monitor-sfx.js"), 1, "注册全部模块后不得有重复地址")


# ---------------------------------------------------------------- 12. 整树检查（不依赖 src_input，任何环境都跑）


class _DomProbe(HTMLParser):
    """极简结构探针：父子关系、id 清单、标签配平。只用标准库，不猜 HTML 语义。"""

    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
            "param", "source", "track", "wbr"}

    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=False)
        self.stack = []            # [(tag, id)]
        self.ids = []
        self.sfx_parent = None
        self.sfx_depth = None
        self.unmatched_close = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        ident = attrs.get("id")
        if ident:
            self.ids.append(ident)
        if ident == "sfxService":
            self.sfx_parent = self.stack[-1] if self.stack else None
            self.sfx_depth = len(self.stack)
        if tag in self.VOID:
            return
        self.stack.append((tag, ident))

    def handle_startendtag(self, tag, attrs):
        ident = dict(attrs).get("id")
        if ident:
            self.ids.append(ident)

    def handle_endtag(self, tag):
        if tag in self.VOID:
            return
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                return
        self.unmatched_close.append(tag)


class IntegrationTreeTest(unittest.TestCase):
    """整树检查组：只读 result/ 自己的文件，不依赖 src_input，接入树里也能跑。"""

    SFX_IDS = ("sfx-service-style", "sfxService", "sfxTitle", "sfxDot", "sfxPill", "sfxOwn",
               "sfxRows", "sfxMode", "sfxNote", "sfxStart", "sfxStop", "sfxRefresh", "sfxAuto")

    @classmethod
    def setUpClass(cls):
        cls.result_dir = HTML_DIR
        cls.page = cls.result_dir / "xiaoba-monitor.html"
        cls.raw = cls.page.read_text(encoding="utf-8")
        cls.lines = cls.raw.splitlines()

    def test_page_is_under_the_line_budget(self):
        self.assertTrue(self.page.is_file(), "找不到 %s" % self.page)
        self.assertLess(len(self.lines), 2500,
                        "整树硬限：xiaoba-monitor.html 必须严格 < 2500 行（现 %d）" % len(self.lines))

    def test_monitor_js_is_referenced_once_and_ordered(self):
        self.assertEqual(self.raw.count('<script src="/monitor-sfx.js">'), 1,
                         "monitor-sfx.js 必须恰好引用一处")
        sfx = self.raw.find('<script src="/monitor-sfx.js">')
        keypool = self.raw.find('<script src="/monitor-keypool.js">')
        review = self.raw.find('<script src="/monitor-review-center.js">')
        self.assertNotEqual(keypool, -1, "既有的 monitor-keypool.js 引用不得丢")
        self.assertNotEqual(review, -1, "既有的 monitor-review-center.js 引用不得丢")
        self.assertLess(sfx, keypool, "monitor-sfx.js 必须在既有两个外链之前")
        self.assertLess(keypool, review, "既有两个外链的相对顺序不得变")

    def test_service_bar_sits_inside_overview_between_main_and_lower(self):
        overview = self.raw.index('<div class="view" id="viewOverview"')
        nxt = self.raw.find('<div class="view" id="', overview + 10)
        block = self.raw[overview:nxt if nxt != -1 else len(self.raw)]
        main = block.index('<section class="main">')
        bar = block.index('id="sfxService"')
        lower = block.index('<section class="lower">')
        self.assertLess(main, bar, "服务条必须在拓扑/详情（.main）之后")
        self.assertLess(bar, lower, "服务条必须在审计事件流（.lower）之前")
        probe = _DomProbe()
        probe.feed(self.raw)
        self.assertIsNotNone(probe.sfx_parent, "缺少 id=sfxService 的服务条容器")
        self.assertEqual(probe.sfx_parent, ("div", "viewOverview"),
                         "服务条必须是 #viewOverview 的直接子节点（三期门户兼容，不放 Key 池视图内）")

    def test_new_ids_exist_once(self):
        probe = _DomProbe()
        probe.feed(self.raw)
        counts = {}
        for ident in probe.ids:
            counts[ident] = counts.get(ident, 0) + 1
        for ident in self.SFX_IDS:
            self.assertEqual(counts.get(ident, 0), 1, "新增 id 必须存在且唯一：%s" % ident)

    def test_tags_are_balanced(self):
        probe = _DomProbe()
        probe.feed(self.raw)
        self.assertEqual(probe.unmatched_close, [], "出现无匹配的闭合标签")
        self.assertEqual([tag for tag, _ident in probe.stack], [], "有未闭合的标签：%r" % (probe.stack,))
        for tag in ("style", "script", "section", "div", "p", "span", "button"):
            opens = len(re.findall(r"<%s\b" % tag, self.raw, re.I))
            closes = len(re.findall(r"</%s>" % tag, self.raw, re.I))
            self.assertEqual(opens, closes, "<%s> 配平失败：%d 开 / %d 闭" % (tag, opens, closes))


# ---------------------------------------------------------------- 13. DSH 工位比对（依赖 src_input 基准）




# ---------------------------------------------------------------- 14. 同实例 start() 幂等


class StartIdempotencyTest(SfxCase):
    """lead 裁决：只有新的中心生命周期（新实例）或用户明确点启动才允许复位。

    重复调用模块启动钩子 `start()` 属于中心生命周期内的重复事件，绝不能把用户按下的停止意图、
    已经打开的熔断或正在退避的重启偷偷翻回去。
    """

    def test_repeated_start_does_not_undo_user_stop(self):
        self.spy_popen()
        module, _app = self.make_module(mode="follow", restart_delays=(0.05, 0.05),
                                        terminate_timeout=1.0)
        module.start()
        self.wait_status(lambda item: item["state"] == "running", timeout=12.0)
        spawns = self.spawn_count()
        child = self.popen_objects[-1]
        code, payload = self.act("/api/sfx/stop")
        self.assertEqual(code, 200, payload)
        self.assertTrue(self.wait_until(lambda: child.poll() is not None, 8.0),
                        "页面停止必须真的收掉本实例子进程")
        flat = self.status()
        self.assertTrue(flat["manual_stop"])
        self.assertEqual(flat["state"], "stopped")
        # 同一实例再调一次启动钩子：不得翻回停止意图
        module.start()
        time.sleep(0.8)
        again = self.status()
        self.assertTrue(again["manual_stop"], "重复 start() 不得清掉 stop-latch")
        self.assertEqual(again["state"], "stopped")
        self.assertEqual(self.spawn_count(), spawns, "重复 start() 不得偷偷再拉起")
        self.assertGreaterEqual(again["restarts"], 0)
        # 对照：用户明确点启动 → 必须复位并重新拉起
        code, payload = self.act("/api/sfx/start")
        self.assertEqual(code, 200, payload)
        self.assertTrue(self.wait_until(lambda: self.spawn_count() == spawns + 1, 12.0),
                        "用户点启动必须复位并重新拉起（spawn +1）")
        fresh = self.wait_status(lambda item: item["state"] == "running", timeout=12.0)
        self.assertFalse(fresh["manual_stop"], "用户启动后 stop-latch 应复位")

    def test_repeated_start_does_not_close_an_open_circuit(self):
        self.write_scenario("recover")          # 先崩，写入 healthy.flag 后才正常
        self.rebind_port()
        self.spy_popen()
        module, _app = self.make_module(mode="follow", max_fast_failures=1,
                                        restart_delays=(0.05,), fast_failure_seconds=60.0)
        module.start()
        flat = self.wait_status(lambda item: item["state"] == "failed", timeout=15.0)
        self.assertEqual(flat["circuit"], "open")
        spawns = self.spawn_count()
        module.start()
        time.sleep(0.8)
        again = self.status()
        self.assertEqual(again["circuit"], "open", "重复 start() 不得关掉熔断")
        self.assertEqual(again["state"], "failed")
        self.assertEqual(self.spawn_count(), spawns, "熔断打开时重复 start() 必须零 spawn")
        # 对照：用户点启动 = 人工复位，必须能重新拉起
        (self.script_dir / "healthy.flag").write_text("ok", encoding="utf-8")
        code, payload = self.act("/api/sfx/start")
        self.assertEqual(code, 200, payload)
        self.assertTrue(self.wait_until(lambda: self.spawn_count() == spawns + 1, 12.0),
                        "用户点启动必须复位熔断并重新拉起（spawn +1）")
        running = self.wait_status(lambda item: item["state"] == "running", timeout=12.0)
        self.assertEqual(running["circuit"], "closed")


# ---------------------------------------------------------------- 15. 说明行只出一句


class NoteSingleSentenceTest(SfxCase):
    """说明行只允许一句话：不得用「 · 」把两句拼起来，409 只显示具体原因 + 操作提示。"""

    mode = "manual"

    def js(self):
        self.make_module()
        return self.app.dispatch(self._raw("GET", "/monitor-sfx.js")).body.decode("utf-8")

    def test_note_line_is_never_concatenated(self):
        body = self.js()
        self.assertNotIn('" · "', body, "说明行不得用「 · 」拼接两句")
        self.assertNotIn("+ ' · ' +", body)
        self.assertEqual(body.count("el.note.textContent ="), 1,
                         "说明行只能有一处赋值，避免两条同义句轮流覆盖")

    def test_each_copy_is_exactly_one_sentence(self):
        body = self.js()
        for name in ("GUIDE", "STOPPED"):
            start = body.find("const %s = {" % name)
            self.assertNotEqual(start, -1, "缺少 %s 文案表" % name)
            end = body.find("};", start)
            block = body[start:end]
            for line in block.splitlines():
                if '"' not in line or ":" not in line:
                    continue
                value = line[line.index(":") + 1:]
                sentences = [part for part in value.split('"') if part.strip(" ,")]
                text = " ".join(sentences)
                if not text.strip():
                    continue
                self.assertLessEqual(text.count("。"), 1,
                                     "%s 的一条文案只能是一句：%r" % (name, text.strip()))

    def test_stopped_keeps_its_three_causes(self):
        body = self.js()
        for key in ("STOPPED.latch", "STOPPED.follow", "STOPPED.manual"):
            self.assertIn(key, body, "stopped 的三成因文案不得丢：%s" % key)

    def test_conflict_reason_is_shown_without_a_second_sentence(self):
        body = self.js()
        self.assertIn("data.error", body, "409 必须显示后端给出的具体原因")
        error_line = [line for line in body.splitlines() if "data.error" in line and "flash" in line]
        self.assertTrue(error_line, "409 分支应把具体原因写进说明行")
        joined = " ".join(error_line)
        self.assertNotIn('" · "', joined, "409 说明不得再拼第二句")
        self.assertLessEqual(joined.count("。"), 1, "409 说明只允许一句原因 + 操作提示")


# ---------------------------------------------------------------- 16. 产物策略（文件留、活物不留）


class ArtifactHygieneTest(SfxCase):
    """用户 2026-12-16 19:00 指令：每轮产物唯一、留在本工位、不删移旧文件。

    收尾只针对**活的东西**：子进程 terminate/kill、监听 socket close、线程 join、patcher.stop()。
    判断一律用本用例自己登记的句柄/socket，不查系统进程列表、不按端口或名字杀进程。
    """

    scenario = "ok"

    def test_artifacts_are_kept_and_nothing_live_is_left(self):
        self.spy_popen()                             # 登记本用例拉起的子进程，收尾时按句柄判断
        module, _app = self.make_module(mode="follow")
        self.assertTrue(str(self.tmp).startswith(str(ARTIFACT_ROOT)),
                        "夹具必须落在本轮产物根目录里：%s（root=%s）" % (self.tmp, ARTIFACT_ROOT))
        self.assertEqual(Path(str(self.tmp)).parent, ARTIFACT_ROOT,
                         "用例目录必须是产物根的直接子目录（不靠 RUN_STAMP 拼路径）")
        module.start()
        self.wait_status(lambda item: item["state"] == "running", timeout=12.0)
        self.assertTrue(self.popen_objects, "本用例应在产物目录里真拉起过一个子进程")
        child = self.popen_objects[-1]
        # ① 活物收尾（只动本用例登记的 Popen 与 socket）
        module.stop()
        self.assertTrue(self.wait_until(lambda: child.poll() is not None, 8.0),
                        "stop() 之后仍存活的子进程")
        self.assertEqual([item.pid for item in self.popen_objects if item.poll() is None], [],
                         "仍有存活子进程")
        leftover = [item.name for item in threading.enumerate()
                    if item not in self.threads_before and item.is_alive()]
        self.assertEqual(leftover, [], "仍有遗留线程：%r" % (leftover,))
        self.assertTrue(self.port_is_free(4.0), "端口仍被占用")
        # ② 产物目录仍在且非空（本轮起不再删除任何产物）
        self.assertTrue(self.tmp.is_dir(), "产物目录不得被删除")
        self.assertTrue((self.script_dir / "sfx_server.py").is_file(), "合成服务脚本必须留在产物目录里")
        self.assertTrue((self.script_dir / "spawn.log").is_file(), "夹具运行痕迹必须保留")
        self.assertTrue(any(self.tmp.iterdir()), "产物目录不得为空")

    def test_artifact_root_lives_in_tempdir_not_in_any_source_tree(self):
        self.assertTrue(str(ARTIFACT_ROOT).startswith(str(TMP_BASE) + os.sep),
                        "产物根必须落在 tempfile.gettempdir() 下：%s（TMP_BASE=%s）" % (ARTIFACT_ROOT, TMP_BASE))
        self.assertIn(os.sep + "sfx-integ-run-", str(ARTIFACT_ROOT),
                      "产物根必须是本轮唯一目录 sfx-integ-run-*")
        self.assertTrue(ARTIFACT_ROOT.is_dir())
        for tree in (TREE_DIR, ROOT, RESULT_DIR, HTML_DIR):
            self.assertFalse(str(ARTIFACT_ROOT).startswith(str(tree) + os.sep),
                             "产物不得落在源码树里：%s vs %s" % (ARTIFACT_ROOT, tree))


class ArtifactRunDirTest(unittest.TestCase):
    """③ 连续两轮独立调用 → 两个不同的 run-* 目录，且前一轮内容未被改动（文件数 + mtime）。"""

    def self_check_once(self):
        script = Path(__file__).resolve()
        done = subprocess.run([sys.executable, "-I", "-B", str(script), "--selfcheck-artifact"],
                              capture_output=True, text=True, timeout=180)
        self.assertEqual(done.returncode, 0, "selfcheck 子进程失败：%s" % done.stderr[-400:])
        roots = [line.split("=", 1)[1].strip() for line in done.stdout.splitlines()
                 if line.startswith("ARTIFACT_ROOT=")]
        self.assertEqual(len(roots), 1, "selfcheck 必须只打印一行 ARTIFACT_ROOT=：%r" % done.stdout[-400:])
        return Path(roots[0])

    def snapshot(self, root):
        files = sorted(item.name for item in root.iterdir())
        marker = root / "selfcheck.txt"
        return (files, marker.read_text(encoding="utf-8"), marker.stat().st_mtime_ns)

    def test_two_runs_keep_two_distinct_artifact_dirs(self):
        first = self.self_check_once()
        self.assertTrue(first.is_dir(), "第一轮没落盘：%s" % first)
        before = self.snapshot(first)
        self.assertIn("run.json", before[0], "每轮必须落一份 run.json 产物索引")
        second = self.self_check_once()
        self.assertTrue(second.is_dir(), "第二轮没落盘：%s" % second)
        self.assertNotEqual(first, second, "两轮必须落在两个不同的 run-* 目录")
        self.assertEqual(self.snapshot(first), before, "前一轮产物被改动/删除/搬移")
        self.assertIn("run.json", self.snapshot(second)[0])


def _main():
    """跑一轮测试，落 run.json 产物索引，并打印 ARTIFACT_ROOT 供独立复核。"""
    if "--selfcheck-artifact" in sys.argv:
        (ARTIFACT_ROOT / "selfcheck.txt").write_text("artifact-root-ok\n", encoding="utf-8")
        write_run_index(None, outcome="OK")
        print("ARTIFACT_ROOT=%s" % ARTIFACT_ROOT, flush=True)
        return 0
    names = [item for item in sys.argv[1:] if not item.startswith("-")]
    verbosity = 2 if "-v" in sys.argv else 1
    loader = unittest.TestLoader()
    suite = (loader.loadTestsFromNames(names, module=sys.modules[__name__]) if names
             else loader.loadTestsFromModule(sys.modules[__name__]))
    result = unittest.TextTestRunner(verbosity=verbosity).run(suite)
    index = write_run_index(result)
    print("ARTIFACT_ROOT=%s" % ARTIFACT_ROOT, flush=True)
    print("RUN_INDEX=%s" % index, flush=True)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(_main())
