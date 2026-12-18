"""音效匹配服务模块：把本机 9878 的 SFX 服务接进监看中心的启停与健康探测。

以前这个服务只能由用户自己在终端里拉起来，监看中心完全看不见它：端口被别的程序占了、
索引是空的、服务起了但没就绪，页面上没有一处能看见，也没有一处能安全地开和关。
接进来之后守三条规矩：

1. **只认 `GET http://127.0.0.1:<port>/readyz` 一个接口**，判定严格到 `service` 版本号。
   陌生程序就算占着同一个端口也不算"我们的服务"（identity=foreign → state=conflict）；
   匹配和反馈接口（/match、/feedback）一次都不调用，素材、日志、配置也都不碰。
2. **中心只结束自己 `Popen` 起来、并且还能证明活着的那一个子进程。** 端口归属拿不准
   （portprobe 三态里的 UNAVAILABLE）就一律禁操控：宁可页面上写"检测不可用"，也不猜，
   更不按端口或进程名去找、去杀任何外部进程。外部启动的同名服务只读展示，不接管。
3. **不做启动风暴，也不拖住中心。** 用户手动停止之后，本次中心生命周期内不再自动拉起；
   反复"起来没多久就退出"按熔断停下来等人工处理；空索引（db_rows=0）不算失败、不重启。

生产取值由 `ctx.config["root"]`（监看中心自己的目录，形如 `<私人助理>/工具/小八监看`）推导，
解释器走既有的 `<私人助理>/.runtime/venvs/core/bin/python`，以 `-I -B` 执行
`<私人助理>/AI视频管线/scripts/sfx_server.py`。这些值一律不来自请求，也**不回落到环境变量**；
测试与灰度只走 `ctx.config["sfx"]` 这一个隔离注入参数。
"""
import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from ..supervise import Backoff, Breaker
from ..web import Response, Route
from . import Module
from .portprobe import CLEAR, LISTENING, UNAVAILABLE, listener_pids

SERVICE_ID = "sfx-match-v3"
DEFAULT_PORT = 9878
HOST = "127.0.0.1"          # 固定回环地址：永不来自请求，也不来自配置
PYTHON_ARGS = ("-I", "-B")  # 隔离模式启动；服务自己把脚本目录插进 sys.path

# 探测结果（内部）：/readyz 的判定按严格程度分五档
PROBE_MATCH = "match"              # service/ready/db_rows 全部合格且 db_rows > 0
PROBE_EMPTY = "empty"              # 身份正确但索引为空
PROBE_PENDING = "pending"          # 身份正确但 ready 不是 True（还在启动里）
PROBE_FOREIGN = "foreign"          # 有响应但身份不符：错 service、字段非法、非 200、重定向、超限
PROBE_UNREACHABLE = "unreachable"  # 连不上、超时、被拒

# 状态 → /api/health 用的映射（契约 §1.3）
HEALTH_MAP = {"running": "ok", "starting": "starting", "stopped": "ok", "empty": "warn",
              "external": "warn", "conflict": "warn", "unknown": "warn",
              "unconfigured": "warn", "failed": "failed"}
# 这四种要进页面正文提示条：运行环境缺失、端口归属不明或被别人占着，
# 光有标签上的悬浮提示不够，必须在正文里说清楚为什么不能操控
WARNING_STATES = ("unknown", "external", "conflict", "unconfigured")
# 禁操控的状态：外部实例/陌生占口/探测未知/运行环境缺失，中心一律不接管
# （failed 不在其中：它是本实例自己的熔断，页面上要点「启动」才能人工复位）
LOCKED_STATES = ("unknown", "external", "conflict", "unconfigured")

# 白名单化的对外说明：detail 只从这里出，绝不拼异常原文、路径、环境
D_STOPPED = "服务未运行，端口空闲，可以启动。"
D_STARTING = "服务正在启动，等待 /readyz 就绪。"
D_RECOVERING = "服务曾就绪，当前探测尚未恢复。若持续无响应，请点「停止」，待停止后再点「启动」。"
D_BUSY = "上一次操作尚未完成，请刷新状态后重试。"
D_SHUTDOWN = "监看中心已关闭，无法启动服务。"
D_RESTARTING = "等待自动重启（已重启 %d/%d 次，异常退出 %d 次）。可点「取消重启」保持停止。"
D_RESTART_LIMIT = "异常退出已达补拉上限（%d 次），不再自动重启；确认原因后可点「启动」复位。"
D_RUNNING = "服务运行中，由本监看中心拉起。"
D_EMPTY = "服务已就绪，但音效索引为空（0 条）：匹配会全部落空，索引建好后自动恢复显示。"
D_EXTERNAL = "端口 %d 上已有同名服务在运行（不是本监看中心拉起的），只读展示，不接管也不关闭。"
D_CONFLICT = "端口 %d 上的服务身份不符（不是本服务的 v3 接口），已拒绝接管。"
D_UNKNOWN = "本机监听检测不可用，无法确认端口归属，已暂停操控。"
D_FAILED = "服务连续启动失败，已熔断并停止自动重启；确认原因后手动点启动可复位。"
D_UNCONFIGURED = "运行环境缺失：本机音效匹配服务的解释器或服务脚本不存在（或不可执行），已禁用启动。"
D_STOP_FAILED = "服务未能在限定时间内停止，仍在运行；已保留进程句柄，请人工确认后重试。"
# manual 模式：用户点启动拉起的进程崩了，不属于"服务反复失败"，也不该占熔断 ——
# 手动模式的约定就是"谁点起来谁负责"，看护线程只如实回报，等用户再点
D_MANUAL_EXIT = "手动启动的进程已退出：手动模式不自动重启，可再点启动。"
D_SUPERSEDED = "更早的启停请求已被后一次被受理的操作取代，本次未执行。"
D_BAD_PORT = "配置无效：注入的端口号不合法，已禁用启动（绝不回落到真实端口）。"
D_BAD_CONFIG = "配置无效：监看注入的 sfx 不是对象，已禁用启动（绝不回落到真实端口）。"

# 环境白名单：只给这几项，凭据、代理、Key 一概不继承
CHILD_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
CHILD_LANG = "en_US.UTF-8"

_DEFAULTS = {
    "mode": "follow",
    "ready_timeout": 12.0,
    "probe_timeout": 0.8,
    "cache_ttl": 2.0,
    "restart_delays": (2.0, 5.0, 15.0, 60.0),
    "max_restarts": 2,
    "max_fast_failures": 3,
    "fast_failure_seconds": 180.0,
    "terminate_timeout": 5.0,
    "max_health_bytes": 8192,
    # 端口归属核对是同步探测，必须短：lsof 卡住不能把中心启动或一次 GET 拖住
    "lsof_timeout": 1.0,
}
MODES = ("follow", "manual")
_ABSENT = object()   # 区分"没给这个键"与"给了 null/非法值"

# 页面脚本正文（由 lead 从 ui 的最终产物合入，随本文件走，不落磁盘文件）
MONITOR_JS = r"""/* 音效匹配服务条（监看中心模块 sfx，本机 9878）：由 GET /monitor-sfx.js 提供，只在「运行总览」内生效。
   页面令牌必须在解析期捕获进本闭包：/monitor-review-center.js 加载时会置 hosted 并移除页面令牌 meta，
   所以 hosted 只能惰性读取、初始化只能放到 DOMContentLoaded。令牌只进 X-Xiaoba-Token 请求头，
   绝不写进 DOM 文本、title 或控制台；这里只访问监看中心自己的 api/sfx/*，不直连 9878。 */
(() => {
  "use strict";
  const meta = document.querySelector('meta[name="xiaoba-page-token"]');
  const pageToken = meta && meta.content ? meta.content : "";   // 解析期捕获，私有闭包，不挂全局

  const LABEL = {running:"运行中", empty:"索引为空", starting:"启动中", stopped:"已停止",
                 external:"外部实例", conflict:"端口被其他程序占用", unknown:"监听检测不可用",
                 unconfigured:"运行环境缺失", failed:"启动失败已熔断"};
  const TONE  = {running:"ok", starting:"busy", empty:"warn", external:"warn", unknown:"warn",
                 conflict:"warn", unconfigured:"warn", failed:"error", stopped:"idle"};
  const OWNER = {self:"本监看中心拉起", external:"外部实例", none:"无", unknown:"未知"};
  const GUIDE = {
    stopped:"服务已停止：本次中心生命周期内不会再自动拉起，需要时点「启动」。",
    starting:"已拉起本机子进程，正在等待 /readyz 就绪。",
    running:"只读探测通过，音效匹配服务可用。",
    empty:"进程已就绪，但音效索引为空：补齐索引后自动转正常，不重复重启。",
    external:"端口上的同名服务不是本监看中心启动的：只读展示，不接管、不停止。",
    conflict:"端口被其他程序占用，已拒绝接管：只结束本监看中心自己拉起的进程，不动外部程序。",
    unknown:"本机监听检测不可用，无法判断端口归属：不再自动启停，只保留对自有进程的停止。",
    unconfigured:"运行环境缺失，暂不能启动本机音效匹配服务；请先补齐本机运行环境。",
    failed:"反复启动失败已熔断，自动重启已停止：确认原因后可再点「启动」复位重试。"
  };
  // stopped 有三种成因，按契约 §1.2 的 manual_stop / mode / desired 快照字段区分；字段缺失回落中性文案。
  const STOPPED = {
    latch:"已停止：本次中心生命周期内不会再自动拉起，需要时点「启动」。",
    follow:"未运行：中心启动时按跟随模式自动拉起；等待中。",
    manual:"未运行：手动模式，只由本页按钮启停。",
    neutral:"服务当前未运行：可点「启动」由监看中心拉起并看护。"
  };
  const LOST = "与监看中心失联，状态未知：已清掉上次读到的绿灯与条数，暂停启停。";
  const OFFLINE = "需要本机监看服务：请从本机监看中心页面打开本页。";

  let status = null, lost = false, busy = false, flash = "", seen = null, seq = 0, auto = true;

  const byId = id => document.getElementById(id);
  const el = {dot:byId("sfxDot"), pill:byId("sfxPill"), own:byId("sfxOwn"), rows:byId("sfxRows"),
              mode:byId("sfxMode"), note:byId("sfxNote"), start:byId("sfxStart"), stop:byId("sfxStop"),
              refresh:byId("sfxRefresh"), auto:byId("sfxAuto"), view:byId("viewOverview")};
  if(!el.dot || !el.pill || !el.own || !el.rows || !el.mode || !el.note || !el.start || !el.stop ||
     !el.refresh || !el.auto || !el.view) return;

  const hosted = () => document.documentElement.dataset.hosted === "1";   // 惰性：外链加载后才置位
  const overview = () => (typeof Tabs !== "undefined" && Tabs && Tabs.current) ? Tabs.current === "overview" : !el.view.hidden;
  const light = st => TONE[st] || "idle";
  const count = v => (typeof v === "number" && isFinite(v) && Math.floor(v) === v && v >= 0) ? String(v) : "—";
  const stoppedNote = s => {
    if(s.manual_stop === true) return STOPPED.latch;
    if(s.mode === "follow" && s.desired === false) return STOPPED.follow;
    return s.mode === "manual" ? STOPPED.manual : STOPPED.neutral;
  };
  // failed 有两种成因：快退熔断（circuit open）沿用原标签与正文；仅慢退到重启配额耗尽（circuit closed 且 restart_quota_left === 0）才显示「已达重启上限」，无 detail 时正文改用上限句；detail 始终优先，字段缺失或未知值一律回落原样。
  const quotaSpent = s => s.circuit === "closed" && s.restart_quota_left === 0;
  const QUOTA_NOTE = "已达重启上限：自动重启已停止，确认原因后可再点「启动」复位重试。";
  const failedLabel = s => quotaSpent(s) ? "已达重启上限" : LABEL.failed;
  // 说明行只出一句：拒绝回显优先，其次 stopped 三成因，再次后端具体说明 detail，最后才回落状态导向句。
  const noteFor = (st, s) => {
    if(flash) return flash;
    if(st === "stopped") return stoppedNote(s);
    if(typeof s.detail === "string" && s.detail) return s.detail;
    if(st === "failed" && quotaSpent(s)) return QUOTA_NOTE;
    return GUIDE[st] || "已读取本机监看中心返回的状态。";
  };
  function setLight(tone, text){
    el.dot.className = "dot " + tone + (tone === "ok" ? " live" : "");
    el.pill.className = "pill " + tone;
    el.pill.textContent = text;
  }
  const waiting = s => s.state === "starting" && s.ownership === "none" && s.pid === null &&
    s.controllable === true && s.desired === true && s.manual_stop === false &&
    Number.isInteger(s.exits) && s.exits > 0 && s.mode === "follow";
  const canStop = s => (s.ownership === "self" && Number.isInteger(s.pid)) || waiting(s);
  const recovering = s => s.state === "starting" && s.ownership === "self" && Number.isInteger(s.pid) &&
    typeof s.detail === "string" && s.detail.startsWith("服务曾就绪");
  function paint(){
    const s = status || {};
    const st = !hosted() || lost ? "" : (typeof s.state === "string" ? s.state : "");
    if(st !== seen){ flash = ""; seen = st; }
    if(!hosted())   setLight("idle", "未连接");
    else if(lost)   setLight("error", "失联");
    else if(!st)    setLight("idle", "读取中");
    else if(recovering(s)) setLight("warn", "等待恢复");
    else if(waiting(s)) setLight("busy", "等待重启");
    else            setLight(light(st), st === "failed" ? failedLabel(s) : (LABEL[st] || "未知状态"));
    const fresh = !!st && !lost;
    el.own.textContent  = fresh ? (OWNER[s.ownership] || "未知") : "—";
    el.rows.textContent = fresh ? count(s.db_rows) : "—";
    el.mode.textContent = fresh ? (s.mode === "manual" ? "手动" : s.mode === "follow" ? "跟随" : "—") : "—";
    el.note.textContent = !hosted() ? OFFLINE : lost ? LOST : !st ? "正在读取音效匹配服务状态…" : noteFor(st, s);
    const ready = hosted() && !lost && !busy && !!st;
    el.start.disabled = !(ready && s.controllable === true && (st === "stopped" || st === "failed"));
    el.stop.disabled  = !(ready && canStop(s));
    el.stop.textContent = fresh && waiting(s) ? "取消重启" : "停止";
    el.refresh.disabled = !hosted() || busy;
    el.auto.disabled = !hosted();
    el.auto.setAttribute("aria-pressed", auto ? "true" : "false");
    el.auto.textContent = auto ? "自动刷新" : "自动刷新已关";
  }
  async function load(){
    if(!hosted()) return;
    const mine = ++seq;
    try{
      const res = await fetch("api/sfx/status", {cache:"no-store"});
      if(mine !== seq) return;
      if(!res.ok) throw new Error("status");
      const data = await res.json();
      if(mine !== seq) return;
      const s = data && data.status ? data.status : data;
      if(!s || typeof s.state !== "string") throw new Error("payload");
      status = s; lost = false;
    }catch(err){
      if(mine !== seq) return;
      status = null; lost = true;
    }
    paint();
  }
  async function act(kind){
    if(!hosted() || busy) return;
    const s = status || {};
    if(kind === "start" && !(s.controllable === true && (s.state === "stopped" || s.state === "failed"))) return;
    if(kind === "stop" && !canStop(s)) return;
    if(!pageToken){ status = null; lost = true; paint(); return; }
    busy = true; paint();
    try{
      const res = await fetch("api/sfx/" + kind, {method:"POST", cache:"no-store",
        headers:{"Content-Type":"application/json", "X-Xiaoba-Token":pageToken}, body:"{}"});
      const data = await res.json().catch(() => null);
      if(!res.ok && data && typeof data.error === "string") flash = "操作被拒绝：" + data.error;
    }catch(err){
      status = null; lost = true;
    }finally{
      busy = false;
      await load();          // 成败都重新读一次权威状态
    }
  }
  function tick(){
    if(auto && hosted() && !document.hidden && overview()) load();
  }
  function init(){
    paint();
    if(hosted()) load();
  }
  el.start.addEventListener("click", () => act("start"));
  el.stop.addEventListener("click", () => act("stop"));
  el.refresh.addEventListener("click", () => { flash = ""; load(); });
  el.auto.addEventListener("click", () => { auto = !auto; paint(); if(auto) load(); });
  document.addEventListener("visibilitychange", tick);
  if(typeof Tabs !== "undefined" && Tabs && typeof Tabs.onChange === "function") Tabs.onChange(name => { if(name === "overview") tick(); });
  setInterval(tick, 10000);
  if(document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();"""


def _cfg(config, key, default=None):
    """按前驱习惯读配置；配置不是映射或缺键时给默认，不抛。"""
    try:
        return config[key]
    except (KeyError, TypeError, IndexError):
        return default


def _number(value, low, high, default):
    """只接受真正的数值（bool 不算），越界或 NaN 回落默认。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    if not (low <= value <= high):
        return default
    return float(value)


def _integer(value, low, high, default):
    """同上，整数用。bool 冒充 int 在这里必须被拒（True 不是端口号）。"""
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value if low <= value <= high else default


def _text(value):
    """可注入的字符串（路径、lsof 覆盖）：只去空白、拒空串和内嵌 NUL。"""
    if isinstance(value, Path):
        value = str(value)
    if not isinstance(value, str):
        return ""
    value = value.strip()
    return "" if "\x00" in value else value


def _delays(value):
    """退避间隔序列：逐项夹到 0.05..3600 秒，非数值丢掉；空序列回落默认。"""
    if isinstance(value, (str, bytes)) or value is None:
        return tuple(_DEFAULTS["restart_delays"])
    try:
        items = list(value)
    except TypeError:
        return tuple(_DEFAULTS["restart_delays"])
    out = []
    for item in items:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            continue
        if not (0.0 <= item <= 3600.0):
            continue
        out.append(max(0.05, float(item)))
    return tuple(out) or tuple(_DEFAULTS["restart_delays"])


def _now():
    """唯一的时间源：寿命、就绪超时、补拉排期全用它（默认 monotonic）。

    测试可以 `mock.patch.object(sfx, "_now", ...)` 把 181 秒慢退压成瞬间；
    `updated_at`/`since` 这些给人看的时间戳仍走墙上时间 `time.time()`，两者不混用。
    """
    return time.monotonic()


class _RejectRedirect(urllib.request.HTTPRedirectHandler):
    """探测绝不跟随重定向：把 3xx 交回调用方判成"身份不符"，不顺着跳去别处。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None   # 交回 urllib 抛 HTTPError，由 _probe_readyz 判为 foreign


class SfxModule(Module):
    id, title, kind = "sfx", "音效匹配", "service"

    # 动作锁的等待上限：拿不到就按"已有动作在途"处理，绝不让一次点击排出一串副作用
    ACTION_WAIT = 3.0
    # 端口被别人占着 / 探测不可用时，后台复查的节奏（拉长，避免启动风暴）
    RECHECK_OTHER = 15.0
    RECHECK_UNKNOWN = 10.0
    TICK = 0.5
    IDLE_TICK = 3.0

    def __init__(self, ctx):
        super().__init__(ctx)
        self._lock = threading.Lock()          # 只保护内存状态，绝不夹带 I/O
        self._action_lock = threading.Lock()   # 串行化开/关（spawn、terminate）
        self._refresh_lock = threading.Lock()  # 状态探测 single-flight
        self._wake = threading.Event()         # 叫醒看护线程（人工动作/中心卸载）
        self._shutdown = threading.Event()     # 中心卸载
        self._thread = None
        self._child = None
        self._child_started_at = 0.0
        self._ready_seen = False
        self._desired = False
        self._manual_stop = False
        self._manual_exit = False   # manual 模式下进程自己退出（不重启、不占熔断）
        self._restart_at = 0.0
        self._restarts = 0          # 实际发出的补拉次数（首次自动启动、被中止的尝试都不算）
        self._exits = 0             # 记账的异常退出次数（与 restarts 分开，页面不许混报）
        self._quota_used = 0            # 已扣减的额度（退出记账时扣，驱动上限与 restart_quota_left）
        self._first_launch = True       # 下一次拉起算「首次/用户显式启动」，不计入补拉次数
        self._quota_exhausted = False   # 补拉额度已耗尽：状态报 failed，不再排期
        self._last_exit = None
        self._state = "stopped"
        self._since = time.time()
        self._cache = None
        self._cache_at = 0.0
        self._opener = None
        self.settings, self.config_notes = self._read_settings()
        self._backoff = Backoff(self.settings["restart_delays"])
        self._breaker = Breaker(self.settings["max_fast_failures"], self.settings["fast_failure_seconds"])
        # 最近一次停止尝试是否失败（SIGKILL 后仍活）：失败时绝不丢句柄、绝不回报"已停止"
        self._stop_failed = False
        # start() 只在本实例第一次调用时初始化状态；重复调用必须幂等（见 start()）
        self._started = False
        # 意图序号：由 _lock 保护。任何一次"被受理的意图写入"都推进一格；动作请求在探测
        # （_refresh 是真实 I/O，可能超过 ACTION_WAIT）之前先记下观察值，落账时序号比较、
        # 推进与该次意图/复位写入共用同一个 `_lock` 临界区 —— 序号变了就说明期间有更晚的
        # 意图先被受理，本次是过期请求（见 _commit_intent）。
        self._intent_seq = 0

    # ---------------------------------------------------------------- 日志
    def _log(self, msg, level="info", **fields):
        try:
            self.ctx.log(self.id, msg, level, **fields)
        except Exception:
            pass   # 日志坏了不能影响服务状态，也不能把异常抛给内核

    # ---------------------------------------------------------------- 配置
    def _read_settings(self):
        """推导生产取值；`ctx.config["sfx"]` 是唯一的隔离注入开关，绝不读环境变量。"""
        notes = []
        raw = _cfg(self.ctx.config, "sfx", None)
        # 「没给 sfx」= 生产缺省（推导 root、端口 9878）；「给了但不是对象」= 配置写坏了，
        # 必须显式拒绝，不能悄悄按生产缺省去碰真实服务。
        sfx_shape_invalid = raw is not None and not isinstance(raw, dict)
        if isinstance(raw, dict):
            injected = raw
        else:
            injected = {}
            if sfx_shape_invalid:
                notes.append("注入的 sfx 配置不是对象：已禁用启动，不按生产缺省回落。")

        root = _text(_cfg(self.ctx.config, "root", ""))
        assistant = None
        if root:
            try:
                # <私人助理>/工具/小八监看 → <私人助理>
                assistant = Path(root).resolve().parent.parent
            except (OSError, ValueError):
                assistant = None
        else:
            notes.append("监看配置缺少 root，无法推导本机音效匹配服务路径。")

        sources = {}

        def injected_path(key, derived):
            value = _text(_cfg(injected, key, None))
            if value:
                sources[key] = "injected"
                return value
            if _cfg(injected, key, None) is not None:
                notes.append("注入的 %s 无效，已改用推导值。" % key)
            sources[key] = "derived"
            return "" if derived is None else str(derived)

        python = injected_path("python", assistant / ".runtime/venvs/core/bin/python" if assistant else None)
        script = injected_path("script", assistant / "AI视频管线/scripts/sfx_server.py" if assistant else None)
        home = _text(_cfg(injected, "home", None)) or ("" if assistant is None else str(assistant))

        raw_port = injected.get("port", _ABSENT)      # 显式 null 与没写这个键是两件事
        port = DEFAULT_PORT if raw_port is _ABSENT else _integer(raw_port, 1, 65535, DEFAULT_PORT)
        # 显式注入的端口非法时**不回落真实端口**：回落到 9878 等于替用户去碰生产服务，
        # 测试里更会真的去探测 9878。这里只记一条配置无效，由 unconfigured 拒绝启动。
        port_invalid = raw_port is not _ABSENT and (
            raw_port is None or isinstance(raw_port, bool) or not isinstance(raw_port, int)
            or not 1 <= raw_port <= 65535)   # 显式 null、9878.0 这类"值对型错"都要拒
        if port_invalid:
            notes.append("注入的端口号无效：已禁用启动，不回落真实端口。")

        mode = _cfg(injected, "mode", _DEFAULTS["mode"])
        if mode not in MODES:
            notes.append("注入的运行方式不在允许范围内，已按默认值 %s 运行。" % _DEFAULTS["mode"])
            mode = _DEFAULTS["mode"]

        settings = {
            "python": python,
            "script": script,
            "path_source": sources,
            "home": home,
            "port": port,
            "port_invalid": port_invalid,
            "sfx_shape_invalid": sfx_shape_invalid,
            "mode": mode,
            "lsof": _text(_cfg(injected, "lsof", None)),        # 仅供测试注入假的监听检测可执行文件
            "lang": _text(_cfg(injected, "lang", None)) or CHILD_LANG,
            "ready_timeout": _number(_cfg(injected, "ready_timeout", _DEFAULTS["ready_timeout"]),
                                     0.2, 120.0, _DEFAULTS["ready_timeout"]),
            "probe_timeout": _number(_cfg(injected, "probe_timeout", _DEFAULTS["probe_timeout"]),
                                     0.05, 3.0, _DEFAULTS["probe_timeout"]),
            "cache_ttl": _number(_cfg(injected, "cache_ttl", _DEFAULTS["cache_ttl"]),
                                 0.0, 60.0, _DEFAULTS["cache_ttl"]),
            "restart_delays": _delays(_cfg(injected, "restart_delays", None)),
            "max_restarts": _integer(_cfg(injected, "max_restarts", _DEFAULTS["max_restarts"]),
                                     0, 20, _DEFAULTS["max_restarts"]),
            "max_fast_failures": _integer(_cfg(injected, "max_fast_failures", _DEFAULTS["max_fast_failures"]),
                                          1, 50, _DEFAULTS["max_fast_failures"]),
            "fast_failure_seconds": _number(_cfg(injected, "fast_failure_seconds",
                                                 _DEFAULTS["fast_failure_seconds"]),
                                            1.0, 86400.0, _DEFAULTS["fast_failure_seconds"]),
            "terminate_timeout": _number(_cfg(injected, "terminate_timeout", _DEFAULTS["terminate_timeout"]),
                                         0.2, 30.0, _DEFAULTS["terminate_timeout"]),
            "max_health_bytes": _integer(_cfg(injected, "max_health_bytes", _DEFAULTS["max_health_bytes"]),
                                         64, 1048576, _DEFAULTS["max_health_bytes"]),
            "lsof_timeout": _number(_cfg(injected, "lsof_timeout", _DEFAULTS["lsof_timeout"]),
                                    0.1, 5.0, _DEFAULTS["lsof_timeout"]),
        }
        return settings, notes

    @property
    def paths_ready(self):
        """生产来源是否真实可用：解释器存在且可执行，服务脚本存在且可读。

        **绝不回落 `sys.executable`、`sfx_python` 或任何虚构的网关脚本**：宁可不启动，
        也不能拿"手边正好有一个 python"顶进生产链路——那是把另一份解释器塞进用户的管线。
        路径与端口只来自 `ctx.config`（生产推导或 `ctx.config["sfx"]` 显式注入），
        `os.environ` 一律不参与。
        """
        return self._path_usable("python") and self._path_usable("script")

    def _path_usable(self, key):
        value = self.settings.get(key) or ""
        if not value:
            return False
        try:
            if key == "python":
                return bool(os.path.isfile(value) and os.access(value, os.X_OK))
            return bool(os.path.isfile(value) and os.access(value, os.R_OK))
        except OSError:
            return False

    def _config_detail(self):
        """配置类 unconfigured 的两种成因分别给话术，都不回落真实端口。"""
        if self.settings.get("sfx_shape_invalid"):
            return D_BAD_CONFIG
        if self.settings.get("port_invalid"):
            return D_BAD_PORT
        return D_UNCONFIGURED

    @property
    def unconfigured(self):
        """区分「运行环境没装好」与「服务自己起不来」——页面上这两件事必须不一样。

        生产推导出来的解释器/脚本缺失或不可执行 → `unconfigured`：只读展示、禁启动、
        health 报 warn 并进正文提示条，一次探测都不发。缺失项若是**显式注入**的
        （测试与灰度），那属于启动失败，照常 spawn 让它走退避与熔断 → `failed`，
        不能把它伪装成环境问题吞掉。
        """
        if self.settings.get("port_invalid") or self.settings.get("sfx_shape_invalid"):
            return True
        if self.paths_ready:
            return False
        for key in ("python", "script"):
            if self._path_usable(key):
                continue
            if self.settings.get("path_source", {}).get(key) != "injected":
                return True
        return False

    def _child_env(self):
        """子进程环境白名单：只给这几项，绝不继承父进程的凭据、代理、Key。"""
        env = {
            "PATH": CHILD_PATH,
            "LANG": self.settings["lang"],
            "LC_ALL": self.settings["lang"],
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUNBUFFERED": "1",
        }
        if self.settings["home"]:
            env["HOME"] = self.settings["home"]
        return env

    # ---------------------------------------------------------------- 探测
    def _http_opener(self):
        if self._opener is None:
            # ProxyHandler({}) 关掉系统代理发现（本机探测走代理既没意义也可能把请求发到外网）；
            # 重定向自己拒绝跟随：陌生服务拿 3xx 把我们引到别处，一律按身份不符处理。
            self._opener = urllib.request.build_opener(_RejectRedirect, urllib.request.ProxyHandler({}))
        return self._opener

    def _probe_readyz(self):
        """唯一的健康接口。返回 (探测结果, db_rows)，任何异常都收敛成结果，不外抛。"""
        url = "http://%s:%d/readyz" % (HOST, self.settings["port"])
        limit = self.settings["max_health_bytes"]
        try:
            with self._http_opener().open(url, timeout=self.settings["probe_timeout"]) as response:
                code = getattr(response, "status", None) or response.getcode()
                body = response.read(limit + 1)
        except urllib.error.HTTPError as exc:
            try:
                exc.close()
            except Exception:
                pass
            return PROBE_FOREIGN, None   # 3xx/4xx/5xx：端口上有人应答，但不符合契约
        except Exception:
            return PROBE_UNREACHABLE, None   # 连不上、超时、协议错 —— 回环地址上就是"没人应答"
        if code != 200:
            return PROBE_FOREIGN, None
        if len(body) > limit:
            return PROBE_FOREIGN, None   # 响应超限：不是我们期待的小 JSON，不可信
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return PROBE_FOREIGN, None
        if not isinstance(payload, dict):
            return PROBE_FOREIGN, None
        if payload.get("service") != SERVICE_ID:
            return PROBE_FOREIGN, None
        if payload.get("ready") is not True:
            return PROBE_PENDING, None
        rows = payload.get("db_rows")
        if isinstance(rows, bool) or not isinstance(rows, int) or rows < 0:
            return PROBE_FOREIGN, None   # 字段类型不对等同身份不符（bool 冒充整数不被接受）
        return (PROBE_EMPTY, 0) if rows == 0 else (PROBE_MATCH, rows)

    def _listener_state(self):
        """三态端口归属核对。UNAVAILABLE 必须当"不知道"，不能当"没人监听"。"""
        try:
            state, pids, _detail = listener_pids(self.settings["port"], timeout=self.settings["lsof_timeout"],
                                                 lsof=self.settings["lsof"] or None)
        except Exception as exc:   # portprobe 自己坏了也不能让本模块崩
            self._log("listener probe crashed", "error", error=repr(exc))
            return UNAVAILABLE, []
        if state not in (CLEAR, LISTENING, UNAVAILABLE):
            return UNAVAILABLE, []
        return state, list(pids or [])

    def _live_child(self):
        """只认本实例自己 Popen 起来的这一个进程；poll() 是它活着的唯一证据。"""
        child = self._child
        if child is None:
            return None
        try:
            return child if child.poll() is None else None
        except Exception:
            return None

    # ---------------------------------------------------------------- 状态合成
    def _enter_state(self, state):
        """状态变了才重置 since（页面上"持续多久"用它）。"""
        now = time.time()
        if state != self._state:
            self._state, self._since = state, now
        return state

    def _classify(self, listener, pids, outcome, rows, child, circuit_open, desired, manual_stop,
                  manual_exit=False, quota_exhausted=False, ready_seen=False):
        """把（本实例子进程、端口探测、/readyz 判定）三件事合成一个状态。

        返回 (state, ownership, identity, detail, db_rows)。这里的每个分支都对应
        页面上一种必须区分开的情形：空索引、错服务、探测不可用、外部已启、启动中、失败、已停。
        """
        owned = child is not None
        pending = D_RECOVERING if ready_seen else D_STARTING
        port = self.settings["port"]
        if listener == UNAVAILABLE:
            # 不知道有没有人监听：不猜、不接管外部进程。但本实例自己 Popen 的那个句柄
            # 是确凿事实（poll() 为 None），归属必须照实是 self —— 否则页面上的「停止」
            # 会被探测失败一起禁掉，把一个我们自己拉起、明明能安全收掉的进程留在原地。
            if owned:
                return "unknown", "self", "unreachable", D_UNKNOWN, None
            return "unknown", "unknown", "unreachable", D_UNKNOWN, None
        if listener == CLEAR:
            if owned:
                return "starting", "self", "none", pending, None
            if manual_exit:
                # 手动启动的进程自己退出了：不重启、不算故障，照实回"已停止"
                return "stopped", "none", "none", D_MANUAL_EXIT, None
            if circuit_open:
                return "failed", "none", "none", D_FAILED, None
            if quota_exhausted:
                # 熔断没开（慢退不累计快速失败），但补拉额度已经用完：同样不许再拉起
                return "failed", "none", "none", D_RESTART_LIMIT % self.settings["max_restarts"], None
            if desired and not manual_stop:
                return "starting", "none", "none", self._pending_detail(), None
            return "stopped", "none", "none", D_STOPPED, None
        # LISTENING：端口上确实有人。是我们自己的子进程在监听吗？pid 对得上才算（归属核对）。
        # 归属只决定 ownership 与「能不能停」，不决定状态词：身份不符一律是 conflict，
        # 哪怕监听方就是本实例自己的子进程（那时它已经从"我们的服务"掉到了"陌生占口"）。
        ours = owned and child.pid in pids
        ownership = "self" if ours else "external"
        if outcome == PROBE_MATCH:
            return (("running", "self", "match", D_RUNNING, rows) if ours
                    else ("external", "external", "match", D_EXTERNAL % port, rows))
        if outcome == PROBE_EMPTY:
            return (("empty", "self", "match", D_EMPTY, 0) if ours
                    else ("external", "external", "match", D_EXTERNAL % port, 0))
        if outcome == PROBE_PENDING:
            # 身份正确、只是还没就绪：只有这一种属于 starting
            return (("starting", "self", "match", pending, rows) if ours
                    else ("external", "external", "match", D_EXTERNAL % port, rows))
        if outcome == PROBE_FOREIGN:
            # 身份不符（错 service / 非 200 / 重定向 / 超限 / 非 JSON / db_rows 类型非法）：
            # 拒绝接管；就算监听方是本实例子进程也一样判 conflict，看护线程不会去杀掉重启
            return "conflict", ownership, "foreign", D_CONFLICT % port, None
        # 有人监听但不应答（还没起来，或者根本不是 HTTP 服务）
        if ours:
            return "starting", ownership, "unreachable", pending, None
        return "conflict", ownership, "unreachable", D_CONFLICT % port, None

    def _pending_detail(self):
        with self._lock:
            restarts, exits = self._restarts, self._exits
            waiting = self._restart_at > _now()
            exhausted = self._quota_exhausted
        if exhausted:                       # 额度用完：待启动的文案要说清"已达上限"而不是"正在补拉"
            return D_RESTART_LIMIT % self.settings["max_restarts"]
        if exits and waiting:
            return D_RESTARTING % (restarts, self.settings["max_restarts"], exits)
        return D_STARTING

    def _payload(self, state, ownership, identity, detail, rows, child,
                 circuit_open, desired, manual_stop, restarts, exits=0, quota_left=0):
        """快照唯一的出口：原 15 键语义不变，新增 `exits` / `restart_quota_left` 两个整数键。

        不加路径、不加原始错误；`restarts` 只数**实际发出的补拉**，与 `exits`（异常退出次数）
        分开报，页面才不会把「第 3 次退出」说成「已重启 3 次」。
        """
        # 自有活句柄优先于探测结论：只要那个 Popen 还活着，停止就必须可用（有界 terminate/kill
        # 只作用在它身上）。没有自有活进程时，external/conflict/unknown/unconfigured 一律禁操控。
        controllable = ownership in ("self", "none") and (state not in LOCKED_STATES or child is not None)
        with self._lock:
            self._enter_state(state)
            since = self._since
        return {"ok": True, "state": state, "ownership": ownership, "identity": identity,
                "controllable": controllable, "mode": self.settings["mode"],
                "manual_stop": bool(manual_stop), "desired": bool(desired), "db_rows": rows,
                "pid": child.pid if (child is not None and ownership == "self") else None,
                "restarts": int(restarts), "circuit": "open" if circuit_open else "closed",
                "exits": int(exits), "restart_quota_left": int(quota_left),
                "detail": detail, "updated_at": int(time.time()), "since": int(since)}

    def _compose(self, listener, pids, outcome, rows):
        """按当前事实合成一份对外快照（扁平、机器可读、无路径、无原始错误）。"""
        with self._lock:
            child = self._live_child()
            desired, manual_stop = self._desired, self._manual_stop
            manual_exit = self._manual_exit
            ready_seen = self._ready_seen
            circuit_open = bool(self._breaker.open)
            restarts, exits = self._restarts, self._exits
            quota_exhausted = self._quota_exhausted
            quota_left = max(0, self.settings["max_restarts"] - self._quota_used)
        if child is None and self.unconfigured:
            # 运行环境缺失（生产推导的解释器/脚本不可用）或显式注入的端口非法：
            # 只读展示、禁启动，不猜也不回落到真实端口
            detail = self._config_detail()
            state, ownership, identity, detail, rows = "unconfigured", "none", "none", detail, None
        else:
            state, ownership, identity, detail, rows = self._classify(
                listener, pids, outcome, rows, child, circuit_open, desired, manual_stop,
                manual_exit, quota_exhausted, ready_seen)
        with self._lock:
            stop_failed = self._stop_failed
        if child is not None and stop_failed:
            # 进程还在（SIGKILL 都没收掉）：状态照实是运行/启动中，但正文必须说清"停不下来"
            detail = D_STOP_FAILED
        return self._payload(state, ownership, identity, detail, rows, child,
                             circuit_open, desired, manual_stop, restarts, exits, quota_left)

    def _refresh(self):
        """做一次归属核对 + 健康探测并写缓存。只在动作路径与 single-flight 里调（会做 I/O）。"""
        with self._lock:
            child = self._live_child()
        if child is None and self.unconfigured:
            # 运行环境缺失：一次探测都不发（连端口都不碰），只读展示并禁启动
            snapshot = self._passive_snapshot()
            with self._lock:
                self._cache, self._cache_at = snapshot, time.time()
            return dict(snapshot)
        listener, pids = self._listener_state()
        outcome, rows = None, None
        if listener == LISTENING:
            outcome, rows = self._probe_readyz()
        elif listener == CLEAR and child is not None:
            outcome = PROBE_UNREACHABLE   # 子进程刚起、还没开始监听
        snapshot = self._compose(listener, pids, outcome, rows)
        with self._lock:
            self._cache, self._cache_at = snapshot, time.time()
        return dict(snapshot)

    def _passive_snapshot(self):
        """完全不做 I/O 的保守快照：无缓存又抢不到探测时用它，GET 因此永不排队。"""
        with self._lock:
            child = self._live_child()
            circuit_open = bool(self._breaker.open)
            desired, manual_stop = self._desired, self._manual_stop
            manual_exit, restarts = self._manual_exit, self._restarts
            ready_seen, stop_failed = self._ready_seen, self._stop_failed
            exits, quota_exhausted = self._exits, self._quota_exhausted
            quota_left = max(0, self.settings["max_restarts"] - self._quota_used)
        if child is not None:
            detail = D_STOP_FAILED if stop_failed else (D_RECOVERING if ready_seen else D_STARTING)
            state, ownership, identity, rows = "starting", "self", "unreachable", None
        elif self.unconfigured:
            detail = self._config_detail()
            state, ownership, identity, detail, rows = "unconfigured", "none", "none", detail, None
        elif manual_exit:
            state, ownership, identity, detail, rows = "stopped", "none", "none", D_MANUAL_EXIT, None
        elif circuit_open:
            state, ownership, identity, detail, rows = "failed", "none", "none", D_FAILED, None
        elif quota_exhausted:
            state, ownership, identity, detail, rows = (
                "failed", "none", "none", D_RESTART_LIMIT % self.settings["max_restarts"], None)
        elif desired and not manual_stop:
            state, ownership, identity, rows = "starting", "none", "unreachable", None
            detail = self._pending_detail()
        else:
            state, ownership, identity, detail, rows = "stopped", "none", "none", D_STOPPED, None
        return self._payload(state, ownership, identity, detail, rows, child,
                             circuit_open, desired, manual_stop, restarts, exits, quota_left)

    def _peek_intent(self):
        """读一次当前意图序号（不推进）。动作请求在探测之前记下这个观察值。"""
        with self._lock:
            return self._intent_seq

    def _commit_intent(self, expected, desired, manual_stop, clear_restart=False, full_reset=False):
        """把先前记下的观察值兑现为一次"被受理的意图写入"，成功返回 True。

        序号比较、序号推进与本次意图/复位计数写入**必须在同一个 `_lock` 临界区里完成**：
        拆成"先提交序号、再另取锁写意图"两段会留下一个真实窗口 —— 本线程刚放锁还没写
        `_desired`，等 `_action_lock` 超时的 stop 已经就地受理并回 200，随后本线程再写一遍
        就把那次手停覆盖掉（stopped、running+self 两条路径都能触发）。

        序号已经变了，说明期间有更晚的意图先被受理：返回 False，本次什么都没改，调用方必须
        原样拒绝（409）并且 **先出锁再取快照** —— `_passive_snapshot()` 自己取 `_lock`，
        在锁里调会自锁。这里只做内存写入，不夹带任何 I/O。
        """
        with self._lock:
            if self._intent_seq != expected or (desired and self._shutdown.is_set()):
                return False
            self._intent_seq += 1
            self._desired, self._manual_stop = desired, manual_stop
            if clear_restart:
                self._restart_at = 0.0
            if full_reset:
                # 用户显式且被接受的启动 = 人工复位：熔断、退避、重启计时与**补拉额度**全部复位。
                # 这是额度唯一的恢复入口（另一个是新实例）；轮询、刷新、重复 start() 都不算。
                self._restart_at = 0.0
                self._manual_exit, self._stop_failed = False, False
                self._restarts, self._quota_used = 0, 0
                self._quota_exhausted, self._first_launch = False, True
                self._backoff.reset()
                self._breaker.reset()
            return True

    def _cached(self):
        with self._lock:
            cache, at = self._cache, self._cache_at
        if cache is not None and (time.time() - at) < self.settings["cache_ttl"]:
            return dict(cache)
        return None

    def _snapshot(self, force=False):
        """状态快照：cache_ttl 内直接用缓存；刷新走 single-flight，抢不到就返回旧的。"""
        if not force:
            cached = self._cached()
            if cached is not None:
                return cached
        # 等锁上限压在一次探测超时附近：GET 永远不会排在一次以上探测后面
        if self._refresh_lock.acquire(timeout=self.settings["probe_timeout"]):
            try:
                if not force:
                    cached = self._cached()
                    if cached is not None:
                        return cached
                return self._refresh()
            finally:
                self._refresh_lock.release()
        cached = self._cached()
        return cached if cached is not None else self._passive_snapshot()

    # ---------------------------------------------------------------- 路由
    def routes(self):
        return [
            # 页面脚本作为模块自己的只读静态资源提供：内联进 HTML 会让整页超过集成测试的
            # 2500 行硬限，新增磁盘文件又属于未登记产物。常量随本文件走，不落盘。
            Route("GET", "/monitor-sfx.js", self.monitor_js, "page"),
            Route("GET", "/api/sfx/status", self.api_status, "read"),
            # 动作接口最多 256 字节：`{}` 之外都嫌大，先在内核层挡掉超大请求体
            Route("POST", "/api/sfx/start", self.api_start, "write", max_body=256),
            Route("POST", "/api/sfx/stop", self.api_stop, "write", max_body=256),
        ]

    @staticmethod
    def _require_empty_action(req):
        """开/关只接受空 JSON 对象：端口、路径、URL、参数一律不接受（ValueError → 内核 400）。"""
        if req.query:
            raise ValueError("不接受任何查询参数")
        data = req.json()          # 内核已强制 JSON 对象；[]、null、false、0、"" 到这里就是 400
        if not isinstance(data, dict) or data:
            raise ValueError("请求体必须是空 JSON 对象")

    def monitor_js(self, req):
        # 与 /monitor-keypool.js 同类：page 门禁（只要求本机 Host），固定 JS 类型
        return Response(200, MONITOR_JS.encode("utf-8"), "application/javascript; charset=utf-8")

    def api_status(self, req):
        # 只读：不读任何查询参数，也就不可能被参数带偏
        return 200, {"ok": True, "status": self._snapshot()}

    def api_start(self, req):
        self._require_empty_action(req)
        if self._shutdown.is_set():
            return 409, {"ok": False, "error": D_SHUTDOWN, "status": self._passive_snapshot()}
        if not self._action_lock.acquire(timeout=self.ACTION_WAIT):
            # 只有一个例外允许越过动作锁：在旧请求仍在探测、尚未受理停止时，
            # 对同一自有且已就绪的活进程确认继续运行。新拉起和人工复位必须等动作锁。
            with self._lock:
                seq, child = self._intent_seq, self._child
            snapshot = self._refresh()
            with self._lock:
                # 手停在发信号前已锁存，首次就绪超时只会终止从未就绪的进程。
                # 中心卸载先置 shutdown。三条终止路径均不能以启动成功应答。
                reusable = (child is not None and child is self._live_child() and
                            self._ready_seen and self._desired and not self._manual_stop and
                            not self._shutdown.is_set() and not self._stop_failed and
                            self._intent_seq == seq and snapshot["controllable"] and
                            snapshot["ownership"] == "self" and snapshot["pid"] == child.pid and
                            snapshot["state"] in ("running", "empty"))
                if reusable:
                    self._intent_seq += 1
            if reusable:
                return 200, {"ok": True, "status": snapshot}
            error = D_BUSY if snapshot["controllable"] else snapshot["detail"]
            return 409, {"ok": False, "error": error, "status": snapshot}
        try:
            seq = self._peek_intent()
            snapshot = self._refresh()
            if not snapshot["controllable"]:
                return 409, {"ok": False, "error": snapshot["detail"], "status": snapshot}
            if snapshot["state"] in ("starting", "running", "empty") and snapshot["ownership"] == "self":
                # 幂等：已经在跑，只把期望记上（意图与序号在同一临界区，见 _commit_intent）
                if not self._commit_intent(seq, True, False):
                    # 探测期间已有更晚的意图被受理（多半是超时分支记下的停止）：本次不覆盖它
                    return 409, {"ok": False, "error": D_SUPERSEDED, "status": self._passive_snapshot()}
                return 200, {"ok": True, "status": snapshot}
            if not self._commit_intent(seq, True, False, full_reset=True):
                # 同上：过期的启动请求绝不 spawn、绝不清熔断/退避/补拉账，也不落到函数末尾的唤醒
                return 409, {"ok": False, "error": D_SUPERSEDED, "status": self._passive_snapshot()}
            # 备注：序号提交挡住"探测期间到达的意图"；提交之后才写下的停止意图，与
            # _spawn_locked 里"Popen 之前再复查一次"共同保证——看护线程会在本次动作结束后
            # 收口，不会把服务永久拉起。
            self._spawn_locked()
            snapshot = self._refresh()
        finally:
            self._action_lock.release()
        self._ensure_watchdog()   # 看护线程要接着盯就绪、退避与熔断
        self._wake.set()
        return 200, {"ok": True, "status": snapshot}

    def api_stop(self, req):
        self._require_empty_action(req)
        if not self._action_lock.acquire(timeout=self.ACTION_WAIT):
            # 动作锁被占用（多半是一次 start 正在 spawn）：这里不能并发 terminate，
            # 但"停止"这个意图必须立刻记下，并交给看护线程在下一轮巡检（~0.5s）收口。
            # 返回的快照可能仍是 starting —— 那是"停止请求已受理，进程正在收敛"，不是没停成。
            with self._lock:
                self._intent_seq += 1
                self._desired, self._manual_stop = False, True
                self._restart_at = 0.0
                self._cache = None
            self._ensure_watchdog()
            self._wake.set()
            return 200, {"ok": True, "status": self._snapshot()}
        try:
            seq = self._peek_intent()
            snapshot = self._refresh()
            if not snapshot["controllable"]:
                # 外部实例 / 陌生服务占口 / 归属探测不了：绝不向任何进程发信号
                return 409, {"ok": False, "error": snapshot["detail"], "status": snapshot}
            if not self._commit_intent(seq, False, True, clear_restart=True):
                # 探测期间已有更晚的意图被受理：本次停止过期，不写意图、不排期、不发信号
                return 409, {"ok": False, "error": D_SUPERSEDED, "status": self._passive_snapshot()}
            stopped = self._reap_child_locked()   # 已经停了就什么都不做（幂等，无第二次信号）
            snapshot = self._refresh()
            if not stopped and snapshot["ownership"] == "self":
                # 本实例子进程仍在跑：停止没完成，如实拒绝，绝不回 200 骗页面
                return 409, {"ok": False, "error": D_STOP_FAILED, "status": snapshot}
        finally:
            self._action_lock.release()
        return 200, {"ok": True, "status": snapshot}

    def health(self):
        """给 /api/health 与 --selftest：只读探测，绝不 spawn、绝不发信号。"""
        snapshot = self._snapshot()
        state = snapshot["state"]
        body = {"status": HEALTH_MAP.get(state, "warn"), "detail": snapshot["detail"], "state": state}
        if state in WARNING_STATES:
            body["warning"] = snapshot["detail"]
        return body

    # ---------------------------------------------------------------- 生命周期
    def start(self):
        """模块启动钩子：O(1) 返回，不在中心启动路径上做任何 I/O，且对同一实例幂等。

        follow 才自动拉起；manual 只置状态。真正的 portprobe 预检与 spawn 全在独立
        daemon 看护线程里做——`App.start()` 是同步逐个调用的，这里若跑一次默认 5 秒的
        lsof，整个监看中心都要跟着等。

        **只有本实例的第一次 start() 才初始化期望与计数器**：重复调用绝不能把用户在页面上
        按下的停止意图（`_manual_stop`）、已经打开的熔断（`_breaker`）或正在退避的重启
        （`_backoff`）翻回去 —— 否则一条多余的 start() 就会把服务偷偷重新拉起来，
        用户"按了停止就不再自动重启"的承诺当场作废。用户明确点「启动」走 api_start()，
        那里的复位是用户意图，不受这条限制。
        """
        if self._shutdown.is_set():
            return                      # 中心已卸载过：不复活、不 spawn
        with self._lock:
            first = not self._started
            if first:
                self._started = True
                self._desired = self.settings["mode"] == "follow"
                self._manual_stop = False
                self._intent_seq += 1     # 不变量：任何被受理的意图写入都推进序号
                self._backoff.reset()
                self._breaker.reset()
        self._ensure_watchdog()
        self._wake.set()

    def _ensure_watchdog(self):
        """确保看护线程在跑。start()、人工启动和停止超时分支共用。

        作用：停止等不到 `_action_lock` 时只记期望就返回，真正的 terminate 得
        有人接着做；那个"人"必须是这条线程，不能指望下一次点击。
        """
        thread = self._thread
        if thread is not None and thread.is_alive():
            return True
        if self._shutdown.is_set():
            return False          # 中心已经卸载：不再新起线程
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            self._thread = threading.Thread(target=self._watchdog, name="watch-sfx", daemon=True)
            self._thread.start()
        return True

    def stop(self):
        """中心卸载钩子：只结束本实例自己拉起的子进程，外部同名服务不受任何影响。

        先置 `_shutdown`/`_manual_stop`（O(1)），再看护线程让路；看护线程若正卡在短探测里，
        本轮不排队等它——直接按"自己看得见的子进程"兜底收尾，`_spawn_locked` 也会在
        shutdown 后自收，保证不留孤儿进程。
        """
        self._shutdown.set()
        with self._lock:
            self._intent_seq += 1     # 不变量：任何被受理的意图写入都推进序号
            self._desired = False
            self._manual_stop = True
        self._wake.set()
        acquired = self._action_lock.acquire(timeout=1.5)
        try:
            if acquired:
                self._reap_child_locked()
            else:
                self._reap_best_effort()
        finally:
            if acquired:
                self._action_lock.release()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=self.settings["terminate_timeout"] + 3.0)
        # 收尾快照不再做 I/O（中心正在退出）；_passive_snapshot 自己取 _lock，别在外面再套一层
        snapshot = self._passive_snapshot()
        with self._lock:
            self._cache, self._cache_at = snapshot, time.time()

    # ---- 以下 *_locked 函数都要求持有 self._action_lock ----
    def _stop_own_child_locked(self):
        """按"期望已关"收尾：只动本实例自己 Popen 的那一个进程。

        手动停止不是故障：记下退出码，但**不**走 `_account_exit_locked`，不占用退避、
        也不给熔断计数。已经是停止状态时什么都不做（幂等，不发第二次信号）。
        归属拿不准（外部同名服务、陌生占口）的进程根本不会走到这里 —— 上层已 409 拦下。
        """
        with self._lock:
            child = self._live_child()
        if child is None:
            with self._lock:                      # 只收掉已经自己退出的引用
                stale = self._child
                if stale is not None:
                    try:
                        code = stale.poll()
                    except Exception:
                        code = None
                    if code is not None:
                        self._last_exit = code
                        self._child = None
                        self._ready_seen = False
                        self._stop_failed = False   # 进程确实没了：停止失败的标记翻篇
                        self._cache = None
            return False
        self._terminate_child(child)
        with self._lock:
            try:
                code = child.poll()
            except Exception:
                code = None
            if code is None:
                # 不变量：只有确认退出（poll() 非 None）才允许丢掉句柄。
                # 还活着就保留引用、标记停止失败，下一轮继续安全重试；
                # 状态合成会照实报"仍在运行"，绝不回报 stopped/成功。
                self._stop_failed = True
                return False
            self._stop_failed = False
            if self._child is child:
                self._last_exit = code
                self._child = None
                self._ready_seen = False
                self._cache = None
        return True

    def _reap_best_effort(self):
        """兜底收尾：拿不到动作锁时也要收掉自己看得见的子进程（它一定是本实例创建的）。"""
        return self._stop_own_child_locked()

    def _reap_child_locked(self):
        """收掉自己的子进程（如果还活着）；已停止则什么都不做（幂等，无第二次信号）。"""
        return self._stop_own_child_locked()

    def _settle_exit_locked(self):
        """发现子进程已经退出：记一次退出账（退避/熔断）。"""
        with self._lock:
            child = self._child
            if child is None:
                return False
            try:
                code = child.poll()
            except Exception:
                code = None
            if code is None:
                return False
            self._last_exit = code
            self._account_exit_locked()
            self._cache = None
            return True

    def _terminate_child(self, child):
        """只对本实例创建的 Popen 调 terminate()/kill()，别的 pid 一概不碰。

        返回值就是"这个进程是否真的没了"：`poll() is not None` 才算收掉。
        SIGKILL 之后仍未退出（卡在内核态、D 状态、假进程）时返回 False，
        由调用方保留句柄，绝不假装停成功。
        """
        try:
            if child.poll() is not None:
                return True
            child.terminate()
            try:
                child.wait(self.settings["terminate_timeout"])
            except subprocess.TimeoutExpired:
                child.kill()
                try:
                    child.wait(2)
                except subprocess.TimeoutExpired:
                    self._log("child did not die after kill", "error", pid=child.pid)
        except OSError as exc:
            self._log("terminate failed", "error", error=str(exc))
        try:
            return child.poll() is not None
        except Exception:
            return False

    def _account_exit_locked(self):
        """子进程退出的账：快速失败熔断 + 累计补拉额度。要求持 _lock。

        两条互不覆盖的刹车：
          * 快速失败熔断（原有语义，行为不变）：连续几次「起来没多久就退出」→ circuit open；
          * 累计补拉上限（本增量）：一个跟随周期内最多补拉 `max_restarts` 次，
            **存活多久都不返还额度**。旧实现只靠 Breaker，而它在
            `lifetime >= fast_failure_seconds` 时会把快速失败计数清零，于是
            「每次活 181 秒再退出」的子进程永远打不开熔断、看护线程无限补拉。
        同一次退出只走这里一次（调用方先在 `_lock` 里确认 `poll()` 非 None 并清引用），
        所以 `exits` 不会被重复记账。
        """
        lifetime = max(0.0, _now() - self._child_started_at) if self._child_started_at else 0.0
        if self._ready_seen and lifetime >= self._breaker.fast_seconds:
            self._backoff.reset()          # 长存活只把退避节奏放回最短，**不**返还额度
        self._exits += 1
        opened = self._breaker.record_exit(lifetime)
        self._child = None
        self._ready_seen = False
        if opened:
            self._restart_at = 0.0
            self._log("circuit open", "error", failures=self._breaker.failures, exits=self._exits)
            return
        if self._quota_used >= self.settings["max_restarts"]:
            # 额度用完：不再排期；状态由 _classify 报 failed + 「已达补拉上限」
            self._restart_at = 0.0
            self._quota_exhausted = True
            self._log("restart quota exhausted", "error", restarts=self._restarts,
                      max_restarts=self.settings["max_restarts"], exits=self._exits)
            return
        delay = self._backoff.next()
        # 额度扣减与补拉排期在同一个临界区里完成（本函数全程持 _lock）：同一次退出既不会被记
        # 两次账，也不会出现"排了期却没扣额度"或反之的中间态。扣的是 _quota_used；
        # _restarts 只在 Popen 真的成功之后才自增（见 _spawn_locked），于是恒有
        # restarts <= quota_used <= max_restarts —— 第 3 次失败时页面看到"已补拉 2/2"，
        # 不会因为一次还没发出的补拉而虚增。
        self._quota_used += 1
        self._restart_at = _now() + delay
        self._log("scheduled restart", "warning", delay=round(delay, 1),
                  restarts=self._restarts, quota_used=self._quota_used, exits=self._exits)

    def _spawn_gate(self):
        """spawn 前的意图/熔断/额度/关闭复查：只读内存状态，**不夹带任何 I/O**。

        `_lock` 里绝不能做探测（那会把状态锁拖成慢锁，GET 也会跟着排队），所以这个复查
        只返回原因字符串，真正的结论由调用方在锁外处理。
        """
        with self._lock:
            if self._breaker.open or self._manual_stop or not self._desired:
                return "held"                # 熔断 / 手动停 / 没期望：不起
            if self._shutdown.is_set():
                return "shutdown"
            if self._quota_exhausted:
                return "quota"               # 额度已尽：等用户点「启动」复位，绝不自己再拉
        return None

    def _spawn_locked(self):
        """核对端口归属之后再 spawn。返回 (是否真的起了, 原因)。"""
        with self._lock:
            alive = self._live_child()
            pending_exit = self._child is not None and alive is None
        if alive is not None:
            return False, "already"          # 单实例：绝不并行起两个
        if pending_exit:
            self._settle_exit_locked()       # 上一次退出先记账（退避/熔断）
        held = self._spawn_gate()
        if held is not None:
            return False, held
        if self.unconfigured:
            # 运行环境缺失：这是环境问题，不是服务反复崩溃 —— 不记账、不重试、不污染熔断计数
            return False, "nopath"
        listener, pids = self._listener_state()
        if listener == UNAVAILABLE:
            return False, "unknown"          # 归属拿不准，宁可不启动
        if listener == LISTENING:
            # 端口上已经有人，而本实例此刻没有活着的子进程（上面已判过）：
            # 同名服务 → 不接管；身份不符 → 不抢占。两种都只记录，不 spawn。
            outcome, _rows = self._probe_readyz()
            if outcome in (PROBE_MATCH, PROBE_EMPTY, PROBE_PENDING):
                return False, "external"
            return False, "conflict"
        # 两根慢探针（unconfigured 的路径判定、portprobe、/readyz）都走完了，Popen 之前必须
        # **再复查一次**：这几段 I/O 期间用户的停止可能刚被受理（超时分支当场回 200，真正
        # 收口要等本线程让出 _action_lock），首次启动 / 故障补拉 / 手动启动三条路径都一样 ——
        # 被停止的请求绝不能在"停止已被受理"之后又创建新进程。
        held = self._spawn_gate()
        if held is not None:
            return False, held
        argv = [self.settings["python"], "-I", "-B", self.settings["script"],
                "--host", HOST, "--port", str(self.settings["port"])]
        env = self._child_env()
        try:
            # start_new_session=True 等价于在子进程里 setsid()，但由 CPython 在 fork 之后、
            # exec 之前用安全实现完成。**不用 preexec_fn**：官方文档明确警告它在多线程进程里
            # 于 fork/exec 之间执行、有死锁风险，而这里看护线程与 HTTP 线程本来就同时在跑。
            child = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     start_new_session=True)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            with self._lock:
                # 失败从"现在"起算：别拿上一次子进程的启动时间算生命周期，那样会把快速失败
                # 误判成"活够了"，熔断永远打不开，退避也退不下来
                self._child_started_at = _now()
                self._account_exit_locked()
            self._log("spawn failed", "error", error=str(exc))
            return False, "spawn-failed"
        with self._lock:
            self._child = child
            self._child_started_at = _now()
            self._ready_seen = False
            self._manual_exit = False         # 真的起来了，"手动退出"的账就翻篇
            # 只有 Popen 成功才把这次算作"已发出的补拉"；被 external/conflict/unknown/
            # nopath/quota 中止的尝试永远不会走到这里，所以 restarts 不会虚增。
            if self._first_launch:
                self._first_launch = False
            else:
                self._restarts += 1
            self._cache = None                # 状态变了，让下一次 GET 重新探测
        self._log("started", pid=child.pid, port=self.settings["port"])
        if self._shutdown.is_set():
            # 中心正在退出（stop() 没抢到动作锁）：自己收掉刚起的这个，绝不留孤儿进程
            self._reap_best_effort()
            return False, "shutdown"
        return True, "spawned"

    # ---------------------------------------------------------------- 看护线程
    def _watchdog(self):
        while not self._shutdown.is_set():
            try:
                wait = self._tick()
            except Exception as exc:   # 看护线程任何故障都只影响本模块，且必须活着继续
                self._log("watchdog tick failed", "error", error=repr(exc))
                wait = self.TICK
            if self._wake.wait(max(0.05, wait)):
                self._wake.clear()

    def _tick(self):
        """一次后台巡检。抢不到动作锁（有人在开/关）就本轮让路，绝不并发操作子进程。"""
        if self._shutdown.is_set():
            return self.IDLE_TICK
        if not self._action_lock.acquire(blocking=False):
            return self.TICK
        try:
            return self._tick_locked()
        finally:
            self._action_lock.release()

    def _tick_locked(self):
        with self._lock:
            desired, manual_stop = self._desired, self._manual_stop
            circuit_open = bool(self._breaker.open)
            child = self._live_child()
            restart_at = self._restart_at
        if self._shutdown.is_set():
            return self.IDLE_TICK
        if not desired or manual_stop:
            # 期望已关（用户按了停止，或 manual 模式没启动）：把还活着的子进程收掉，
            # 但手动停止不是故障 —— 只记退出码，不计入退避与熔断
            self._stop_own_child_locked()
            return self.TICK
        if circuit_open:
            return self.IDLE_TICK          # 熔断：等人工启动复位，不再自动拉起
        if child is not None:
            return self._watch_child(child)
        if self.settings["mode"] == "manual":
            # 契约 §1.4：manual 只启停、不看护重启。退出不算故障，不计熔断，等人工再启动。
            self._record_manual_exit_locked()
            return self.IDLE_TICK
        if self._quota_exhausted:
            return self.IDLE_TICK          # 补拉额度用完：等用户「启动」复位，不排期也不尝试
        # 没有活着的子进程：先记账，再按退避时间决定要不要试
        self._settle_exit_locked()
        with self._lock:
            restart_at = self._restart_at
            circuit_open = bool(self._breaker.open)
        if circuit_open:
            return self.IDLE_TICK
        if restart_at and _now() < restart_at:
            return max(0.05, restart_at - _now())
        spawned, reason = self._spawn_locked()
        if spawned:
            return self.TICK
        if reason in ("external", "conflict"):
            return self.RECHECK_OTHER      # 别人占着口：慢慢复查，不抢、不风暴
        if reason == "unknown":
            return self.RECHECK_UNKNOWN
        if reason in ("nopath", "quota"):
            return self.IDLE_TICK          # 路径推导不出来 / 额度用完：不反复尝试
        return self.TICK

    def _record_manual_exit_locked(self):
        """manual 模式下自己的子进程退出了：只收尾，不重启、不计退避与熔断。

        契约 §1.4（lead 裁决）：自动重启只在 `mode=="follow"` 生效。手动启动的进程崩了
        就照实回到"已停止"，把退出码记下来，等用户再点「启动」——那是新的用户意图。
        """
        with self._lock:
            child = self._child
            if child is None:
                return False
            try:
                code = child.poll()
            except Exception:
                code = None
            if code is None:
                return False
            self._last_exit = code
            self._child = None
            self._ready_seen = False
            self._manual_exit = True
            self._desired = False
            self._stop_failed = False
            self._cache = None
            self._log("manual child exited; no auto restart", "warning", exit=code)
            return True

    def _watch_child(self, child):
        """子进程活着：判定就绪、处理就绪超时；空索引、身份不符、已就绪后的短暂失联都不触发重启。"""
        outcome, _rows = self._probe_readyz()
        # 年龄必须用同一条时钟：_child_started_at 记的是 monotonic，混用 time.time()
        # 会让 age 变成一个巨大的数，子进程刚起来就被判超时杀掉
        age = _now() - self._child_started_at if self._child_started_at else 0.0
        if outcome in (PROBE_MATCH, PROBE_EMPTY):
            with self._lock:
                if not self._ready_seen:
                    self._ready_seen = True
                    self._backoff.reset()
                    self._cache = None
            return self.IDLE_TICK
        if outcome == PROBE_FOREIGN:
            # 身份不符：绝不 terminate、绝不记退出账。杀掉再重启只会「起来→再冲突」打成
            # 启动风暴，还会把熔断误开成 failed；这里只放慢复查节奏，等人来看。
            return self.RECHECK_OTHER
        with self._lock:
            # 只认本实例当前那个子进程自己的就绪事实（新 spawn 会把它清成 False）
            was_ready = self._ready_seen and self._child is child
        if was_ready:
            # 已经就绪过（含空索引 empty）的进程：/readyz 某一次无应答或 pending 只是探测
            # 抖动，不是启动失败。**不能**拿"进程总年龄 > ready_timeout"去终止它 —— 那会把
            # 一个跑了 12 秒、60 秒、1 小时后偶发慢应答的可用服务误杀，还白扣一次补拉额度。
            # 这里只放慢观察节奏，等它自己应答；真退出由 poll() 在 _tick_locked /
            # _settle_exit_locked 里按既有逻辑记账（状态查询照实显示当前探测结论）。
            return self.RECHECK_OTHER
        timeout = self.settings["ready_timeout"]
        if age > timeout:
            # 起了但一直没 READY（无应答或 ready 不为 True）：按一次快速失败处理，
            # 交给退避与熔断，不死等也不无限重启
            self._log("ready timeout", "warning", seconds=round(timeout, 1), pid=child.pid)
            gone = self._terminate_child(child)
            with self._lock:
                if self._child is child:
                    if not gone:
                        # 杀不掉：保留句柄、标记停止失败，慢复查。绝不能"记了账却没杀掉"，
                        # 那会同时留下孤儿进程和虚高的 restarts / 误熔断。
                        self._stop_failed = True
                        self._cache = None
                        return self.RECHECK_OTHER
                    self._last_exit = child.poll()
                    self._account_exit_locked()
                    self._cache = None
            return self.TICK
        return self.TICK
