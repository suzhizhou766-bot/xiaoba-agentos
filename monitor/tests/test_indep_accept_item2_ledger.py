"""独立验收用例（第二项）——今日运行台账：真实结果 / 执行者 / 完成时间 / 尝试次数 / 空态与异常。

本文件由独立验收方新建，只读实现（monitor_core.modules.overview），不改 overview.py，
也不改动他人测试。全部用内存 SQLite + 标准库，不触碰任何真实库。

验收口径（本次派单）：
1. 已完成任务显示真实结果；缺执行者写「未记录执行者」；缺完成证据写「未记录」，
   绝不用最后更新时间或候选作者补位；
2. 尝试次数单列，与结果、完成时间分属不同字段；
3. 正常空榜（今天 0 条）与读取异常（表/列缺失、查询失败、账本链断裂）必须分开。

运行：
  <pinned-python3.14> -B -m unittest test_indep_accept_item2_ledger -v   （在 monitor/tests 目录）
  <pinned-python3.14> -B development/integrated-candidate/scripts/run_parallel_suites.py . --suite monitor
"""
import datetime
import json
import sqlite3
import sys
import unittest
from pathlib import Path

MONITOR = Path(__file__).resolve().parents[1]
REPO = MONITOR.parent
for path in (str(MONITOR), str(REPO / "development/integrated-candidate/src")):
    if path not in sys.path:
        sys.path.insert(0, path)

from monitor_core.modules import overview as ov  # noqa: E402

DAY = "2026-12-10"
TZ8 = datetime.timezone(datetime.timedelta(hours=8))
DAY_START = datetime.datetime.combine(
    datetime.date.fromisoformat(DAY), datetime.time.min, tzinfo=TZ8).timestamp()

TASK_COLUMNS = [
    "id TEXT PRIMARY KEY", "title TEXT", "status TEXT", "created_at REAL",
    "attempts INTEGER", "max_attempts INTEGER", "completed_at REAL", "updated_at REAL",
    "execution_mode TEXT", "execution_snapshot_json TEXT", "provenance_json TEXT",
    "last_error TEXT",
]
EVENT_COLUMNS = [
    "sequence INTEGER PRIMARY KEY AUTOINCREMENT", "event_id TEXT UNIQUE NOT NULL",
    "task_id TEXT", "event_type TEXT NOT NULL", "payload_json TEXT NOT NULL",
    "created_at REAL NOT NULL", "prev_hash TEXT NOT NULL", "event_hash TEXT UNIQUE NOT NULL",
]


def at(offset):
    return DAY_START + offset


def shanghai(offset):
    return datetime.datetime.fromtimestamp(at(offset), TZ8).strftime("%Y-%m-%d %H:%M:%S")


class LedgerFixture(unittest.TestCase):
    def make_db(self, *, tasks=True, task_columns=None, events=True, runs=True):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        self.addCleanup(con.close)
        if tasks:
            con.execute("CREATE TABLE tasks (%s)" % ", ".join(task_columns or TASK_COLUMNS))
        if runs:
            con.execute("CREATE TABLE agent_runs (task_id TEXT, agent_name TEXT, created_at REAL)")
            con.execute("CREATE TABLE constraint_holds (task_id TEXT, status TEXT)")
            con.execute("CREATE TABLE ri_sources (id TEXT, data TEXT)")
        if events:
            con.execute("CREATE TABLE events (%s)" % ", ".join(EVENT_COLUMNS))
        return con

    def add_task(self, con, task_id, **overrides):
        values = {
            "id": task_id, "title": "验收任务 " + task_id, "status": "completed",
            "created_at": at(10), "attempts": None, "max_attempts": None,
            "completed_at": None, "updated_at": at(900), "execution_mode": None,
            "execution_snapshot_json": None, "provenance_json": None, "last_error": None,
        }
        values.update(overrides)
        keys = list(values)
        con.execute("INSERT INTO tasks (%s) VALUES (%s)" % (
            ",".join(keys), ",".join("?" for _ in keys)), [values[k] for k in keys])

    def add_event(self, con, task_id, event_type, payload, offset, *, sequence=None,
                  prev_hash="0" * 64, event_hash=None):
        self._event_seq = getattr(self, "_event_seq", 0) + 1
        con.execute(
            "INSERT INTO events (sequence, event_id, task_id, event_type, payload_json,"
            " created_at, prev_hash, event_hash) VALUES (?,?,?,?,?,?,?,?)",
            (sequence, "EVT-%d-%s-%s" % (self._event_seq, task_id, event_type), task_id,
             event_type, json.dumps(payload, ensure_ascii=False), at(offset), prev_hash,
             event_hash or ("hash-%d" % self._event_seq)))

    def ledger(self, con):
        before = con.total_changes
        result = ov.today_ledger(con, day=DAY)
        self.assertEqual(before, con.total_changes, "台账投影必须只读")
        return result

    def only(self, con):
        result = self.ledger(con)
        self.assertTrue(result["available"], result)
        self.assertEqual(1, len(result["items"]), result)
        return result["items"][0]


class ResultExecutorAndTimeAcceptance(LedgerFixture):
    def test_completed_task_with_only_author_and_updated_at_reports_unrecorded(self):
        """反例：任务只记录候选作者与最后更新时间，台账不得据此补位。"""
        con = self.make_db()
        self.add_task(con, "T-author-only", status="completed", attempts=2, max_attempts=3,
                      completed_at=None, updated_at=at(900),
                      execution_mode="host_authored",
                      execution_snapshot_json=json.dumps({"author": "候选撰稿人"}),
                      provenance_json=json.dumps({"kind": "session_model_direct"}))
        self.add_event(con, "T-author-only", "memory.candidate_authored",
                       {"author": "候选撰稿人", "external_agents_called": False}, 60)
        item = self.only(con)
        self.assertEqual("completed", item["result_status"])
        self.assertEqual("已完成", item["result_label"])
        self.assertEqual([], item["executor"])
        self.assertEqual("未记录执行者", item["executor_text"])
        self.assertEqual(ov.UNRECORDED_EXECUTOR, item["executor_text"])
        self.assertIsNone(item["completed_at"])
        self.assertEqual("未记录", item["completed_at_text"])
        self.assertEqual(ov.UNRECORDED_TIME, item["completed_at_text"])
        self.assertEqual("2/3", item["attempts_text"])
        self.assertNotIn("候选撰稿人", item["executor_text"])
        self.assertNotEqual(shanghai(900), item["completed_at"])

    def test_author_counts_as_executor_only_with_full_direct_execution_evidence(self):
        con = self.make_db()
        self.add_task(con, "T-direct", status="completed", completed_at=at(300),
                      execution_mode="host_authored",
                      execution_snapshot_json=json.dumps({"author": "直办执行者"}),
                      provenance_json=json.dumps({"kind": "session_model_direct"}))
        self.add_event(con, "T-direct", "task.completed", {"result_sha256": "sha-body"}, 300)
        self.add_event(con, "T-direct", "memory.candidate_authored",
                       {"author": "直办执行者", "body_sha256": "sha-body",
                        "external_agents_called": False}, 320)
        item = self.only(con)
        self.assertEqual(["直办执行者"], item["executor"])
        self.assertEqual("直办执行者", item["executor_text"])

    def test_author_is_not_executor_when_external_agents_were_called(self):
        con = self.make_db()
        self.add_task(con, "T-delegated", status="completed", completed_at=at(300),
                      execution_mode="host_authored",
                      execution_snapshot_json=json.dumps({"author": "候选撰稿人"}),
                      provenance_json=json.dumps({"kind": "session_model_direct"}))
        self.add_event(con, "T-delegated", "task.completed", {"result_sha256": "sha-body"}, 300)
        self.add_event(con, "T-delegated", "memory.candidate_authored",
                       {"author": "候选撰稿人", "body_sha256": "sha-body",
                        "external_agents_called": True}, 320)
        item = self.only(con)
        self.assertEqual([], item["executor"])
        self.assertEqual("未记录执行者", item["executor_text"])

    def test_author_is_not_executor_when_snapshot_author_conflicts(self):
        con = self.make_db()
        self.add_task(con, "T-conflict", status="completed", completed_at=at(300),
                      execution_mode="host_authored",
                      execution_snapshot_json=json.dumps({"author": "快照作者"}),
                      provenance_json=json.dumps({"kind": "session_model_direct"}))
        self.add_event(con, "T-conflict", "task.completed", {"result_sha256": "sha-body"}, 300)
        self.add_event(con, "T-conflict", "memory.candidate_authored",
                       {"author": "事件作者", "body_sha256": "sha-body",
                        "external_agents_called": False}, 320)
        item = self.only(con)
        self.assertEqual("未记录执行者", item["executor_text"])

    def test_non_executor_participant_roles_never_become_executor(self):
        con = self.make_db()
        self.add_task(con, "T-roles", status="completed", completed_at=at(300))
        self.add_event(con, "T-roles", "task.participant_recorded",
                       {"role": "author", "actor_id": "候选撰稿人"}, 100)
        self.add_event(con, "T-roles", "task.participant_recorded",
                       {"role": "collaborator", "actor_id": "协作者"}, 110)
        item = self.only(con)
        self.assertEqual([], item["executor"])
        self.assertEqual("未记录执行者", item["executor_text"])

    def test_executor_comes_from_real_runs_and_participant_executor_role(self):
        con = self.make_db()
        self.add_task(con, "T-runs", status="completed", completed_at=at(300))
        con.execute("INSERT INTO agent_runs VALUES (?,?,?)", ("T-runs", "node-x", at(120)))
        con.execute("INSERT INTO ri_sources VALUES (?,?)",
                    ("node-x", json.dumps({"node": {"name": "主力实现节点"}})))
        self.assertEqual(["主力实现节点"], self.only(con)["executor"])

        con2 = self.make_db()
        self.add_task(con2, "T-role", status="completed", completed_at=at(300))
        self.add_event(con2, "T-role", "task.participant_recorded",
                       {"role": "executor", "actor_id": "真实执行者"}, 120)
        self.assertEqual(["真实执行者"], self.only(con2)["executor"])

    def test_completion_time_uses_completed_column_then_completed_event_never_updated_at(self):
        con = self.make_db()
        self.add_task(con, "T-col", status="completed", completed_at=at(500), updated_at=at(900))
        self.assertEqual(shanghai(500), self.only(con)["completed_at"])

        con2 = self.make_db()
        self.add_task(con2, "T-evt", status="completed", completed_at=None, updated_at=at(900))
        self.add_event(con2, "T-evt", "task.completed", {}, 700)
        item = self.only(con2)
        self.assertEqual(shanghai(700), item["completed_at"])
        self.assertNotEqual(shanghai(900), item["completed_at"])

    def test_attempts_are_listed_separately_from_result_and_completion_time(self):
        con = self.make_db()
        self.add_task(con, "T-attempts", status="completed", attempts=3, max_attempts=5,
                      completed_at=at(500))
        item = self.only(con)
        self.assertEqual(3, item["attempts"])
        self.assertEqual(5, item["max_attempts"])
        self.assertEqual("3/5", item["attempts_text"])
        self.assertEqual(shanghai(500), item["completed_at"])
        self.assertNotIn("3/5", item["completed_at"])
        self.assertEqual("已完成", item["progress"])
        self.assertNotIn("3/5", item["result_label"])

    def test_unfinished_task_never_invents_a_completion_time(self):
        con = self.make_db()
        self.add_task(con, "T-running", status="running", attempts=4, max_attempts=6,
                      updated_at=at(900))
        item = self.only(con)
        self.assertIsNone(item["completed_at"])
        self.assertEqual("4/6", item["attempts_text"])
        self.assertEqual("运行中", item["result_label"])

    def test_terminal_results_stay_distinct(self):
        con = self.make_db()
        self.add_task(con, "T-fail", status="failed", last_error="执行失败")
        self.add_task(con, "T-abandon", status="failed")
        self.add_event(con, "T-abandon", "task.abandoned", {}, 200)
        self.add_task(con, "T-cancel", status="failed")
        self.add_event(con, "T-cancel", "task.cancelled", {}, 210)
        by_id = {item["task_id"]: item for item in self.ledger(con)["items"]}
        self.assertEqual("failed", by_id["T-fail"]["result_status"])
        self.assertEqual("abandoned", by_id["T-abandon"[:8]]["result_status"])
        self.assertEqual("cancelled", by_id["T-cancel"[:8]]["result_status"])
        self.assertEqual("已放弃", by_id["T-abandon"[:8]]["result_label"])
        self.assertEqual("已取消", by_id["T-cancel"[:8]]["result_label"])


class EmptyVersusErrorAcceptance(LedgerFixture):
    def test_normal_empty_ledger_is_available_with_zero_items(self):
        con = self.make_db()
        result = self.ledger(con)
        self.assertTrue(result["available"])
        self.assertEqual([], result["items"])
        self.assertEqual([], result["problems"])

    def test_missing_tasks_table_is_a_read_error_not_an_empty_ledger(self):
        con = self.make_db(tasks=False)
        result = self.ledger(con)
        self.assertFalse(result["available"])
        self.assertEqual([], result["items"])
        self.assertTrue(result["problems"])

    def test_missing_required_columns_is_a_read_error_not_an_empty_ledger(self):
        con = self.make_db(task_columns=["id TEXT PRIMARY KEY", "created_at REAL"])
        con.execute("INSERT INTO tasks (id, created_at) VALUES (?,?)", ("T-bad", at(10)))
        result = self.ledger(con)
        self.assertFalse(result["available"])
        self.assertEqual([], result["items"])
        self.assertTrue(result["problems"])

    def test_ranking_without_events_table_is_error_state(self):
        con = self.make_db(events=False)
        result = ov.permanent_total_ranking(con)
        self.assertFalse(result["available"])
        self.assertEqual("error", result["state"])
        self.assertEqual([], result["items"])
        self.assertTrue(result["problems"])

    def test_ranking_with_valid_but_empty_ledger_is_empty_state(self):
        con = self.make_db()
        result = ov.permanent_total_ranking(con)
        self.assertTrue(result["available"], result)
        self.assertEqual("empty", result["state"])
        self.assertEqual([], result["items"])
        self.assertEqual([], result["problems"])

    def test_ranking_with_broken_event_chain_is_error_state(self):
        con = self.make_db()
        self.add_event(con, "T-chain", "memory.reuse_scored", {"source_task_id": "C1"},
                       100, sequence=1, prev_hash="0" * 64, event_hash="deadbeef")
        result = ov.permanent_total_ranking(con)
        self.assertFalse(result["available"])
        self.assertEqual("error", result["state"])
        self.assertTrue(result["problems"])


class MasterCounterexampleAcceptance(unittest.TestCase):
    """主控复现的反例：completed、无 completed_at、无 task.completed，只有 updated_at 与快照作者。

    主控用 LedgerAcceptance 内存库复现时（列集合不含 execution_mode、events 表无哈希列），
    曾得到「执行者=候选撰稿人、完成时间=01:30」。本类按同一列集合逐个变体复验：
    通用更新时间与候选作者在任何列形状下都不得冒充完成时间与执行者。
    """

    COLUMNS = [
        "id TEXT PRIMARY KEY", "title TEXT", "status TEXT", "created_at REAL",
        "attempts INTEGER", "max_attempts INTEGER", "completed_at REAL", "updated_at REAL",
        "execution_snapshot_json TEXT", "provenance_json TEXT", "last_error TEXT",
    ]

    def make_db(self, columns=None):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        self.addCleanup(con.close)
        con.execute("CREATE TABLE tasks (%s)" % ", ".join(columns or self.COLUMNS))
        con.execute("CREATE TABLE agent_runs (task_id TEXT, agent_name TEXT, created_at REAL)")
        con.execute("CREATE TABLE events (task_id TEXT, event_type TEXT, created_at REAL,"
                    " payload_json TEXT, sequence INTEGER)")
        con.execute("CREATE TABLE constraint_holds (task_id TEXT, status TEXT)")
        con.execute("CREATE TABLE ri_sources (id TEXT, data TEXT)")
        return con

    def add_task(self, con, tid, columns=None, **overrides):
        values = {
            "id": tid, "title": "台账任务 " + tid, "status": "completed",
            "created_at": at(10), "attempts": None, "max_attempts": None,
            "completed_at": None, "updated_at": at(100),
            "execution_snapshot_json": None, "provenance_json": None, "last_error": None,
        }
        values.update(overrides)
        keys = [k for k in values if not columns or k in columns]
        con.execute("INSERT INTO tasks (%s) VALUES (%s)" % (
            ",".join(keys), ",".join("?" for _ in keys)), [values[k] for k in keys])

    def add_event(self, con, tid, event_type, payload, offset, sequence=1):
        con.execute("INSERT INTO events VALUES (?,?,?,?,?)",
                    (tid, event_type, at(offset), json.dumps(payload, ensure_ascii=False), sequence))

    def assert_unrecorded(self, con, tid):
        before = con.total_changes
        result = ov.today_ledger(con, day=DAY)
        self.assertEqual(before, con.total_changes, "台账投影必须只读")
        self.assertTrue(result["available"], result)
        item = next(i for i in result["items"] if i["task_id"] == tid[:8])
        self.assertEqual("completed", item["result_status"])
        self.assertEqual("已完成", item["result_label"])
        self.assertEqual([], item["executor"])
        self.assertEqual(ov.UNRECORDED_EXECUTOR, item["executor_text"])
        self.assertNotIn("候选撰稿人", item["executor_text"])
        self.assertIsNone(item["completed_at"])
        self.assertEqual(ov.UNRECORDED_TIME, item["completed_at_text"])
        self.assertNotEqual(shanghai(5400), item["completed_at"])
        self.assertNotIn("01:30", item["completed_at_text"])
        return item

    def test_master_repro_author_and_updated_at_never_backfill(self):
        """主控原样反例：无任何事件，只有 updated_at=01:30 与快照作者。"""
        con = self.make_db()
        self.add_task(con, "T-mc-01", completed_at=None, updated_at=at(5400),
                      execution_snapshot_json=json.dumps({"author": "候选撰稿人"}, ensure_ascii=False))
        self.assert_unrecorded(con, "T-mc-01")

    def test_provenance_alone_does_not_make_author_the_executor(self):
        con = self.make_db()
        self.add_task(con, "T-mc-02", completed_at=None, updated_at=at(5400),
                      execution_snapshot_json=json.dumps({"author": "候选撰稿人"}, ensure_ascii=False),
                      provenance_json=json.dumps({"kind": "session_model_direct"}))
        self.assert_unrecorded(con, "T-mc-02")

    def test_authored_event_without_completion_evidence_does_not_make_author_executor(self):
        con = self.make_db()
        self.add_task(con, "T-mc-03", completed_at=None, updated_at=at(5400),
                      execution_snapshot_json=json.dumps({"author": "候选撰稿人"}, ensure_ascii=False),
                      provenance_json=json.dumps({"kind": "session_model_direct"}))
        self.add_event(con, "T-mc-03", "memory.candidate_authored",
                       {"author": "候选撰稿人", "external_agents_called": False}, 120)
        self.assert_unrecorded(con, "T-mc-03")

    def test_missing_completed_column_still_never_uses_updated_at(self):
        columns = ["id TEXT PRIMARY KEY", "title TEXT", "status TEXT", "created_at REAL",
                   "updated_at REAL", "execution_snapshot_json TEXT"]
        con = self.make_db(columns=columns)
        self.add_task(con, "T-mc-04", columns=[c.split()[0] for c in columns],
                      completed_at=None, updated_at=at(5400),
                      execution_snapshot_json=json.dumps({"author": "候选撰稿人"}, ensure_ascii=False))
        self.assert_unrecorded(con, "T-mc-04")

    def test_empty_finished_at_column_never_falls_back_to_updated_at(self):
        columns = ["id TEXT PRIMARY KEY", "title TEXT", "status TEXT", "created_at REAL",
                   "finished_at REAL", "updated_at REAL", "execution_snapshot_json TEXT"]
        con = self.make_db(columns=columns)
        self.add_task(con, "T-mc-05", columns=[c.split()[0] for c in columns],
                      completed_at=None, updated_at=at(5400),
                      execution_snapshot_json=json.dumps({"author": "候选撰稿人"}, ensure_ascii=False))
        self.assert_unrecorded(con, "T-mc-05")

    def test_attempts_stay_separate_even_when_nothing_else_is_recorded(self):
        con = self.make_db()
        self.add_task(con, "T-mc-06", attempts=2, max_attempts=3, completed_at=None,
                      updated_at=at(5400),
                      execution_snapshot_json=json.dumps({"author": "候选撰稿人"}, ensure_ascii=False))
        item = self.assert_unrecorded(con, "T-mc-06")
        self.assertEqual("2/3", item["attempts_text"])
        self.assertNotIn("2/3", item["completed_at_text"])
        self.assertNotIn("2/3", item["result_label"])


if __name__ == "__main__":
    unittest.main()
