"""独立验收用例（第二项：今日台账投影）——只读、仅用标准库 + 内存 SQLite。

派单口径（本次派单为准）：
  1. 已完成 + 未记录执行者要能被区分；
  2. 真实完成时间与尝试次数要分开（不同字段、不同来源）；
  3. 正常空榜（今天 0 条）与读取异常（表/列缺失或查询失败）要严格分开。

本文件只新建独立测试，不修改 overview.py 或其他实现。运行：
  python3 -B development/integrated-candidate/scripts/run_parallel_suites.py . --suite monitor
  python3 -B -m unittest monitor.tests.test_acceptance_item2_ledger -v
"""
import datetime
import json
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from monitor_core.modules import overview as ov  # noqa: E402

DAY = "2026-12-10"
TZ8 = datetime.timezone(datetime.timedelta(hours=8))
DAY_START = datetime.datetime.combine(
    datetime.date.fromisoformat(DAY), datetime.time.min, tzinfo=TZ8).timestamp()
DAY_END = DAY_START + 86400


def _at(offset=60):
    return DAY_START + offset


class LedgerAcceptance(unittest.TestCase):
    def make_db(self, *, with_tasks=True, columns=None):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        self.addCleanup(con.close)
        if with_tasks:
            cols = columns or [
                "id TEXT PRIMARY KEY", "title TEXT", "status TEXT", "created_at REAL",
                "attempts INTEGER", "max_attempts INTEGER", "completed_at REAL",
                "updated_at REAL", "execution_snapshot_json TEXT", "provenance_json TEXT",
                "last_error TEXT",
            ]
            con.execute("CREATE TABLE tasks (%s)" % ", ".join(cols))
            con.execute("CREATE TABLE agent_runs (task_id TEXT, agent_name TEXT, created_at REAL)")
            con.execute("CREATE TABLE events (task_id TEXT, event_type TEXT, created_at REAL, "
                        "payload_json TEXT, sequence INTEGER)")
            con.execute("CREATE TABLE constraint_holds (task_id TEXT, status TEXT)")
            con.execute("CREATE TABLE ri_sources (id TEXT, data TEXT)")
        return con

    def add_task(self, con, tid, status="completed", **overrides):
        values = {
            "id": tid, "title": "台账任务 " + tid, "status": status,
            "created_at": _at(10), "attempts": None, "max_attempts": None,
            "completed_at": None, "updated_at": _at(100),
            "execution_snapshot_json": None, "provenance_json": None, "last_error": None,
        }
        values.update(overrides)
        keys = list(values)
        con.execute("INSERT INTO tasks (%s) VALUES (%s)" % (
            ",".join(keys), ",".join("?" for _ in keys)), [values[k] for k in keys])

    def view(self, con):
        """只读校验：台账查询不得写库。"""
        before = con.total_changes
        result = ov.today_ledger(con, day=DAY)
        self.assertEqual(before, con.total_changes, "台账投影必须是只读的")
        return result

    # --- 1. 已完成 + 未记录执行者 ---
    def test_completed_task_without_executor_is_labeled_completed_and_unrecorded(self):
        con = self.make_db()
        self.add_task(con, "T-done-01", status="completed")
        result = self.view(con)
        self.assertTrue(result["available"])
        self.assertEqual(1, len(result["items"]))
        item = result["items"][0]
        self.assertEqual("completed", item["result_status"])
        self.assertEqual("已完成", item["result_label"])
        self.assertEqual([], item["executor"])
        self.assertEqual(ov.UNRECORDED_EXECUTOR, item["executor_text"])

    def test_executor_is_resolved_from_runs_and_pool_node_names(self):
        con = self.make_db()
        self.add_task(con, "T-done-02", status="completed")
        con.execute("INSERT INTO agent_runs VALUES (?,?,?)", ("T-done-02", "node-x", _at(20)))
        con.execute("INSERT INTO agent_runs VALUES (?,?,?)", ("T-done-02", "agy_review", _at(30)))
        con.execute("INSERT INTO ri_sources VALUES (?,?)",
                    ("node-x", json.dumps({"node": {"name": "主力实现节点"}})))
        item = self.view(con)["items"][0]
        self.assertEqual(["主力实现节点", ov.AGENT_LABEL["agy_review"]], item["executor"])
        self.assertNotEqual(ov.UNRECORDED_EXECUTOR, item["executor_text"])

    # --- 2. 真实完成时间与尝试次数分开 ---
    def test_completion_time_and_attempts_are_separate_fields(self):
        con = self.make_db()
        self.add_task(con, "T-done-03", status="completed", attempts=3, max_attempts=5,
                      completed_at=_at(500))
        item = self.view(con)["items"][0]
        # 完成时间是Asia/Shanghai格式的日期时间字符串，不是尝试次数文本。
        self.assertEqual(
            datetime.datetime.fromtimestamp(_at(500), TZ8).strftime("%Y-%m-%d %H:%M:%S"),
            item["completed_at"])
        self.assertEqual(3, item["attempts"])
        self.assertEqual(5, item["max_attempts"])
        self.assertEqual("3/5", item["attempts_text"])
        self.assertNotIn("3/5", item["completed_at"])
        # 进度展示为真实结果标签，而不是把尝试次数冒充完成状态。
        self.assertEqual("已完成", item["progress"])

    def test_completion_time_falls_back_to_completed_event(self):
        con = self.make_db()
        self.add_task(con, "T-done-04", status="completed", completed_at=None, attempts=2)
        con.execute("INSERT INTO events VALUES (?,?,?,?,?)",
                    ("T-done-04", "task.completed", _at(700), "{}", 1))
        item = self.view(con)["items"][0]
        self.assertEqual(
            datetime.datetime.fromtimestamp(_at(700), TZ8).strftime("%Y-%m-%d %H:%M:%S"),
            item["completed_at"])
        self.assertEqual(2, item["attempts"])
        self.assertNotEqual(item["completed_at"], item["attempts_text"])

    def test_attempts_without_completion_time_does_not_invent_completion(self):
        con = self.make_db()
        self.add_task(con, "T-run-05", status="running", attempts=4, max_attempts=6)
        item = self.view(con)["items"][0]
        self.assertIsNone(item["completed_at"], "未完成任务不得虚构完成时间")
        self.assertEqual("4/6", item["attempts_text"])

    # --- 3. 正常空榜 vs 读取异常分开 ---
    def test_normal_empty_ledger_is_available_with_no_items(self):
        con = self.make_db()
        result = self.view(con)
        self.assertTrue(result["available"])
        self.assertEqual([], result["items"])
        self.assertEqual([], result["problems"])

    def test_missing_tasks_table_is_read_error_not_empty(self):
        con = self.make_db(with_tasks=False)
        result = self.view(con)
        self.assertFalse(result["available"])
        self.assertEqual([], result["items"])
        self.assertTrue(result["problems"])

    def test_missing_required_columns_is_read_error_not_empty(self):
        # 只有 id/created_at，缺 status：属于读取异常，不是空榜。
        con = self.make_db(columns=["id TEXT PRIMARY KEY", "created_at REAL"])
        con.execute("INSERT INTO tasks (id, created_at) VALUES (?,?)", ("T-bad-06", _at(10)))
        result = self.view(con)
        self.assertFalse(result["available"])
        self.assertEqual([], result["items"])
        self.assertTrue(result["problems"])

    # --- 结果分类隔离（完成/放弃/取消/暂挂不混写） ---
    def test_terminal_events_distinguish_abandon_and_cancel(self):
        con = self.make_db()
        self.add_task(con, "T-abort-07", status="failed")
        con.execute("INSERT INTO events VALUES (?,?,?,?,?)",
                    ("T-abort-07", "task.abandoned", _at(200), "{}", 1))
        self.add_task(con, "T-cancel-08", status="failed")
        con.execute("INSERT INTO events VALUES (?,?,?,?,?)",
                    ("T-cancel-08", "task.cancelled", _at(210), "{}", 2))
        by_id = {i["task_id"]: i for i in self.view(con)["items"]}
        self.assertEqual("abandoned", by_id["T-abort-07"[:8]]["result_status"])
        self.assertEqual("cancelled", by_id["T-cancel-08"[:8]]["result_status"])

    def test_pending_constraint_hold_marks_completed_as_hold(self):
        con = self.make_db()
        self.add_task(con, "T-hold-09", status="completed")
        con.execute("INSERT INTO constraint_holds VALUES (?,?)", ("T-hold-09", "pending"))
        item = self.view(con)["items"][0]
        self.assertEqual("constraint_hold", item["result_status"])
        self.assertIsNone(item["completed_at"], "暂挂待核对不写已完成时间")


if __name__ == "__main__":
    unittest.main()
