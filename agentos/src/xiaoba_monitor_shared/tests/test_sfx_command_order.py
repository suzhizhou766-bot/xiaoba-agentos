import threading
import types
import unittest
from unittest import mock

from monitor_core import web
from monitor_core.modules.sfx import SfxModule
from monitor_core.modules import sfx

import sys

# 下面这份测试只验证一件事：**后到的启停意图不能被先前那个卡在探测里的旧请求翻掉**。
# 全部依赖（端口探测 /readyz、lsof 归属核对、subprocess.Popen、看护线程、时间源）都在
# setUp 里换成内存替身：一个真实进程、一个真实套接字都不会被碰到，也不起看护线程
# （需要复现后台行为时一律手写 `with mod._action_lock: mod._tick_locked()`）。

# 状态快照的 17 个键（契约固定，不多不少）
STATUS_KEYS = frozenset((
    "ok", "state", "ownership", "identity", "controllable", "mode", "manual_stop", "desired",
    "db_rows", "pid", "restarts", "circuit", "exits", "restart_quota_left", "detail",
    "updated_at", "since",
))

# 所有等待都有上限：宁可报超时，也绝不让用例卡死；同步只用 Event/join，不用 sleep
WAIT = 5.0

# 端口 45999 只是注入配置里的一个数字：探测全被替身接管，一次真请求都发不出去
TEST_PORT = 45999


def sfx_settings(**overrides):
    """隔离注入的 sfx 配置：解释器/脚本只为让 paths_ready 为真，绝不真的 spawn。"""
    cfg = {
        "python": sys.executable,
        "script": __file__,
        "port": TEST_PORT,
        "mode": "follow",
        "probe_timeout": 0.05,
        "cache_ttl": 0.0,          # 每次 _refresh 都真的看假探测，不被缓存挡掉
        "lsof_timeout": 0.1,
        "terminate_timeout": 0.2,
        "ready_timeout": 0.3,
    }
    cfg.update(overrides)
    return cfg


def ctx_config(**sfx_overrides):
    return {"root": "/dsh-sfx-command-order-test/工具/小八监看", "sfx": sfx_settings(**sfx_overrides)}


class _Req(object):
    """内核请求对象的内存替身：启停接口只接受空 query + 空 JSON 对象。"""

    def __init__(self, query=None, body=None):
        self.query = {} if query is None else dict(query)
        self._body = {} if body is None else body

    def json(self):
        return dict(self._body)


class _FakeCtx(object):
    """监看内核 ctx 的替身：Module 只需要 config（只读）与 log。"""

    def __init__(self, config):
        self.config = dict(config)
        self.logs = []
        self.autofilled = set()

    def log(self, module_id, message, level="info", **fields):
        self.logs.append((module_id, message, level, dict(fields)))

    def __getattr__(self, name):
        # 内核若还读到 ctx 的别的东西，给内存替身并记一笔，不让它变成用例噪声
        if name.startswith("__"):
            raise AttributeError(name)
        self.autofilled.add(name)
        return mock.MagicMock(name="ctx.%s" % name)


class _TimeoutExpired(Exception):
    """替身版 subprocess.TimeoutExpired：只在本模块的内存替身里出现。"""


class _SubprocessError(Exception):
    """替身版 subprocess.SubprocessError。"""


class _FakeChild(object):
    """内存替身子进程：只记录收到过几次 terminate/kill/wait，绝不碰真进程。"""

    def __init__(self, pid, alive=True, exit_code=0, dies_on_signal=True):
        self.pid = pid
        self.alive = alive
        self.exit_code = exit_code
        self.dies_on_signal = dies_on_signal
        self.terminate_calls = 0
        self.kill_calls = 0
        self.wait_calls = []

    def poll(self):
        return None if self.alive else self.exit_code

    def terminate(self):
        self.terminate_calls += 1
        if self.dies_on_signal:
            self.alive = False

    def kill(self):
        self.kill_calls += 1
        if self.dies_on_signal:
            self.alive = False

    def wait(self, timeout=None):
        self.wait_calls.append(timeout)
        if not self.dies_on_signal:
            raise _TimeoutExpired("fake child ignores SIGTERM")
        self.alive = False
        return self.exit_code


class _PopenRecorder(object):
    """subprocess.Popen 的替身：被调用就把参数记进 calls，并返回一个内存 FakeChild。"""

    def __init__(self, children):
        self.calls = []
        self.children = children
        self._next_pid = 410001

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), dict(kwargs)))
        child = _FakeChild(self._next_pid)
        self._next_pid += 1
        self.children.append(child)
        return child


class _Clock(object):
    """可控单调时钟：喂给 sfx._now，用来把 181 秒慢退压成瞬间。"""

    def __init__(self, start=1000.0):
        self.value = float(start)

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += float(seconds)
        return self.value


class SfxCommandOrderTest(unittest.TestCase):
    def setUp(self):
        self.req = _Req()
        self.children = []
        self.Popen = _PopenRecorder(self.children)
        self.mods = []
        self._races = []
        self._patchers = []          # 独立登记，逐条 start()/stop()，不用全局 stopall
        # 探测脚本：下标 = 第几次被调用（超出则复用最后一项）
        self.listener_results = [(sfx.CLEAR, [], "")]
        self.listener_calls = []
        self.probe_results = [(sfx.PROBE_UNREACHABLE, None)]
        self.probe_calls = []
        self.block = None            # 由 _race 置为 (entered, gate)：让第 block_index 次探测停住
        self.block_index = 0
        self._start_patch(mock.patch.object(sfx, "subprocess", types.SimpleNamespace(
            Popen=self.Popen, DEVNULL=-3, TimeoutExpired=_TimeoutExpired,
            SubprocessError=_SubprocessError)))
        self._start_patch(mock.patch.object(sfx, "listener_pids", self._fake_listener_pids))
        # 看护线程一律不起：后台行为用手动 _tick_locked() 复现
        self._start_patch(mock.patch.object(SfxModule, "_ensure_watchdog", lambda mod: True))
        self._start_patch(mock.patch.object(SfxModule, "ACTION_WAIT", 0.05))
        self.mod = self._make_module()

    def tearDown(self):
        for gate, thread in self._races:
            gate.set()
            thread.join(WAIT)
        self._races = []
        for mod in self.mods:
            try:
                mod.stop()
            except Exception:
                pass
        while self._patchers:
            self._patchers.pop().stop()

    # ------------------------------------------------------------------ 替身
    def _start_patch(self, patcher):
        patcher.start()
        self._patchers.append(patcher)
        return patcher

    def _make_module(self, **sfx_overrides):
        mod = SfxModule(_FakeCtx(ctx_config(**sfx_overrides)))
        self.mods.append(mod)
        # 挂在**实例**上：类属性会被描述符协议再绑一次，替身就会多收一个位置参数
        self._start_patch(mock.patch.object(mod, "_probe_readyz", self._fake_probe_readyz))
        return mod

    def _make_child(self, pid, alive=True, exit_code=0, dies_on_signal=True):
        child = _FakeChild(pid, alive=alive, exit_code=exit_code, dies_on_signal=dies_on_signal)
        self.children.append(child)
        return child

    def _fake_listener_pids(self, port, timeout=None, lsof=None):
        index = len(self.listener_calls)
        self.listener_calls.append((port, timeout, lsof))
        if self.block is not None and index == self.block_index:
            entered, gate = self.block
            entered.set()
            if not gate.wait(WAIT):
                raise AssertionError("卡在端口探测里的动作请求没有被放行（用例自身的同步坏了）")
        result = self.listener_results[index] if index < len(self.listener_results) \
            else self.listener_results[-1]
        return tuple(result)

    def _fake_probe_readyz(self):
        # 已绑定的实例替身：真实调用点就是 self._probe_readyz()，不带任何额外参数
        self.probe_calls.append(len(self.probe_calls))
        result = self.probe_results[min(len(self.probe_calls) - 1, len(self.probe_results) - 1)]
        return tuple(result)

    def _intent(self, mod):
        with mod._lock:
            return mod._desired, mod._manual_stop

    def _assert_rejected(self, outcome, why):
        code, payload = outcome
        self.assertEqual(code, 409, "%s：过期/被禁的请求应返回 409，实际 %r/%r" % (why, code, payload))
        self.assertIs(payload.get("ok"), False, "%s：拒绝载荷的 ok 必须是 False（%r）" % (why, payload))
        error = payload.get("error")
        self.assertIsInstance(error, str, "%s：拒绝必须带白名单文案字符串，实际 %r" % (why, error))
        self.assertTrue(error, "%s：拒绝说明不能是空串" % why)
        self.assertIn("status", payload, "%s：拒绝载荷要带上当前状态快照" % why)
        self.assertEqual(set(payload["status"]), set(STATUS_KEYS),
                         "%s：状态快照键集合应是契约里的 17 键" % why)

    # ------------------------------------------------------------------ 并发工具
    def _race(self, first, second, first_result, later_result=None):
        """D 里复用的是这个工具，A/B/C 共用同一手法。

        让第一个动作请求（first）拿到 _action_lock 后卡在 _refresh() 的端口探测里；
        此刻在**当前线程**跑第二个动作请求（second），它只能在 ACTION_WAIT 上超时，
        走"记下意图就返回"的分支；然后放行第一个请求，把两份返回值交回调用方断言。
        返回 (first 的 (code, payload), second 的 (code, payload))。
        """
        entered, gate = threading.Event(), threading.Event()
        self.listener_results = [tuple(first_result), tuple(later_result or first_result)]
        self.block, self.block_index = (entered, gate), 0
        box = {}

        def run():
            try:
                box["result"] = first(self.req)
            except BaseException as exc:      # noqa: BLE001 - 交回主线程重抛，给出清晰栈
                box["error"] = exc

        thread = threading.Thread(target=run, name="sfx-stale-action", daemon=True)
        self._races.append((gate, thread))
        thread.start()
        self.assertTrue(entered.wait(WAIT), "第一个动作请求没有进入 _refresh() 的端口探测")
        held = self.mod._action_lock.acquire(blocking=False)
        if held:
            self.mod._action_lock.release()
        self.assertFalse(held, "第一个动作请求应当仍持有 _action_lock，否则构造不出"
                              "「在途动作 + 后到请求超时」这个场景")
        try:
            second_outcome = second(self.req)
        finally:
            gate.set()
            self.block = None
        thread.join(WAIT)
        self.assertFalse(thread.is_alive(), "放行探测之后第一个动作请求仍未返回")
        if "error" in box:
            raise box["error"]
        self.assertIn("result", box, "第一个动作请求没有返回结果")
        return box["result"], second_outcome

    # ------------------------------------------------------------------ A
    def test_stale_start_does_not_override_accepted_stop(self):
        mod = self.mod
        (code, payload), (stop_code, stop_payload) = self._race(
            mod.api_start, mod.api_stop, (sfx.CLEAR, [], ""))
        self.assertEqual(stop_code, 200, "并发的停止请求应被受理（拿不到动作锁也要记下停止意图）")
        self.assertIs(stop_payload.get("ok"), True, "受理的停止必须回报 ok=True：%r" % (stop_payload,))
        self.assertIs(stop_payload["status"]["manual_stop"], True,
                      "受理的停止必须在快照里立刻体现为手停：%r" % (stop_payload["status"],))
        self._assert_rejected((code, payload), "被后来停止意图取代的旧启动请求")
        desired, manual_stop = self._intent(mod)
        self.assertIs(desired, False, "旧启动请求不得把启动期望翻回去")
        self.assertIs(manual_stop, True, "旧启动请求不得清掉已受理的手动停止")
        self.assertEqual(self.Popen.calls, [], "被取代的旧启动请求一次都不许拉起进程")
        self.assertIsNone(mod._child, "被取代的旧启动请求不得留下子进程句柄")
        # 后台巡检同样不许拿这个旧请求去激活服务：手停态 / 故障态都不是它的授权
        with mod._action_lock:
            mod._tick_locked()
        self.assertEqual(self.Popen.calls, [], "_tick_locked 不得替被取代的旧启动请求补拉进程")
        desired, manual_stop = self._intent(mod)
        self.assertIs(desired, False, "巡检之后停止意图仍应保持")
        self.assertIs(manual_stop, True, "巡检之后手停仍应保持")

    # ------------------------------------------------------------------ B
    def test_stale_idempotent_start_keeps_manual_stop(self):
        mod = self.mod
        child = self._make_child(4243)
        with mod._lock:
            mod._child = child
            mod._ready_seen = True
            mod._desired, mod._manual_stop = True, False
        self.probe_results = [(sfx.PROBE_MATCH, 42)]
        (code, payload), (stop_code, stop_payload) = self._race(
            mod.api_start, mod.api_stop, (sfx.LISTENING, [child.pid], ""))
        self.assertEqual(stop_code, 200, "并发停止请求应走动作锁超时分支被受理")
        self.assertIs(stop_payload["status"]["manual_stop"], True,
                      "受理的停止必须立刻在手停字段上体现：%r" % (stop_payload["status"],))
        # 幂等分支（服务已经在跑）同样不许把刚受理的手停清掉
        self._assert_rejected((code, payload), "被后来停止意图取代的旧幂等启动请求")
        _desired, manual_stop = self._intent(mod)
        self.assertIs(manual_stop, True, "旧启动请求不得清掉已受理的手动停止")
        self.assertIs(mod._child, child, "旧启动请求不该动自己那个还在跑的子进程")
        self.assertEqual(child.terminate_calls, 0, "旧启动请求不得向任何进程发信号")
        self.assertEqual(self.Popen.calls, [], "旧启动请求不得拉起新进程")
        # 之后由看护巡检按停止意图收尾：只收"自己的"那一个
        with mod._action_lock:
            mod._tick_locked()
        self.assertEqual(child.terminate_calls, 1, "巡检应按停止意图收掉本实例自己的子进程")
        self.assertEqual(child.kill_calls, 0, "SIGTERM 已生效，不该再补 SIGKILL")
        self.assertIsNone(mod._child, "收掉之后句柄必须清空")
        self.assertEqual(self.Popen.calls, [], "停止意图下巡检不得拉起新进程")

    # ------------------------------------------------------------------ C
    def test_stale_start_keeps_breaker_and_quota_accounting(self):
        mod = self.mod = self._make_module(max_fast_failures=1, fast_failure_seconds=60.0,
                                           max_restarts=2)
        self.listener_results = [(sfx.CLEAR, [], "")]
        for _ in range(4):
            if mod._breaker.open:
                break
            mod._breaker.record_exit(0.05)
        self.assertTrue(mod._breaker.open, "用例前提没成立：record_exit(短寿命) 应把熔断打开")
        with mod._lock:
            mod._quota_used, mod._quota_exhausted, mod._restarts = 2, True, 2
            mod._desired, mod._manual_stop = False, True
        open_before = bool(mod._breaker.open)
        exhausted_before, quota_before, restarts_before = \
            mod._quota_exhausted, mod._quota_used, mod._restarts
        (code, payload), (stop_code, _stop_payload) = self._race(
            mod.api_start, mod.api_stop, (sfx.CLEAR, [], ""))
        self.assertEqual(stop_code, 200, "并发停止请求应被受理")
        self._assert_rejected((code, payload), "被后来停止意图取代的旧启动请求（故障态）")
        self.assertEqual(mod._quota_used, quota_before, "旧启动请求不得清掉补拉额度占用")
        self.assertIs(mod._quota_exhausted, True, "旧启动请求不得解除「补拉额度已尽」")
        self.assertEqual(mod._restarts, restarts_before, "旧启动请求不得改动补拉次数")
        self.assertEqual(bool(mod._breaker.open), open_before, "旧启动请求不得复位熔断")
        self.assertEqual((exhausted_before, quota_before, restarts_before), (True, 2, 2),
                         "用例前提：账应停在额度已尽、补拉 2 次")
        self.assertEqual(self.Popen.calls, [], "故障态下的旧启动请求不得拉起进程")
        # 手停 + 熔断同时开着时，spawn 的复查先按 held 拦住，账目一格都不许动
        with mod._action_lock:
            self.assertEqual(mod._spawn_locked(), (False, "held"),
                             "手停/熔断同时开着时不许拉起（先按 held 拦）")
        self.assertEqual(self.Popen.calls, [], "手停/熔断下 _spawn_locked 不得拉起进程")
        self.assertEqual(mod._quota_used, quota_before, "被 held 拦下时也不得动额度占用")
        self.assertIs(mod._quota_exhausted, True, "被 held 拦下时也不得解除额度已尽")
        # 只在用例内部清掉锁定状态并复位熔断，单独验证「额度已尽」这一条刹车
        with mod._lock:
            mod._desired, mod._manual_stop = True, False
            mod._breaker.reset()
        with mod._action_lock:
            self.assertEqual(mod._spawn_locked(), (False, "quota"), "额度已尽时仍不许补拉")
        self.assertEqual(self.Popen.calls, [], "_spawn_locked 在额度已尽下不得拉起进程")

    # ------------------------------------------------------------------ D
    def test_stale_stop_does_not_override_later_start(self):
        mod = self.mod
        child = self._make_child(4245)
        with mod._lock:
            mod._child = child
            mod._ready_seen = True
            mod._desired, mod._manual_stop = True, False
        self.probe_results = [(sfx.PROBE_MATCH, 42)]
        (code, payload), (start_code, start_payload) = self._race(
            mod.api_stop, mod.api_start, (sfx.LISTENING, [child.pid], ""))
        self.assertEqual(start_code, 200, "并发的启动请求应被受理（动作锁超时分支）")
        self.assertIs(start_payload.get("ok"), True, "受理的启动必须回报 ok=True：%r" % (start_payload,))
        self.assertIs(start_payload["status"]["desired"], True,
                      "受理的启动必须立刻在快照里体现为期望运行：%r" % (start_payload["status"],))
        self._assert_rejected((code, payload), "被后来启动意图取代的旧停止请求")
        desired, manual_stop = self._intent(mod)
        self.assertIs(desired, True, "旧停止请求不得把后到的启动意图翻掉")
        self.assertIs(manual_stop, False, "旧停止请求不得写入手停")
        self.assertEqual(child.terminate_calls, 0, "旧停止请求不得收掉子进程")
        self.assertEqual(child.kill_calls, 0, "旧停止请求不得发 SIGKILL")
        self.assertIs(mod._child, child, "旧停止请求不得丢掉自己的子进程句柄")
        self.assertEqual(self.Popen.calls, [], "本用例只测停止，一次都不该拉起进程")

    # ------------------------------------------------------------------ E
    def test_new_start_after_manual_stop_resets(self):
        mod = self.mod
        self.listener_results = [(sfx.CLEAR, [], "")]
        for _ in range(5):
            if mod._breaker.open:
                break
            mod._breaker.record_exit(0.05)
        self.assertTrue(mod._breaker.open, "用例前提没成立：熔断应为开启")
        with mod._lock:
            mod._manual_stop, mod._desired = True, False
            mod._quota_used, mod._quota_exhausted, mod._restarts = 2, True, 2
            mod._restart_at = 1234.5
        code, payload = mod.api_start(self.req)
        self.assertEqual(code, 200, "用户显式点「启动」必须被接受：%r" % (payload,))
        self.assertIs(payload.get("ok"), True, "被接受的启动应回报 ok=True：%r" % (payload,))
        self.assertEqual(len(self.Popen.calls), 1, "被接受的启动应恰好拉起一次子进程：%r" % (self.Popen.calls,))
        with mod._lock:
            self.assertIs(mod._manual_stop, False, "新的用户启动要清掉手停")
            self.assertIs(mod._desired, True, "新的用户启动要置上期望运行")
            self.assertEqual(mod._quota_used, 0, "新的用户启动要归还补拉额度")
            self.assertIs(mod._quota_exhausted, False, "新的用户启动要解除额度已尽")
            self.assertEqual(mod._restarts, 0, "新的用户启动要把补拉计数归零")
            self.assertEqual(mod._restart_at, 0.0, "新的用户启动要取消退避排期")
            self.assertFalse(mod._breaker.open, "新的用户启动要复位熔断")
        status = payload["status"]
        self.assertEqual(set(status), set(STATUS_KEYS), "状态快照键集合应是契约里的 17 键：%r" % (sorted(status),))
        self.assertIs(status["manual_stop"], False, "返回快照也要体现手停已清：%r" % (status,))
        self.assertIs(status["desired"], True, "返回快照也要体现期望运行：%r" % (status,))
        self.assertEqual(status["circuit"], "closed", "返回快照里熔断应为 closed：%r" % (status,))
        self.assertEqual(status["restart_quota_left"], mod.settings["max_restarts"],
                         "额度归还后 restart_quota_left 应回到上限：%r" % (status,))

    # ------------------------------------------------------------------ F
    def test_repeated_start_hook_never_resurrects(self):
        mod = self.mod
        self.listener_results = [(sfx.CLEAR, [], "")]
        # 正常生命周期：模块钩子先起一次（跟随模式），随后用户在页面上按了停止
        mod.start()
        with mod._lock:
            mod._desired, mod._manual_stop = False, True
        mod.start()
        mod.start()
        desired, manual_stop = self._intent(mod)
        self.assertIs(manual_stop, True, "重复的 start() 钩子不得清掉用户的手停")
        self.assertIs(desired, False, "重复的 start() 钩子不得把期望翻回运行")
        self.assertEqual(self.Popen.calls, [], "重复的 start() 钩子不得拉起进程")
        with mod._action_lock:
            mod._tick_locked()
        self.assertEqual(self.Popen.calls, [], "手停态下的巡检不得把服务偷偷拉起来")
        desired, manual_stop = self._intent(mod)
        self.assertIs(manual_stop, True, "手停意图在巡检之后仍应保持")
        self.assertIs(desired, False, "停止意图在巡检之后仍应保持")

    # ------------------------------------------------------------------ G
    def test_external_or_conflict_is_never_taken_over_or_stopped(self):
        cases = (
            ("conflict-foreign", (sfx.LISTENING, [9999], ""), (sfx.PROBE_FOREIGN, None), True),
            ("external-same-name", (sfx.LISTENING, [9999], ""), (sfx.PROBE_MATCH, 42), False),
            ("probe-unavailable", (sfx.UNAVAILABLE, [], ""), (sfx.PROBE_UNREACHABLE, None), False),
        )
        mod = self.mod
        for name, listener, probe, own_child in cases:
            with self.subTest(case=name):
                self.listener_results = [listener]
                self.probe_results = [probe]
                with mod._lock:
                    mod._child = self._make_child(4290) if own_child else None
                    mod._desired, mod._manual_stop = False, False
                self._assert_rejected(mod.api_start(self.req), "%s：不可控状态不得被接管启动" % name)
                self._assert_rejected(mod.api_stop(self.req), "%s：不可控状态不得被接管停止" % name)
                self.assertEqual(self.Popen.calls, [], "%s：拒绝之后仍不许拉起任何进程" % name)
                for child in self.children:
                    self.assertEqual(child.terminate_calls, 0,
                                     "%s：外部/未知归属的进程一次信号都不许收到" % name)
                    self.assertEqual(child.kill_calls, 0, "%s：不许 SIGKILL 任何进程" % name)
                self.assertEqual(mod.health()["status"], "warn",
                                 "%s：这类状态在 /api/health 里只能是 warn，不得报成失败或正常" % name)

    # ------------------------------------------------------------------ J（Popen 之前的复查）
    def _spawn_probe_race(self, mod, driver, block_index):
        """让在途动作卡在 `_spawn_locked` 的端口归属探测里，主线程趁这段时间受理一次停止。

        与 `_race` 的差别：`_race` 卡住的是 `_refresh()` 的第一根探针（意图还没落账），这里
        卡住的是"意图已提交、正在核对归属、还没 Popen"的那一根，专门验证 Popen 之前的复查。
        """
        entered, gate = threading.Event(), threading.Event()
        self.listener_results = [(sfx.CLEAR, [], ""), (sfx.CLEAR, [], ""), (sfx.CLEAR, [], "")]
        self.block, self.block_index = (entered, gate), block_index
        box = {}

        def run():
            try:
                box["result"] = driver()
            except BaseException as exc:      # noqa: BLE001 - 交回主线程重抛，给出清晰栈
                box["error"] = exc

        thread = threading.Thread(target=run, name="sfx-spawn-probe", daemon=True)
        self._races.append((gate, thread))
        thread.start()
        self.assertTrue(entered.wait(WAIT), "在途动作没有停在端口归属探测里")
        held = mod._action_lock.acquire(blocking=False)
        if held:
            mod._action_lock.release()
        self.assertFalse(held, "在途动作请求应当仍持有 _action_lock，否则构造不出这个窗口")
        try:
            stop_outcome = mod.api_stop(self.req)
        finally:
            gate.set()
            self.block = None
        thread.join(WAIT)
        self.assertFalse(thread.is_alive(), "放行探测之后在途动作请求仍未返回")
        if "error" in box:
            raise box["error"]
        self.assertIn("result", box, "在途动作请求没有返回结果")
        return box["result"], stop_outcome

    def test_stop_accepted_during_spawn_probe_never_creates_process(self):
        """手停在慢探针期间被受理后，三条拉起入口都不许再创建进程。"""
        entries = (
            ("手动启动", "api", 1),
            ("看护首次拉起", "first", 0),
            ("看护故障补拉", "repair", 0),
        )
        for name, kind, block_index in entries:
            with self.subTest(entry=name):
                mod = self.mod = self._make_module()
                self.listener_calls, self.probe_calls = [], []
                with mod._lock:
                    mod._desired, mod._manual_stop = True, False
                    if kind == "repair":      # 已经补拉过一次、退避排期已到
                        mod._quota_used, mod._restarts, mod._restart_at = 1, 1, 0.0
                if kind == "api":
                    def driver(mod=mod):
                        return mod.api_start(self.req)
                else:
                    def driver(mod=mod):
                        with mod._action_lock:
                            return mod._tick_locked()
                result, (stop_code, stop_payload) = self._spawn_probe_race(mod, driver, block_index)
                self.assertEqual(stop_code, 200, "%s：并发停止应被受理（等锁超时也要记下意图）" % name)
                self.assertIs(stop_payload["status"]["manual_stop"], True,
                              "%s：受理的停止要立刻体现为手停：%r" % (name, stop_payload["status"]))
                self.assertEqual(self.Popen.calls, [],
                                 "%s：停止已受理，Popen 之前的复查必须拦住，一次进程都不许创建" % name)
                self.assertIsNone(mod._child, "%s：不许留下子进程句柄" % name)
                desired, manual_stop = self._intent(mod)
                self.assertIs(desired, False, "%s：后到的停止意图不得被在途启动翻回去" % name)
                self.assertIs(manual_stop, True, "%s：已受理的手停必须保持" % name)
                if kind == "api":
                    code, payload = result
                    self.assertIn(code, (200, 409), "%s：沿用既有应答接口（成功或拒绝）" % name)
                    self.assertIs(payload["status"]["manual_stop"], True,
                                  "%s：在途启动的返回值要如实报出已受理的手停：%r" % (name, payload["status"]))
                else:
                    self.assertIsInstance(result, float, "%s：巡检返回值仍是下一轮的等待秒数" % name)

    # ------------------------------------------------------------------ H
    def test_slow_exits_stop_after_two_restarts(self):
        mod = self.mod = self._make_module(mode="follow", max_restarts=2,
                                           fast_failure_seconds=1.0, max_fast_failures=50)
        clock = _Clock(1000.0)
        self._start_patch(mock.patch.object(sfx, "_now", clock))
        for round_no in range(3):
            child = self._make_child(4300 + round_no, alive=False, exit_code=1)
            with mod._lock:
                mod._child = child
                mod._child_started_at = clock() - 10.0   # 活了 10 秒 ≫ fast_failure_seconds
                mod._ready_seen = True
            with mod._action_lock:
                self.assertTrue(mod._settle_exit_locked(), "第 %d 轮：已退出的子进程应记账" % (round_no + 1))
            self.assertIsNone(mod._child, "第 %d 轮：记账后句柄应清空" % (round_no + 1))
            clock.advance(5.0)
        self.assertEqual(mod._exits, 3, "三次退出都要记进 exits")
        self.assertEqual(mod._quota_used, 2, "补拉额度只扣 max_restarts 次")
        self.assertIs(mod._quota_exhausted, True, "第三次退出后额度应已用尽")
        with mod._lock:
            mod._desired, mod._manual_stop = True, False
        with mod._action_lock:
            self.assertEqual(mod._spawn_locked(), (False, "quota"), "额度已尽时不许再补拉")
        self.assertEqual(self.Popen.calls, [], "额度已尽后一次进程都不许拉起")
        snap = mod._passive_snapshot()
        self.assertEqual(snap["state"], "failed", "额度已尽应报 failed：%r" % (snap,))
        self.assertEqual(snap["detail"], sfx.D_RESTART_LIMIT % 2, "应给出补拉上限的话术：%r" % (snap["detail"],))
        self.assertEqual(snap["restart_quota_left"], 0, "restart_quota_left 应归零：%r" % (snap,))
        self.assertEqual(snap["circuit"], "closed", "慢退出不该开熔断：%r" % (snap,))
        self.assertFalse(mod._breaker.open, "慢退（寿命 ≥ fast_failure_seconds）不得累积快速失败")

    # ------------------------------------------------------------------ I
    def test_fast_exits_open_breaker(self):
        mod = self.mod = self._make_module(mode="follow", max_restarts=5,
                                           max_fast_failures=2, fast_failure_seconds=180.0)
        clock = _Clock(1000.0)
        self._start_patch(mock.patch.object(sfx, "_now", clock))
        for round_no in range(2):
            child = self._make_child(4400 + round_no, alive=False, exit_code=1)
            with mod._lock:
                mod._child = child
                mod._child_started_at = clock()      # 起来没多久就退出
                mod._ready_seen = True
            with mod._action_lock:
                self.assertTrue(mod._settle_exit_locked(), "第 %d 轮：快速退出应记账" % (round_no + 1))
            clock.advance(0.05)
        self.assertTrue(mod._breaker.open, "连续两次快速失败后熔断应打开")
        with mod._lock:
            mod._desired, mod._manual_stop = True, False
        with mod._action_lock:
            self.assertEqual(mod._spawn_locked(), (False, "held"), "熔断打开时不许拉起")
        self.assertEqual(self.Popen.calls, [], "熔断打开后一次进程都不许拉起")
        snap = mod._passive_snapshot()
        self.assertEqual(snap["circuit"], "open", "快照要如实报出熔断：%r" % (snap,))
        self.assertEqual(snap["state"], "failed", "熔断态应报 failed：%r" % (snap,))
        self.assertEqual(snap["detail"], sfx.D_FAILED, "熔断态应给熔断话术：%r" % (snap["detail"],))

    # ------------------------------------------------------------------ K（就绪后不再误停）
    def test_ready_child_survives_transient_probe_failure(self):
        """已就绪（含空索引）的活子进程遇到短暂失联/pending：不终止、不记账、不扣额度。"""
        mod = self.mod
        clock = _Clock(1000.0)
        self._start_patch(mock.patch.object(sfx, "_now", clock))
        child = self._make_child(4501)
        with mod._lock:
            mod._child = child
            # 年龄远超 ready_timeout（0.3）也远超 fast_failure_seconds：修复前这里必被误杀
            mod._child_started_at = clock() - 3600.0
            mod._ready_seen = True
        for outcome in (sfx.PROBE_UNREACHABLE, sfx.PROBE_PENDING):
            with self.subTest(outcome=outcome):
                self.probe_results = [(outcome, None)]
                self.probe_calls = []
                self.assertEqual(mod._watch_child(child), mod.RECHECK_OTHER,
                                 "就绪后短暂 %s 只做低频观察，不按启动超时收尾" % (outcome,))
                self.assertIs(mod._child, child, "不得丢掉已就绪子进程的句柄")
                self.assertEqual(child.terminate_calls, 0, "不得终止已就绪的进程")
                self.assertEqual(child.kill_calls, 0, "不得 SIGKILL 已就绪的进程")
                self.assertEqual(mod._exits, 0, "探测抖动不得记成一次异常退出")
                self.assertEqual(mod._quota_used, 0, "探测抖动不得扣补拉额度")
                self.assertEqual(mod._restarts, 0, "探测抖动不得补拉")
                self.assertIs(mod._ready_seen, True, "就绪事实仍然成立")
        # 恢复应答：还是同一个进程，照常态节奏继续看
        self.probe_results = [(sfx.PROBE_MATCH, 42)]
        self.assertEqual(mod._watch_child(child), mod.IDLE_TICK, "恢复应答后回到常态节奏")
        self.assertIs(mod._child, child, "恢复后仍是同一个子进程")
        self.assertEqual(child.terminate_calls, 0, "全程一次信号都不许发")
        self.assertEqual(self.Popen.calls, [], "全程不该再拉起进程")

    def test_never_ready_child_still_hits_ready_timeout(self):
        """对照：从未就绪的进程仍按启动超时终止并记一次异常退出（既有语义不变）。"""
        mod = self.mod
        clock = _Clock(1000.0)
        self._start_patch(mock.patch.object(sfx, "_now", clock))
        child = self._make_child(4502)
        with mod._lock:
            mod._child = child
            mod._child_started_at = clock() - 1.0      # 超过注入的 ready_timeout=0.3
            mod._ready_seen = False
        self.probe_results = [(sfx.PROBE_UNREACHABLE, None)]
        self.probe_calls = []
        self.assertEqual(mod._watch_child(child), mod.TICK, "终止之后仍按常态节奏接着看")
        self.assertEqual(child.terminate_calls, 1, "从未就绪的进程要按启动超时终止")
        self.assertIsNone(mod._child, "确认退出后句柄必须清空")
        self.assertEqual(mod._exits, 1, "要记一次异常退出")
        self.assertEqual(mod._quota_used, 1, "要扣一次补拉额度")
        self.assertIs(mod._quota_exhausted, False, "还有额度，不该直接判额度用尽")
        self.assertEqual(self.Popen.calls, [], "本方法只终止，不负责补拉")

    def _owned(self, ready=True):
        child = self._make_child(4721)
        m = self.mod
        m._child, m._desired, m._first_launch = child, True, False
        m._ready_seen = ready
        self.listener_results = [(sfx.LISTENING, [child.pid], "")]
        self.probe_results = [(sfx.PROBE_MATCH, 42)]
        return child

    def test_review_loss_after_ready_is_not_first_launch(self):
        m = self.mod
        child = self._owned(False)
        self.assertEqual(m._compose(sfx.CLEAR, [], None, None)["detail"], sfx.D_STARTING)
        m._watch_child(child)
        for listener, outcome in [(sfx.LISTENING, sfx.PROBE_PENDING),
                                  (sfx.LISTENING, sfx.PROBE_UNREACHABLE), (sfx.CLEAR, None)]:
            status = m._compose(listener, [child.pid], outcome, None)
            self.assertEqual(status["state"], "starting")
            self.assertEqual(set(status), STATUS_KEYS)
            self.assertIn("曾就绪", status["detail"])
            self.assertIn("停止", status["detail"])
        self.assertIn("曾就绪", m._passive_snapshot()["detail"])
        foreign = m._compose(sfx.LISTENING, [9999], sfx.PROBE_UNREACHABLE, None)
        self.assertFalse(foreign["controllable"])
        self.assertNotIn("曾就绪", foreign["detail"])
        self.assertEqual(m._refresh()["state"], "running")
        self.assertEqual((m._quota_used, child.terminate_calls), (0, 0))
        m._stop_failed = True
        self.assertEqual(m._passive_snapshot()["detail"], sfx.D_STOP_FAILED)

    def test_review_cancel_first_backoff(self):
        m = self.mod
        child = self._owned()
        child.alive = False
        self.listener_results = [(sfx.CLEAR, [], "")]
        with m._action_lock:
            self.assertTrue(m._settle_exit_locked())
        for status in (m._refresh(), m._passive_snapshot()):
            self.assertEqual(status["detail"], sfx.D_RESTARTING % (0, 2, 1))
            self.assertTrue(status["controllable"])
            self.assertIsNone(status["pid"])
        self.assertEqual(m.api_stop(self.req)[0], 200)
        self.assertEqual((m._restart_at, m._desired, m._manual_stop), (0, False, True))
        with m._action_lock:
            m._tick_locked()
        self.assertFalse(self.Popen.calls)

    def _during_termination(self, watchdog):
        m = self.mod
        child = self._owned(not watchdog)
        m._restarts = m._quota_used = 2
        m._child_started_at = sfx._now() - 10
        if watchdog:
            self.probe_results = [(sfx.PROBE_UNREACHABLE, None)]
        entered, gate = threading.Event(), threading.Event()
        results = []
        child.dies_on_signal = False

        def slow_wait(timeout):
            entered.set()
            if not gate.wait(WAIT):
                raise AssertionError("未放行慢停止")
            child.alive = False
            self.listener_results = [(sfx.CLEAR, [], "")]
            return 0

        def run():
            if watchdog:
                with m._action_lock:
                    results.append(m._watch_child(child))
            else:
                results.append(m.api_stop(self.req)[0])

        child.wait = slow_wait
        thread = threading.Thread(target=run)
        self._races.append((gate, thread))
        thread.start()
        self.assertTrue(entered.wait(WAIT))
        before = (m._intent_seq, m._desired, m._manual_stop)
        try:
            result = m.api_start(self.req)
            self._assert_rejected(result, "终止未完成")
            self.assertIn("重试", result[1]["error"])
            self.assertEqual((m._intent_seq, m._desired, m._manual_stop), before)
            self.assertEqual((m._quota_used, m._restarts, m._first_launch), (2, 2, False))
        finally:
            gate.set()
            thread.join(WAIT)
        self.assertEqual(results, [m.TICK if watchdog else 200])
        self.assertIsNone(m._child)
        self.assertFalse(self.Popen.calls)
        self.assertEqual(m.api_start(self.req)[0], 200)
        self.assertEqual((m._quota_used, m._restarts, len(self.Popen.calls)), (0, 0, 1))

    def test_review_start_during_slow_stop(self):
        self._during_termination(False)

    def test_review_start_during_watchdog_termination(self):
        self._during_termination(True)

    def test_review_busy_start_rechecks_listener(self):
        m = self.mod
        self._owned()
        before = m._intent_seq
        with m._action_lock:
            for listener in [(sfx.LISTENING, [9999], ""), (sfx.UNAVAILABLE, [], "")]:
                self.listener_results = [listener]
                self._assert_rejected(m.api_start(self.req), "没有可确认的自有监听")
            self.assertEqual(m._intent_seq, before)

    def test_review_busy_start_without_child_and_shutdown(self):
        m = self.mod
        self.listener_results = [(sfx.CLEAR, [], "")]
        before = m._intent_seq
        with m._action_lock:
            self._assert_rejected(m.api_start(self.req), "没有可复用的自有进程")
        m.stop()
        self._assert_rejected(m.api_start(self.req), "已经卸载")
        self.assertEqual(m._intent_seq, before + 1)
        self.assertFalse(self.Popen.calls)

    # ------------------------------------------------------------------ 路由契约
    @unittest.skipUnless(isinstance(getattr(web, "Route", None), type),
                         "web.Route 不在位，跳过路由对象契约断言")
    def test_routes_are_web_route_objects(self):
        routes = self.mod.routes()
        self.assertEqual(len(routes), 4, "本模块应注册 4 条路由：%r" % (routes,))
        for route in routes:
            self.assertIsInstance(route, web.Route, "每条路由都必须是 web.Route 实例：%r" % (route,))
        if isinstance(getattr(web, "Response", None), type):
            self.assertIsInstance(self.mod.monitor_js(self.req), web.Response,
                                  "页面脚本要返回 web.Response")


if __name__ == "__main__":
    unittest.main(verbosity=2)
