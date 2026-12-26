#!/usr/bin/env python3
"""小八监看中心：入口。

用法：
  python3 xiaoba_monitor.py               直接运行监看中心（前台）
  python3 xiaoba_monitor.py --supervise   带看护运行：监看中心退出或不响应时自动重启（启动脚本用这个）
  python3 xiaoba_monitor.py --supervise --detach
                                          带看护运行并脱离调用方的会话和进程组（启动脚本用）
  python3 xiaoba_monitor.py --selftest    自检：配置、文件、路由、数据库是否就绪，不启动任何服务
  python3 xiaoba_monitor.py --once        打印一次运行总览快照后退出

结构：monitor_core 是内核（HTTP 与安全门禁、进程看护、日志、配置），
monitor_core/modules 下每个文件是一个模块。新增模块在下面 MODULES 里加一行即可。
只监听 127.0.0.1。
"""
import argparse
import json
import os
import signal
import socket
import stat
import sys
import threading
import time
import urllib.request
from pathlib import Path

from monitor_core import VERSION, config as cfg, logs
from monitor_core import lifecycle
from monitor_core.modules.atlas import AtlasModule
from monitor_core.modules.backends import BackendsModule
from monitor_core.modules.director import DirectorModule
from monitor_core.modules.keypool import KeyPoolModule
from monitor_core.modules.localtools import LocalToolsModule
from monitor_core.modules.overview import OverviewModule
from monitor_core.modules.review import FrozenModule, ReviewModule
from monitor_core.modules.sfx import SfxModule
from monitor_core.modules.stage import StageModule
from monitor_core.modules.system import SystemModule
from monitor_core.modules.taskcards import TaskCardsModule
from monitor_core.supervise import Backoff, Breaker, ManagedProcess
from monitor_core.web import App, Context

# 监管 / 直启身份输出词（启停脚本共用）
SUPERVISOR_MATCH = lifecycle.KIND_MATCH
SUPERVISOR_OTHER = lifecycle.KIND_OTHER
SUPERVISOR_UNKNOWN = lifecycle.KIND_UNKNOWN
SUPERVISOR_STALE = lifecycle.KIND_STALE

# 模块注册表：顺序即启动顺序。
# SfxModule 排在最后：跟随模式要拉起本机音效匹配服务，等中心自身先起来再拉起，启动阶段不阻塞。
MODULES = [SystemModule, ReviewModule, FrozenModule, OverviewModule, DirectorModule, LocalToolsModule, StageModule, AtlasModule, KeyPoolModule, BackendsModule, TaskCardsModule, SfxModule]

ROOT = Path(__file__).resolve().parent
RUN_DIR = ROOT / "run"


def build_app(config, logger):
    ctx = Context(config, logger, int(config["port"]))
    app = App(ctx)
    for module_class in MODULES:
        app.register(module_class(ctx))
    from monitor_core.modules.agent_pool import AgentPoolModule
    loader = AgentPoolModule(ctx)
    app.register(loader)
    loader.attach(app)
    return app


def validated_listen_port(value):
    """监看中心对外监听端口：必须是 1..65535 的整数。"""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("monitor.json 的 port 必须是整数，收到 %r" % (value,))
    if not 1 <= value <= 65535:
        raise ValueError("monitor.json 的 port 超出范围 1..65535：%r" % (value,))
    return value


def resolve_listen_port(config_file=None, port_override=None):
    """启停脚本复用的端口解析：显式 --port（含环境变量经脚本传入）> monitor.json > 默认 8799。

    不直接读 XIAOBA_MONITOR_PORT：由启停脚本把环境值转成 --port 再进来，保证校验入口唯一。
    配置不可读或 port 非法（含 0、负数、越界、布尔、非整数）时抛错，供脚本在探测/杀进程前失败。
    """
    overrides = {"port": port_override} if port_override is not None else None
    config = cfg.load(config_file, overrides)
    return validated_listen_port(config["port"])


def port_in_use(port):
    """端口探测只作诊断：有人监听 ≠ 本目录受管进程。"""
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def classify_supervisor_argv(argv, port, root=None):
    return lifecycle.classify_argv(argv, port, Path(root or ROOT), role=lifecycle.ROLE_SUPERVISE)


def classify_supervisor_process(pid, port, root=None):
    return lifecycle.classify_process(pid, port, Path(root or ROOT), role=lifecycle.ROLE_SUPERVISE)


def healthy(port, timeout=3):
    try:
        # 只探测回环地址；默认代理发现会在 macOS 的 fork 后监管进程里调用不安全的系统 API。
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:%d/healthz" % port, timeout=timeout) as response:
            return response.status == 200
    except Exception:
        return False


def make_logger(config, filename="monitor.log"):
    settings = config["log"]
    return logs.setup(cfg.resolve(config, settings["dir"]), settings["max_bytes"], settings["backups"], filename=filename)


# ---------------------------------------------------------------- 直接运行
def serve(config, supervised_child=False):
    port = int(config["port"])
    # 端口探测只诊断冲突；真正归属靠 claim。无法证明端口空闲时仍可能 bind 失败。
    if port_in_use(port):
        print("端口 %d 已被占用：请先关闭占用方或本目录已登记的监看中心（端口探测不能证明归属）。" % port, file=sys.stderr)
        return 2
    token = None
    if not supervised_child:
        # 直接启动：自己登记 serve claim，供关闭脚本按归属停止。
        token, err = lifecycle.acquire_claim(RUN_DIR, ROOT, port, lifecycle.ROLE_SERVE)
        if err is not None:
            code, message = err
            print(message, file=sys.stderr)
            return code
    logger = make_logger(config)
    app = build_app(config, logger)
    httpd = app.server()
    stopping = threading.Event()

    def shutdown(_signum, _frame):
        if not stopping.is_set():
            stopping.set()
            threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    app.start()
    app.ctx.log("core", "monitor started", port=port, version=VERSION, pid=os.getpid(),
                modules=[module.id for module in app.modules])
    print("小八监看中心 v%s：http://127.0.0.1:%d/" % (VERSION, port), flush=True)
    try:
        httpd.serve_forever()
    finally:
        app.stop()          # 先停掉自己拉起的子服务，再退出
        httpd.server_close()
        app.ctx.log("core", "monitor stopped")
        # 仅当 token 仍属本实例时解除；旧实例不得拆掉新所有权。
        if token is not None:
            lifecycle.release_claim(RUN_DIR, token)
    return 0


# ---------------------------------------------------------------- 脱离调用方会话
def detach_from_caller():
    """离开调用方的会话和进程组，调用方的终端或后台命令被整组结束时不跟着退出。

    卡 69：v1.6.12 起启动脚本用 nohup + & 拉起看护进程，仍在调用方的进程组里；
    调用它的终端命令结束时（宿主会整组回收），监看中心被一起关掉，停了约 2 小时。
    先 fork 再 setsid，保证本进程不是进程组组长（组长调 setsid 会 EPERM）；
    第二次 fork 之后不再是会话首进程，不会再拿到控制终端。
    """
    if os.environ.get("XIAOBA_MONITOR_DETACHED") == "1":
        return
    if os.fork() > 0:
        os._exit(0)
    os.setsid()
    if os.fork() > 0:
        os._exit(0)
    os.environ["XIAOBA_MONITOR_DETACHED"] = "1"
    # 标准输入不再连终端；输出是脚本重定向的日志文件时保留，连着终端的改成空设备。
    devnull = os.open(os.devnull, os.O_RDWR)
    os.dup2(devnull, 0)
    for fd in (1, 2):
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                os.dup2(devnull, fd)
        except OSError:
            os.dup2(devnull, fd)
    os.close(devnull)


# ---------------------------------------------------------------- 带看护运行
def supervise(config):
    port = int(config["port"])
    RUN_DIR.mkdir(exist_ok=True)
    # 先按 claim / 原生身份认领；不再仅凭“PID 文件里的数字还活着”。
    token, err = lifecycle.acquire_claim(RUN_DIR, ROOT, port, lifecycle.ROLE_SUPERVISE)
    if err is not None:
        code, message = err
        print(message, file=sys.stderr)
        return code
    # 认领成功后仍用端口探测做冲突诊断；不能证明监听方归属，只拒绝再绑。
    if port_in_use(port):
        lifecycle.release_claim(RUN_DIR, token)
        print("端口 %d 已被占用：请先关闭占用方（端口探测不能证明归属）。" % port, file=sys.stderr)
        return 2
    logger = make_logger(config, "supervisor.log")
    watchdog = config["watchdog"]
    # 子进程是受管 serve；不单独再写 serve claim，归属挂在 supervisor claim 上。
    child = ManagedProcess(
        "monitor", [sys.executable, str(ROOT / "xiaoba_monitor.py"), "--port", str(port), "--supervised-child"],
        logger, cwd=str(ROOT),
        ready=lambda: healthy(port), ready_timeout=30,
        backoff=Backoff(watchdog["backoff_seconds"]),
        breaker=Breaker(watchdog["max_fast_failures"], watchdog["fast_failure_seconds"]),
        output_path=str(cfg.resolve(config, config["log"]["dir"]) / "monitor.out.log"))
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    logs.event(logger, "supervisor", "started", pid=os.getpid(), port=port)
    child.start()
    misses = 0
    try:
        while not stopping.wait(watchdog["health_interval_seconds"]):
            state = child.status()["state"]
            if state == "failed":
                logs.event(logger, "supervisor", "monitor keeps failing; giving up", "error", error=child.last_error)
                return 1
            if state != "running":
                misses = 0
                continue
            # 进程还在但不响应，同样算故障：连续几次探测失败就重启它
            misses = 0 if healthy(port) else misses + 1
            if misses >= watchdog["health_failures_to_restart"]:
                logs.event(logger, "supervisor", "monitor unresponsive; restarting", "warning", misses=misses)
                misses = 0
                child.kill_child()
    finally:
        child.stop()
        # 旧实例 finally 若晚于新实例认领，token 不匹配则不得 unlink。
        lifecycle.release_claim(RUN_DIR, token)
        logs.event(logger, "supervisor", "stopped")
    return 0


# ---------------------------------------------------------------- 自检
def selftest(config):
    checks = []

    def check(name, ok, detail=""):
        checks.append({"check": name, "ok": bool(ok), "detail": str(detail)})

    try:
        app = build_app(config, logs.setup(None))
        check("模块注册", True, "、".join(module.id for module in app.modules))
        check("路由表", len(app.routes) > 0, "%d 条" % len(app.routes))
        for module in app.modules:
            if module.id == "review":
                check("裁决后端脚本", module.script.is_file(), module.script)
                check("AgentOS 配置", module.config_path.is_file(), module.config_path)
            else:
                health = module.health()
                check("模块 %s" % module.id, health.get("status") != "failed", health.get("detail", ""))
        page = cfg.resolve(config, config["page_file"])
        check("页面文件", page.is_file(), page)
        snapshot = app.ctx.modules["overview"].monitor.snapshot()
        check("运行数据可读", not snapshot["system"].get("note"), snapshot["system"].get("note") or "数据库与日志读取正常")
    except Exception as exc:
        check("自检过程", False, repr(exc))
    ok = all(item["ok"] for item in checks)
    print(json.dumps({"ok": ok, "version": VERSION, "checks": checks}, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def main():
    parser = argparse.ArgumentParser(description="小八监看中心")
    parser.add_argument("--config-file", default=None, help="默认读取同目录的 monitor.json（可以没有）")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--supervise", action="store_true", help="带看护运行")
    parser.add_argument("--detach", action="store_true",
                        help="带看护运行时先脱离调用方的会话和进程组（启动脚本用）")
    parser.add_argument("--supervised-child", action="store_true",
                        help=argparse.SUPPRESS)  # 仅监管器拉起子进程时使用；不单独写 serve claim
    parser.add_argument("--resolve-port", action="store_true",
                        help="只解析并打印对外监听端口后退出（启动脚本健康探测与打开页面用）")
    parser.add_argument("--classify-supervisor-pid", type=int, default=None,
                        help="判断该 pid 是否为本目录、--port 所指端口的监管进程；输出 match/other/unknown/stale")
    parser.add_argument("--stop-owned", action="store_true",
                        help="按 lifecycle claim 停止已证明归属的进程；不向无归属监听者发信号")
    parser.add_argument("--preflight-legacy", action="store_true",
                        help="B09：旧裸 supervisor.pid 归属预检，写出 migration.binding.json（不发信号）")
    parser.add_argument("--migration-stop", action="store_true",
                        help="B10：仅按 B09 binding 受控迁移停止（不扩大普通关闭权限）")
    parser.add_argument("--binding-file", default=None,
                        help="B10：migration binding JSON 路径（默认 run/migration.binding.json）")
    parser.add_argument("--close-report", action="store_true",
                        help="B11：公开关闭报告（停止结果与端口状态分离，机器可读 JSON）")
    parser.add_argument("--selftest", action="store_true", help="自检后退出")
    parser.add_argument("--once", action="store_true", help="打印一次运行总览快照后退出")
    args = parser.parse_args()
    if args.classify_supervisor_pid is not None:
        if args.port is None:
            print("无法判断监管进程：缺少 --port", file=sys.stderr)
            return 2
        kind, detail = classify_supervisor_process(args.classify_supervisor_pid, args.port)
        if detail and kind != SUPERVISOR_MATCH:
            print(detail, file=sys.stderr)
        print(kind)
        return 0
    if args.preflight_legacy:
        if args.port is None:
            print("无法预检：缺少 --port", file=sys.stderr)
            return 2
        result = lifecycle.preflight_legacy_migration(RUN_DIR, ROOT, args.port)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get("status") == lifecycle.STATUS_BOUND else 3
    if args.migration_stop:
        if args.port is None:
            print("无法迁移停止：缺少 --port", file=sys.stderr)
            return 2
        bpath = args.binding_file or str(lifecycle.binding_path(RUN_DIR))
        try:
            result = lifecycle.migration_stop(RUN_DIR, ROOT, args.port, bpath)
        except Exception as exc:  # 公开 CLI：任何异常 → 可判定 JSON，不 traceback
            result = {
                "status": "rejected",
                "signals": 0,
                "detail": "migration_stop 失败：%s" % exc,
                "trace": [],
            }
        print(json.dumps(result, ensure_ascii=False))
        if result.get("status") in ("stopped", "already_stopped"):
            return 0
        if result.get("status") in ("rejected", "unknown"):
            return 3
        return 1
    if args.close_report:
        if args.port is None:
            print("无法关闭报告：缺少 --port", file=sys.stderr)
            return 2
        report = lifecycle.close_report(RUN_DIR, ROOT, args.port)
        print(json.dumps(report, ensure_ascii=False))
        if report.get("user_message"):
            stream = sys.stdout if report.get("closed_ok") else sys.stderr
            print(report["user_message"], file=stream)
        return int(report.get("exit_code", 1))
    if args.stop_owned:
        if args.port is None:
            print("无法停止：缺少 --port", file=sys.stderr)
            return 2
        result = lifecycle.stop_owned(RUN_DIR, ROOT, args.port)
        print(json.dumps(result, ensure_ascii=False))
        if result["status"] in ("stopped", "already_stopped"):
            return 0
        if result["status"] in ("conflict", "unknown", lifecycle.STATUS_LEGACY_UNCLAIMED):
            return 3
        return 1
    if args.resolve_port:
        try:
            # args.port 用 is not None：--port 0 必须进校验并拒绝，不能因真假回落到默认 8799。
            print(resolve_listen_port(args.config_file, args.port if args.port is not None else None))
            return 0
        except (OSError, ValueError, json.JSONDecodeError, TypeError) as exc:
            print("无法解析监看中心端口：%s" % exc, file=sys.stderr)
            return 2
    # 同上：显式 None 判断，保留 --port 0 的拒绝语义。
    config = cfg.load(args.config_file, {"port": args.port} if args.port is not None else None)
    # 运行前再校验一次，避免非法 port 拖到 bind 才爆。
    try:
        validated_listen_port(config["port"])
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.selftest:
        return selftest(config)
    if args.once:
        app = build_app(config, logs.setup(None))
        app.ctx.modules["overview"].start()
        print(json.dumps(app.ctx.modules["overview"].monitor.snapshot(), ensure_ascii=False, indent=2, default=str))
        return 0
    if args.supervise:
        if args.detach:
            detach_from_caller()
        return supervise(config)
    return serve(config, supervised_child=args.supervised_child)


if __name__ == "__main__":
    sys.exit(main())
