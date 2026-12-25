"""裁决模块：监看中心自己拥有并看护裁决后端，页面只和监看中心打交道。

裁决后端就是小八AgentOS 自带、经过验收的裁决中心代码（integrations/review-center/server.py），
经 monitor_core/review_backend.py 启动。这里不重写它的任何逻辑：候选版本比对、证据哈希校验、
调用已校验的 AgentOS CLI 写审核、发布与索引校验、待审队列同步到第二大脑，全部仍由它完成，
它自己的来源与 csrf 校验也原样保留。

另有一组“待核对的保留文件”接口（v1.5.5 起）：经验发布失败时，小八把被换下来的原文件留在原处等用户核对。
这里只做两件事：把已安装入口 `xiaoba memory-retained-list` 的结果转给页面；用户在页面上点了某一个文件之后，
对这一个文件调用 `xiaoba memory-retained-resolve`。是否处理、处理哪一个，始终由用户在页面上逐个决定，
监看中心不会自己发起，也不会批量处理。

冻结任务同样只走已安装的 CLI：用只读 state filter 分页，恢复和放弃始终由用户逐个确认。
FrozenModule 放在此受管文件中，使普通 UI 同步即可更新该模块；旧 frozen.py 不需要覆盖。

监看中心负责它的生命周期：
  - 监看中心启动时把它拉起来并持续看护（退出自动重启，反复失败则熔断报障）；
  - 它只监听本机一个每次临时分配的内部端口，没有自己的网页；旧的 8797 地址不再存在；
  - 监看中心被强行结束后重新起来时，会认出并重新接管上一次留下的后端；
  - 监看中心关闭时，后端一并关闭。
  端口监听检测不可用时（找不到 lsof、被拒或超时），认不出上一次留下的后端：不认领、不结束任何进程，
  也不另起一个新后端（避免两个后端同时改写待审队列），只把原因写进健康状态，页面能看到；检测恢复后自动接管。
兼容：如果旧的独立裁决服务（legacy_port，默认 8797）又被别人启动了，就直接使用它，不重复拉起，
避免两个后端同时改写第二大脑的待审队列。
"""
import hashlib
import json
import os
import re
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .. import config as cfg
from ..supervise import Backoff, Breaker, ManagedProcess
from ..web import Route
from . import Module
from .portprobe import LISTENING, UNAVAILABLE, listener_pids

UUID_RE = re.compile(r"^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")


# 保留文件：命令行给出的英文原因，换成给人看的说法；认不出的原样显示
RETAINED_REASONS = (
    ("created the file", "这次发布新建的文件，发布失败后已从原位置撤下"),
    ("staged the file", "这次命令暂存的证据文件，失败后已从原位置撤下"),
    ("newer writer took the live path", "原位置已被别的写入占用，旧内容没有放回"),
    ("not this call's own write", "这个文件不是本次发布写入的，没有放回"),
    ("could not be put back", "旧内容放回原位置失败"),
    ("previous bytes were put back", "旧内容已放回原位置，这是被替换下来的那一份"),
)
RETAINED_OPERATIONS = {"memory.note": "经验笔记", "memory.catalog": "经验目录", "memory.index": "检索索引",
                       "evidence": "暂存证据", "constraint-hold-release": "暂存证据"}
RETAINED_ACTIONS = {"trash": "--trash", "confirm_deleted": "--confirm-deleted"}


def short(value, limit=160):
    text = str(value or "").replace("\n", " ").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _coalesce_inflight(lock, table, key, fn):
    with lock:
        flight = table.get(key)
        owner = flight is None
        if owner:
            flight = [threading.Event(), None, None]
            table[key] = flight
    if owner:
        try:
            flight[1] = fn()
        except BaseException as exc:
            flight[2] = exc
            raise
        finally:
            with lock:
                if table.get(key) is flight:
                    table.pop(key, None)
            flight[0].set()
    else:
        flight[0].wait()
        if flight[2] is not None:
            raise flight[2]
    code, payload = flight[1]
    if isinstance(payload, (dict, list)):
        payload = json.loads(json.dumps(payload, ensure_ascii=False))
    return code, payload


def legacy_port_decision(previous, previous_alive, legacy_alive, probe_warning, manage, script_exists):
    """卡 07 C07-02：把 review.py 的旧端口（默认 8797）分支的判定抽成纯函数，便于反例验证。

    背景与解释（不是错误复用，未证实前不得盲目删除兼容）：
      - 自 v1.5.5 起裁决后端由监看中心拉起在每次临时分配的端口；monitor.json 的
        review.port（默认 8797）只是“旧独立服务端口”，用于发现别人是否又启动了旧服务。
      - 若旧服务确实在 legacy_port 上监听，继续使用它可以避免两个后端同时改写第二大脑
        待审队列导致脑裂；这是为防双写而保留的兼容探测，不是把 8797 当默认后端。
      - 默认态（legacy_port 上没有服务）应走“自己拉起临时端口”；探测不可用时不另起。
    返回动作字符串：adopt / use_legacy / defer_probe / spawn / missing_script / idle。
    """
    if previous and previous_alive:
        return "adopt"
    if probe_warning:
        return "defer_probe"
    if legacy_alive:
        return "use_legacy"
    if manage:
        return "spawn" if script_exists else "missing_script"
    return "idle"


class ReviewModule(Module):
    id, title, kind = "review", "裁决中心", "view"

    def __init__(self, ctx, manage=True):
        super().__init__(ctx)
        settings = ctx.config["review"]
        self.legacy_port = int(settings["port"])      # 旧独立服务的端口，只用于发现“别人又把它启动了”
        self.port = self.legacy_port                  # 当前实际通信的端口；自己拉起时改为临时分配的内部端口
        self.project = Path(ctx.config["agentos_project"])
        self.script = self.project / settings["script"]
        self.launcher = Path(__file__).resolve().parent.parent / "review_backend.py"
        self.python = settings["python"]
        self.start_timeout = int(settings["start_timeout_seconds"])
        self.config_path = cfg.agentos_config_path(ctx.config)
        # 已安装并自带发布校验的小八入口；保留文件的列出与处理只经过它
        self.cli = Path(settings.get("cli") or (Path.home() / ".agents/skills/xiaoba-agentos/scripts/xiaoba"))
        self._retained_lock = threading.Lock()
        self.public_url = "http://127.0.0.1:%d" % ctx.port
        self.manage = manage          # 测试时可关掉，只连接已有后端
        # idle / external（别人启动的旧独立服务，只使用不管理）/ managed（本次由监看中心拉起）
        # / adopted（监看中心上一次运行时拉起、重启后重新接管的）
        self.mode = "idle"
        self.process = None
        self.adopted_pid = None
        self.state_file = cfg.resolve(ctx.config, "run") / "review-backend.json"
        self._stop = threading.Event()
        self._thread = None
        self.probe_warning = ""       # 端口监听检测不可用时的说明，只在健康状态里给人看
        self._cached_csrf = None      # (port, csrf) 仅保存在服务端内存，绝不下发浏览器
        self._read_lock = threading.Lock()
        self._inflight_reads = {}

    @property
    def base(self):
        return "http://127.0.0.1:%d" % self.port

    # ---- 生命周期 ----
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._keep, name="review-keeper", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self.process:
            self.process.stop()
        if self.mode == "adopted" and self.adopted_pid:
            try:
                os.kill(self.adopted_pid, signal.SIGTERM)
            except OSError:
                pass
        if self.mode in ("managed", "adopted"):
            try:
                self.state_file.unlink()
            except OSError:
                pass

    @staticmethod
    def _free_port():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    def _note_unavailable(self, detail, where):
        """检测不可用：记一条可读警告（同一原因只记一次），保留给页面显示。"""
        if self.probe_warning != detail:
            self.ctx.log(self.id, "listener detection unavailable; " + where, "warning", detail=detail)
        self.probe_warning = detail

    def _listener_pid(self, port):
        """port 上的监听进程号：确认没有监听返回 None，有监听返回第一个，检测不可用记警告并返回 None。"""
        state, pids, detail = listener_pids(port)
        if state == UNAVAILABLE:
            self._note_unavailable(detail, "cannot tell who listens on port %d" % port)
            return None
        self.probe_warning = ""
        return pids[0] if pids else None

    def _previous_backend(self):
        """上一次运行时由监看中心拉起、现在仍在监听的后端：返回 (pid, port)，没有则 None。

        端口监听检测不可用时返回 None 并把原因写进 self.probe_warning：不认领——不确定它还在不在。
        """
        self.probe_warning = ""
        try:
            record = json.loads(self.state_file.read_text(encoding="utf-8"))
            pid, port = int(record["pid"]), int(record["port"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        state, pids, detail = listener_pids(port)
        if state == UNAVAILABLE:
            self._note_unavailable(detail, "not adopting a previous backend on port %d" % port)
            return None
        self.probe_warning = ""
        return (pid, port) if state == LISTENING and pids[0] == pid else None

    def _record_backend(self):
        # 等后端真正起来后记下它的进程号与端口，供监看中心重启后认领
        for _ in range(self.start_timeout):
            if self._stop.is_set() or not self.process:
                return
            status = self.process.status()
            if status["pid"] and status["state"] == "running":
                try:
                    self.state_file.parent.mkdir(parents=True, exist_ok=True)
                    self.state_file.write_text(json.dumps({"pid": status["pid"], "port": self.port}), encoding="utf-8")
                except OSError:
                    pass
                return
            time.sleep(1)

    def _alive(self, port=None):
        code, data = (self.call("/api/health", timeout=4) if port is None
                      else self.call("/api/health", timeout=4, port=port))
        if code == 404:
            code, data = (self.call("/api/state", timeout=4) if port is None
                          else self.call("/api/state", timeout=4, port=port))
        if code != 200 or not isinstance(data, dict) or not data.get("ok"):
            return False
        remote_cfg_sha = data.get("config_sha256")
        cfg_path = getattr(self, "config_path", None)
        if isinstance(remote_cfg_sha, str) and remote_cfg_sha and isinstance(cfg_path, Path) and cfg_path.is_file():
            try:
                local_cfg_sha = hashlib.sha256(cfg_path.read_bytes()).hexdigest()
            except OSError:
                return False
            if remote_cfg_sha != local_cfg_sha:
                return False
        return True

    def _spawn(self):
        watchdog = self.ctx.config["watchdog"]
        env = dict(os.environ)
        env.update({"XIAOBA_CONFIG": str(self.config_path), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"})
        log_dir = cfg.resolve(self.ctx.config, self.ctx.config["log"]["dir"])
        log_dir.mkdir(parents=True, exist_ok=True)
        self.port = self._free_port()
        self.process = ManagedProcess(
            "review-backend",
            [self.python, str(self.launcher), "--server-script", str(self.script), "--port", str(self.port),
             "--config", str(self.config_path), "--public-url", self.public_url],
            self.ctx.logger, env=env, cwd=str(Path.home()),
            ready=self._alive, ready_timeout=self.start_timeout,
            backoff=Backoff(watchdog["backoff_seconds"]),
            breaker=Breaker(watchdog["max_fast_failures"], watchdog["fast_failure_seconds"]),
            output_path=str(log_dir / "review-backend.log"))
        self.process.start()
        self.mode = "managed"
        self.ctx.log(self.id, "backend managed by monitor", port=self.port)
        threading.Thread(target=self._record_backend, name="review-pid", daemon=True).start()

    def _keep(self):
        """决定后端从哪来：认领自己上次拉起的 → 使用别人启动的旧独立服务 → 自己拉起。"""
        while not self._stop.is_set():
            if self.mode == "adopted":
                if not self._alive():
                    self.mode, self.adopted_pid = "idle", None
            elif self.mode == "external":
                if not self._alive():
                    self.mode = "idle"
            if self.mode == "idle":
                previous = self._previous_backend()
                previous_alive = bool(previous and self._alive(previous[1]))
                legacy_alive = False if previous_alive else self._alive(self.legacy_port)
                decision = legacy_port_decision(previous, previous_alive, legacy_alive,
                                                self.probe_warning, self.manage, self.script.is_file())
                if decision == "adopt":
                    self.adopted_pid, self.port = previous
                    self.mode = "adopted"
                    self.ctx.log(self.id, "re-adopted backend started by a previous run", pid=previous[0], port=previous[1])
                elif decision == "use_legacy":
                    self.port, self.mode = self.legacy_port, "external"
                    self.ctx.log(self.id, "legacy standalone review service is running; using it", "warning", port=self.port)
                elif decision == "defer_probe":
                    # 端口监听检测不可用：上一次留下的后端可能还在监听，认不出它就绝不另起一个
                    self.ctx.log(self.id, "listener detection unavailable; not starting a backend", "warning",
                                 detail=self.probe_warning)
                elif decision == "missing_script":
                    self.ctx.log(self.id, "backend script missing", "error", script=str(self.script))
                elif decision == "spawn":
                    self._spawn()
            self._stop.wait(10)

    def reset(self):
        if self.process:
            self.process.reset()

    def health(self):
        if self.mode == "external":
            status = {"status": "warn", "mode": "external",
                      "detail": "旧的独立裁决服务（端口 %d）又在运行，当前使用它；停用它后监看中心会自动接管" % self.port}
        elif self.mode == "adopted":
            status = {"status": "ok", "mode": "managed", "detail": "由监看中心运行（重启后重新接管）", "pid": self.adopted_pid}
        elif self.mode == "managed" and self.process:
            info = self.process.status()
            mapped = {"running": "ok", "starting": "starting", "backoff": "warn", "failed": "failed"}.get(info["state"], "warn")
            detail = {"running": "由监看中心运行", "starting": "正在启动（发布校验与第二大脑同步，约需几十秒）",
                      "backoff": "已退出，等待自动重启", "failed": info["error"] or "已停止自动重启"}.get(info["state"], info["state"])
            status = {"status": mapped, "mode": "managed", "detail": detail, "pid": info["pid"],
                      "restarts": info["restarts"]}
        elif not self.script.is_file():
            status = {"status": "failed", "mode": self.mode, "detail": "找不到裁决后端：%s" % self.script}
        else:
            status = {"status": "starting", "mode": self.mode, "detail": "正在连接裁决后端"}
        if self.probe_warning:
            status["detail"] = "%s；%s" % (status["detail"], self.probe_warning)
            status["warning"] = self.probe_warning   # 端口监听检测不可用：页面正文里要看得见
        return status

    # ---- 与后端通信 ----
    def call(self, path, body=None, csrf=None, timeout=10, port=None):
        base = self.base if port is None else "http://127.0.0.1:%d" % port
        headers = {"Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers.update({"Content-Type": "application/json", "Origin": base, "X-Review-CSRF": csrf or ""})
        request = urllib.request.Request(base + path, data=data, headers=headers,
                                         method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                payload = json.loads(exc.read().decode("utf-8"))
            except Exception:
                payload = {"ok": False, "error": "裁决后端返回 HTTP %d" % exc.code}
            return exc.code, payload
        except Exception as exc:
            return 502, {"ok": False, "error": self._unavailable(exc)}

    def _unavailable(self, exc=None):
        health = self.health()
        if health["status"] in ("starting", "warn", "failed"):
            return "裁决后端暂不可用：%s" % health["detail"]
        return "裁决后端没有响应：%s" % short(exc, 120)

    def _coalesced_call(self, key, fn):
        lock = getattr(self, "_read_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._read_lock = lock
            self._inflight_reads = {}
        return _coalesce_inflight(lock, self._inflight_reads, key, fn)

    def _fetch_csrf(self):
        code, state = self.call("/api/state")
        csrf = state.get("csrf") if isinstance(state, dict) else None
        if code == 200 and csrf:
            self._cached_csrf = (self.port, csrf)
            return csrf
        return None

    def _post(self, path, body, timeout):
        cached = getattr(self, "_cached_csrf", None)
        csrf = cached[1] if (cached and cached[0] == self.port) else self._fetch_csrf()
        if not csrf:
            return 502, {"ok": False, "error": "无法连接裁决后端，未提交任何内容"}
        code, result = self.call(path, body=body, csrf=csrf, timeout=timeout)
        current = getattr(self, "_cached_csrf", None)
        if code == 403 and current and current[0] == self.port:
            # 后端重启后 csrf 会轮换；刷新一次新令牌重发，避免因旧缓存误报 403。
            fresh = self._fetch_csrf()
            if fresh and fresh != csrf:
                code, result = self.call(path, body=body, csrf=fresh, timeout=timeout)
        return code, result

    def state(self):
        def load():
            code, data = self.call("/api/state")
            if code == 200 and isinstance(data, dict) and data.get("csrf"):
                self._cached_csrf = (self.port, data["csrf"])
            return code, data

        code, data = self._coalesced_call(("state", self.port), load)
        if isinstance(data, dict):
            data.pop("csrf", None)  # 后端的 csrf 只在服务端使用，不下发给浏览器
        return code, data

    # ---- 路由 ----
    def routes(self):
        return [
            Route("GET", "/api/review/state", lambda req: self.state(), "read"),
            Route("GET", "/api/review/candidate", self.candidate, "read"),
            Route("GET", "/api/review/deliveries", lambda req: self.deliveries(), "read"),
            Route("GET", "/api/review/delivery", self.delivery_get, "read"),
            Route("POST", "/api/review/delivery", self.delivery_post, "write"),
            Route("POST", "/api/review/decisions", self.decisions, "write"),
            Route("POST", "/api/review/sync", self.sync, "write"),
            Route("GET", "/api/review/retained", self.retained, "read"),
            Route("POST", "/api/review/retained/resolve", self.retained_resolve, "write"),
        ]

    def deliveries(self):
        return self.call("/api/deliveries", timeout=25)

    def delivery_get(self, req):
        task_id = req.param("id")
        if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 256:
            return 400, {"ok": False, "error": "任务编号无效"}
        qs = "id=" + urllib.parse.quote(task_id.strip(), safe="")
        ver = req.param("version")
        if isinstance(ver, str) and ver.strip() and len(ver) <= 256:
            qs += "&version=" + urllib.parse.quote(ver.strip(), safe="")
        return self.call("/api/delivery?" + qs, timeout=25)

    def delivery_post(self, req):
        body = req.json()
        if not isinstance(body, dict) or body.get("user_selected") is not True:
            return 400, {"ok": False, "error": "需要本次明确选择交付或撤回"}
        return self._post("/api/delivery", body, timeout=90)

    def candidate(self, req):
        task_id = req.param("id")
        if not UUID_RE.match(task_id):
            return 400, {"ok": False, "error": "候选编号无效"}
        return self._coalesced_call(("candidate", self.port, task_id),
                                    lambda: self.call("/api/candidate?id=" + task_id))

    def decisions(self, req):
        body = req.json()
        items = body.get("items") if isinstance(body.get("items"), list) else []
        # 每条裁决最长约 4 分钟（发布与索引校验），等待上限随条数放宽
        return self._post("/api/decisions", body, timeout=120 + 260 * max(1, min(len(items), 100)))

    def sync(self, req):
        req.json()
        return self._post("/api/sync", {}, timeout=180)

    # ---- 待核对的保留文件 ----
    def _cli(self, args, timeout=90):
        """调用已安装的小八入口，返回 (退出码, 解析后的 JSON 或 None, 出错说明)。"""
        if not self.cli.is_file():
            return None, None, "找不到已安装的小八入口：%s" % self.cli
        try:
            done = subprocess.run([str(self.cli)] + list(args), capture_output=True, text=True,
                                  timeout=timeout, cwd=str(Path.home()))
        except subprocess.TimeoutExpired:
            return None, None, "小八入口在 %d 秒内没有返回" % timeout
        except OSError as exc:
            return None, None, "无法运行小八入口：%s" % short(exc, 120)
        try:
            data = json.loads(done.stdout)
        except ValueError:
            return done.returncode, None, short(done.stderr or done.stdout or "命令没有返回内容", 300)
        return done.returncode, (data if isinstance(data, dict) else None), ""

    def _retained_raw(self):
        code, data, error = self._cli(["memory-retained-list"])
        if data is None or not isinstance(data.get("objects"), list):
            return None, error or "当前版本的小八没有保留文件清单（需要 v1.5.5 或更新）"
        return data, ""

    @staticmethod
    def _retained_item(obj):
        reason = str(obj.get("reason") or "")
        label = next((text for key, text in RETAINED_REASONS if key in reason), reason or "未记录原因")
        missing = obj.get("state") == "record_without_object"
        return {
            "path": obj.get("retained_path"), "originalPath": obj.get("original_path"),
            "exists": not missing,
            "operation": RETAINED_OPERATIONS.get(str(obj.get("operation")), str(obj.get("operation") or "未知")),
            "reason": label, "task": str(obj.get("task_id") or "")[:8], "recordedAt": obj.get("recorded_at"),
            "sizeBytes": obj.get("size_bytes"), "readable": bool(obj.get("readable", True)),
            "problems": [short(p, 200) for p in (obj.get("problems") or [])][:5],
        }

    @staticmethod
    def _pending(obj):
        return isinstance(obj, dict) and obj.get("retained_path") and obj.get("manual_verification", "pending") == "pending"

    def retained(self, req):
        def load_retained():
            data, error = self._retained_raw()
            if data is None:
                return 502, {"ok": False, "error": error}
            items = [self._retained_item(o) for o in data["objects"] if self._pending(o)]
            return 200, {
                "ok": True, "checkedAt": data.get("checked_at"), "items": items, "pending": len(items),
                "enumerationOk": bool(data.get("enumeration_ok", False)),
                "anomalies": [short(a.get("detail") or a.get("kind"), 200) if isinstance(a, dict) else short(a, 200)
                              for a in (data.get("anomalies") or [])][:10],
                "problems": [short(p, 200) for p in (data.get("problems") or [])][:10],
            }

        return self._coalesced_call(("retained", str(self.cli)), load_retained)

    def retained_resolve(self, req):
        body = req.json()
        path, action = body.get("path"), body.get("action")
        if action not in RETAINED_ACTIONS or not isinstance(path, str) or not path:
            return 400, {"ok": False, "error": "请求无效：需要指明一个保留文件和处理方式"}
        with self._retained_lock:   # 一次只处理一个，前一个没结束不接下一个
            data, error = self._retained_raw()
            if data is None:
                return 502, {"ok": False, "error": error}
            # 只接受清单里此刻确实列着、且仍待核对的那一个；页面传来的路径不直接交给命令行
            target = next((o for o in data["objects"] if self._pending(o) and o.get("retained_path") == path), None)
            if target is None:
                return 409, {"ok": False, "error": "这个文件已不在待核对清单里，请刷新后再看"}
            args = ["memory-retained-resolve", RETAINED_ACTIONS[action]]
            if action == "trash" and target.get("dev") is not None and target.get("ino") is not None:
                # 带上清单里看到的文件身份：这期间文件若被换成了别的，命令行会拒绝
                args += ["--expect-dev", str(target["dev"]), "--expect-ino", str(target["ino"])]
            code, result, error = self._cli(args + [path], timeout=120)
            ok = code == 0 and isinstance(result, dict) and result.get("ok") is not False
            self.ctx.log(self.id, "retained object resolved by user" if ok else "retained object resolve refused",
                         "info" if ok else "warning", action=action, name=Path(path).name)
            if ok:
                return 200, {"ok": True, "action": action, "trashPath": result.get("trash_path")}
            detail = error
            if isinstance(result, dict):
                issues = result.get("issues") if isinstance(result.get("issues"), list) else []
                detail = "；".join(str(p) for p in issues[:3]) or result.get("error") or result.get("status") or detail
            return 409, {"ok": False, "error": "没有处理：%s" % short(detail or "命令行拒绝了这次操作", 300)}

    # ---- 给运行总览用的摘要：只有标题、阶段、时间，不带正文与哈希 ----
    def queue_summary(self, ts_text=str):
        out = {"online": False, "items": [], "pending": 0, "byStage": {}, "recentDecisions": []}
        health = self.health()
        out["mode"], out["backend"] = health.get("mode"), health.get("status")

        def load_summary():
            code, data = self.call("/api/summary", timeout=3)
            if code == 404:
                code, data = self.call("/api/state", timeout=3)
                if code == 200 and isinstance(data, dict) and data.get("csrf"):
                    self._cached_csrf = (self.port, data["csrf"])
            return code, data

        code, data = self._coalesced_call(("summary", self.port), load_summary)
        if code != 200 or not isinstance(data, dict):
            out["error"] = short(data.get("error") if isinstance(data, dict) else "", 120)
            out["starting"] = health.get("status") == "starting"
            return out
        out["online"] = True
        stages = {}
        for item in data.get("items") or []:
            if not isinstance(item, dict):
                continue
            stage = item.get("stage") or "?"
            stages[stage] = stages.get(stage, 0) + 1
            out["items"].append({"id": str(item.get("task_id") or "")[:8], "fullId": item.get("task_id"),
                                 "title": short(item.get("title") or item.get("prompt"), 60), "stage": item.get("stage"),
                                 "status": item.get("status"), "statusLabel": item.get("status_label"),
                                 "createdAt": ts_text(item.get("created_at")), "updatedAt": ts_text(item.get("updated_at"))})
        out["pending"], out["byStage"] = len(out["items"]), stages
        reviews = [r for r in (data.get("reviews") or []) if isinstance(r, dict)]
        reviews.sort(key=lambda r: r.get("created_at") or 0, reverse=True)
        out["recentDecisions"] = [{"task": str(r.get("task_id") or "")[:8], "stage": r.get("stage"),
                                   "decision": r.get("decision"), "at": ts_text(r.get("created_at"))} for r in reviews[:5]]
        sync = data.get("sync") if isinstance(data.get("sync"), dict) else {}
        out.update({"total": data.get("total"), "holds": data.get("holds"), "release": data.get("release"),
                    "updated": data.get("updated"), "syncState": sync.get("state"), "syncAt": sync.get("at")})
        return out


_FREEZE_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_FROZEN_CURSOR_RE = re.compile(r"[a-zA-Z0-9_-]{1,768}")
_FROZEN_PAGE_SIZE = 25

# 命令行拒绝恢复时给出的英文原因，换成给人看的说法；认不出的原样显示。顺序即匹配顺序。
_FROZEN_REFUSALS = (
    ("no current healthy probe", "needs_probe",
     "失败的节点还没有在冻结之后重新测试通过。请先到 Agent 池给它点“测试运行”，通过后再回来恢复"),
    ("explicit freeze hash is required", "hash_mismatch", "没有带上冻结哈希"),
    ("freeze hash mismatch", "hash_mismatch", "冻结哈希与当前记录不一致，任务可能已被重新冻结，请刷新后核对"),
    ("task is not frozen", "not_frozen", "这个任务已经不在冻结状态"),
    ("receipt", "evidence_gap", "证据缺口：成功侧的执行回执缺失，或与冻结时不一致"),
    ("snapshot", "evidence_gap", "证据缺口：执行快照在冻结期间发生了变化"),
    ("Agent run is missing", "evidence_gap", "证据缺口：成功侧的运行记录缺失"),
    ("output hash", "evidence_gap", "证据缺口：成功侧的输出与冻结时不一致"),
    ("Provider attempt event", "evidence_gap", "证据缺口：事件记录与冻结时不一致"),
    ("frozen task record", "evidence_gap", "证据缺口：冻结记录本身损坏或被改动"),
)



class FrozenModule(Module):
    id, title, kind = "frozen", "冻结任务", "service"

    def __init__(self, ctx):
        super().__init__(ctx)
        settings = ctx.config["review"]
        # 已安装并自带发布校验的小八入口；与裁决模块用的是同一个
        self.cli = Path(settings.get("cli") or (Path.home() / ".agents/skills/xiaoba-agentos/scripts/xiaoba"))
        self.config_path = cfg.agentos_config_path(ctx.config)   # 默认跟随 Worker，见 config.agentos_config_path
        self._resume_lock = threading.Lock()
        self._read_lock = threading.Lock()
        self._inflight_reads = {}

    def routes(self):
        return [
            Route("GET", "/api/review/frozen", self.listing, "read"),
            Route("POST", "/api/review/frozen/resume", self.resume, "write"),
            Route("POST", "/api/review/frozen/abandon", self.abandon, "write"),
        ]

    # ---- 调用小八入口 ----
    def _cli(self, args, timeout=90):
        """用与 Worker 相同的配置调用已安装的小八入口，返回 (退出码, 解析后的 JSON 或 None, 出错说明)。"""
        if not self.cli.is_file():
            return None, None, "找不到已安装的小八入口：%s" % self.cli
        try:
            done = subprocess.run([str(self.cli), "--config", str(self.config_path)] + list(args),
                                  capture_output=True, text=True, timeout=timeout, cwd=str(Path.home()))
        except subprocess.TimeoutExpired:
            return None, None, "小八入口在 %d 秒内没有返回" % timeout
        except OSError as exc:
            return None, None, "无法运行小八入口：%s" % short(exc, 120)
        try:
            data = json.loads(done.stdout)
        except ValueError:
            return done.returncode, None, short(done.stderr or done.stdout or "命令没有返回内容", 300)
        return done.returncode, (data if isinstance(data, dict) else None), ""

    # ---- 只读页／单项 ----
    def _frozen_read(self, options):
        code, data, error = self._cli(["task-frozen-list", "--json", *options], timeout=20)
        if code == 0 and isinstance(data, dict) and data.get("ok") is True:
            return 200, data
        if isinstance(data, dict):
            if data.get("error_code") == "invalid_page":
                return 400, {"ok": False, "error": short(data.get("error"), 160)}
            if isinstance(data.get("database_schema"), dict):
                error = "小八的数据库需要先迁移，暂时读不到任务"
            elif data.get("error_code") == "query_unavailable":
                error = "暂时无法读取冻结任务，请稍后重新查询。"
        elif code == 2:
            error = "当前小八入口未返回冻结分页，请核对小八和监看中心是否已同步升级。"
        return 502, {"ok": False, "error": error or "小八入口没有返回冻结任务清单"}

    @staticmethod
    def _item(task, health):
        try:
            frozen = json.loads(task.get("freeze_json") or "{}")
        except (ValueError, TypeError, RecursionError):
            frozen = None
        readable = isinstance(frozen, dict) and bool(frozen)
        frozen = frozen if readable else {}
        def elements(key):
            value = frozen.get(key)
            return value if isinstance(value, list) else []

        failures = []
        gates = task.get("failure_health_required")
        entries = elements("failures")
        classified = isinstance(gates, list) and len(gates) == len(entries)
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                continue
            agent = str(entry.get("agent") or "")
            failures.append({
                "agent": agent or "未知", "failureClass": str(entry.get("failure_class") or ""),
                "error": short(entry.get("error"), 300),
                "outputBudget": entry.get("output_limit_exhausted") is True,
                # 探测记录与本项是否要求探测分开显示，恢复时由核心重验。
                "probe": health.get(agent) or "none",
                **({"healthRequired": gates[index]}
                   if classified and type(gates[index]) is bool else {}),
            })
        completed = [str(run.get("agent")) for run in elements("completed_runs")
                     if isinstance(run, dict) and run.get("agent")]
        receipts = [r for r in elements("execution_receipts") if isinstance(r, dict)]
        task_id = str(task["id"])
        return {
            "id": task_id, "shortId": task_id[:8], "title": short(task.get("prompt"), 80) or "（没有标题）",
            "status": task.get("status"), "legacy": task.get("status") == "resume_ready",
            "frozenAt": frozen.get("frozen_at") or task.get("updated_at"),
            "failureClass": str(task.get("failure_class") or frozen.get("failure_class") or ""),
            "failures": failures, "succeeded": completed,
            "hasReceipt": bool(receipts), "receipts": len(receipts),
            "freezeHash": str(task.get("freeze_hash") or ""),
            "resumeGeneration": int(task.get("resume_generation") or 0),
            "problem": ("冻结回执详情超出页面展示上限，原记录仍保留；操作时小八仍会校验"
                        if task.get("details_limited") else
                        "" if readable else "冻结记录读不出来，命令行多半会拒绝恢复"),
        }

    def listing(self, req):
        limit = req.param("limit", str(_FROZEN_PAGE_SIZE))
        cursor = req.param("cursor")
        if (not re.fullmatch(r"[0-9]{1,3}", limit) or not 1 <= int(limit) <= 100
                or cursor and not _FROZEN_CURSOR_RE.fullmatch(cursor)
                or any(len(req.query.get(name, [])) > 1 for name in ("limit", "cursor"))):
            return 400, {"ok": False, "error": "冻结任务分页参数无效；请回到第一页。"}
        options = ["--limit", limit]
        if cursor:
            options += ["--cursor", cursor]
        lock = getattr(self, "_read_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._read_lock = lock
            self._inflight_reads = {}
        code, data = _coalesce_inflight(
            lock, self._inflight_reads,
            ("frozen", str(self.cli), str(self.config_path), limit, cursor or ""),
            lambda: self._frozen_read(options),
        )
        if code != 200:
            return code, data
        rows, total, after = data.get("tasks"), data.get("total"), data.get("next_cursor")
        health_rows = data.get("agent_health")
        if (not isinstance(rows, list) or len(rows) > int(limit) or type(total) is not int or total < len(rows)
                or type(data.get("complete")) is not bool or data["complete"] != (len(rows) == total)
                or not isinstance(health_rows, list) or
                any(not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"] for row in rows)
                or after is not None and (not isinstance(after, str) or not _FROZEN_CURSOR_RE.fullmatch(after)
                                          or not rows or data["complete"])):
            return 502, {"ok": False, "error": "小八入口返回的冻结任务分页不完整，暂时不能确认任务数量。"}
        health = {str(row.get("agent_name")): str(row.get("status")) for row in health_rows
                  if isinstance(row, dict)}
        items = [self._item(row, health) for row in rows]
        return 200, {"ok": True, "items": items, "count": len(items), "complete": data["complete"],
                     "total": total, "nextCursor": after}

    # ---- 恢复：一次一个，必须带页面上显示的那个冻结哈希 ----
    @staticmethod
    def _refusal(result, error):
        raw = str(result.get("error") or "") if isinstance(result, dict) else ""
        for key, kind, label in _FROZEN_REFUSALS:
            if key in raw:
                return kind, label
        if isinstance(result, dict) and raw and raw.strip("'\"") == str(result.get("task_id") or ""):
            return "not_found", "小八里找不到这个任务"
        return "blocked", short(raw or error or "命令行拒绝了这次恢复", 300)

    def abandon(self, req):
        """放弃一个冻结任务：同样一次一个、带页面上显示的冻结哈希，由命令行结束任务。"""
        return self._act(req, "task-abandon", "放弃",
                         lambda result: result.get("status") == "failed" and result.get("abandoned") is True)

    def resume(self, req):
        return self._act(req, "task-resume", "恢复", lambda result: result.get("status") == "retry")

    def _act(self, req, command, verb, succeeded):
        body = req.json()
        task_id, freeze_hash = body.get("taskId"), body.get("freezeHash")
        if any(key in body for key in ("items", "tasks", "taskIds")) or isinstance(task_id, (list, dict)):
            return 400, {"ok": False, "error": "一次只能%s一个任务" % verb}
        if (not isinstance(task_id, str) or not 0 < len(task_id) <= 128
                or any(ord(ch) < 32 or ch == "\x7f" for ch in task_id)):
            return 400, {"ok": False, "error": "请求无效：需要指明一个任务"}
        if not isinstance(freeze_hash, str) or not _FREEZE_HASH_RE.fullmatch(freeze_hash):
            return 400, {"ok": False, "error": "请求无效：需要带上页面上显示的冻结哈希"}
        if not self._resume_lock.acquire(blocking=False):   # 前一个没结束不接下一个
            return 409, {"ok": False, "kind": "busy", "error": "上一个操作还没有结束，请等它返回后再操作"}
        try:
            code, current = self._frozen_read(["--task-id="+task_id])
            if code != 200:
                return code, current
            # Direct read by the exact task id, independent of the visible page.
            # The write command revalidates status, hash and evidence atomically.
            if "task" not in current or current["task"] is not None and (
                    not isinstance(current["task"], dict) or current["task"].get("id") != task_id):
                return 502, {"ok": False, "error": "小八入口没有返回所指明的冻结任务。"}
            target = current["task"]
            if target is None:
                return 409, {"ok": False, "kind": "not_frozen", "error": "这个任务已不在冻结清单里，请刷新后再看"}
            if str(target.get("freeze_hash") or "") != freeze_hash:
                return 409, {"ok": False, "kind": "hash_mismatch",
                             "error": "冻结哈希与当前记录不一致，任务可能已被重新冻结，请刷新后核对"}
            task_arg = target["id"]
            argv = ([command, "--freeze-hash", freeze_hash, "--", task_arg] if task_arg.startswith("-")
                    else [command, task_arg, "--freeze-hash", freeze_hash])
            code, result, error = self._cli(argv, timeout=120)
            ok = code == 0 and isinstance(result, dict) and succeeded(result)
            self.ctx.log(self.id, "frozen task %s by user: %s" % (command, "done" if ok else "refused"),
                         "info" if ok else "warning", task=task_id[:8])
            if ok and command == "task-abandon":
                return 200, {"ok": True, "status": "failed", "taskId": task_id, "abandoned": True, "result": result}
            if ok:
                return 200, {"ok": True, "status": "retry", "taskId": task_id,
                             "resumeGeneration": result.get("resume_generation"),
                             "resumedFrom": result.get("resumed_from"),
                             "outputBudgetExhausted": result.get("output_budget_exhausted") is True,
                             "warning": result.get("warning") or "", "result": result}
            kind, label = self._refusal(result, error)
            return 409, {"ok": False, "kind": kind, "error": "没有%s：%s" % (verb, label), "result": result,
                         "detail": "" if result else short(error, 300)}
        finally:
            self._resume_lock.release()
