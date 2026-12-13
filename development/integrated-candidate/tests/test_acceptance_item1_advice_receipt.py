"""独立验收用例（第一项：候选建议命中账 / 执行者核对回执）——只读回读 + 事件链。

派单口径（本次派单为准）：任务回执串起「命中原因 → 待核对/适用/不适用 → 适用时
验证或交付证据」，模糊案例只建议、不自动采用。原话/改述/无装饰字幕三种样本都要
能登记命中；词面重合但不适用的反例靠执行者核对落成「不适用」。

本文件只新建独立测试，不修改 advice_ledger.py 等实现。运行：
  python3 -B development/integrated-candidate/scripts/run_parallel_suites.py . --suite core
  python3 -B -m unittest test_acceptance_item1_advice_receipt -v   （在 tests 目录）
"""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / "src"
for p in (str(SRC), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

import test_experience_loop as loop  # noqa: E402
from fixtures_review import _admit_authored_candidate  # noqa: E402
from xiaoba_agentos.advice_ledger import (  # noqa: E402
    JUDGMENTS, UNJUDGED, hit_identity, read_dispositions, record_disposition, record_hits,
)
from xiaoba_agentos.experience_loop import record_application  # noqa: E402
from test_experience_loop import record_delivery  # noqa: E402

KEY = "acceptance-advice-key"
TITLE = "验收候选：字幕装饰动效落位"
VERBATIM = "AE字幕装饰动效按参考片节奏落位，照这个参数做"
PARAPHRASE = "给视频字幕加装饰动效，参考那条片子的落位节奏"
NO_DECOR = "这条片子只要干净字幕，不要任何装饰效果"


def suggestion(c, reason, keywords, basis="keywords"):
    return {
        "candidate_id": c["task_id"], "candidate_sha256": c["evidence_sha256"],
        "delivery_review_id": "TEST-review", "problem_key": KEY,
        "match_basis": basis, "match_reason": reason, "matched_keywords": keywords,
        "missing_conditions": ["applicability_conditions"], "classification": "method",
        "validation_state": "awaiting_trial", "normal_retrieval": False,
    }


class AdviceReceiptAcceptance(unittest.TestCase):
    setUp = loop.ExperienceLoopTests.setUp
    file = loop.ExperienceLoopTests.file
    count = loop.ExperienceLoopTests.count
    event_count = loop.ExperienceLoopTests.event_count
    application = loop.ExperienceLoopTests.application
    delivery = loop.ExperienceLoopTests.delivery
    legacy_application = loop.ExperienceLoopTests.legacy_application

    def authored(self):
        c = self.store.create_authored_candidate(
            TITLE, "TEST reusable recipe", self.cfg.runtime_dir / "memory-outbox",
            author="TEST-author", experience_kind="method", problem_key=KEY)
        c = _admit_authored_candidate(self.store, c)
        self.store.review_memory(c["task_id"], "delivery", "approve", "TEST human", c["evidence_sha256"])
        return c

    def hit(self, c, *, reason, keywords, basis="keywords", route_id=None, task_id=None):
        value = record_hits(self.store, route_id=route_id, task_id=task_id,
                            suggestions=[suggestion(c, reason, keywords, basis)])
        self.assertEqual("recorded", value["status"], value)
        self.assertEqual(1, len(value["hits"]))
        # 路由号是每次登记的唯一键；hit_id 只由候选+命中依据+关键词决定，
        # 不同原话若关键词相同会共享 hit_id，故用路由号定位本条回执。
        self.assertIsNotNone(route_id)
        return route_id

    def item(self, route_id, *, candidate_id):
        view = read_dispositions(self.store, candidate_id=candidate_id)
        self.assertTrue(view["ok"], view)
        rows = [i for i in view["items"] if i["route_id"] == route_id]
        self.assertEqual(1, len(rows), rows)
        return rows[0]

    def disposition(self, item, judgment, **changes):
        value = {"version": 1, "hit_id": item["hit"]["hit_id"], "candidate_id": item["candidate_id"],
                 "judgment": judgment, "checked_by": "TEST-executor",
                 "reason": "TEST executor checked the hit on a real task"}
        value.update(changes)
        return value

    # --- 命中原因串起：原话 / 改述 / 无装饰字幕都能登记，但不自动采用 ---
    def test_verbatim_paraphrase_and_no_decoration_all_register_reason_without_adopting(self):
        c = self.authored()
        samples = [
            (VERBATIM, ["字幕", "装饰"], "route-verbatim"),
            (PARAPHRASE, ["字幕", "节奏"], "route-paraphrase"),
            (NO_DECOR, ["字幕", "装饰"], "route-no-decor"),
        ]
        for prompt, keywords, route in samples:
            hid = self.hit(c, reason=prompt, keywords=keywords, route_id=route)
            row = self.item(hid, candidate_id=c["task_id"])
            self.assertEqual(prompt, row["hit"]["match_reason"])
            self.assertEqual(sorted(keywords), sorted(row["hit"]["matched_keywords"]))
            self.assertEqual("keywords", row["hit"]["match_basis"])
            self.assertEqual(UNJUDGED, row["judgment_label"])
            # 只建议不自动采用：命中不入普通检索、不计正式复用、不写采纳事件。
            self.assertFalse(row["counts_as_formal_reuse"])
            self.assertEqual(0, row["formal_reuse_score_readonly"])
        self.assertEqual(3, len(read_dispositions(self.store, candidate_id=c["task_id"])["items"]))
        self.assertEqual(0, self.count("memory_reuse"))
        self.assertEqual(0, self.event_count("memory.reuse_scored"))
        self.assertEqual(0, self.event_count("memory.application_recorded"))

    # --- 三态判定：待核对 / 适用 / 不适用 ---
    def test_pending_applicable_not_applicable_labels_round_trip(self):
        c = self.authored()
        pending_id = self.hit(c, reason=VERBATIM, keywords=["落位", "节奏"], route_id="r-pending")
        pending = self.item(pending_id, candidate_id=c["task_id"])
        result = record_disposition(self.store, self.disposition(pending, "pending"))
        self.assertEqual(JUDGMENTS["pending"], result["judgment_label"])
        self.assertEqual("待核对", self.item(pending_id, candidate_id=c["task_id"])["judgment_label"])

        neg_id = self.hit(c, reason=NO_DECOR, keywords=["字幕", "装饰"], route_id="r-neg")
        neg = self.item(neg_id, candidate_id=c["task_id"])
        record_disposition(self.store, self.disposition(neg, "not_applicable",
                           reason="本任务只要干净字幕，不做装饰"))
        viewed = self.item(neg_id, candidate_id=c["task_id"])
        self.assertEqual("not_applicable", viewed["judgment"])
        self.assertEqual("不适用", viewed["judgment_label"])
        self.assertIsNone(viewed["evidence"]["application"])
        self.assertIsNone(viewed["evidence"]["delivery"])

        # 适用必须绑定证据，空证据被拒。
        pos_id = self.hit(c, reason=PARAPHRASE, keywords=["装饰", "参数"], route_id="r-pos")
        pos = self.item(pos_id, candidate_id=c["task_id"])
        with self.assertRaisesRegex(ValueError, "适用结论必须绑定"):
            record_disposition(self.store, self.disposition(pos, "applicable"))

    # --- 适用时证据关联：应用记录 / 已验收交付 ---
    def test_applicable_binds_application_and_delivery_evidence_readonly(self):
        c = self.authored()
        hid = self.hit(c, reason=VERBATIM, keywords=["字幕", "装饰"], route_id="r-evidence")
        item = self.item(hid, candidate_id=c["task_id"])
        value = self.application(c)
        value["real_task"]["problem_key"] = KEY
        app = record_application(self.store, value)
        delivery = record_delivery(self.store, self.delivery())
        result = record_disposition(self.store, self.disposition(
            item, "applicable", application_id=app["application_id"],
            delivery_event_id=delivery["event_id"]))
        self.assertEqual("适用", result["judgment_label"])
        viewed = self.item(hid, candidate_id=c["task_id"])
        self.assertEqual(app["application_id"], viewed["evidence"]["application"]["application_id"])
        self.assertEqual(delivery["event_id"], viewed["evidence"]["delivery"]["event_id"])
        self.assertEqual("accept", viewed["evidence"]["delivery"]["decision"])
        # 证据关联不改变候选状态，也不写正式复用分。
        self.assertFalse(viewed["counts_as_formal_reuse"])
        self.assertEqual(0, viewed["formal_reuse_score_readonly"])
        self.assertEqual(0, self.event_count("memory.reuse_scored"))
        with self.assertRaisesRegex(ValueError, "不适用结论不能同时声明"):
            record_disposition(self.store, self.disposition(item, "not_applicable",
                               application_id=app["application_id"]))

    # --- 幂等与显式改判，保留完整核对链 ---
    def test_idempotent_receipt_and_explicit_revision(self):
        c = self.authored()
        hid = self.hit(c, reason=VERBATIM, keywords=["字幕", "装饰"], route_id="r-revise")
        item = self.item(hid, candidate_id=c["task_id"])
        first = record_disposition(self.store, self.disposition(item, "pending"))
        replay = record_disposition(self.store, self.disposition(item, "pending"))
        self.assertTrue(replay["idempotent"])
        self.assertEqual(first["disposition_id"], replay["disposition_id"])
        with self.assertRaisesRegex(ValueError, "newer judgment"):
            record_disposition(self.store, self.disposition(item, "not_applicable", reason="无改判号"))
        second = record_disposition(self.store, self.disposition(
            item, "not_applicable", reason="核对后确认不需要", revises=first["disposition_id"]))
        self.assertFalse(second["idempotent"])
        viewed = self.item(hid, candidate_id=c["task_id"])
        self.assertEqual("not_applicable", viewed["judgment"])
        self.assertEqual(2, len(viewed["history"]))
        self.assertEqual(first["disposition_id"], viewed["history"][-1]["revises"])

    # --- 旧数据只读回退：冻结快照 / 历史应用 ---
    def test_legacy_snapshot_and_application_remain_readable(self):
        c = self.authored()
        legacy = self.store.submit("TEST legacy task", 1, snapshot={
            "task_purpose": "user_task",
            "experience_policy": {"version": 1, "kind": "method", "problem_key": KEY},
            "trial_suggestions": [suggestion(c, "旧快照命中原因", ["字幕", "装饰"])],
        })
        rows = read_dispositions(self.store, task_id=legacy)["items"]
        self.assertEqual(1, len(rows))
        self.assertEqual("frozen_snapshot", rows[0]["hit_source"])
        self.assertEqual("旧快照命中原因", rows[0]["hit"]["match_reason"])
        self.assertEqual(UNJUDGED, rows[0]["judgment_label"])
        legacy_app = self.legacy_application(c)
        items = read_dispositions(self.store, candidate_id=c["task_id"])["items"]
        apps = [i for i in items if i["judgment_source"] == "legacy_application"]
        self.assertEqual(1, len(apps))
        self.assertEqual("适用", apps[0]["judgment_label"])
        self.assertEqual(0, apps[0]["formal_reuse_score_readonly"])


if __name__ == "__main__":
    unittest.main()
