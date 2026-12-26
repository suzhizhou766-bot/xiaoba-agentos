"""运行总览模块：只读地汇总小八AgentOS 的运行状态。

只读取运行数据，不调用 xiaoba CLI，不写任何文件：
  - .runtime/agentos.sqlite3（以 mode=ro 打开）
  - .runtime/worker-state.json、.runtime/releases/index.json
  - .runtime/logs/worker.out.log 末尾（只取 status 等字段，不转发答案正文）
  - 配置文件里的 agents 启用状态
待审队列摘要来自裁决模块。
"""
import collections
import contextlib
import datetime
import json
import math
import os
import socket
import sqlite3
import threading
import time
from pathlib import Path

from .. import config as cfg
from ..web import Route
from . import Module

SCHEMA_VERSION = 2  # /api/status 的结构版本；字段含义变化时递增

AGENT_NODE = {"agy_review": "agy", "dsh_review": "dsh"}   # v1.5.0 起后台只有这两个；历史记录里的旧后台不再画节点
AGENT_LABEL = {"agy_review": "AGY 审查", "dsh_review": "DSH 审查"}

EVENT_LABEL = {
    "route.decided": "路由已决定",
    "task.submitted": "任务已提交",
    "task.leased": "Worker 租用任务",
    "task.completed": "任务完成",
    "task.failed": "任务失败",
    "task.frozen": "任务已冻结，等待恢复",
    "task.resumed": "任务已恢复",
    "agent.started": "后台开始执行",
    "agent.finished": "后台返回结果",
    "agent.provider_attempt": "后台调用模型",
    "health.agent_probe": "后台真实探针",
    "health.provider_attempt": "健康检查调用模型",
    "judge.decided": "裁判已选出胜者",
    "memory.candidate_staged": "经验候选进入暂存",
}
# 事件类型前缀 → 拓扑节点
EVENT_SOURCE = [
    ("route.", "router"), ("task.submitted", "queue"), ("task.leased", "worker"), ("task.", "queue"),
    ("health.", "gate"), ("judge.", "judge"), ("memory.candidate", "outbox"), ("memory.review", "review"),
    ("memory.publish", "vault"), ("review.", "review"), ("repair.", "gate"), ("session.", "host"),
]
# 事件 → 点亮哪些链路
EVENT_LINKS = {
    "route.decided": [("host", "cli"), ("cli", "router")],
    "task.submitted": [("router", "queue"), ("knowlp", "queue")],
    "task.leased": [("queue", "worker"), ("worker", "gate")],
    "judge.decided": [("judge", "audit")],
    "memory.candidate_staged": [("judge", "outbox")],
}


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True
    except Exception:
        return False


def port_open(port, host="127.0.0.1"):
    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except Exception:
        return False


def tail_lines(path, max_bytes=65536):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            data = f.read().decode("utf-8", "replace")
        lines = data.splitlines()
        if size > max_bytes and lines:
            lines = lines[1:]
        return lines, size
    except Exception:
        return [], 0


def pick(cols, *names):
    for n in names:
        if n in cols:
            return n
    for n in names:
        for c in cols:
            if n in c:
                return c
    return None


def ts_text(v):
    """数据库里的时间是 Unix 秒（REAL）；转成本地时间文本，其他类型原样返回。"""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        try:
            return datetime.datetime.fromtimestamp(v).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return v
    return v


def short(s, n=40):
    s = str(s or "").replace("\n", " ").strip()
    return s if len(s) <= n else s[: n - 1] + "…"


class Monitor:
    def __init__(self, project, config_path, review=None):
        self.project = Path(project)
        self.config_path = Path(config_path)
        self.config_error = None
        try:
            self.runtime = cfg.agentos_runtime(self.config_path)
            self.db_path = self.runtime / "agentos.sqlite3"
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.runtime = self.db_path = None
            self.config_error = "AgentOS 配置不可读：" + type(exc).__name__
        self.review = review
        self.pool_readiness = None
        self.last_seq = None
        self.log_size = None
        self.arrivals = collections.deque()  # (time, event_type, agent)
        self.lock = threading.Lock()
        self._rq_lock = threading.Lock()
        self._rq_inflight = None
        self._rq_seq = 0
        self._rq_latest_seq = 0
        self._rq_latest_val = None
        self._knowlp_cache = None  # ((dev, ino, size, mtime_ns), result)

    # ---------- 数据读取 ----------
    def connect(self):
        uri = self.db_path.as_uri() + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=2)
        con.row_factory = sqlite3.Row
        return con

    def columns(self, con, table):
        try:
            return [r[1] for r in con.execute("PRAGMA table_info(%s)" % table)]
        except Exception:
            return []

    def agents_config(self):
        cfg = read_json(self.config_path) or {}
        raw = cfg.get("agents", {})
        out = {}
        items = raw.items() if isinstance(raw, dict) else [(a.get("name") or a.get("id"), a) for a in raw if isinstance(a, dict)]
        for name, a in items:
            if not name:
                continue
            out[name] = {"enabled": bool(a.get("enabled", True)) if isinstance(a, dict) else True}
        for name in AGENT_NODE:
            out.setdefault(name, {"enabled": name in ("agy_review", "dsh_review")})
        return out

    def _coalesced_review_queue(self):
        lock = getattr(self, "_rq_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._rq_lock = lock
            self._rq_inflight = None
            self._rq_seq = 0
            self._rq_latest_seq = 0
            self._rq_latest_val = None
        with lock:
            flight = self._rq_inflight
            owner = flight is None
            if owner:
                self._rq_seq += 1
                seq = self._rq_seq
                flight = [threading.Event(), None, seq, None]
                self._rq_inflight = flight
        if owner:
            try:
                val = self.review_queue()
            except BaseException as exc:
                flight[3] = exc
                raise
            finally:
                with lock:
                    if flight[3] is None and flight[2] >= self._rq_latest_seq and "val" in locals():
                        self._rq_latest_seq = flight[2]
                        self._rq_latest_val = val
                    flight[1] = self._rq_latest_val if flight[3] is None else None
                    if self._rq_inflight is flight:
                        self._rq_inflight = None
                flight[0].set()
        else:
            flight[0].wait()
            if flight[3] is not None:
                raise flight[3]
        return json.loads(json.dumps(flight[1], ensure_ascii=False)) if flight[1] is not None else self.review_queue()

    def _cached_knowlp_telemetry(self, trajectory_path):
        try:
            p = Path(trajectory_path)
            if not p.parent.is_symlink() and not p.is_symlink() and p.is_file():
                st = p.stat()
                sig = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
                cached = getattr(self, "_knowlp_cache", None)
                if cached is not None and cached[0] == sig:
                    return json.loads(json.dumps(cached[1], ensure_ascii=False))
                fresh = read_knowlp_telemetry(trajectory_path)
                self._knowlp_cache = (sig, fresh)
                return json.loads(json.dumps(fresh, ensure_ascii=False))
        except OSError:
            pass
        self._knowlp_cache = None
        return read_knowlp_telemetry(trajectory_path)

    def snapshot(self):
        if self.config_error:
            with self.lock:
                return self._snapshot()
        # Keep HTTP socket waits outside self.lock while coalescing concurrent polls.
        rq = self._coalesced_review_queue()
        with self.lock:
            return self._snapshot(rq=rq)

    def _snapshot(self, rq=None):
        if self.config_error:
            unavailable = {"available": False, "items": [], "problems": [self.config_error]}
            return {"ts": now_iso(), "source": "live", "schema": SCHEMA_VERSION,
                    "system": {"status": "down", "version": "?", "uptimeSec": None, "note": self.config_error},
                    "metrics": {}, "nodes": [], "links": [], "agents": [], "events": [], "eventsMode": "replace",
                    "reviewQueue": {"online": False, "pending": 0, "items": []},
                    "ops": {"available": False, "schema": OPS_SCHEMA_VERSION,
                            **{key: dict(unavailable) for key in ("todayLedger", "weeklyScores", "b19")},
                            "permanentRanking": {**unavailable, "state": "error"},
                            "poolNodes": {"available": False, "nodes": [], "enabled": 0, "healthy": 0,
                                          "problems": [self.config_error]},
                            "knowlpTelemetry": {"available": False, "total": 0, "healthProbes": 0, "topHits": [],
                                                "zeroHitQueries": [], "callers": [], "lastQueryAt": None,
                                                "avgDrift": None, "problems": [self.config_error]}},
                    "nodeHealth": {"available": False, "source": "unavailable", "ready": None, "enabled": None}}
        t = time.time()
        nodes = {}
        facts = collections.defaultdict(dict)
        warnings = []

        # 发布与 Worker
        rel = read_json(self.runtime / "releases" / "index.json") or {}
        version = str(rel.get("current_release") or "?").lstrip("v")
        rel_info = (rel.get("releases") or {})
        if isinstance(rel_info, list):
            rel_info = {r.get("version") or r.get("name"): r for r in rel_info if isinstance(r, dict)}
        rel_status = (rel_info.get(version) or rel_info.get("v" + version) or {}).get("status") if isinstance(rel_info, dict) else None
        ws = read_json(self.runtime / "worker-state.json") or {}
        worker_pid = ws.get("pid")
        worker_up = bool(worker_pid) and pid_alive(worker_pid)
        started = ws.get("started_at")
        uptime = int(t - started) if (worker_up and started) else None

        lines, size = tail_lines(self.runtime / "logs" / "worker.out.log")
        recent_status = []
        last_completed = None
        for ln in lines[-200:]:
            try:
                j = json.loads(ln)
            except Exception:
                continue
            st = j.get("status")
            if st:
                recent_status.append(st)
            if st == "completed":
                last_completed = {"task_id": j.get("task_id"), "winner": j.get("winner"), "scores": j.get("scores")}
        last_status = recent_status[-1] if recent_status else None
        log_grew = self.log_size is not None and size > self.log_size
        self.log_size = size

        # 数据库
        tasks_by_status, events_total, pending_review, today_tasks = {}, 0, 0, 0
        agent_rows, running_tasks, recent_tasks, events_out, new_events = [], [], [], [], []
        health = {}
        runs_by_agent = collections.Counter()
        running_by_agent = {}
        route_counts = collections.Counter()
        knowlp_telemetry = self._cached_knowlp_telemetry(self.runtime / "knowlp" / "trajectory.jsonl")
        ops = {"available": False, "schema": OPS_SCHEMA_VERSION,
               "todayLedger": {"available": False, "items": [], "problems": ["数据库不可读"]},
               "weeklyScores": {"available": False, "week_start": None, "items": [], "problems": ["数据库不可读"]},
               "permanentRanking": {"available": False, "state": "error", "items": [], "problems": ["数据库不可读"]},
               "b19": {"available": False, "items": [], "problems": ["数据库不可读"]},
               "poolNodes": {"available": False, "nodes": [], "healthy": 0, "enabled": 0, "problems": ["数据库不可读"]},
               "knowlpTelemetry": knowlp_telemetry}
        try:
            with contextlib.closing(self.connect()) as con:
                tcols = self.columns(con, "tasks")
                t_id, t_st = pick(tcols, "task_id", "id"), pick(tcols, "status")
                t_cr = pick(tcols, "created_at", "submitted_at")
                t_up = pick(tcols, "updated_at", "completed_at", "finished_at")
                t_title = pick(tcols, "title", "summary", "task_text", "message", "prompt", "task")
                if t_st:
                    for r in con.execute("SELECT %s s, COUNT(*) c FROM tasks GROUP BY %s" % (t_st, t_st)):
                        tasks_by_status[r["s"]] = r["c"]
                today = datetime.date.today().isoformat()
                if t_cr:
                    day_start = datetime.datetime.combine(datetime.date.today(), datetime.time.min).timestamp()
                    today_tasks = con.execute(
                        "SELECT COUNT(*) FROM tasks WHERE (typeof(%s) IN ('real','integer') AND %s >= ?) OR %s LIKE ?" % (t_cr, t_cr, t_cr),
                        (day_start, today + "%")).fetchone()[0]
                if t_id and t_st:
                    order = t_up or t_cr or "rowid"
                    sel = ", ".join(c for c in {t_id, t_st, t_cr, t_up, t_title} if c)
                    for r in con.execute("SELECT %s FROM tasks ORDER BY %s DESC LIMIT 20" % (sel, order)):
                        d = dict(r)
                        recent_tasks.append({"id": str(d.get(t_id))[:8], "status": d.get(t_st), "title": short(d.get(t_title)) if t_title else "",
                                             "at": ts_text(d.get(t_up) or d.get(t_cr))})
                running_tasks = [x for x in recent_tasks if x["status"] not in ("completed", "failed", "cancelled", "retired")]

                rcols = self.columns(con, "agent_runs")
                r_ag, r_st = pick(rcols, "agent_name", "agent"), pick(rcols, "status")
                r_end, r_task = pick(rcols, "finished_at", "ended_at", "completed_at"), pick(rcols, "task_id")
                r_start = pick(rcols, "started_at", "created_at")
                if r_ag:
                    for r in con.execute("SELECT %s a, COUNT(*) c FROM agent_runs GROUP BY %s" % (r_ag, r_ag)):
                        runs_by_agent[r["a"]] = r["c"]
                    where = []
                    if r_end:
                        where.append("%s IS NULL" % r_end)
                    if r_st:
                        where.append(("%s NOT IN ('completed','failed','cancelled','error','timeout','permanent_error','transient_error')" if r_end else "%s IN ('running','started')") % r_st)
                    if where:
                        q = "SELECT %s a%s%s FROM agent_runs WHERE %s ORDER BY rowid DESC LIMIT 10" % (
                            r_ag, (", %s t" % r_task) if r_task else "", (", %s s" % r_start) if r_start else "", " AND ".join(where))
                        live_ids = set(x["id"] for x in running_tasks)
                        for r in con.execute(q):
                            d = dict(r)
                            tid = str(d.get("t") or "")[:8]
                            if r_task and tid not in live_ids:
                                continue  # 任务已结束的残留记录不算在跑
                            running_by_agent.setdefault(d["a"], {"task": tid, "since": ts_text(d.get("s"))})

                hcols = self.columns(con, "agent_health")
                h_ag = pick(hcols, "agent_name", "agent")
                h_st = pick(hcols, "status", "state")
                h_pr, h_mo = pick(hcols, "provider"), pick(hcols, "model")
                h_at = pick(hcols, "checked_at", "updated_at", "probed_at", "created_at")
                h_er = pick(hcols, "error", "last_error", "reason")
                if h_ag:
                    for r in con.execute("SELECT * FROM agent_health"):
                        d = dict(r)
                        health[d.get(h_ag)] = {"status": d.get(h_st), "provider": d.get(h_pr), "model": d.get(h_mo),
                                               "at": ts_text(d.get(h_at)), "error": short(d.get(h_er), 80) if h_er and d.get(h_er) else None}

                mcols = self.columns(con, "memory_candidates")
                m_st = pick(mcols, "status", "stage")
                if m_st:
                    pending_review = con.execute(
                        "SELECT COUNT(*) FROM memory_candidates WHERE %s LIKE 'pending%%'" % m_st).fetchone()[0]

                dcols = self.columns(con, "route_decisions")
                d_rt = pick(dcols, "route", "decision")
                if d_rt:
                    for r in con.execute("SELECT %s r, COUNT(*) c FROM route_decisions GROUP BY %s" % (d_rt, d_rt)):
                        route_counts[r["r"]] = r["c"]

                events_total = con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
                max_seq = con.execute("SELECT MAX(sequence) FROM events").fetchone()[0] or 0
                if self.last_seq is not None and max_seq > self.last_seq:
                    for r in con.execute("SELECT sequence, event_type, payload_json FROM events WHERE sequence > ? ORDER BY sequence LIMIT 500", (self.last_seq,)):
                        new_events.append((r["event_type"], self.payload_agent(r["payload_json"])))
                self.last_seq = max_seq
                for r in con.execute("SELECT sequence, task_id, event_type, payload_json, created_at FROM events ORDER BY sequence DESC LIMIT 60"):
                    events_out.append(self.format_event(r))
                # 卡 07 补充投影：复用同一只读连接，绝不写库、不派活、不调模型。
                # 每个投影自带 available 标志与 problems，API 不可用与数量 0 明确区分。
                try:
                    from xiaoba_agentos.read_snapshot import read_tx_scope as _tx_scope
                except ImportError:
                    _tx_scope = lambda _c: contextlib.nullcontext()
                with _tx_scope(con):
                    shared_assessments = _assessments(con)
                    ops = {"available": True, "schema": OPS_SCHEMA_VERSION,
                           "todayLedger": today_ledger(con),
                           "weeklyScores": weekly_agent_model_scores(con, _preloaded=shared_assessments),
                           "permanentRanking": permanent_total_ranking(con),
                           "b19": b19_consecutive_failures(con, _preloaded=shared_assessments),
                           "poolNodes": dynamic_pool_nodes(con, self.pool_readiness),
                           "knowlpTelemetry": knowlp_telemetry}
        except Exception as e:  # 数据库不可读时仍返回其余状态
            warnings.append("数据库读取失败：%s" % e)

        for et, ag in new_events:
            self.arrivals.append((t, et, ag))
        if log_grew:
            self.arrivals.append((t, "worker.poll", None))
        while self.arrivals and t - self.arrivals[0][0] > 120:
            self.arrivals.popleft()

        # ---------- 节点 ----------
        agents_cfg = self.agents_config()
        queue_depth = sum(c for s, c in tasks_by_status.items() if s not in ("completed", "failed", "cancelled", "retired"))
        done = tasks_by_status.get("completed", 0)
        failed = tasks_by_status.get("failed", 0)
        win = [x for x in recent_tasks if x["status"] in ("completed", "failed")]
        success = (sum(1 for x in win if x["status"] == "completed") / len(win)) if win else None
        activity = collections.Counter()
        for (_, et, ag) in self.arrivals:
            activity[self.event_source(et, ag)] += 1

        gate_status = {"idle": "ok", "completed": "ok", "worker_started": "ok", "candidate_required": "warn",
                       "degraded_health": "warn", "blocked_configuration": "down"}.get(last_status, "idle")
        status_text = {"idle": "空闲轮询", "completed": "刚完成任务", "worker_started": "刚启动", "degraded_health": "后台健康降级",
                       "blocked_configuration": "配置受阻", "candidate_required": "等待候选"}.get(last_status, last_status or "无记录")

        def node(nid, status, summary, **f):
            nodes[nid] = {"id": nid, "status": status, "summary": summary, "activity": activity.get(nid, 0)}
            facts[nid].update({k: v for k, v in f.items() if v is not None})

        node("host", "ok", "Codex / 桌面会话", 路由决定累计=sum(route_counts.values()) or None,
             路由分布="、".join("%s %d" % (k, v) for k, v in route_counts.most_common()) or None)
        node("cli", "ok" if rel_status in (None, "verified_immutable") else "warn", "v%s · %s" % (version, "已校验" if rel_status == "verified_immutable" else (rel_status or "未知")),
             当前发布="v" + version, 发布状态=rel_status)
        node("router", "ok", "规则路由 · 不调模型", direct=route_counts.get("direct"), agentos_multi=route_counts.get("agentos_multi"),
             review=route_counts.get("review"), ask_user=route_counts.get("ask_user"))
        node("knowlp", "ok" if Path("/Users/suzhizhou/Documents/Codex/KnowLP/runtime/knowlp_mcp.py").exists() else "warn", "提交时冻结检索结果",
             图目录=".runtime/knowlp")
        node("queue", "busy" if queue_depth else "ok", "待处理 %d · 完成 %d · 失败 %d" % (queue_depth, done, failed),
             **{"状态分布": "、".join("%s %d" % (k, v) for k, v in sorted(tasks_by_status.items())) or "空"})
        node("worker", ("busy" if running_tasks else "ok") if worker_up else "down",
             ("pid %s · 运行 %s" % (worker_pid, fmt_dur(uptime))) if worker_up else "进程未运行",
             进程=worker_pid, 最近轮询=status_text, 数据库版本=ws.get("database_schema_version"))
        node("gate", gate_status if worker_up else "down", status_text,
             近200行=("、".join("%s %d" % kv for kv in collections.Counter(recent_status).most_common())) or None)
        agents_out = []
        for name, nid in AGENT_NODE.items():
            enabled = agents_cfg.get(name, {}).get("enabled", False)
            h = health.get(name) or {}
            run = running_by_agent.get(name)
            if not enabled:
                st = "disabled"
            elif run:
                st = "busy"
            elif (h.get("status") or "") in ("healthy", "ok"):
                st = "ok"
            elif h.get("status"):
                st = "warn"
            else:
                st = "idle"
            model = " · ".join(x for x in (h.get("provider"), h.get("model")) if x)   # 上次探针那一刻的值
            node(nid, st, ("已禁用" if not enabled else (model or "未探测")), 探针状态=h.get("status"),
                 最近探针=h.get("at"), 探针时模型=model or None,
                 运行次数=runs_by_agent.get(name), 当前任务=(run or {}).get("task"), 错误=h.get("error"))
            agents_out.append({"id": nid, "name": AGENT_LABEL[name], "key": name, "status": st, "model": model or "—",
                               "modelNow": None, "modelSource": "historical_probe",
                               "task": (run or {}).get("task") or ("—" if enabled else "已禁用"), "runs": runs_by_agent.get(name, 0),
                               "probeAt": h.get("at")})
        node("judge", "ok", ("上次胜者 %s" % last_completed["winner"]) if last_completed else "等待两份合格结果",
             上次任务=str((last_completed or {}).get("task_id") or "")[:8] or None,
             上次得分=("、".join("%s %.3f" % kv for kv in (last_completed or {}).get("scores", {}).items()) or None) if last_completed else None)
        node("audit", "ok", "累计 %d 条 · 哈希链" % events_total, 事件总数=events_total)
        node("outbox", "warn" if pending_review else "ok", "待审核 %d" % pending_review, 待审核候选=pending_review)
        rq = self.review_queue() if rq is None else rq
        where = {"managed": "由监看中心运行", "external": "沿用已在运行的后端"}.get(rq.get("mode"), "未连接")
        node("review", ("warn" if rq["pending"] else "ok") if rq["online"] else ("idle" if rq.get("starting") else "down"),
             "监看中心内 · %s" % (("待审 %d" % rq["pending"]) if rq["online"] else ("启动中" if rq.get("starting") else "不可用")),
             后端=where, 待审=rq["pending"] if rq["online"] else None, 第二大脑同步=rq.get("syncState"),
             同步时间=rq.get("syncAt"), 错误=rq.get("error") or None)
        node("vault", "ok" if Path("/Users/suzhizhou/Documents/私人助理/第二大脑").exists() else "warn",
             "Obsidian · 经验库", 目录="第二大脑")
        for nid in nodes:
            nodes[nid]["facts"] = facts[nid]

        # ---------- 链路 ----------
        rates = collections.Counter()
        for (_, et, ag) in self.arrivals:
            for pair in EVENT_LINKS.get(et, []):
                rates[pair] += 1
            an = AGENT_NODE.get(ag or "")
            if an and et.startswith(("agent.", "health.")):
                rates[("gate", an)] += 1
                if et == "agent.finished":
                    rates[(an, "judge")] += 1
            if et == "worker.poll":
                rates[("queue", "worker")] += 0.3
        links = [{"from": a, "to": b, "rate": min(4.0, 0.4 + c / 3.0)} for (a, b), c in rates.items()]
        for name, run in running_by_agent.items():
            an = AGENT_NODE.get(name)
            if an:
                links.append({"from": "gate", "to": an, "rate": 1.2})

        sys_status = "down" if not worker_up else ("warn" if gate_status in ("warn", "down") else "ok")
        healthy = sum(1 for n in ("agy_review", "dsh_review") if (health.get(n) or {}).get("status") in ("healthy", "ok"))
        pool = ops["poolNodes"]
        # 卡 07：全局节点健康以真实动态 Agent 池为准，removed 不计、旧固定双槽不再作为统计来源。
        # pool 不可读时明确标记，而不是回退到旧的固定两槽当“健康”。
        dynamic_node_health = {
            "source": "agent_pool" if pool["available"] else "unavailable",
            "ready": pool["healthy"] if pool["available"] else None,
            "enabled": pool["enabled"] if pool["available"] else None,
            "available": pool["available"],
            "legacyFixedTwo": healthy,
        }
        return {
            "ts": now_iso(),
            "source": "live",
            "schema": SCHEMA_VERSION,
            "system": {"status": sys_status, "version": version, "uptimeSec": uptime, "note": "；".join(warnings) or None},
            "metrics": {"todayTasks": today_tasks, "successRate": success, "queueDepth": queue_depth,
                        "pendingReview": pending_review, "healthyAgents": healthy, "eventsTotal": events_total},
            "nodes": list(nodes.values()),
            "links": links,
            "agents": agents_out,
            "reviewQueue": rq,
            "events": events_out,
            "eventsMode": "replace",
            # 卡 07 C07-03：新增只读投影，独立于旧字段，旧读者忽略即可。
            "ops": ops,
            "nodeHealth": dynamic_node_health,
        }

    def review_queue(self):
        review = self.review
        if review is None:
            return {"online": False, "items": [], "pending": 0, "byStage": {}, "recentDecisions": [], "error": "裁决模块未启用"}
        return review.queue_summary(ts_text)

    def payload_agent(self, payload):
        try:
            p = json.loads(payload or "{}")
            for k in ("agent", "agent_name", "agent_id", "name"):
                if isinstance(p.get(k), str):
                    return p[k]
        except Exception:
            pass
        return None

    def event_source(self, et, agent):
        if agent in AGENT_NODE and et.startswith(("agent.", "health.")):
            return AGENT_NODE[agent]
        if et == "worker.poll":
            return "worker"
        for prefix, nid in EVENT_SOURCE:
            if et.startswith(prefix):
                return nid
        return "audit"

    def format_event(self, r):
        et = r["event_type"] or ""
        agent = self.payload_agent(r["payload_json"])
        low = et.lower()
        level = "error" if any(k in low for k in ("fail", "error", "frozen")) else (
            "warn" if any(k in low for k in ("degrad", "block", "retry", "timeout", "reject")) else "info")
        msg = EVENT_LABEL.get(et, et)
        if agent:
            msg += " · " + AGENT_LABEL.get(agent, agent)
        if r["task_id"]:
            msg += " · 任务 " + str(r["task_id"])[:8]
        return {"ts": ts_text(r["created_at"]), "level": level, "source": self.event_source(et, agent), "msg": msg, "type": et}


def fmt_dur(s):
    if s is None:
        return "—"
    d, h, m = s // 86400, s % 86400 // 3600, s % 3600 // 60
    return "%d天%d时" % (d, h) if d else ("%d时%d分" % (h, m) if h else "%d分" % m)


# ---------------------------------------------------------------------------
# 卡 07 C07-03：运行总览补充投影。全部只读，不调用 CLI、不改库、不派活、不调模型。
# 每个投影都区分“API 不可用 / 数量 0”两种状态，绝不把读不到缓存成假健康。
# event payload 结构随版本变化，所以这里只做防御式解析，坏行跳过并在 problems 里可见。
# ---------------------------------------------------------------------------
SHANGHAI_ZONE = datetime.timezone(datetime.timedelta(hours=8))
OPS_SCHEMA_VERSION = 1
UNRECORDED_EXECUTOR = "未记录执行者"
UNRECORDED_TIME = "未记录"
LEDGER_RESULT_LABELS = {
    "completed": "已完成",
    "direct_completed": "直办已完成",
    "failed": "失败",
    "abandoned": "已放弃",
    "cancelled": "已取消",
    "frozen_paused": "已冻结",
    "resume_ready": "已冻结",
    "frozen": "已冻结",
    "constraint_hold": "暂挂待核对",
    "running": "运行中",
    "pending": "排队中",
    "queued": "排队中",
    "retry": "等待重试",
    "retired": "已退役",
}


def _week_start(day):
    """自然周（周一）起始 ISO 日期，Asia/Shanghai。"""
    d = datetime.date.fromisoformat(day) if isinstance(day, str) else day
    return (d - datetime.timedelta(days=d.weekday())).isoformat()


def _op_available(items, problems, available=True):
    """available 只表示“数据源可读”；坏行被隔离写进 problems，不等于不可用。"""
    return {"available": available, "items": items, "problems": problems}


def _ranking_result(items, problems, available=True, state=None):
    """正式复用排名统一结构：显式区分空态（empty）、正常（ok）与异常（degraded / error）。"""
    cleaned = [str(p) for p in (problems or []) if str(p).strip()]
    if not available:
        if not cleaned:
            cleaned = ["正式复用分账本不可用"]
        resolved_state = "error"
    elif state in ("ok", "empty", "degraded", "error"):
        resolved_state = state
    elif cleaned:
        resolved_state = "degraded" if items else "error"
    else:
        resolved_state = "ok" if items else "empty"
    return {"available": available, "state": resolved_state, "items": items, "problems": cleaned}


def _ts_shanghai(val):
    """按 Asia/Shanghai 格式化 Unix 秒时间戳；非空文本原样保留，空值或无效数返回 None。"""
    if isinstance(val, (int, float)) and not isinstance(val, bool) and _finite_number(val):
        try:
            return datetime.datetime.fromtimestamp(val, SHANGHAI_ZONE).strftime("%Y-%m-%d %H:%M:%S")
        except (OSError, OverflowError, ValueError):
            return None
    if isinstance(val, str):
        text = val.strip()
        return text or None
    return None


def _int_or_none(val):
    if type(val) is int:
        return val
    if type(val) is float and _finite_number(val) and val.is_integer():
        return int(val)
    return None


def _load_pool_node_names(con, problems):
    """从 ri_sources 只读解析动态池节点 ID → 展示名称，便于台账展示真实执行者。"""
    if not exists_table(con, "ri_sources"):
        return {}
    names = {}
    try:
        for row in con.execute("SELECT id, data FROM ri_sources"):
            try:
                source = json.loads(row[1])
            except (ValueError, TypeError):
                continue
            if isinstance(source, dict) and isinstance(source.get("node"), dict):
                name = str(source["node"].get("name") or "").strip()
                if name:
                    names[str(row[0])] = name[:60]
    except sqlite3.Error as exc:
        problems.append("执行者节点名读取跳过：" + type(exc).__name__)
    return names


def _resolve_executor_name(raw, node_names):
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    return node_names.get(text) or AGENT_LABEL.get(text) or text


def _unique_names(raw_list, node_names):
    seen = set()
    out = []
    for raw in raw_list:
        resolved = _resolve_executor_name(raw, node_names)
        if resolved and resolved not in seen:
            seen.add(resolved)
            out.append(resolved)
    return out


# 仅登记经过实测确认的同层模型改名等价关系；严禁跨档位（如 Neon 与 Hydrogen）合并。
MODEL_DISPLAY_ALIASES = {
    "Gemini 4 Hydrogen (XHigh)": "Gemini Hydrogen (XHigh)",
}


def _row_sort_ts(value):
    if value is None:
        return 0.0
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return 0.0
        try:
            return float(text)
        except ValueError:
            pass
        try:
            dt = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=SHANGHAI_ZONE)
            return dt.timestamp()
        except ValueError:
            return 0.0
    return 0.0


def _direct_completed_ledger_rows(con, day, day_start, day_end, existing_task_ids, problems, task_id_col=None):
    """Project same-day task.direct_completed events by Shanghai bounds, deduped against all tasks."""
    if not exists_table(con, "events"):
        return []
    ecols = set(r[1] for r in con.execute("PRAGMA table_info(events)"))
    if not {"event_type", "created_at", "payload_json"} <= ecols:
        return []
    order = "sequence ASC" if "sequence" in ecols else "rowid ASC"
    latest_by_id = {}
    invalid_count = 0
    try:
        for r in con.execute(
            "SELECT created_at, payload_json FROM events "
            "WHERE event_type='task.direct_completed' ORDER BY " + order
        ):
            eat, eraw = r[0], r[1]
            sort_ts = _row_sort_ts(eat)
            if sort_ts <= 0.0:
                invalid_count += 1
                continue
            if not (day_start <= sort_ts < day_end):
                continue
            if not eraw:
                invalid_count += 1
                continue
            try:
                payload = json.loads(eraw)
            except (ValueError, TypeError):
                invalid_count += 1
                continue
            if not isinstance(payload, dict):
                invalid_count += 1
                continue
            real_task = payload.get("real_task")
            if not isinstance(real_task, dict):
                invalid_count += 1
                continue
            rt_id = str(real_task.get("id") or "").strip()
            if not rt_id or rt_id in existing_task_ids:
                continue
            completed_at = _ts_shanghai(eat)
            desc = real_task.get("description") or rt_id
            latest_by_id[rt_id] = (
                sort_ts,
                {
                    "task_id": rt_id[:8],
                    "title": short(desc),
                    "status": "direct_completed",
                    "result_status": "direct_completed",
                    "result_label": LEDGER_RESULT_LABELS["direct_completed"],
                    "executor": ["宿主直办"],
                    "executor_text": "宿主直办",
                    "completed_at": completed_at,
                    "completed_at_text": completed_at if completed_at else UNRECORDED_TIME,
                    "attempts": None,
                    "max_attempts": None,
                    "attempts_text": "—",
                    "progress": LEDGER_RESULT_LABELS["direct_completed"],
                    "created": completed_at,
                    "error": None,
                },
            )
    except sqlite3.Error as exc:
        problems.append("直办台账读取跳过：" + type(exc).__name__)
    if invalid_count:
        problems.append(f"直办完成事件结构无效，已跳过 {invalid_count} 条")
    if latest_by_id and task_id_col:
        candidates = tuple(latest_by_id)
        try:
            for start in range(0, len(candidates), 500):
                chunk = candidates[start:start + 500]
                marks = ",".join("?" * len(chunk))
                for (found_tid,) in con.execute(
                    "SELECT %s FROM tasks WHERE %s IN (%s)" % (task_id_col, task_id_col, marks),
                    chunk,
                ):
                    if found_tid is not None:
                        latest_by_id.pop(str(found_tid), None)
        except sqlite3.Error as exc:
            problems.append("全量任务去重查询跳过：" + type(exc).__name__)
    return list(latest_by_id.values())


def today_ledger(con, day=None, limit=200):
    """今日台账：真实结果、执行者（缺失写未记录执行者）、完成时间（缺完成证据写未记录）、尝试次数单列。只读。

    available=False 表示读不到（表/列缺失或查询失败），与“今天 0 个任务”严格区分。
    """
    day = day or datetime.datetime.now(SHANGHAI_ZONE).date().isoformat()
    problems = []
    try:
        tcols = [r[1] for r in con.execute("PRAGMA table_info(tasks)")]
        if not tcols:
            return _op_available([], ["tasks 表不可读"], available=False)
        t_id = pick(tcols, "task_id", "id")
        t_title = pick(tcols, "title", "summary", "prompt")
        t_status = pick(tcols, "status")
        t_created = pick(tcols, "created_at", "submitted_at")
        t_attempts = "attempts" if "attempts" in tcols else None
        t_max = "max_attempts" if "max_attempts" in tcols else None
        t_completed = "completed_at" if "completed_at" in tcols else ("finished_at" if "finished_at" in tcols else None)
        t_mode = "execution_mode" if "execution_mode" in tcols else None
        t_snapshot = "execution_snapshot_json" if "execution_snapshot_json" in tcols else None
        t_provenance = "provenance_json" if "provenance_json" in tcols else None
        t_error = "last_error" if "last_error" in tcols else None
        if not (t_id and t_status and t_created):
            return _op_available([], ["tasks 缺少台账所需列"], available=False)
        day_start = datetime.datetime.combine(datetime.date.fromisoformat(day), datetime.time.min, tzinfo=SHANGHAI_ZONE).timestamp()
        day_end = day_start + 86400
        selected_cols = list(dict.fromkeys(
            c for c in (t_id, t_title, t_status, t_created, t_attempts, t_max,
                        t_completed, t_mode, t_snapshot, t_provenance, t_error) if c
        ))
        cursor = con.execute(
            "SELECT %s FROM tasks WHERE (typeof(%s) IN ('real','integer') AND %s>=? AND %s<?) "
            "OR %s LIKE ? ORDER BY %s DESC LIMIT ?" % (
                ", ".join(selected_cols),
                t_created, t_created, t_created, t_created, t_created),
            (day_start, day_end, day + "%", limit))
        cols = [d[0] for d in cursor.description]
        rows = cursor.fetchall()
        task_dicts = [dict(zip(cols, r)) for r in rows]
        task_ids = [str(d.get(t_id)) for d in task_dicts]
        existing_task_ids = set(task_ids)
        placeholders = ",".join("?" * len(task_ids)) if task_ids else ""
        node_names = _load_pool_node_names(con, problems) if task_ids else {}

        run_executors = {}
        if task_ids and exists_table(con, "agent_runs"):
            acols = [r[1] for r in con.execute("PRAGMA table_info(agent_runs)")]
            a_name = pick(acols, "agent_name", "agent")
            a_task = pick(acols, "task_id")
            a_created = pick(acols, "created_at", "started_at")
            if a_name and a_task:
                try:
                    order = ("%s ASC, rowid ASC" % a_created) if a_created else "rowid ASC"
                    for r in con.execute(
                        "SELECT %s,%s FROM agent_runs WHERE %s IN (%s) ORDER BY %s" % (
                            a_task, a_name, a_task, placeholders, order),
                        task_ids,
                    ):
                        run_executors.setdefault(str(r[0]), []).append(r[1])
                except sqlite3.Error as exc:
                    problems.append("执行者读取跳过：" + type(exc).__name__)

        completed_event_at = {}
        completed_result_sha = {}
        terminal_event = {}
        authored_events = {}
        participant_executors = {}
        event_executors = {}
        if task_ids and exists_table(con, "events"):
            ecols = set(r[1] for r in con.execute("PRAGMA table_info(events)"))
            if {"task_id", "event_type", "created_at", "payload_json"} <= ecols:
                order = "sequence ASC" if "sequence" in ecols else "rowid ASC"
                try:
                    ev_types = (
                        "task.completed", "task.failed", "task.abandoned", "task.cancelled",
                        "task.participant_recorded", "memory.candidate_authored",
                        "agent.started", "agent.finished",
                    )
                    ev_placeholders = ",".join("?" * len(ev_types))
                    for r in con.execute(
                        "SELECT task_id, event_type, created_at, payload_json FROM events "
                        "WHERE task_id IN (%s) AND event_type IN (%s) ORDER BY %s" % (
                            placeholders, ev_placeholders, order),
                        (*task_ids, *ev_types),
                    ):
                        etid, etype, eat, eraw = str(r[0]), str(r[1]), r[2], r[3]
                        payload = None
                        if eraw is not None:
                            try:
                                parsed = json.loads(eraw)
                                if isinstance(parsed, dict):
                                    payload = parsed
                            except (ValueError, TypeError):
                                payload = None
                        if etype == "task.completed":
                            completed_event_at[etid] = eat
                            terminal_event[etid] = etype
                            if payload and isinstance(payload.get("result_sha256"), str) and payload["result_sha256"].strip():
                                completed_result_sha[etid] = payload["result_sha256"].strip()
                        elif etype in ("task.failed", "task.abandoned", "task.cancelled"):
                            terminal_event[etid] = etype
                        elif payload is not None:
                            if etype == "task.participant_recorded":
                                # 仅采纳明确 role='executor' 的参与事件，绝不把 author/collaborator 混成执行者
                                if payload.get("role") == "executor" and isinstance(payload.get("actor_id"), str) and payload["actor_id"].strip():
                                    participant_executors.setdefault(etid, []).append(payload["actor_id"].strip())
                            elif etype == "memory.candidate_authored":
                                authored_events[etid] = payload
                            elif etype in ("agent.started", "agent.finished"):
                                agent_val = payload.get("agent") or payload.get("agent_name")
                                if isinstance(agent_val, str) and agent_val.strip():
                                    event_executors.setdefault(etid, []).append(agent_val.strip())
                except sqlite3.Error as exc:
                    problems.append("事件台账读取跳过：" + type(exc).__name__)

        pending_holds = set()
        if task_ids and exists_table(con, "constraint_holds"):
            ccols = set(r[1] for r in con.execute("PRAGMA table_info(constraint_holds)"))
            if {"task_id", "status"} <= ccols:
                try:
                    for r in con.execute(
                        "SELECT task_id FROM constraint_holds WHERE status='pending' AND task_id IN (%s)" % placeholders,
                        task_ids,
                    ):
                        pending_holds.add(str(r[0]))
                except sqlite3.Error as exc:
                    problems.append("暂挂状态读取跳过：" + type(exc).__name__)

        sortable_ledger = []
        for d in task_dicts:
            tid = str(d.get(t_id))
            raw_status = str(d.get(t_status) or "").strip()
            last_error = str(d.get(t_error) or "").strip() if t_error else ""
            exec_mode = str(d.get(t_mode) or "").strip() if t_mode else ""
            prov = None
            if t_provenance and d.get(t_provenance):
                try:
                    parsed_prov = json.loads(d.get(t_provenance))
                    if isinstance(parsed_prov, dict):
                        prov = parsed_prov
                except (ValueError, TypeError):
                    pass
            prov_status = prov.get("status") if prov else None
            prov_kind = prov.get("kind") if prov else None

            term_ev = terminal_event.get(tid)
            if raw_status == "completed":
                result_status = "constraint_hold" if (tid in pending_holds or prov_status == "constraint_hold") else "completed"
            elif raw_status == "failed":
                if term_ev == "task.abandoned" or (not term_ev and last_error.startswith("用户放弃")):
                    result_status = "abandoned"
                elif term_ev == "task.cancelled" or (not term_ev and last_error.startswith("用户取消")):
                    result_status = "cancelled"
                else:
                    result_status = "failed"
            elif raw_status in ("frozen_paused", "resume_ready", "frozen"):
                result_status = "frozen_paused"
            elif raw_status in ("pending", "queued"):
                result_status = "pending"
            elif raw_status:
                result_status = raw_status
            else:
                result_status = "unknown"
            result_label = LEDGER_RESULT_LABELS.get(result_status) or (raw_status if raw_status else "状态缺失")

            # 执行者仅取真实执行证据：agent_runs -> role='executor' 参与事件 -> agent.started/finished 事件。
            # 一般候选作者不等同于执行者；仅当 host_authored 直写任务同时具备 session_model_direct、
            # task.completed 与 external_agents_called=False 的 memory.candidate_authored 业务事件且无冲突时，
            # 才可证明作者即本次唯一直接执行者。
            exec_list = _unique_names(run_executors.get(tid, []), node_names)
            if not exec_list and tid in participant_executors:
                exec_list = _unique_names(participant_executors[tid], node_names)
            if not exec_list and tid in event_executors:
                exec_list = _unique_names(event_executors[tid], node_names)
            if (not exec_list and result_status == "completed"
                    and exec_mode == "host_authored"
                    and prov_kind == "session_model_direct"
                    and tid in completed_event_at
                    and tid in authored_events):
                authored = authored_events[tid]
                authored_actor = authored.get("author")
                body_sha = authored.get("body_sha256")
                result_sha = completed_result_sha.get(tid)
                sha_bound = (body_sha is None) or (isinstance(body_sha, str) and bool(result_sha) and body_sha.strip() == result_sha)
                snap_conflict = False
                if t_snapshot and d.get(t_snapshot):
                    try:
                        snap = json.loads(d.get(t_snapshot))
                        snap_author = snap.get("author") if isinstance(snap, dict) else None
                        if isinstance(snap_author, str) and snap_author.strip() and isinstance(authored_actor, str):
                            snap_conflict = snap_author.strip() != authored_actor.strip()
                    except (ValueError, TypeError):
                        snap_conflict = True
                if (authored.get("external_agents_called") is False
                        and isinstance(authored_actor, str) and authored_actor.strip()
                        and sha_bound and not snap_conflict):
                    exec_list = _unique_names([authored_actor], node_names)
            executor_text = "、".join(exec_list) if exec_list else UNRECORDED_EXECUTOR

            # 完成时间仅采信明确完成证据（显式 completed_at/finished_at 列或 task.completed 事件）；
            # 绝不回退到通用 updated_at，避免后续裁决、弃用或改名更新把更新时间误报成完成时间。
            completed_at = None
            completed_at_text = "—"
            if result_status == "completed":
                raw_completed = None
                if t_completed and d.get(t_completed) is not None:
                    raw_completed = d.get(t_completed)
                elif completed_event_at.get(tid) is not None:
                    raw_completed = completed_event_at.get(tid)
                completed_at = _ts_shanghai(raw_completed)
                completed_at_text = completed_at if completed_at else UNRECORDED_TIME

            attempts_val = _int_or_none(d.get(t_attempts)) if t_attempts else None
            max_val = _int_or_none(d.get(t_max)) if t_max else None
            if attempts_val is not None and max_val is not None:
                attempts_text = "%d/%d" % (attempts_val, max_val)
            elif attempts_val is not None:
                attempts_text = str(attempts_val)
            else:
                attempts_text = "—"

            sortable_ledger.append((_row_sort_ts(d.get(t_created)), {
                "task_id": tid[:8],
                "title": short(d.get(t_title)) if t_title else "",
                "status": raw_status or d.get(t_status),
                "result_status": result_status,
                "result_label": result_label,
                "executor": exec_list,
                "executor_text": executor_text,
                "completed_at": completed_at,
                "completed_at_text": completed_at_text,
                "attempts": attempts_val,
                "max_attempts": max_val,
                "attempts_text": attempts_text,
                "progress": result_label,
                "created": _ts_shanghai(d.get(t_created)),
                "error": short(last_error, 80) if (last_error and result_status in ("failed", "frozen_paused", "retry")) else None,
            }))
        sortable_ledger.extend(_direct_completed_ledger_rows(
            con, day, day_start, day_end, existing_task_ids, problems, task_id_col=t_id))
        sortable_ledger.sort(key=lambda item: item[0], reverse=True)
        ledger = [item[1] for item in sortable_ledger[:limit]]
        return _op_available(ledger, problems)
    except sqlite3.Error as exc:
        return _op_available([], ["台账读取失败：" + type(exc).__name__], available=False)


def _finite_number(val):
    if type(val) not in (int, float):
        return False
    try:
        return math.isfinite(val)
    except OverflowError:
        return False


def _event_payloads(con, event_type, problems):
    for row in con.execute("SELECT sequence,created_at,payload_json FROM events WHERE event_type=? ORDER BY sequence", (event_type,)):
        try:
            value = json.loads(row["payload_json"])
            if not isinstance(value, dict):
                raise ValueError("事件不是对象")
            yield value, row["created_at"]
        except (ValueError, TypeError, OverflowError):
            problems.append("事件 %s 结构无效，已隔离" % row["sequence"])


def _assessments(con):
    """Use the release-owned ledger audit; never infer scores from raw revisions."""
    try:
        from xiaoba_agentos.task_scores import audit_ledger_tx
        if not exists_table(con, "events"):
            return [], ["events 表不可读"], False
        audit = audit_ledger_tx(con)
        problems = list(audit["problems"])
        rows = []
        for value in audit["valid_rows"]:
            if value.get("outcome") == "void":
                continue
            if (not all(isinstance(value.get(k), str) and value[k].strip()
                        for k in ("source_ref", "node_id", "task_id", "week_start", "role"))
                    or value.get("role") not in ("review", "collaborate")
                    or value.get("model") is not None and not isinstance(value["model"], str)):
                problems.append("评分 %s 身份字段无效，已隔离" % value["id"])
                continue
            rows.append(value)
        return rows, problems, audit["reason"] != "chain_invalid"
    except (ImportError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
        return [], ["评分账本核验不可用：" + type(exc).__name__], False


def weekly_agent_model_scores(con, day=None, *, _preloaded=None):
    """Aggregate only the latest audited nonvoid assessment for each task/node/role."""
    day = day or datetime.datetime.now(SHANGHAI_ZONE).date().isoformat()
    start = _week_start(day)
    rows, problems, available = _assessments(con) if _preloaded is None else (
        _preloaded[0], list(_preloaded[1]), _preloaded[2]
    )
    groups = {}
    for current in rows:
        if current["week_start"] != start:
            continue
        role, reviewer = current["role"], current["source_ref"]
        raw_model = current.get("model") or "未登记模型"
        model = MODEL_DISPLAY_ALIASES.get(raw_model, raw_model)
        group = groups.setdefault((role, reviewer, model), {
            "role": role, "reviewer": reviewer, "model": model,
            "raw_models": set(),
            "points": 0, "tasks": 0, "good_tasks": 0})
        group["raw_models"].add(raw_model)
        group["points"] += current["points"]
        group["tasks"] += 1
        group["good_tasks"] += current["points"]
    ranking = list(groups.values())
    for group in ranking:
        group["raw_models"] = sorted(group["raw_models"])
        group["success_rate"] = round(group["good_tasks"] / group["tasks"], 4)
    ranking.sort(key=lambda g: (-g["points"], -g["success_rate"], g["reviewer"], g["model"]))
    return {"available": available, "week_start": start, "items": ranking, "problems": problems}


def permanent_total_ranking(con):
    """正式经验永久总分排名，复用发布账本的事件链与逐条绑定校验，显式区分空态与异常。只读。"""
    try:
        if not exists_table(con, "events"):
            return _ranking_result([], ["events 表不可读"], available=False)
        from xiaoba_agentos.reuse_scores import snapshot_tx

        snapshot = snapshot_tx(con)
        if (not isinstance(snapshot, dict)
                or not isinstance(snapshot.get("problems"), list)
                or not isinstance(snapshot.get("items"), list)):
            return _ranking_result([], ["永久总分账本返回结构无效"], available=False)
        problems = snapshot["problems"]
        if not snapshot.get("available"):
            reasons = [p.get("reason", "复用分账本不可用") if isinstance(p, dict) else str(p)
                       for p in problems]
            return _ranking_result([], reasons or ["复用分账本不可用"], available=False)
        ranking = [{"source_task_id": item["source_task_id"], "score": item["score"], "used": item["used"]}
                   for item in snapshot["items"]]
        ranking.sort(key=lambda x: (-x["score"], -x["used"], x["source_task_id"]))
        return _ranking_result(ranking, [str(p) for p in problems], available=True)
    except sqlite3.Error as exc:
        return _ranking_result([], ["永久总分读取失败：" + type(exc).__name__], available=False)
    except (ImportError, KeyError, TypeError, ValueError, AttributeError, RuntimeError) as exc:
        return _ranking_result([], ["永久总分读取失败：" + type(exc).__name__], available=False)


def b19_consecutive_failures(con, *, _preloaded=None):
    """Latest audited assessments, ordered by original task completion, not correction time."""
    rows, problems, available = _assessments(con) if _preloaded is None else (
        _preloaded[0], list(_preloaded[1]), _preloaded[2]
    )
    streams = {}
    run_finished = {}
    task_updated = {}
    if rows:
        try:
            run_ids = tuple({r["run_id"] for r in rows if isinstance(r.get("run_id"), str) and r["run_id"]})
            if run_ids:
                for start in range(0, len(run_ids), 500):
                    chunk = run_ids[start:start + 500]
                    marks = ",".join("?" * len(chunk))
                    for rid, fin in con.execute(f"SELECT id, finished_at FROM agent_runs WHERE id IN ({marks})", chunk):
                        run_finished[str(rid)] = fin
            else:
                con.execute("SELECT finished_at FROM agent_runs WHERE 0").fetchall()
            t_ids = tuple({r["task_id"] for r in rows if isinstance(r.get("task_id"), str) and r["task_id"]})
            if t_ids:
                for start in range(0, len(t_ids), 500):
                    chunk = t_ids[start:start + 500]
                    marks = ",".join("?" * len(chunk))
                    for tid, upd in con.execute(f"SELECT id, updated_at FROM tasks WHERE id IN ({marks})", chunk):
                        task_updated[str(tid)] = upd
            else:
                con.execute("SELECT updated_at FROM tasks WHERE 0").fetchall()
        except sqlite3.Error as exc:
            return _op_available([], problems + ["B19 任务证据读取失败：" + type(exc).__name__], False)
    for current in rows:
        # Ledger insertion order breaks same-day ties for historical manual rows.
        # Native tasks have an exact completion timestamp that corrections retain.
        rid = current.get("run_id")
        fin = run_finished.get(rid) if isinstance(rid, str) else None
        upd = task_updated.get(current["task_id"])
        raw_completed = fin if fin is not None else (upd if upd is not None else 0)
        completed = raw_completed if _finite_number(raw_completed) else 0
        key = (current["source_ref"], current.get("model") or "未登记模型")
        streams.setdefault(key, []).append((current.get("completed_date", current.get("date", "")),
                                           completed, current["points"] == 0))
    items = []
    for (reviewer, model), values in streams.items():
        flags = [v[2] for v in sorted(values, key=lambda v: (v[0], v[1]))]
        streak = 0
        for flag in reversed(flags):
            if not flag:
                break
            streak += 1
        if streak:
            items.append({"reviewer": reviewer, "model": model, "consecutive": streak,
                          "total_unqualified": sum(flags), "total": len(flags)})
    items.sort(key=lambda x: (-x["consecutive"], x["reviewer"]))
    return _op_available(items, problems, available)


def dynamic_pool_nodes(con, readiness=None):
    """真实动态节点状态：从 ri_sources 读 Agent 池节点，removed 不计入可用。

    返回 available、节点明细与可用计数；读不到返回 available=False，绝不回退成
    旧的 AGY/DSH 固定双槽，也不用过期健康状态覆盖池节点新状态。
    """
    problems = []
    try:
        if not exists_table(con, "ri_sources"):
            return {"available": False, "nodes": [], "healthy": 0, "enabled": 0,
                    "problems": ["ri_sources 表不可读（未加载 Agent 池或只读连接失败）"]}
        nodes = []
        enabled = healthy = 0
        verified = callable(readiness)
        if not verified:
            problems.append("当前执行器未接入，不能用旧测试记录推断就绪数")
        for row in con.execute("SELECT id,data FROM ri_sources"):
            try:
                source = json.loads(row["data"])
            except (ValueError, TypeError):
                problems.append("节点记录解析失败，已跳过")
                continue
            if not isinstance(source, dict) or not isinstance(source.get("node"), dict):
                problems.append("节点 %s 缺少动态节点资料，已隔离" % row["id"])
                continue
            node = source["node"]
            if type(node.get("enabled")) is not bool or type(node.get("removed")) is not bool:
                problems.append("节点 %s 启用状态无效，已隔离" % row["id"])
                continue
            removed = node["removed"]
            on = node["enabled"] and not removed
            test = node.get("test") if isinstance(node.get("test"), dict) else {}
            # A stored pass alone does not account for changed executors, missing
            # evidence or a later cooldown. The active release owns that decision.
            state = {}
            if on and callable(readiness):
                try:
                    if source.get("reviewer_id") != row["id"]:
                        raise ValueError("node id mismatch")
                    state = readiness(con, source)
                    if not isinstance(state, dict) or type(state.get("ready")) is not bool:
                        raise ValueError("unreadable readiness")
                except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
                    verified = False
                    state = {}
                    problems.append("动态节点运行资格无法核验")
            ready = on and state.get("ready") is True and state.get("reason") == "tested"
            if on:
                enabled += 1
                if ready:
                    healthy += 1
            nodes.append({"node_id": row["id"], "name": str(node.get("name") or row["id"])[:60],
                          "model": node.get("model"), "enabled": on, "removed": removed,
                          "model_source": "pool_configuration", "ready": ready,
                          "test_status": test.get("status"),
                          "cooldown": on and state.get("reason") == "cooldown"})
        nodes.sort(key=lambda n: (n["removed"], not n["enabled"], n["node_id"]))
        return {"available": verified and not problems, "nodes": nodes, "healthy": healthy, "enabled": enabled,
                "problems": problems}
    except sqlite3.Error as exc:
        return {"available": False, "nodes": [], "healthy": 0, "enabled": 0,
                "problems": ["动态节点读取失败：" + type(exc).__name__]}


def _extract_knowlp_caller(row):
    """从轨迹记录提取调用方标识，兼容 KnowLP v3.0.12 session_id 命名与显式 caller 字段。"""
    explicit = row.get("caller")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()[:32]
    sid = row.get("session_id")
    if not isinstance(sid, str) or not sid.strip():
        return "unknown"
    text = sid.strip()
    if text.startswith("mcp-session-"):
        rest = text[len("mcp-session-"):]
        parts = [p for p in rest.split("-") if p]
        if len(parts) == 1 and len(parts[0]) == 8 and parts[0].isdigit():
            return "mcp"
        if len(parts) >= 2 and len(parts[0]) == 8 and parts[0].isdigit():
            return "-".join(parts[1:])[:32]
        if len(parts) >= 2 and len(parts[-1]) == 8 and parts[-1].isdigit():
            return "-".join(parts[:-1])[:32]
        return (rest or "mcp")[:32]
    return text[:32]


def read_knowlp_telemetry(trajectory_path, max_bytes=262144):
    """只读聚合 KnowLP v3.0.12 被动检索轨迹（trajectory.jsonl），产出命中热点与零命中盲区。

    显式区分“暂无记录（available=True, total=0）”与“不可读/软链拒绝（available=False）”；
    仅限尾部有界读取，损坏行隔离并记录到 problems，不阻塞 /api/status。
    """
    base = {
        "available": True,
        "total": 0,
        "healthProbes": 0,
        "topHits": [],
        "zeroHitQueries": [],
        "callers": [],
        "lastQueryAt": None,
        "avgDrift": None,
        "problems": [],
    }
    if trajectory_path is None:
        return {**base, "available": False, "problems": ["KnowLP 轨迹路径不可用"]}
    path = Path(trajectory_path)
    try:
        if path.parent.is_symlink() or path.is_symlink():
            return {**base, "available": False, "problems": ["KnowLP 轨迹路径拒绝软链接"]}
        if not path.exists():
            return base
        if not path.is_file():
            return {**base, "available": False, "problems": ["KnowLP 轨迹路径不是普通文件"]}
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            raw = f.read().decode("utf-8", "replace")
    except OSError as exc:
        return {**base, "available": False, "problems": ["KnowLP 轨迹读取失败：" + type(exc).__name__]}

    lines = raw.splitlines()
    if size > max_bytes and lines:
        lines = lines[1:]

    total = 0
    health_probes = 0
    bad_lines = 0
    hit_counts = collections.Counter()
    zero_counts = collections.Counter()
    caller_counts = collections.Counter()
    last_ts = 0.0
    drift_sum = 0.0
    drift_n = 0

    for ln in lines:
        if not ln.strip():
            continue
        try:
            row = json.loads(ln)
        except (ValueError, TypeError):
            bad_lines += 1
            continue
        if not isinstance(row, dict):
            bad_lines += 1
            continue
        if str(row.get("query") or "").strip() == "AgentOS health probe":
            health_probes += 1
            continue
        total += 1
        ts_val = _row_sort_ts(row.get("ts"))
        if ts_val > last_ts:
            last_ts = ts_val
        caller_counts[_extract_knowlp_caller(row)] += 1
        retrieved = row.get("retrieved")
        if isinstance(retrieved, list):
            seen_titles = set()
            for item in retrieved:
                if isinstance(item, str) and item.strip():
                    seen_titles.add(short(item.strip(), 80))
            if seen_titles:
                for title in seen_titles:
                    hit_counts[title] += 1
            else:
                q = short(row.get("query") or "", 60)
                if q:
                    zero_counts[q] += 1
        drift = row.get("drift_score")
        if _finite_number(drift):
            drift_sum += float(drift)
            drift_n += 1

    problems = []
    if bad_lines:
        problems.append("已隔离 %d 条损坏的 KnowLP 轨迹行" % bad_lines)
    top_hits = [{"title": k, "count": v} for k, v in sorted(hit_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]]
    zero_hits = [{"query": k, "count": v} for k, v in sorted(zero_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]]
    callers = [{"caller": k, "count": v} for k, v in sorted(caller_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:8]]
    return {
        "available": True,
        "total": total,
        "healthProbes": health_probes,
        "topHits": top_hits,
        "zeroHitQueries": zero_hits,
        "callers": callers,
        "lastQueryAt": _ts_shanghai(last_ts) if last_ts > 0.0 else None,
        "avgDrift": round(drift_sum / drift_n, 4) if drift_n else None,
        "problems": problems,
    }


def exists_table(con, table):
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())


class OverviewModule(Module):
    id, title, kind = "overview", "运行总览", "view"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.monitor = Monitor(ctx.config["agentos_project"], cfg.agentos_config_path(ctx.config))

    def start(self):
        self.monitor.review = self.ctx.modules.get("review")
        loader = self.ctx.modules.get("agent-pool-loader")
        pool = getattr(getattr(loader, "extension", None), "pool", None)
        self.monitor.pool_readiness = getattr(getattr(pool, "runtime", None), "readiness", None)

    def routes(self):
        return [Route("GET", "/api/status", self.status, "read"),
                Route("GET", "/api/guardrails", self.guardrails, "read")]

    def guardrails(self, req):
        loader = self.ctx.modules.get("agent-pool-loader")
        fetch = getattr(getattr(loader, "extension", None), "guardrail_report", None)
        if not callable(fetch):
            return 503, {"error": "活动版本尚未提供底线监管"}
        return fetch()

    def status(self, req):
        return 200, self.monitor.snapshot()

    def health(self):
        if self.monitor.config_error:
            return {"status": "failed", "detail": self.monitor.config_error}
        if not self.monitor.db_path.exists():
            return {"status": "failed", "detail": "找不到 AgentOS 数据库：%s" % self.monitor.db_path}
        return {"status": "ok", "detail": "只读读取 AgentOS 运行数据"}
