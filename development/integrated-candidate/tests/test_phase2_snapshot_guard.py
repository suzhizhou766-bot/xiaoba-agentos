"""2B 创作快轨：原生快照损坏与中断恢复的安全边界。

本文件随 2B 补丁交付，**不改动** `test_phase2_creative.py` 里原有的 28 项断言。

覆盖两类缺口：

1. `tasks.execution_snapshot_json` 为 NULL、不可解码或不是对象时，创作快轨必须在
   共享校验（workflow 的 verified_snapshot）读到它之前**明确拒绝**，而不是让
   `json.loads(None)` 抛 TypeError、或让 `.get` 抛 AttributeError 穿透出去。
   预览的「自动定位」与「显式传证据」两条路，以及确认路径，都要验。
2. 发布索引中断后若快照损坏，`_finish()` 既有的取消分支必须能安全收敛：
   不悬挂、不发布、检索可恢复；第三方改动仍被拒绝并原样保留。

开关只在临时合成夹具里以 `patch.object` 打开；磁盘上 `FAST_POLICY_RELEASED` 始终是 False。
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
for _cand in (_HERE, _HERE.parent / "src", _HERE.parent / "review-ingress"):
    if _cand.is_dir():
        sys.path.insert(0, str(_cand))

import test_phase2_creative as base  # noqa: E402
from xiaoba_agentos import creative_track as ft  # noqa: E402
from xiaoba_agentos.validation_basis import _read_stable  # noqa: E402

DAMAGED = ft.DAMAGED_SNAPSHOT


class SnapshotGuardTests(base.CreativeTests):
    """复用官方夹具；只新增用例，不重写原 28 项。"""

    def runTest(self):  # pragma: no cover - 只为让基类可被收集
        pass

    # ---- helpers -------------------------------------------------------
    def native_row(self, snapshot=json.dumps({"experience_policy": {"kind": "method"}}), task="first"):
        with self.db.connect() as conn:
            conn.execute("DELETE FROM tasks WHERE id=?", (task,))
            conn.execute(
                "INSERT INTO tasks(id,prompt,status,max_attempts,run_after,created_at,updated_at,"
                "execution_snapshot_json) VALUES (?,?,?,?,?,?,?,?)",
                (task, "TEST 创作任务", "completed", 1, 0, 0, 0, snapshot))
        return self

    def events(self, kind=None):
        with self.db.read_only() as conn:
            if kind is None:
                return conn.execute("SELECT count(*) FROM events").fetchone()[0]
            return conn.execute("SELECT count(*) FROM events WHERE event_type=?",
                                (kind,)).fetchone()[0]

    def notes(self):
        return sorted(p.name for p in (self.v / ft.BASE).glob(ft.PREFIX + "*"))

    def auto_located(self):
        """预览的自动定位路径：草案不带 application，由库里冻结引用补。"""
        draft = dict(self.req["draft"])
        draft.pop("application", None)
        return draft

    def explicit(self):
        """预览的显式证据路径：草案自带 application。"""
        return dict(self.req["draft"])

    # ---- 1. NULL / 非对象快照必须被明确拒绝 ----------------------------
    def test_null_snapshot_refused_before_shared_validation(self):
        self.native_row(snapshot=None)
        before_events, before_notes = self.events(), self.notes()
        for label, payload in (("auto", self.auto_located()), ("explicit", self.explicit())):
            with self.subTest(path=label):
                with self.assertRaises(ValueError) as ctx:
                    self.a.preview(payload)
                self.assertEqual(DAMAGED, str(ctx.exception))
        self.assertEqual(before_events, self.events(), "拒绝路径不得写事件")
        self.assertEqual(before_notes, self.notes(), "拒绝路径不得留下修订笔记")

    def test_non_object_snapshot_refused(self):
        for raw in ("[]", '"a string"', "42", "true", "null", "{not json", ""):
            with self.subTest(snapshot=raw):
                self.native_row(snapshot=raw)
                for label, payload in (("auto", self.auto_located()), ("explicit", self.explicit())):
                    with self.assertRaises(ValueError) as ctx:
                        self.a.preview(payload)
                    self.assertEqual(DAMAGED, str(ctx.exception))

    def test_decide_path_also_refuses_damaged_snapshot(self):
        self.native_row(snapshot="[]")
        with self.assertRaises(ValueError) as ctx:
            self.decide()
        self.assertEqual(DAMAGED, str(ctx.exception))

    def test_guard_does_not_fire_without_native_row(self):
        # 控制组：没有原生 tasks 行时不得误拒（官方夹具正是这种形态）。
        with self.db.read_only() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM tasks WHERE id='first'").fetchone())
        result = self.a.preview(self.explicit())
        self.assertIn("evidence", result)
        self.assertFalse(result["authorized"])

    def test_valid_object_snapshot_passes_through(self):
        # 守卫只拦损坏；合法对象交回共享校验，完整性由共享校验判定。
        self.native_row(snapshot=json.dumps({"experience_policy": {"kind": "method"}}))
        try:
            self.a.preview(self.explicit())
        except ValueError as exc:
            self.assertNotEqual(DAMAGED, str(exc), "合法对象快照不得被本守卫拦下")

    # ---- 2. 中断后快照损坏：既有 _finish 安全取消 ----------------------
    def test_interrupted_publication_cancels_on_damaged_snapshot(self):
        pending = self.interrupt()                       # 正常走到 prepared 后中断
        self.assertEqual(pending["operation"], self.a.status()["pending"]["operation"])
        self.native_row(snapshot=None)                   # 中断之后原生快照损坏

        result = self.a.resume(pending["operation"])

        self.assertEqual(ft.EVENTS[3], result["outcome"], "损坏快照必须以取消收敛")
        self.assertIsNone(self.a.status()["pending"], "不得留下悬挂的待恢复操作")
        self.assertEqual(0, self.events(ft.EVENTS[1]), "损坏快照不得发布")
        # 取消按既有语义把笔记降级为 retired 墓碑（留证），不得留下 active 修订
        notes = self.notes()
        self.assertEqual(1, len(notes), "取消只应留下一条 retired 墓碑")
        body = (self.v / ft.BASE / notes[0]).read_text(encoding="utf-8")
        self.assertIn('status: "retired"', body)
        self.assertNotIn("降低灯光反差", body, "墓碑不得保留正文")
        self.assertEqual([], self.a.status()["active"], "取消后不得有活动修订")
        result = self.a.search("肤色")
        self.assertIsInstance(result, dict, "检索必须恢复可用")
        self.assertNotIn(pending["note"], {h.get("note") for h in result["hits"]},
                         "取消的修订不得出现在检索结果里")

    def test_resume_keeps_third_party_edit_when_snapshot_damaged(self):
        pending = self.interrupt()
        note = self.a._note(pending["note"])
        note.write_text("其他人编辑", encoding="utf-8")
        self.native_row(snapshot="[]")
        with self.assertRaises(ValueError):
            self.a.resume(pending["operation"])
        self.assertEqual("其他人编辑", note.read_text(encoding="utf-8"), "第三方修改必须原样保留")
        self.assertEqual(pending["operation"], self.a.status()["pending"]["operation"],
                         "未收敛时仍应可见，不能静默丢单")

    # ---- 3. 空摘要仍被拒绝（防止把"已拒绝"误报成"可通过"）---------------
    def test_read_stable_still_rejects_empty_digest(self):
        workspace = self.root.resolve()
        target = workspace / "evidence.txt"
        target.write_text("x", encoding="utf-8")
        for bad in ("", None, "not-a-digest", "0" * 63, "0" * 65):
            with self.subTest(digest=bad):
                with self.assertRaises(ValueError):
                    _read_stable({"path": str(target), "sha256": bad}, workspace)


def load():
    names = [n for n in vars(SnapshotGuardTests) if n.startswith("test_")]
    return unittest.TestSuite(SnapshotGuardTests(n) for n in sorted(names))


if __name__ == "__main__":
    outcome = unittest.TextTestRunner(verbosity=2).run(load())
    raise SystemExit(0 if outcome.wasSuccessful() else 1)
