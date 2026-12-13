"""建议命中账：沿日常路由、提交与实际任务回执链路记录并可读回候选 ID、命中原因、
执行者适用／不适用／待核对判断，以及对应的验证任务或交付证据。

样本用 AE 字幕这一条业务链：原话照抄、改述（同一问题换说法）、仅字幕无装饰的反例
（词面重合但实际不适用）。反例必须能落成“不适用”，且未发布候选的命中与结论都不计
正式复用；重复登记幂等，旧数据（只有冻结快照或只有历史应用记录）仍可原样读回。
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import test_experience_loop as loop
from fixtures_review import _admit_authored_candidate, _run_cli
from fixtures_validation import native_trial
from xiaoba_agentos.advice_ledger import (
    JUDGMENTS, UNJUDGED, hit_identity, read_dispositions, record_disposition, record_hits,
)
from xiaoba_agentos.experience_loop import record_application
from xiaoba_agentos.experience_workflow import match_trials
from xiaoba_agentos.pending_matching import explain, negated_terms
from test_experience_loop import record_delivery

AE_TITLE = "AE字幕装饰动效按参考片节奏落位"
AE_KEY = "ae-caption-motion"
AE_VERBATIM = "AE字幕装饰动效按参考片节奏落位，照这个参数做"
AE_PARAPHRASE = "给视频字幕加装饰动效，参考那条片子的落位节奏"
AE_NEGATIVE = "这条片子只要干净字幕，不要任何装饰效果"
AE_SUBTITLE_ONLY = "给这条采访视频加个字幕"
AE_EXPORT = "把字幕导成SRT文件"
# 只读生产 AE 卡 b272d636 的标题与真实策略（problem_key 为空），仅在临时库里重建。
CARD_TITLE = "AE 动态字幕装饰：挂在文字上、跟文字动画联动，交付前查表达式错误"
CARD_POLICY = {"version": 1, "kind": "method", "problem_key": "", "task_type": None,
               "applicability_conditions": None, "environment": None}


class AdviceLedgerTests(unittest.TestCase):
    PROBE_HIT_ID = "probe-hit-id"
    setUp = loop.ExperienceLoopTests.setUp
    file = loop.ExperienceLoopTests.file
    count = loop.ExperienceLoopTests.count
    event_count = loop.ExperienceLoopTests.event_count
    application = loop.ExperienceLoopTests.application
    delivery = loop.ExperienceLoopTests.delivery
    legacy_application = loop.ExperienceLoopTests.legacy_application

    def authored(self, title=AE_TITLE, key=AE_KEY):
        c = self.store.create_authored_candidate(title, "TEST reusable recipe", self.cfg.runtime_dir / "memory-outbox",
            author="TEST-author", experience_kind="method", problem_key=key)
        c = _admit_authored_candidate(self.store, c)
        self.store.review_memory(c["task_id"], "delivery", "approve", "TEST human", c["evidence_sha256"])
        return c

    def intake(self, prompt, message_id, *extra):
        """真子进程走日常路由入口，确认接线在实际命令上生效。"""
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        env.pop("PYTHONPATH", None)
        src = str(Path(__file__).resolve().parents[1] / "src")
        code = "import sys;sys.path.insert(0,sys.argv.pop(1));from xiaoba_agentos.cli import main;sys.exit(main())"
        result = subprocess.run(
            [sys.executable, "-B", "-c", code, src, "--config", str(self.cfg.path),
             "intake", prompt, "--message-id", message_id, *extra],
            capture_output=True, text=True, env=env, timeout=20,
        )
        self.assertEqual(0, result.returncode, result.stderr + result.stdout)
        return json.loads(result.stdout)

    def receipt(self, name, value):
        path = self.root / (name + ".json")
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def disposition(self, item, **changes):
        value = {"version": 1, "hit_id": item["hit"]["hit_id"], "candidate_id": item["candidate_id"],
                 "judgment": "pending", "checked_by": "TEST-executor",
                 "reason": "TEST executor checked this hit on the real task"}
        value.update(changes)
        if value.get("revises") is None:
            value.pop("revises", None)
        return value

    def first_hit(self, **filters):
        view = read_dispositions(self.store, **filters)
        self.assertTrue(view["ok"], view)
        self.assertEqual(1, len(view["items"]), view["items"])
        return view["items"][0]

    def test_verbatim_and_paraphrase_hits_record_candidate_and_reason(self):
        c = self.authored()
        verbatim = self.intake(AE_VERBATIM, "TEST-ae-verbatim")
        self.assertEqual("recorded", verbatim["advice_ledger"]["status"])
        suggestion = verbatim["trial_suggestions"][0]
        self.assertEqual(c["task_id"], suggestion["candidate_id"])
        item = self.first_hit(route_id=verbatim["route_id"])
        self.assertEqual(c["task_id"], item["candidate_id"])
        self.assertEqual(suggestion["candidate_sha256"], item["candidate_sha256"])
        self.assertEqual(suggestion["match_basis"], item["hit"]["match_basis"])
        self.assertEqual(suggestion["match_reason"], item["hit"]["match_reason"])
        self.assertEqual(hit_identity(suggestion), item["hit"]["hit_id"])
        self.assertEqual(sorted(suggestion["matched_keywords"]), sorted(item["hit"]["matched_keywords"]))
        self.assertEqual("ledger", item["hit_source"])
        self.assertIsNone(item["judgment"])
        self.assertEqual("未核对", item["judgment_label"])
        self.assertEqual(AE_TITLE, item["title"])
        self.assertFalse(item["formal"])
        self.assertFalse(item["counts_as_formal_reuse"])
        self.assertEqual(0, item["formal_reuse_score_readonly"])
        paraphrase = self.intake(AE_PARAPHRASE, "TEST-ae-paraphrase")
        self.assertEqual("recorded", paraphrase["advice_ledger"]["status"])
        other = self.first_hit(route_id=paraphrase["route_id"])
        self.assertNotEqual(item["hit"]["hit_id"], other["hit"]["hit_id"])
        self.assertTrue(other["hit"]["matched_keywords"])
        # 三类 AE 字幕样本都能召回，且只读查询不写账：原话 > 改述 > 仅字幕无装饰反例。
        before = self.event_count("memory.advice_hit_recorded")
        scores = {}
        for label, query in (("原话", AE_VERBATIM), ("改述", AE_PARAPHRASE)):
            rows = match_trials(self.store, query=query)
            self.assertEqual([c["task_id"]], [row["candidate_id"] for row in rows], label)
            scores[label] = rows[0]["match_score"]
        self.assertEqual([], match_trials(self.store, query="晚餐预约意大利餐厅"))
        self.assertGreater(scores["原话"], scores["改述"])
        # 仅字幕无装饰的反例现在由匹配入口直接排除，不再靠执行者兜底。
        self.assertEqual([], match_trials(self.store, query=AE_NEGATIVE), "反例仍被召回")
        self.assertEqual(before, self.event_count("memory.advice_hit_recorded"))
        self.assertEqual(0, self.count("memory_reuse"))
        self.assertEqual(0, self.event_count("memory.application_recorded"))
        self.assertEqual(0, self.event_count("memory.reuse_scored"))

    def test_no_decoration_counterexamples_are_excluded_by_the_real_matcher(self):
        c = self.authored()
        # 只提字幕、不要装饰，或明确否定装饰：都不该把 AE 装饰卡当建议给出。
        self.assertEqual([], match_trials(self.store, query=AE_NEGATIVE))
        self.assertEqual([], match_trials(self.store, query=AE_SUBTITLE_ONLY))
        self.assertEqual([], match_trials(self.store, query=AE_EXPORT))
        reviews_before = self.count("memory_reviews")
        payload = self.intake(AE_NEGATIVE, "TEST-ae-negative")
        self.assertEqual([], payload["trial_suggestions"])
        self.assertNotIn("advice_ledger", payload)
        self.assertEqual(0, self.event_count("memory.advice_hit_recorded"))
        self.assertEqual(reviews_before, self.count("memory_reviews"))
        self.assertEqual(0, self.count("memory_reuse"))
        # 其余真实查询入口同一口径；显式 problem_key 命中不受否定影响。
        code, index = _run_cli(["--config", str(self.cfg.path), "memory-pending-index", "--query", AE_NEGATIVE])
        self.assertEqual(0, code, index)
        self.assertEqual([], index["entries"])
        code, keyed = _run_cli(["--config", str(self.cfg.path), "memory-trial-match",
                                "--problem-key", AE_KEY])
        self.assertEqual(0, code, keyed)
        self.assertEqual([c["task_id"]], [row["candidate_id"] for row in keyed["matches"]])

    def test_executor_can_decline_a_surviving_hit_without_counting_reuse(self):
        c = self.authored()
        reviews_before = self.count("memory_reviews")
        payload = self.intake(AE_PARAPHRASE, "TEST-ae-decline")
        self.assertEqual([c["task_id"]], [row["candidate_id"] for row in payload["trial_suggestions"]])
        item = self.first_hit(route_id=payload["route_id"])
        result = record_disposition(self.store, self.disposition(
            item, judgment="not_applicable", reason="TEST 本任务只要干净字幕，不做装饰动效"))
        self.assertEqual("不适用", result["judgment_label"])
        view = read_dispositions(self.store, candidate_id=c["task_id"])
        self.assertEqual("not_applicable", view["items"][0]["judgment"])
        self.assertIsNone(view["items"][0]["evidence"]["application"])
        self.assertIsNone(view["items"][0]["evidence"]["delivery"])
        self.assertEqual(0, view["summary"]["applicable"])
        self.assertEqual(1, view["summary"]["not_applicable"])
        self.assertFalse(view["summary"]["counts_as_formal_reuse"])
        self.assertEqual(reviews_before, self.count("memory_reviews"))
        self.assertEqual(0, self.count("memory_reuse"))
        self.assertEqual(0, self.event_count("memory.reuse_scored"))
        self.assertEqual(0, self.event_count("memory.application_recorded"))

    def test_negation_removes_only_the_negated_evidence(self):
        candidate = self.authored()
        # 生产 AE 卡口径：否定装饰才是反例；否定无关项或只否定尺寸不得误伤正例。
        def hit(query):
            return explain("", query, CARD_TITLE, CARD_POLICY)

        positive = hit("给采访提问做逐字字幕，让光点跟着文字出现")
        self.assertIsNotNone(positive)
        self.assertIn("字幕", positive["matched_keywords"])
        declined = hit("这条片子只要干净字幕，不要任何装饰效果")
        self.assertIsNone(declined, "明确不要装饰仍被召回")
        partial = hit("字幕要跟文字动画联动，交付前不用查表达式错误")
        self.assertIsNotNone(partial, "只否定一个环节，其余证据仍应召回")
        self.assertTrue({"表达", "达式"} & set(partial["negated_keywords"]),
                        partial["negated_keywords"])
        self.assertIn("字幕", partial["matched_keywords"])
        self.assertIn("联动", partial["matched_keywords"])
        self.assertTrue(partial["match_reason"].startswith("关键词重合，已排除明确否定项"))
        unrelated = hit("字幕装饰按参考片落位，不要背景音乐")
        self.assertIsNotNone(unrelated, "否定项与候选无关时不得误伤")
        self.assertEqual([], unrelated["negated_keywords"])
        sized = hit("字幕装饰要有，字幕不要太大")
        self.assertIsNotNone(sized, "否定尺寸描述不得抹掉主体命中")
        self.assertNotIn("字幕", sized["negated_keywords"])
        self.assertIn("字幕", sized["matched_keywords"])
        declined = negated_terms("不要装饰和音效")
        self.assertIn("装饰", declined)
        self.assertIn("音效", declined)
        self.assertNotIn("字幕", declined)
        # 部分否定的命中经真实入口进账时，否定项与保留项都可读回。
        partial_query = "字幕装饰按参考片节奏落位，不要动效"
        payload = self.intake(partial_query, "TEST-ae-partial")
        self.assertEqual([candidate["task_id"]],
                         [row["candidate_id"] for row in payload["trial_suggestions"]])
        row = self.first_hit(route_id=payload["route_id"])
        self.assertIn("动效", row["hit"]["negated_keywords"])
        self.assertNotIn("动效", row["hit"]["matched_keywords"])
        self.assertIn("字幕", row["hit"]["matched_keywords"])
        # 反例经真实入口后不进命中账，正例照常可登记与回读。
        self.assertIsNone(explain("", AE_NEGATIVE, AE_TITLE, {"problem_key": AE_KEY}))
        self.assertEqual([], match_trials(self.store, query=AE_NEGATIVE))
        self.assertEqual([candidate["task_id"]],
                         [row["candidate_id"] for row in match_trials(self.store, query=AE_VERBATIM)])

    def test_applicable_needs_existing_application_or_delivery_evidence(self):
        c = self.authored()
        payload = self.intake(AE_VERBATIM, "TEST-ae-evidence")
        item = self.first_hit(route_id=payload["route_id"])
        with self.assertRaisesRegex(ValueError, "适用结论必须绑定"):
            record_disposition(self.store, self.disposition(item, judgment="applicable"))
        value = self.application(c)
        value["real_task"]["problem_key"] = AE_KEY
        application = record_application(self.store, value)
        self.assertFalse(application.get("formal_reuse"))
        before = self.store.get_memory_candidate(c["task_id"])
        result = record_disposition(self.store, self.disposition(
            item, judgment="applicable", application_id=application["application_id"],
            reason="TEST the same subtitle layout steps were applied on this task"))
        after = self.store.get_memory_candidate(c["task_id"])
        self.assertEqual(before["updated_at"], after["updated_at"])
        self.assertEqual(before["status"], after["status"])
        self.assertEqual("适用", result["judgment_label"])
        view = self.first_hit(candidate_id=c["task_id"])
        self.assertEqual(application["application_id"], view["evidence"]["application"]["application_id"])
        self.assertEqual(self.artifact["path"], view["evidence"]["application"]["artifact"]["path"])
        self.assertEqual(self.real_task_id, view["task_id"])
        self.assertFalse(view["evidence"]["application"]["formal_reuse"])
        self.assertEqual(0, view["formal_reuse_score_readonly"])
        with self.assertRaisesRegex(ValueError, "不适用结论不能同时声明"):
            record_disposition(self.store, self.disposition(item, judgment="not_applicable",
                reason="TEST contradictory claim", application_id=application["application_id"]))
        with self.assertRaisesRegex(ValueError, "unknown hit"):
            record_disposition(self.store, self.disposition(item, hit_id="0" * 64, reason="TEST forged hit"))

    def test_accepted_delivery_is_readable_evidence_without_formal_reuse(self):
        c = self.authored()
        payload = self.intake(AE_VERBATIM, "TEST-ae-delivery")
        item = self.first_hit(route_id=payload["route_id"])
        value = self.application(c)
        value["real_task"]["problem_key"] = AE_KEY
        application = record_application(self.store, value)
        request = self.delivery()
        delivery = record_delivery(self.store, request)
        result = record_disposition(self.store, self.disposition(
            item, judgment="applicable", application_id=application["application_id"],
            delivery_event_id=delivery["event_id"], reason="TEST user accepted this product version"))
        self.assertEqual(delivery["event_id"], result["delivery_event_id"])
        view = self.first_hit(candidate_id=c["task_id"])
        self.assertEqual("accept", view["evidence"]["delivery"]["decision"])
        self.assertTrue(view["evidence"]["delivery"]["accepted"])
        self.assertEqual(self.artifact["path"], view["evidence"]["delivery"]["artifact"]["path"])
        self.assertEqual(self.delivery_record["path"], view["evidence"]["delivery"]["delivery_record"]["path"])
        self.assertEqual(application["application_id"], view["evidence"]["application"]["application_id"])
        self.assertEqual(self.real_task_id, view["task_id"])
        self.assertFalse(view["formal"])
        self.assertFalse(view["counts_as_formal_reuse"])
        self.assertEqual(0, self.count("memory_reuse"))
        self.assertEqual(0, self.event_count("memory.reuse_scored"))
        self.assertEqual(0, view["formal_reuse_score_readonly"])
        with self.store.read_only() as conn:
            from xiaoba_agentos.reuse_scores import snapshot_tx
            self.assertEqual({}, snapshot_tx(conn)["scores"])
        # 撤回验收后回读仍在，但正式复用分照样是 0：账本不写分。
        withdrawal = self.delivery(message_id="TEST-ae-withdraw", decision="withdraw",
                                   user_message="撤回验收")
        record_delivery(self.store, withdrawal)
        after = self.first_hit(candidate_id=c["task_id"])
        self.assertEqual("applicable", after["judgment"])
        self.assertFalse(after["evidence"]["delivery"]["accepted"])
        self.assertEqual(0, after["formal_reuse_score_readonly"])

    def test_duplicate_registration_is_idempotent_and_revisions_are_explicit(self):
        c = self.authored()
        payload = self.intake(AE_VERBATIM, "TEST-ae-repeat")
        suggestion = payload["trial_suggestions"][0]
        before = self.count("events")
        again = record_hits(self.store, route_id=payload["route_id"], suggestions=[suggestion])
        self.assertEqual("already_recorded", again["status"])
        self.assertEqual([], again["hits"])
        self.assertEqual([hit_identity(suggestion)], again["duplicates"])
        self.assertEqual(before, self.count("events"))
        item = self.first_hit(route_id=payload["route_id"])
        # 同一次命中换一个绑定（提交后的任务）再登记，才新增一条；重复登记不新增。
        task_bound = record_hits(self.store, task_id=self.real_task_id, suggestions=[suggestion])
        self.assertEqual([hit_identity(suggestion)], task_bound["hits"])
        self.assertEqual(before + 1, self.count("events"))
        self.assertEqual(2, len(read_dispositions(self.store, candidate_id=c["task_id"])["items"]))
        self.assertEqual(1, len(read_dispositions(self.store, task_id=self.real_task_id)["items"]))
        first = record_disposition(self.store, self.disposition(
            item, route_id=payload["route_id"], reason="需要核对参考片参数"))
        replay = record_disposition(self.store, self.disposition(
            item, route_id=payload["route_id"], reason="需要核对参考片参数"))
        self.assertTrue(replay["idempotent"])
        self.assertEqual(first["disposition_id"], replay["disposition_id"])
        self.assertEqual(1, self.event_count("memory.advice_disposition_recorded"))
        with self.assertRaisesRegex(ValueError, "newer judgment"):
            record_disposition(self.store, self.disposition(
                item, route_id=payload["route_id"], judgment="not_applicable", reason="后改"))
        second = record_disposition(self.store, self.disposition(
            item, route_id=payload["route_id"], judgment="not_applicable",
            reason="核对后确认这次任务不需要装饰动效", revises=first["disposition_id"]))
        self.assertFalse(second["idempotent"])
        rows = read_dispositions(self.store, candidate_id=c["task_id"])["items"]
        self.assertEqual(2, len(rows))
        route_row = next(row for row in rows if row["route_id"] == payload["route_id"])
        task_row = next(row for row in rows if row["hit_binding"]["task_id"] == self.real_task_id)
        self.assertEqual("not_applicable", route_row["judgment"])
        self.assertEqual(2, len(route_row["history"]))
        # 同一 hit_id 换个绑定另登记：结论按绑定分域，不继承另一条。
        self.assertEqual(UNJUDGED, task_row["judgment_label"])
        self.assertEqual([], task_row["history"])
        view = route_row
        self.assertEqual(second["disposition_id"], view["history"][-1]["disposition_id"])
        self.assertEqual(first["disposition_id"], view["history"][-1]["revises"])
        self.assertEqual(2, self.event_count("memory.advice_disposition_recorded"))

    def test_legacy_snapshot_and_application_records_stay_readable(self):
        c = self.authored()
        legacy_task = self.store.submit("TEST legacy submitted task", 1, snapshot={
            "task_purpose": "user_task",
            "experience_policy": {"version": 1, "kind": "method", "problem_key": AE_KEY},
            "trial_suggestions": [{"candidate_id": c["task_id"], "candidate_sha256": c["evidence_sha256"],
                "delivery_review_id": "TEST-legacy-review", "problem_key": AE_KEY,
                "match_basis": "keywords", "match_reason": "旧快照里的命中原因",
                "matched_keywords": ["字幕", "装饰"], "missing_conditions": ["applicability_conditions"]}],
        })
        frozen = self.first_hit(task_id=legacy_task)
        self.assertEqual("frozen_snapshot", frozen["hit_source"])
        self.assertEqual("旧快照里的命中原因", frozen["hit"]["match_reason"])
        self.assertIsNone(frozen["judgment"])
        self.assertEqual("未核对", frozen["judgment_label"])
        self.assertEqual(0, self.event_count("memory.advice_hit_recorded"))
        legacy = self.legacy_application(c)
        items = read_dispositions(self.store, candidate_id=c["task_id"])["items"]
        rows = [item for item in items if item["judgment_source"] == "legacy_application"]
        self.assertEqual(1, len(rows))
        self.assertEqual("applicable", rows[0]["judgment"])
        self.assertEqual("适用", rows[0]["judgment_label"])
        self.assertEqual(legacy["application_id"], rows[0]["evidence"]["application"]["application_id"])
        self.assertEqual(self.real_task_id, rows[0]["task_id"])
        self.assertEqual(0, rows[0]["formal_reuse_score_readonly"])
        self.assertFalse(rows[0]["counts_as_formal_reuse"])
        self.assertFalse(rows[0]["normal_retrieval"])
        # 审查隔离：审计／验证壳任务的快照建议不得当日常命中回推，并留下跳过原因。
        audit_legacy = self.store.submit("TEST audit legacy task", 1, snapshot={
            "task_purpose": "technical_audit",
            "experience_policy": {"version": 1, "kind": "audit"},
            "trial_suggestions": [{"candidate_id": c["task_id"],
                "candidate_sha256": c["evidence_sha256"],
                "delivery_review_id": "TEST-legacy-review", "problem_key": AE_KEY,
                "match_basis": "keywords", "match_reason": "审计任务快照里的命中",
                "matched_keywords": ["字幕"], "missing_conditions": []}],
        })
        audit_view = read_dispositions(self.store, task_id=audit_legacy)
        self.assertEqual([], [item for item in audit_view["items"]
                              if item["hit_source"] == "frozen_snapshot"])
        self.assertTrue(any("review/audit" in str(problem.get("reason") or "")
                            for problem in audit_view["problems"]), audit_view["problems"])

    def test_audit_and_validation_tasks_cannot_author_a_disposition(self):
        c = self.authored()
        payload = self.intake(AE_VERBATIM, "TEST-ae-isolation")
        item = self.first_hit(route_id=payload["route_id"])
        audit = self.store.submit("TEST technical audit", 1, snapshot={
            "task_purpose": "technical_audit", "experience_policy": {"version": 1, "kind": "audit"}})
        with self.assertRaisesRegex(ValueError, "真实日常任务"):
            record_disposition(self.store, self.disposition(item, task_id=audit, reason="TEST audit source"))
        trial = native_trial(self.store, c, card={"problem_key": AE_KEY})
        # 审查隔离：审计与验证壳任务连命中都不进账，避免把审查链路当日常建议采用。
        hits_before = self.event_count("memory.advice_hit_recorded")
        for review_task in (audit, trial["task_id"]):
            with self.subTest(review_task=review_task):
                skipped = record_hits(self.store, task_id=review_task,
                                      suggestions=payload["trial_suggestions"])
                self.assertEqual("skipped_review_task", skipped["status"])
                self.assertEqual([], skipped["hits"])
        self.assertEqual(hits_before, self.event_count("memory.advice_hit_recorded"))
        with self.assertRaisesRegex(ValueError, "真实日常任务"):
            record_disposition(self.store, self.disposition(item, task_id=trial["task_id"], reason="TEST trial source"))
        with self.assertRaisesRegex(ValueError, "not an isolated trial"):
            record_disposition(self.store, self.disposition(item, verification_task_id=audit, reason="TEST wrong"))
        # 隔离验证自己会推进候选状态与修订时间；核对结论这一步不得再动状态或审核。
        reviews_before = self.count("memory_reviews")
        candidate_before = self.store.get_memory_candidate(c["task_id"])
        result = record_disposition(self.store, self.disposition(
            item, verification_task_id=trial["task_id"], reason="等这次隔离验证出结论",
            missing_conditions=["independent_reviews"]))
        self.assertEqual("待核对", result["judgment_label"])
        view = self.first_hit(candidate_id=c["task_id"])
        self.assertEqual("pending", view["judgment"])
        self.assertEqual(trial["task_id"], view["evidence"]["verification_tasks"][0]["task_id"])
        self.assertTrue(view["evidence"]["verification_tasks"][0]["referenced"])
        self.assertEqual(trial["task_id"], view["verification_task_id"])
        self.assertEqual(reviews_before, self.count("memory_reviews"))
        self.assertEqual(0, self.count("memory_reuse"))
        candidate_after = self.store.get_memory_candidate(c["task_id"])
        self.assertEqual(candidate_before["updated_at"], candidate_after["updated_at"])
        self.assertEqual(candidate_before["status"], candidate_after["status"])

    def suggestion_for_second_task(self, c, reason="同一候选在另一条真实任务里被同样关键词命中"):
        return {"candidate_id": c["task_id"], "candidate_sha256": c["evidence_sha256"],
                "delivery_review_id": "TEST-review", "problem_key": AE_KEY,
                "match_basis": "keywords", "match_reason": reason,
                "matched_keywords": ["字幕", "装饰"], "missing_conditions": ["applicability_conditions"]}

    def second_task(self):
        project = self.root / "real-task-b"
        project.mkdir()
        artifact = {"path": str(project / "product-b.txt"), "version": "v1"}
        (project / "product-b.txt").write_text("TEST delivered product b v1")
        artifact["sha256"] = hashlib.sha256((project / "product-b.txt").read_bytes()).hexdigest()
        task = self.store.submit("TEST second ordinary user task", 1, snapshot={
            "task_purpose": "user_task",
            "experience_policy": {"version": 1, "kind": "method", "problem_key": AE_KEY}})
        self.store.complete_manually(task, "TEST second ordinary task completed")
        return task, project, artifact

    def test_two_tasks_sharing_one_hit_keep_judgment_revision_and_evidence_separate(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        task_b, _, _ = self.second_task()
        first = record_hits(self.store, route_id="TEST-route-a", task_id=self.real_task_id,
                            suggestions=[suggestion])
        second = record_hits(self.store, route_id="TEST-route-b", task_id=task_b,
                             suggestions=[suggestion])
        self.assertEqual([hit_identity(suggestion)], first["hits"])
        self.assertEqual([hit_identity(suggestion)], second["hits"])
        rows = {row["hit_binding"]["route_id"]: row
                for row in read_dispositions(self.store, candidate_id=c["task_id"])["items"]}
        self.assertEqual({"TEST-route-a", "TEST-route-b"}, set(rows))
        # 同一候选、同样关键词：hit_id 相同，但两条任务各自成域。
        self.assertEqual(rows["TEST-route-a"]["hit"]["hit_id"], rows["TEST-route-b"]["hit"]["hit_id"])
        # 同一 hit_id 落在两条绑定上时，不带路由／任务的结论被拒绝，防止默认串到别条。
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            record_disposition(self.store, self.disposition(
                rows["TEST-route-a"], judgment="pending", reason="TEST 不带绑定消歧"))
        value = self.application(c)
        value["real_task"]["problem_key"] = AE_KEY
        application = record_application(self.store, value)
        delivery = record_delivery(self.store, self.delivery())
        applied = record_disposition(self.store, self.disposition(
            rows["TEST-route-a"], judgment="applicable", task_id=self.real_task_id,
            application_id=application["application_id"], delivery_event_id=delivery["event_id"],
            reason="TEST 这条任务真的照候选做了成品并已被用户验收"))
        rejected = record_disposition(self.store, self.disposition(
            rows["TEST-route-b"], judgment="not_applicable", task_id=task_b,
            reason="TEST 另一条任务只要干净字幕，不做装饰动效"))
        self.assertEqual("applicable", applied["judgment"])
        self.assertEqual("not_applicable", rejected["judgment"])
        by_route = {row["hit_binding"]["route_id"]: row
                    for row in read_dispositions(self.store, candidate_id=c["task_id"])["items"]}
        accepted = by_route["TEST-route-a"]
        declined = by_route["TEST-route-b"]
        self.assertEqual("适用", accepted["judgment_label"])
        self.assertEqual("不适用", declined["judgment_label"])
        self.assertEqual(1, len(accepted["history"]))
        self.assertEqual(1, len(declined["history"]))
        self.assertEqual(application["application_id"], accepted["evidence"]["application"]["application_id"])
        self.assertEqual(self.real_task_id, accepted["evidence"]["application"]["real_task"]["id"])
        self.assertEqual(delivery["event_id"], accepted["evidence"]["delivery"]["event_id"])
        self.assertEqual(self.real_task_id, accepted["task_id"])
        self.assertIsNone(declined["evidence"]["application"])
        self.assertIsNone(declined["evidence"]["delivery"])
        self.assertEqual(task_b, declined["task_id"])
        # 按任务回读也各看各的。
        self.assertEqual(["TEST-route-a"], [row["hit_binding"]["route_id"] for row in
                         read_dispositions(self.store, task_id=self.real_task_id)["items"]])
        self.assertEqual(["TEST-route-b"], [row["hit_binding"]["route_id"] for row in
                         read_dispositions(self.store, task_id=task_b)["items"]])
        # 改判只影响自己那条：B 改判后 A 的结论与证据不变。
        revised = record_disposition(self.store, self.disposition(
            rows["TEST-route-b"], judgment="not_applicable", task_id=task_b,
            reason="TEST 复核后仍不适用：本任务只做干净字幕", revises=rejected["disposition_id"]))
        self.assertFalse(revised["idempotent"])
        after = {row["hit_binding"]["route_id"]: row
                 for row in read_dispositions(self.store, candidate_id=c["task_id"])["items"]}
        self.assertEqual(2, len(after["TEST-route-b"]["history"]))
        self.assertEqual(1, len(after["TEST-route-a"]["history"]))
        self.assertEqual("applicable", after["TEST-route-a"]["judgment"])
        self.assertEqual(application["application_id"], after["TEST-route-a"]["evidence"]["application"]["application_id"])
        # 拿 B 的改判号去改 A：被拒绝，证明改判链也按命中分域。
        with self.assertRaisesRegex(ValueError, "newer judgment"):
            record_disposition(self.store, self.disposition(
                rows["TEST-route-a"], judgment="pending", task_id=self.real_task_id,
                reason="TEST 用另一条任务的改判号", revises=rejected["disposition_id"]))
        # 未发布候选：两条任务的处置都不计正式复用。
        self.assertEqual(0, self.count("memory_reuse"))
        self.assertEqual(0, self.event_count("memory.reuse_scored"))
        self.assertEqual(0, after["TEST-route-a"]["formal_reuse_score_readonly"])
        self.assertFalse(after["TEST-route-a"]["counts_as_formal_reuse"])

    def test_show_delivery_view_and_receipt_log_expose_disposition(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        record_hits(self.store, route_id="TEST-route-show", task_id=self.real_task_id,
                    suggestions=[suggestion])
        row = next(row for row in read_dispositions(self.store, task_id=self.real_task_id)["items"]
                   if row["hit_binding"]["route_id"] == "TEST-route-show")
        value = self.application(c)
        value["real_task"]["problem_key"] = AE_KEY
        application = record_application(self.store, value)
        record_disposition(self.store, self.disposition(
            row, judgment="applicable", task_id=self.real_task_id,
            application_id=application["application_id"],
            reason="TEST 普通任务回执里应能直接看到这条核对结论"))
        code, show = _run_cli(["--config", str(self.cfg.path), "show", self.real_task_id])
        self.assertEqual(0, code, show)
        shown = [item for item in show["advice_dispositions"]["items"]
                 if item["hit_binding"]["route_id"] == "TEST-route-show"]
        self.assertEqual(1, len(shown))
        self.assertEqual("适用", shown[0]["judgment_label"])
        self.assertEqual(application["application_id"], shown[0]["evidence"]["application"]["application_id"])
        code, view = _run_cli(["--config", str(self.cfg.path), "task-delivery-view",
                               "--task-id", self.real_task_id])
        self.assertEqual(0, code, view)
        self.assertEqual("适用", view["advice_dispositions"]["items"][0]["judgment_label"])
        code, receipts = _run_cli(["--config", str(self.cfg.path), "receipt-log", self.real_task_id])
        self.assertEqual(0, code, receipts)
        self.assertEqual("适用", receipts["advice_dispositions"]["items"][0]["judgment_label"])
        self.assertEqual(self.real_task_id, receipts["advice_dispositions"]["items"][0]["task_id"])

    def file_in(self, workspace, name, content):
        path = Path(workspace) / name
        path.write_text(content)
        return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    def single_artifact_of(self, workspace_name, file_name):
        path = self.root / workspace_name / file_name
        return {"path": str(path), "version": "v1",
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    def application_for(self, c, task_id, workspace, artifact, location):
        value = self.application(c)
        value["real_task"] = dict(value["real_task"], id=task_id, workspace=str(workspace),
                                  problem_key=AE_KEY)
        value["artifact"] = artifact
        value["application_location"] = location
        slug = re.sub(r"[^a-z0-9]+", "-", location.lower()).strip("-")
        value["execution_evidence"] = [self.file_in(workspace, "evidence-" + slug + ".txt",
                                                    "TEST execution evidence " + location)]
        return record_application(self.store, value)

    def ledger_head(self):
        self.assertTrue(self.store.verify_event_chain()["ok"])
        with self.store.read_only() as conn:
            return conn.execute("SELECT count(*) FROM events").fetchone()[0]

    def ledger_state(self):
        """拒绝前后要比较的真实状态：事件数＋实际链头哈希，而不是自己和自己比。"""
        check = self.store.verify_event_chain()
        self.assertTrue(check["ok"], check)
        with self.store.read_only() as conn:
            count = conn.execute("SELECT count(*) FROM events").fetchone()[0]
            advice = conn.execute("SELECT count(*) FROM events WHERE event_type=?",
                                  ("memory.advice_disposition_recorded",)).fetchone()[0]
        return {"events": count, "dispositions": advice, "head": check["head"]}

    def latest_judgment(self, route_id):
        return self.first_hit(route_id=route_id)["history"][-1]["disposition_id"]

    def test_evidence_task_must_match_the_hit_binding(self):
        c = self.authored()
        task_b, project_b, artifact_b = self.second_task()
        suggestion = self.suggestion_for_second_task(c)
        record_hits(self.store, route_id="TEST-route-a2", task_id=self.real_task_id,
                    suggestions=[suggestion])
        application_b = self.application_for(c, task_b, project_b, artifact_b, "TEST B step")
        delivery_b = record_delivery(self.store, self.delivery(
            real_task_id=task_b, artifact=artifact_b,
            delivery_record=self.file_in(project_b, "delivery-b.md", "TEST user acceptance for task b")))
        row = self.first_hit(route_id="TEST-route-a2")
        before = self.ledger_head()
        # 只给 A 的路由、省略 task_id，塞 B 的应用记录／已验收交付：必须原子拒绝。
        for evidence in ({"application_id": application_b["application_id"]},
                         {"delivery_event_id": delivery_b["event_id"]}):
            with self.subTest(evidence=sorted(evidence)):
                with self.assertRaisesRegex(ValueError, "处置证据与命中实际绑定的任务不一致"):
                    record_disposition(self.store, self.disposition(
                        row, judgment="applicable", route_id="TEST-route-a2", **evidence))
                self.assertEqual(before, self.ledger_head())
                self.assertIsNone(self.first_hit(route_id="TEST-route-a2")["judgment"])
        # 选择器冲突（A 的路由 + B 的任务）同样原子拒绝。
        with self.assertRaisesRegex(ValueError, "unknown hit for this route or task"):
            record_disposition(self.store, self.disposition(
                row, judgment="pending", task_id=task_b, route_id="TEST-route-a2"))
        self.assertEqual(before, self.ledger_head())
        # 纯路由命中（直答路由没有任务行）挂同一任务的证据是合法读写。
        record_hits(self.store, route_id="TEST-route-direct", suggestions=[suggestion])
        direct = self.first_hit(route_id="TEST-route-direct")
        self.assertIsNone(direct["hit_binding"]["task_id"])
        # 同一 hit_id 现在跨两条绑定，不带选择器直接被歧义拒绝。
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            record_disposition(self.store, self.disposition(
                direct, judgment="pending", reason="TEST 不带选择器"))
        applied = record_disposition(self.store, self.disposition(
            direct, judgment="applicable", route_id="TEST-route-direct",
            application_id=application_b["application_id"],
            delivery_event_id=delivery_b["event_id"]))
        self.assertEqual("适用", applied["judgment_label"])
        viewed = self.first_hit(route_id="TEST-route-direct")
        self.assertEqual(task_b, viewed["task_id"])
        self.assertEqual(application_b["application_id"], viewed["evidence"]["application"]["application_id"])
        self.assertEqual(delivery_b["event_id"], viewed["evidence"]["delivery"]["event_id"])
        self.assertEqual(0, self.count("memory_reuse"))
        self.assertEqual(0, self.event_count("memory.reuse_scored"))

    def test_route_only_hits_use_the_same_isolation_and_route_task_binding(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        audit = self.store.submit("TEST audit route task", 1, route_decision_id="TEST-route-audit",
                                  snapshot={"task_purpose": "technical_audit",
                                            "experience_policy": {"version": 1, "kind": "audit"}})
        skipped = record_hits(self.store, route_id="TEST-route-audit", suggestions=[suggestion])
        self.assertEqual("skipped_review_task", skipped["status"], skipped)
        self.assertEqual(0, self.event_count("memory.advice_hit_recorded"))
        # 一条路由派生出多个任务：纯路由命中可以存在，写结论需另用任务型命中。
        for suffix in ("one", "two"):
            task = self.store.submit("TEST multi route " + suffix, 1,
                                     route_decision_id="TEST-route-multi",
                                     snapshot={"task_purpose": "user_task",
                                               "experience_policy": {"version": 1, "kind": "method",
                                                                     "problem_key": AE_KEY}})
            self.store.complete_manually(task, "TEST multi route task completed " + suffix)
        record_hits(self.store, route_id="TEST-route-multi", suggestions=[suggestion])
        row = self.first_hit(route_id="TEST-route-multi")
        self.assertIsNone(row["hit_binding"]["task_id"])
        with self.assertRaisesRegex(ValueError, "hit route maps to several tasks"):
            record_disposition(self.store, self.disposition(
                row, judgment="pending", route_id="TEST-route-multi"))
        self.assertEqual(0, self.event_count("memory.advice_disposition_recorded"))
        # 纯路由命中的合法回读：该路由只派生一个普通任务时，按任务也能看到这条命中。
        single = self.store.submit("TEST single route task", 1, route_decision_id="TEST-route-single",
                                   snapshot={"task_purpose": "user_task",
                                             "experience_policy": {"version": 1, "kind": "method",
                                                                   "problem_key": AE_KEY}})
        record_hits(self.store, route_id="TEST-route-single", suggestions=[suggestion])
        by_task = [item for item in read_dispositions(self.store, task_id=single)["items"]
                   if item["hit_binding"]["route_id"] == "TEST-route-single"]
        self.assertEqual([single], [item["task_id"] for item in by_task])
        self.assertEqual([None], [item["hit_binding"]["task_id"] for item in by_task])
        self.assertEqual("未核对", by_task[0]["judgment_label"])

    def test_bound_evidence_must_be_the_same_artifact_and_a_unique_application(self):
        c = self.authored()
        record_hits(self.store, route_id="TEST-route-art", task_id=self.real_task_id,
                    suggestions=[self.suggestion_for_second_task(c)])
        row = self.first_hit(route_id="TEST-route-art")
        first_v1 = self.application_for(c, self.real_task_id, self.project, self.artifact, "TEST v1 step")
        second_v1 = self.application_for(c, self.real_task_id, self.project, self.artifact, "TEST v1 rerun")
        artifact_v2 = self.file("product-v2.txt", "TEST delivered product v2")
        artifact_v2["version"] = "v2"
        v2 = self.application_for(c, self.real_task_id, self.project, artifact_v2, "TEST v2 step")
        delivery_v1 = record_delivery(self.store, self.delivery())
        before = self.ledger_head()
        # 只给已验收交付、但该交付接受了同一成品版本的两条应用：无法唯一确定，拒绝。
        with self.assertRaisesRegex(ValueError, "实际应用记录（唯一）"):
            record_disposition(self.store, self.disposition(
                row, judgment="applicable", delivery_event_id=delivery_v1["event_id"]))
        self.assertEqual(before, self.ledger_head())
        # 交付的成品版本与所选应用不一致：拒绝。
        with self.assertRaisesRegex(ValueError,
                                    "delivery product version differs|did not accept the bound application"):
            record_disposition(self.store, self.disposition(
                row, judgment="applicable", application_id=v2["application_id"],
                delivery_event_id=delivery_v1["event_id"]))
        self.assertEqual(before, self.ledger_head())
        # 一致的应用＋交付：接受，并保留所选应用。
        ok = record_disposition(self.store, self.disposition(
            row, judgment="applicable", application_id=first_v1["application_id"],
            delivery_event_id=delivery_v1["event_id"]))
        self.assertEqual("适用", ok["judgment_label"])
        viewed = self.first_hit(route_id="TEST-route-art")
        self.assertEqual(first_v1["application_id"], viewed["evidence"]["application"]["application_id"])
        self.assertNotEqual(second_v1["application_id"], viewed["evidence"]["application"]["application_id"])
        self.assertEqual(0, self.count("memory_reuse"))

    def test_delivery_evidence_is_fully_verified_on_both_selection_paths(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        record_hits(self.store, route_id="TEST-route-derive", task_id=self.real_task_id,
                    suggestions=[suggestion])
        row = self.first_hit(route_id="TEST-route-derive")
        application = self.application_for(c, self.real_task_id, self.project, self.artifact,
                                           "TEST derive step")
        delivery = record_delivery(self.store, self.delivery())
        # 证据完好：显式与反查两条路径都接受，反查会回填 application_id。
        explicit = record_disposition(self.store, self.disposition(
            row, route_id="TEST-route-derive", judgment="applicable",
            application_id=application["application_id"], reason="TEST 显式应用记录"))
        derived = record_disposition(self.store, self.disposition(
            row, route_id="TEST-route-derive", judgment="applicable",
            delivery_event_id=delivery["event_id"],
            reason="TEST 只给已验收交付，反查应用记录", revises=explicit["disposition_id"]))
        self.assertEqual(application["application_id"], derived["application_id"])
        self.assertEqual(2, len(self.first_hit(route_id="TEST-route-derive")["history"]))
        artifact_path = Path(self.artifact["path"])
        evidence_path = Path(application["execution_evidence"][0]["path"])
        originals = {artifact_path: artifact_path.read_bytes(), evidence_path: evidence_path.read_bytes()}
        # 成品文件与独立执行证据文件各坏一次；两条路径都用 applicable 走完整核验。
        for broken in ("artifact-changed", "artifact-missing", "evidence-changed", "evidence-missing"):
            with self.subTest(broken=broken):
                for path in originals:
                    path.write_bytes(originals[path])
                target = artifact_path if broken.startswith("artifact") else evidence_path
                if broken.endswith("missing"):
                    target.unlink()
                else:
                    target.write_bytes(target.read_bytes() + b" TEST tampered")
                before = self.ledger_state()
                for evidence in ({"application_id": application["application_id"]},
                                 {"delivery_event_id": delivery["event_id"]}):
                    with self.subTest(selection=sorted(evidence)):
                        with self.assertRaisesRegex(ValueError, "changed|regular file"):
                            record_disposition(self.store, self.disposition(
                                row, route_id="TEST-route-derive", judgment="applicable",
                                revises=self.latest_judgment("TEST-route-derive"),
                                reason="TEST 证据破损后仍要写适用结论", **evidence))
                        after = self.ledger_state()
                        self.assertEqual(before, after)
                        self.assertEqual("applicable",
                                         self.first_hit(route_id="TEST-route-derive")["judgment"])
                        self.assertEqual(2, len(self.first_hit(route_id="TEST-route-derive")["history"]))
                for path, content in originals.items():
                    path.write_bytes(content)
                self.assertEqual(self.artifact["sha256"],
                                 hashlib.sha256(artifact_path.read_bytes()).hexdigest())
                self.assertEqual(application["execution_evidence"][0]["sha256"],
                                 hashlib.sha256(evidence_path.read_bytes()).hexdigest())
        # 显式绑定的应用不在该交付接受的清单里：拒绝且不写事件。
        newer = self.file("product-v2.txt", "TEST delivered product v2")
        newer["version"] = "v2"
        application_v2 = self.application_for(c, self.real_task_id, self.project, newer, "TEST v2 step")
        before = self.ledger_state()
        with self.assertRaisesRegex(ValueError, "did not accept the bound application"):
            record_disposition(self.store, self.disposition(
                row, route_id="TEST-route-derive", judgment="applicable",
                application_id=application_v2["application_id"], delivery_event_id=delivery["event_id"],
                revises=self.latest_judgment("TEST-route-derive"), reason="TEST 成品版本不一致"))
        self.assertEqual(before, self.ledger_state())
        # 交付记录把本候选的应用与另一成品版本配在一起（陈旧或伪造）：
        # 成品一致性核验在显式与反查两条路径都拦住。
        forged = {"decision": "accept", "real_task_id": self.real_task_id,
                  "message_id": "TEST-forged-delivery", "source_ref": "TEST forged pairing",
                  "artifact": newer, "application_ids": [application["application_id"]],
                  "input_sha256": "0" * 64, "origin": "user", "user_message": "交付"}
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            forged_id = self.store._append_event_tx(conn, None, "task.delivery_recorded", forged)
        for extra in ({"delivery_event_id": forged_id},
                      {"application_id": application["application_id"], "delivery_event_id": forged_id}):
            with self.subTest(forged=sorted(extra)):
                before = self.ledger_state()
                with self.assertRaisesRegex(ValueError, "delivery product version differs"):
                    record_disposition(self.store, self.disposition(
                        row, route_id="TEST-route-derive", judgment="applicable",
                        revises=self.latest_judgment("TEST-route-derive"),
                        reason="TEST 成品版本与交付不一致", **extra))
                self.assertEqual(before, self.ledger_state())
                self.assertEqual("applicable", self.first_hit(route_id="TEST-route-derive")["judgment"])
        # 交付引用了无法解析的应用编号：拒绝，不静默放过。
        dangling = dict(forged, message_id="TEST-dangling-delivery",
                        artifact=self.artifact,
                        application_ids=[application["application_id"], "0" * 32])
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            dangling_id = self.store._append_event_tx(conn, None, "task.delivery_recorded", dangling)
        before = self.ledger_state()
        with self.assertRaisesRegex(ValueError, "cannot be resolved|cannot resolve"):
            record_disposition(self.store, self.disposition(
                row, route_id="TEST-route-derive", judgment="applicable",
                revises=self.latest_judgment("TEST-route-derive"),
                reason="TEST 交付引用无法解析", delivery_event_id=dangling_id))
        self.assertEqual(before, self.ledger_state())
        # 交付重复列出同一应用编号：拒绝，不静默去重后继续核验。
        duplicated = dict(forged, message_id="TEST-duplicate-delivery", artifact=self.artifact,
                          application_ids=[application["application_id"], application["application_id"]])
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            duplicate_id = self.store._append_event_tx(conn, None, "task.delivery_recorded", duplicated)
        before = self.ledger_state()
        with self.assertRaisesRegex(ValueError, "duplicate application ids"):
            record_disposition(self.store, self.disposition(
                row, route_id="TEST-route-derive", judgment="applicable",
                revises=self.latest_judgment("TEST-route-derive"),
                reason="TEST 交付重复引用", delivery_event_id=duplicate_id))
        self.assertEqual(before, self.ledger_state())
        # 只给交付、该任务上没有本候选的应用：唯一性拒绝（0 条）。
        project_c = self.root / "real-task-c"
        project_c.mkdir()
        artifact_c = self.file_in(project_c, "product-c.txt", "TEST delivered product c v1")
        artifact_c["version"] = "v1"
        task_c = self.store.submit("TEST third ordinary user task", 1,
                                   route_decision_id="TEST-route-c",
                                   snapshot={"task_purpose": "user_task",
                                             "experience_policy": {"version": 1, "kind": "method",
                                                                   "problem_key": AE_KEY}})
        self.store.complete_manually(task_c, "TEST third ordinary task completed")
        record_hits(self.store, route_id="TEST-route-c", suggestions=[suggestion])
        delivery_c = record_delivery(self.store, self.delivery(
            message_id="TEST-message-c", real_task_id=task_c, artifact=artifact_c,
            real_task={"id": task_c, "workspace": str(project_c), "problem_key": AE_KEY,
                       "task_type": "TEST ordinary", "description": "TEST third ordinary task",
                       "authorization_ref": "TEST user request c"},
            delivery_record=self.file_in(project_c, "delivery-c.md", "TEST user acceptance c")))
        row_c = self.first_hit(route_id="TEST-route-c")
        before = self.ledger_state()
        with self.assertRaisesRegex(ValueError, "实际应用记录（唯一）"):
            record_disposition(self.store, self.disposition(
                row_c, route_id="TEST-route-c", judgment="applicable",
                delivery_event_id=delivery_c["event_id"]))
        self.assertEqual(before, self.ledger_state())
        self.assertIsNone(self.first_hit(route_id="TEST-route-c")["judgment"])
        # 证据完好时仍可正常写结论：拒绝没有留下半截状态。
        ok = record_disposition(self.store, self.disposition(
            row, route_id="TEST-route-derive", judgment="pending",
            revises=self.latest_judgment("TEST-route-derive"), reason="TEST 证据修复后再写结论"))
        self.assertEqual("待核对", ok["judgment_label"])
        self.assertEqual(0, self.count("memory_reuse"))
        self.assertEqual(0, self.event_count("memory.reuse_scored"))

    def test_same_delivery_covers_every_accepted_application_of_the_task(self):
        first = self.authored()
        second = self.authored("AE字幕装饰动效按参考片节奏落位（第二张卡）")
        task_b, project_b, artifact_b = self.second_task()
        record_hits(self.store, route_id="TEST-route-multi-card", task_id=self.real_task_id,
                    suggestions=[self.suggestion_for_second_task(first)])
        row = self.first_hit(route_id="TEST-route-multi-card")
        app_first = self.application_for(first, self.real_task_id, self.project, self.artifact, "TEST first card")
        app_second = self.application_for(second, self.real_task_id, self.project, self.artifact, "TEST second card")
        delivery = record_delivery(self.store, self.delivery())
        self.assertEqual({app_first["application_id"], app_second["application_id"]},
                         set(delivery["application_ids"]))
        # 合法的“一次交付接受两张候选”：本候选仍能唯一反查并写入。
        ok = record_disposition(self.store, self.disposition(
            row, route_id="TEST-route-multi-card", judgment="applicable",
            delivery_event_id=delivery["event_id"], reason="TEST 交付同时接受两张卡的应用"))
        self.assertEqual(app_first["application_id"], ok["application_id"])
        # 另一张候选的执行证据坏了：同一次交付的联合核验必须拦住本候选的结论。
        evidence_path = Path(app_second["execution_evidence"][0]["path"])
        original = evidence_path.read_bytes()
        evidence_path.write_bytes(original + b" TEST other card tampered")
        before = self.ledger_state()
        for extra in ({"delivery_event_id": delivery["event_id"]},
                      {"application_id": app_first["application_id"], "delivery_event_id": delivery["event_id"]}):
            with self.subTest(selection=sorted(extra)):
                with self.assertRaisesRegex(ValueError, "changed|regular file"):
                    record_disposition(self.store, self.disposition(
                        row, route_id="TEST-route-multi-card", judgment="applicable",
                        revises=self.latest_judgment("TEST-route-multi-card"),
                        reason="TEST 同交付的另一候选证据已失效", **extra))
                self.assertEqual(before, self.ledger_state())
        # 修复后照常可写，证明拒绝没有污染账本。
        evidence_path.write_bytes(original)
        self.assertEqual(app_second["execution_evidence"][0]["sha256"],
                         hashlib.sha256(evidence_path.read_bytes()).hexdigest())
        revised = record_disposition(self.store, self.disposition(
            row, route_id="TEST-route-multi-card", judgment="applicable",
            revises=self.latest_judgment("TEST-route-multi-card"),
            delivery_event_id=delivery["event_id"], reason="TEST 证据已修复"))
        self.assertEqual("适用", revised["judgment_label"])
        self.assertEqual(0, self.count("memory_reuse"))
        self.assertEqual(0, self.event_count("memory.reuse_scored"))

    def zero_application_task(self, name, route_id, message_id):
        """一个合法普通任务 + 验收交付，但交付里没有任何应用记录（application_ids=[]）。"""
        workspace = self.root / ("zero-app-" + name)
        workspace.mkdir()
        artifact = self.file_in(workspace, "product-%s.txt" % name, "TEST delivered product " + name)
        artifact["version"] = "v1"
        task = self.store.submit("TEST zero-app task " + name, 1, route_decision_id=route_id,
                                 snapshot={"task_purpose": "user_task",
                                           "experience_policy": {"version": 1, "kind": "method",
                                                                 "problem_key": AE_KEY}})
        self.store.complete_manually(task, "TEST zero-app task completed " + name)
        delivery = record_delivery(self.store, self.delivery(
            message_id=message_id, real_task_id=task, artifact=artifact,
            real_task={"id": task, "workspace": str(workspace), "problem_key": AE_KEY,
                       "task_type": "TEST ordinary", "description": "TEST zero-app task " + name,
                       "authorization_ref": "TEST user request " + name},
            delivery_record=self.file_in(workspace, "delivery-%s.md" % name, "TEST user acceptance " + name)))
        self.assertEqual([], delivery["application_ids"])
        return task, delivery

    def test_zero_application_delivery_cannot_cross_tasks_for_any_judgment(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        # 命中一：显式绑定任务 A；命中二：纯路由命中，路由唯一派生任务 C。
        record_hits(self.store, route_id="TEST-route-zero-a", task_id=self.real_task_id,
                    suggestions=[suggestion])
        task_c, delivery_c_task = self.zero_application_task("c", "TEST-route-zero-c", "TEST-zero-c")
        record_hits(self.store, route_id="TEST-route-zero-c", suggestions=[suggestion])
        task_b, delivery_b = self.zero_application_task("b", "TEST-route-zero-b", "TEST-zero-b")
        self.assertNotEqual(self.real_task_id, task_b)
        bound = self.first_hit(route_id="TEST-route-zero-a")
        routed = self.first_hit(route_id="TEST-route-zero-c")
        self.assertEqual(task_c, routed["task_id"])
        self.assertIsNone(routed["hit_binding"]["task_id"])
        # 0 应用的交付不能跨任务引用：待核对／不适用 × 显式任务／纯路由定位，全部原子拒绝。
        for judgment in ("pending", "not_applicable"):
            for label, row, selectors in (
                    ("explicit-task", bound, {"task_id": self.real_task_id,
                                              "route_id": "TEST-route-zero-a"}),
                    ("route-only", routed, {"route_id": "TEST-route-zero-c"})):
                with self.subTest(judgment=judgment, locate=label):
                    before = self.ledger_state()
                    with self.assertRaisesRegex(ValueError, "处置证据与命中实际绑定的任务不一致"):
                        record_disposition(self.store, self.disposition(
                            row, judgment=judgment, delivery_event_id=delivery_b["event_id"],
                            reason="TEST 零应用交付跨任务", **selectors))
                    self.assertEqual(before, self.ledger_state())
                    self.assertIsNone(self.first_hit(route_id=row["hit_binding"]["route_id"])["judgment"])
        # 适用同样拒（零应用无法唯一反查），状态不变。
        before = self.ledger_state()
        with self.assertRaisesRegex(ValueError, "实际应用记录（唯一）"):
            record_disposition(self.store, self.disposition(
                bound, route_id="TEST-route-zero-a", judgment="applicable",
                delivery_event_id=delivery_b["event_id"]))
        self.assertEqual(before, self.ledger_state())
        # 同一命中要引用的交付必须属于它自己的任务：B 的交付只在 B 的命中上可引用。
        record_hits(self.store, route_id="TEST-route-zero-b", task_id=task_b, suggestions=[suggestion])
        own = self.first_hit(route_id="TEST-route-zero-b")
        overridden = dict(self.disposition(own, route_id="TEST-route-zero-b", judgment="pending",
                                           delivery_event_id=delivery_b["event_id"],
                                           reason="TEST 自己的任务上引用自己的交付"),
                          route_id="TEST-route-zero-b")
        # 该候选在 B 上没有应用记录，pending 不要求应用；合法通过，且结论任务就是 B。
        recorded = record_disposition(self.store, overridden)
        self.assertEqual(task_b, recorded["task_id"])
        viewed = self.first_hit(route_id="TEST-route-zero-b")
        self.assertEqual("待核对", viewed["judgment_label"])
        self.assertEqual(delivery_b["event_id"], viewed["evidence"]["delivery"]["event_id"])
        # 纯路由命中（按路由唯一派生任务）绑定自己任务的 0 应用交付：合法，保留 task_id
        # 并照常过普通任务判定。
        task_d, delivery_d = self.zero_application_task("d", "TEST-route-zero-d", "TEST-zero-d")
        record_hits(self.store, route_id="TEST-route-zero-d", suggestions=[suggestion])
        routed_d = self.first_hit(route_id="TEST-route-zero-d")
        self.assertEqual(task_d, routed_d["task_id"])
        self.assertIsNone(routed_d["hit_binding"]["task_id"])
        allowed = record_disposition(self.store, self.disposition(
            routed_d, route_id="TEST-route-zero-d", judgment="pending",
            delivery_event_id=delivery_d["event_id"], reason="TEST 纯路由命中引用本任务交付"))
        self.assertEqual(task_d, allowed["task_id"])
        self.assertFalse(allowed["normal_retrieval"])
        self.assertFalse(allowed["counts_as_formal_reuse"])
        viewed_d = self.first_hit(route_id="TEST-route-zero-d")
        self.assertEqual(delivery_d["event_id"], viewed_d["evidence"]["delivery"]["event_id"])
        self.assertEqual("待核对", viewed_d["judgment_label"])
        # 交付指向审计／验证壳任务：普通任务判定必须拦住，即使命中没有别的任务声明。
        audit = self.store.submit("TEST audit delivery owner", 1, snapshot={
            "task_purpose": "technical_audit",
            "experience_policy": {"version": 1, "kind": "audit"}})
        audit_delivery = {"decision": "accept", "real_task_id": audit,
                          "message_id": "TEST-audit-delivery", "source_ref": "TEST audit acceptance",
                          "artifact": self.artifact, "application_ids": [],
                          "input_sha256": "0" * 64, "origin": "user", "user_message": "交付"}
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            audit_delivery_id = self.store._append_event_tx(conn, None, "task.delivery_recorded", audit_delivery)
        # 用一个没有派生任务的直答路由作命中，让 claims 只剩交付自身指认的任务，
        # 这样隔离判定是唯一原因，不会被任务不一致先挡掉。
        record_hits(self.store, route_id="TEST-route-bare", suggestions=[suggestion])
        bare = self.first_hit(route_id="TEST-route-bare")
        self.assertIsNone(bare["hit_binding"]["task_id"])
        before = self.ledger_state()
        with self.assertRaisesRegex(ValueError, "真实日常任务"):
            record_disposition(self.store, self.disposition(
                bare, route_id="TEST-route-bare", judgment="pending",
                delivery_event_id=audit_delivery_id, reason="TEST 审计任务的交付不得被引用"))
        self.assertEqual(before, self.ledger_state())
        self.assertIsNone(self.first_hit(route_id="TEST-route-bare")["judgment"])
        # 交付自身没有 real_task_id：不可引用，拒绝且不写事件。
        orphan = {"decision": "accept", "real_task_id": "", "message_id": "TEST-orphan-delivery",
                  "source_ref": "TEST orphan", "artifact": self.artifact,
                  "application_ids": [], "input_sha256": "0" * 64,
                  "origin": "user", "user_message": "交付"}
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            orphan_id = self.store._append_event_tx(conn, None, "task.delivery_recorded", orphan)
        before = self.ledger_state()
        with self.assertRaisesRegex(ValueError, "needs its own real_task_id"):
            record_disposition(self.store, self.disposition(
                bound, route_id="TEST-route-zero-a", judgment="pending",
                delivery_event_id=orphan_id, reason="TEST 交付缺任务身份"))
        self.assertEqual(before, self.ledger_state())
        self.assertIsNone(self.first_hit(route_id="TEST-route-zero-a")["judgment"])
        self.assertEqual(0, self.count("memory_reuse"))
        self.assertEqual(0, self.event_count("memory.reuse_scored"))

    def test_revision_keeps_the_task_first_established_for_a_hit(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        # 直答路由没有任务行：首次只能从已验收交付取得任务身份。
        record_hits(self.store, route_id="TEST-bare-a", suggestions=[suggestion])
        task_a, delivery_a = self.zero_application_task("attr-a", "TEST-attr-a", "TEST-attr-a")
        task_b, delivery_b = self.zero_application_task("attr-b", "TEST-attr-b", "TEST-attr-b")
        row = self.first_hit(route_id="TEST-bare-a")
        self.assertIsNone(row["hit_binding"]["task_id"])
        first = record_disposition(self.store, self.disposition(
            row, route_id="TEST-bare-a", judgment="pending",
            delivery_event_id=delivery_a["event_id"], reason="TEST 首次从交付取得任务"))
        self.assertEqual(task_a, first["task_id"])
        # 改判换成 B 的交付：任务归属不能跟着搬，原子拒绝且状态一字不动。
        before = self.ledger_state()
        with self.assertRaisesRegex(ValueError, "处置证据与命中实际绑定的任务不一致"):
            record_disposition(self.store, self.disposition(
                row, route_id="TEST-bare-a", judgment="not_applicable",
                delivery_event_id=delivery_b["event_id"], revises=first["disposition_id"],
                reason="TEST 想把结论搬到任务 B"))
        self.assertEqual(before, self.ledger_state())
        held = self.first_hit(route_id="TEST-bare-a")
        self.assertEqual("pending", held["judgment"])
        self.assertEqual(task_a, held["task_id"])
        self.assertEqual(1, len(held["history"]))
        # 同任务改判：合法，仍归 A。
        same = record_disposition(self.store, self.disposition(
            row, route_id="TEST-bare-a", judgment="not_applicable",
            delivery_event_id=delivery_a["event_id"], revises=first["disposition_id"],
            reason="TEST 同任务复核后改判"))
        self.assertEqual(task_a, same["task_id"])
        # 无新证据的更新：也必须保持已确定的归属，不能退回空域再被 B 抢走。
        state = self.ledger_state()
        quiet = record_disposition(self.store, self.disposition(
            row, route_id="TEST-bare-a", judgment="pending", revises=same["disposition_id"],
            reason="TEST 没有新证据的补充说明"))
        self.assertEqual(task_a, quiet["task_id"])
        self.assertEqual(state["events"] + 1, self.ledger_state()["events"])
        project_b = self.root / "zero-app-attr-b"
        artifact_b = self.file_in(project_b, "product-attr-b.txt", "TEST delivered product attr-b")
        artifact_b["version"] = "v1"
        app_b = self.application_for(c, task_b, project_b, artifact_b, "TEST attr b step")
        before = self.ledger_state()
        with self.assertRaisesRegex(ValueError, "处置证据与命中实际绑定的任务不一致"):
            record_disposition(self.store, self.disposition(
                row, route_id="TEST-bare-a", judgment="applicable",
                application_id=app_b["application_id"], revises=quiet["disposition_id"],
                reason="TEST 改判带别的任务的应用"))
        self.assertEqual(before, self.ledger_state())
        # 重试同一条回执：幂等，不追加事件。
        replay_state = self.ledger_state()
        retry = self.disposition(
            row, route_id="TEST-bare-a", judgment="pending", revises=quiet["revises"],
            reason="TEST 没有新证据的补充说明", delivery_event_id=quiet["delivery_event_id"])
        with self.assertRaisesRegex(ValueError, "revises"):
            record_disposition(self.store, dict(retry, revises=quiet["disposition_id"]))
        replayed = record_disposition(self.store, retry)
        self.assertTrue(replayed["idempotent"])
        self.assertEqual(replay_state, self.ledger_state())
        # 历史与按任务回读：只有 A 看得见这条命中，B 看不见。
        view = self.first_hit(route_id="TEST-bare-a")
        self.assertEqual([task_a] * len(view["history"]),
                         [item["task_id"] for item in view["history"]])
        self.assertEqual("pending", view["judgment"])
        self.assertIn("TEST-bare-a", [item["hit_binding"]["route_id"]
                                      for item in read_dispositions(self.store, task_id=task_a)["items"]])
        self.assertNotIn("TEST-bare-a", [item["hit_binding"]["route_id"]
                                         for item in read_dispositions(self.store, task_id=task_b)["items"]])
        # 不同命中互不干扰：另一条直答命中可以自行确立 B 的归属。
        record_hits(self.store, route_id="TEST-bare-b", suggestions=[suggestion])
        other = self.first_hit(route_id="TEST-bare-b")
        second = record_disposition(self.store, self.disposition(
            other, route_id="TEST-bare-b", judgment="pending",
            delivery_event_id=delivery_b["event_id"], reason="TEST 另一条命中确立 B"))
        self.assertEqual(task_b, second["task_id"])
        self.assertEqual(task_a, self.first_hit(route_id="TEST-bare-a")["task_id"])
        self.assertEqual(0, self.count("memory_reuse"))
        self.assertEqual(0, self.event_count("memory.reuse_scored"))

    def legacy_disposition(self, route_id, task_id, judgment, reason, hit_id, candidate_id,
                           sha256, with_route=True, with_task=True, scoped=False, **extra):
        """按 r4 之前的形状直接落一条历史结论，用于验证旧数据兼容。"""
        from xiaoba_agentos.experience_workflow import digest
        row = {"version": 1, "hit_id": hit_id, "candidate_id": candidate_id,
               "candidate_sha256": sha256, "judgment": judgment,
               "checked_by": "TEST-legacy-executor", "reason": reason,
               "missing_conditions": [], "verification_task_id": None,
               "application_id": None, "delivery_event_id": None,
               "route_id": route_id if with_route else None,
               "task_id": task_id if with_task else None, "revises": None,
               "counts_as_formal_reuse": False, "normal_retrieval": False}
        row.update(extra)
        if scoped:
            # r4/r5 期间写入的绑定列是 (route, None)，而路由后来能派生任务。
            row["hit_route_id"] = route_id
            row["hit_task_id"] = None
        row["disposition_id"] = digest({k: v for k, v in row.items()
                                        if k not in {"disposition_id"}})
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            event_id = self.store._append_event_tx(conn, candidate_id,
                                                   "memory.advice_disposition_recorded", row)
        return dict(row, event_id=event_id)

    def test_route_derived_task_blocks_contradictory_legacy_fallback(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        route = "TEST-c1"
        a, delivery = self.zero_application_task("c1-a", route, "TEST-c1-a")
        b, _ = self.zero_application_task("c1-b", "TEST-other", "TEST-c1-b")
        record_hits(self.store, route_id=route, suggestions=[suggestion])
        receipts = [self.legacy_disposition(
            route, b, "pending", "TEST conflict " + str(i), hit_identity(suggestion),
            c["task_id"], c["evidence_sha256"], **opts)
            for i, opts in enumerate(({}, {"with_route": False}, {"scoped": True}))]
        view = read_dispositions(self.store, route_id=route)
        diagnosed = [p["event_id"] for p in view["problems"] if p.get("attribution") == "unproven"]
        self.assertCountEqual([r["event_id"] for r in receipts], diagnosed)
        row = self.first_hit(route_id=route)
        self.assertEqual((a, []), (row["task_id"], row["history"]))
        before = self.ledger_state()
        with self.assertRaises(ValueError):
            record_disposition(self.store, self.disposition(row, route_id=route,
                               revises=receipts[0]["disposition_id"]))
        self.assertEqual(before, self.ledger_state())
        value = self.disposition(row, route_id=route, delivery_event_id=delivery["event_id"])
        self.assertEqual(a, record_disposition(self.store, value)["task_id"])
        self.assertTrue(record_disposition(self.store, value)["idempotent"])

    def test_later_backdated_hit_preserves_revision_and_retry(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        route = "TEST-c2"
        a, _ = self.zero_application_task("c2-a", route, "TEST-c2-a")
        record_hits(self.store, route_id=route, suggestions=[suggestion])
        old = self.legacy_disposition(None, a, "pending", "TEST old", hit_identity(suggestion),
                                      c["task_id"], c["evidence_sha256"])
        self.legacy_hit_event(c, "TEST-c2-other", None, hit_identity(suggestion), created_at=1.0)
        row = self.first_hit(route_id=route)
        value = self.disposition(row, route_id=route, judgment="not_applicable",
                                 revises=old["disposition_id"])
        new = record_disposition(self.store, value)
        state = self.ledger_state()
        self.assertTrue(record_disposition(self.store, value)["idempotent"])
        self.assertEqual(state, self.ledger_state())
        self.assertEqual([old["disposition_id"], new["disposition_id"]],
                         [h["disposition_id"] for h in self.first_hit(route_id=route)["history"]])

    def test_orphans_do_not_hide_legacy_application(self):
        c = self.authored()
        app = self.legacy_application(c)
        expected = {}
        for anchor in (None, "TEST-unknown"):
            event = self.legacy_disposition(None, None, "applicable", "TEST orphan",
                                            "0" * 64, c["task_id"], c["evidence_sha256"],
                                            application_id=app["application_id"], hit_event_id=anchor)
            expected[event["event_id"]] = "unknown-hit-event" if anchor else "unproven"
        view = read_dispositions(self.store, candidate_id=c["task_id"])
        self.assertCountEqual(list(expected.items()), [(p["event_id"], p.get("attribution"))
                                                       for p in view["problems"]])
        self.assertEqual(["legacy_application"], [i["judgment_source"] for i in view["items"]])

    def import_without_submission(self, source, route):
        with self.store.connect() as conn:
            task = dict(conn.execute("SELECT * FROM tasks WHERE id=?", (source,)).fetchone())
            task["route_decision_id"] = route
            task["id"] = "TEST-import"
            conn.execute("INSERT INTO tasks (" + ",".join(task) + ") VALUES (" +
                         ",".join("?" for _ in task) + ")", list(task.values()))
        return task["id"]

    def backfill_submission(self, task, route):
        with self.store.connect() as conn, patch("time.time", return_value=1.0):
            self.store._append_event_tx(conn, task, "task.submitted",
                                        {"task_id": task, "route_decision_id": route})

    def test_r15_direct_hits_before_and_after_an_isolated_chain(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        hit_id = hit_identity(suggestion)
        source, delivery = self.zero_application_task("r15-source", "TEST-source", "TEST-r15-source")
        routes = ["TEST-r15-" + suffix for suffix in ("early", "early-proof", "late", "late-proof")]
        for route in routes[:2]:
            record_hits(self.store, route_id=route, suggestions=[suggestion])
        isolated = "TEST-r15-isolated"
        task = self.import_without_submission(source, isolated)
        record_hits(self.store, route_id=isolated, suggestions=[suggestion])
        chain = [self.legacy_disposition(isolated, task, "pending", "TEST isolated root",
                                         hit_id, c["task_id"], c["evidence_sha256"], scoped=True)]
        self.backfill_submission(task, isolated)
        for level in (1, 2):
            chain.append(self.legacy_disposition(
                isolated, task, "not_applicable", "TEST isolated " + str(level),
                hit_id, c["task_id"], c["evidence_sha256"], scoped=True,
                revises=chain[-1]["disposition_id"]))
        for route in routes[2:]:
            record_hits(self.store, route_id=route, suggestions=[suggestion])

        def isolated_state():
            view = read_dispositions(self.store, route_id=isolated)
            with self.store.read_only() as conn:
                raw = [conn.execute("SELECT payload_json, event_hash FROM events WHERE event_id=?",
                                    (item["event_id"],)).fetchone() for item in chain]
            return view["items"], view["problems"], [tuple(row) for row in raw], self.count("memory_reuse")

        original = isolated_state()
        self.assertEqual([], original[0][0]["history"])
        self.assertCountEqual([item["event_id"] for item in chain], [p["event_id"] for p in original[1]])
        for route in routes:
            with self.subTest(route=route):
                row = self.first_hit(route_id=route)
                request = self.disposition(row, route_id=route)
                if route.endswith("-proof"):
                    request["delivery_event_id"] = delivery["event_id"]
                before = self.ledger_state()
                for bad in (dict(request, task_id=source), dict(request, revises=chain[0]["disposition_id"])):
                    with self.assertRaises(ValueError):
                        record_disposition(self.store, bad)
                self.assertEqual(before, self.ledger_state())
                first = record_disposition(self.store, request)
                self.assertEqual(source if route.endswith("-proof") else None, first["task_id"])
                self.assertEqual(3, first["legacy_history_unattributed"])
                saved = self.ledger_state()
                self.assertEqual(before["events"] + 1, saved["events"])
                self.assertTrue(record_disposition(self.store, request)["idempotent"])
                for item in chain:
                    with self.assertRaisesRegex(ValueError, "revises does not name"):
                        record_disposition(self.store, dict(request, revises=item["disposition_id"]))
                self.assertEqual(saved, self.ledger_state())
                revision = dict(request, judgment="not_applicable", revises=first["disposition_id"],
                                delivery_event_id=delivery["event_id"])
                self.assertEqual(source, record_disposition(self.store, revision)["task_id"])
                saved = self.ledger_state()
                self.assertTrue(record_disposition(self.store, revision)["idempotent"])
                self.assertEqual(saved, self.ledger_state())
                self.assertEqual(2, len(self.first_hit(route_id=route)["history"]))
                self.assertEqual(original, isolated_state())

    def test_r15_existing_unbound_retry_survives_later_isolation_elsewhere(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        route = "TEST-r15-first"
        record_hits(self.store, route_id=route, suggestions=[suggestion])
        request = self.disposition(self.first_hit(route_id=route), route_id=route)
        first = record_disposition(self.store, request)
        source, delivery = self.zero_application_task("r15-first", "TEST-source", "TEST-r15-first")
        other = "TEST-later-isolated"
        imported = self.import_without_submission(source, other)
        record_hits(self.store, route_id=other, suggestions=[suggestion])
        isolated = self.legacy_disposition(other, imported, "pending", "TEST isolated",
                                           hit_identity(suggestion), c["task_id"], c["evidence_sha256"],
                                           scoped=True)
        before = self.ledger_state()
        self.assertTrue(record_disposition(self.store, request)["idempotent"])
        with self.assertRaisesRegex(ValueError, "revises does not name"):
            record_disposition(self.store, dict(request, revises=isolated["disposition_id"]))
        self.assertEqual(before, self.ledger_state())
        updated = record_disposition(self.store, dict(request, revises=first["disposition_id"],
                                                     delivery_event_id=delivery["event_id"]))
        self.assertEqual(source, updated["task_id"])
        self.assertEqual([], self.first_hit(route_id=other)["history"])

    def test_r15_mixed_diagnostics_still_block_empty_binding(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        hit_id = hit_identity(suggestion)
        source, delivery = self.zero_application_task("r15-mixed", "TEST-source", "TEST-r15-mixed")
        route = "TEST-r15-empty"
        record_hits(self.store, route_id=route, suggestions=[suggestion])
        row = self.first_hit(route_id=route)
        other = "TEST-r15-other"
        imported = self.import_without_submission(source, other)
        record_hits(self.store, route_id=other, suggestions=[suggestion])
        elsewhere = self.legacy_disposition(other, imported, "pending", "TEST other", hit_id,
                                             c["task_id"], c["evidence_sha256"], scoped=True)

        def assert_blocked():
            before = self.ledger_state()
            for evidence in ({}, {"delivery_event_id": delivery["event_id"]}):
                with self.assertRaisesRegex(ValueError, "refusing to rebind"):
                    record_disposition(self.store, self.disposition(row, route_id=route, **evidence))
            self.assertEqual(before, self.ledger_state())

        # 同组既有唯一指向别处的诊断，也有无法定位的旧证据，不能因前者而放行后者。
        unknown = self.legacy_disposition(None, None, "pending", "TEST unknown", hit_id,
                                          c["task_id"], c["evidence_sha256"], hit_event_id="TEST-missing")
        assert_blocked()
        self.assertCountEqual([elsewhere["event_id"], unknown["event_id"]], [p["event_id"] for p in
                              read_dispositions(self.store, route_id=route)["problems"]])

        # 再加入本命中自身的乱序记录，三类诊断必须同时保留。
        own = self.bound_disposition(route, None, None, hit_id, c["task_id"], c["evidence_sha256"],
                                     "TEST own ordering conflict", created_at=1.0)
        assert_blocked()
        view = read_dispositions(self.store, route_id=route)
        self.assertEqual({elsewhere["event_id"]: "unproven", unknown["event_id"]: "unknown-hit-event",
                          own["event_id"]: "unrecoverable-ordering"},
                         {p["event_id"]: p["attribution"] for p in view["problems"]})

    def test_r15_inferred_elsewhere_still_blocks_unbound_direct_hit(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        record_hits(self.store, route_id="TEST-weak", suggestions=[suggestion])
        self.legacy_disposition(None, None, "pending", "TEST only hit", hit_identity(suggestion),
                                c["task_id"], c["evidence_sha256"])
        route = "TEST-r15-new"
        record_hits(self.store, route_id=route, suggestions=[suggestion])
        row = self.first_hit(route_id=route)
        before = self.ledger_state()
        with self.assertRaisesRegex(ValueError, "refusing to rebind"):
            record_disposition(self.store, self.disposition(row, route_id=route))
        self.assertEqual(before, self.ledger_state())

    def test_r14_isolated_revision_chain_cannot_replay_on_its_hit(self):
        from xiaoba_agentos.advice_ledger import _hit_history
        from xiaoba_agentos.experience_workflow import digest

        c = self.authored()
        route = "TEST-r14-route"
        suggestion = self.suggestion_for_second_task(c)
        hit_id = hit_identity(suggestion)
        source, _ = self.zero_application_task("r14-source", "TEST-source", "TEST-r14-source")
        task = self.import_without_submission(source, route)
        record_hits(self.store, route_id=route, suggestions=[suggestion])
        with self.store.read_only() as conn:
            anchor = conn.execute("SELECT event_id FROM events WHERE event_type=?",
                                  ("memory.advice_hit_recorded",)).fetchone()[0]
        parent = self.legacy_disposition(route, task, "pending", "TEST unproven parent",
                                         hit_id, c["task_id"], c["evidence_sha256"], scoped=True)
        self.backfill_submission(task, route)
        row = self.first_hit(route_id=route)
        # 新格式的摘要不含 revises。第二级使用不带锚点的旧格式，验证两种路径都能继续隔离。
        revisions = []
        previous = parent["disposition_id"]
        for level in range(3):
            request = self.disposition(row, route_id=route, judgment="not_applicable",
                                       reason="TEST isolated level " + str(level))
            core = dict(request, task_id=task, hit_event_id=anchor, hit_route_id=route,
                        hit_task_id=None, candidate_sha256=row["candidate_sha256"],
                        missing_conditions=[], verification_task_id=None,
                        application_id=None, delivery_event_id=None)
            core.pop("route_id")
            if level == 1:
                core.pop("hit_event_id")
                core.pop("missing_conditions")
            payload = dict(core, disposition_id=digest(core), revises=previous, route_id=route,
                           normal_retrieval=False, counts_as_formal_reuse=False)
            with self.store.connect() as conn:
                self.store._append_event_tx(conn, c["task_id"], "memory.advice_disposition_recorded", payload)
            revisions.append((request, payload))
            previous = payload["disposition_id"]

        def snapshot():
            with self.store.read_only() as conn:
                raw = conn.execute("SELECT payload_json FROM events WHERE event_type IN (?,?) "
                                   "ORDER BY sequence", ("memory.advice_hit_recorded",
                                                         "memory.advice_disposition_recorded")).fetchall()
            return (self.ledger_state(), [r[0] for r in raw], self.count("memory_reuse"),
                    read_dispositions(self.store, candidate_id=c["task_id"]),
                    read_dispositions(self.store, route_id=route),
                    read_dispositions(self.store, task_id=task))

        before = snapshot()
        self.assertEqual([], self.first_hit(route_id=route)["history"])
        with self.store.read_only() as conn:
            _, rejected, _ = _hit_history(conn, hit_id, anchor)
        self.assertEqual([anchor] * 4, [item.get("rejected_hit") for item in rejected])
        self.assertEqual(["unproven"] * 4, [p["attribution"] for p in before[4]["problems"]])
        for request, payload in revisions:
            for ref in (None, payload["revises"], payload["disposition_id"]):
                with self.subTest(reason=request["reason"], revises=ref):
                    with self.assertRaises(ValueError):
                        record_disposition(self.store, dict(request, revises=ref))
                    self.assertEqual(before, snapshot())

        # 旧入口若已把同摘要副本写入链，或在补齐旧格式的缺省字段后重算摘要，均保留诊断。
        with self.store.connect() as conn:
            for _, payload in revisions[:2]:
                copy = dict(payload, revises=None)
                if "missing_conditions" not in payload:
                    copy.update(missing_conditions=[], hit_event_id=anchor)
                    copy["disposition_id"] = digest({k: v for k, v in copy.items()
                                                     if k not in {"route_id", "disposition_id", "revises",
                                                                  "normal_retrieval", "counts_as_formal_reuse"}})
                self.store._append_event_tx(conn, c["task_id"], "memory.advice_disposition_recorded", copy)
        view = read_dispositions(self.store, route_id=route)
        self.assertEqual([], view["items"][0]["history"])
        self.assertEqual(6, len(view["problems"]))
        self.assertTrue(all("rejected_hit" not in p for p in view["problems"]))

        # 同一任务、同一 hit_id、相同内容，但命中事件不同，不能按内容全局封锁。
        record_hits(self.store, task_id=task, suggestions=[suggestion])
        other = dict(revisions[0][0], task_id=task)
        other.pop("route_id")
        written = record_disposition(self.store, other)
        self.assertNotEqual(anchor, written["hit_event_id"])
        self.assertTrue(record_disposition(self.store, other)["idempotent"])
        self.assertEqual([], self.first_hit(route_id=route)["history"])

        fresh = dict(revisions[0][0], reason="TEST independent new judgment")
        current = record_disposition(self.store, fresh)
        before = snapshot()
        self.assertTrue(record_disposition(self.store, fresh)["idempotent"])
        for request, payload in revisions:
            with self.assertRaises(ValueError):
                record_disposition(self.store, dict(request, revises=current["disposition_id"]))
            with self.assertRaises(ValueError):
                record_disposition(self.store, dict(fresh, revises=payload["disposition_id"]))
        self.assertEqual(before, snapshot())
        update = dict(fresh, judgment="pending", revises=current["disposition_id"])
        record_disposition(self.store, update)
        self.assertTrue(record_disposition(self.store, update)["idempotent"])
        self.assertEqual(2, len(self.first_hit(route_id=route)["history"]))

    def test_r13_backfill_keeps_unproven_history_out_of_every_view(self):
        c = self.authored()
        route = "TEST-backfill"
        suggestion = self.suggestion_for_second_task(c)
        b, delivery = self.zero_application_task("same-name", "TEST-other", "TEST-b")
        record_hits(self.store, route_id=route, suggestions=[suggestion])
        old = self.legacy_disposition(route, b, "pending", "TEST legacy before import",
                                      hit_identity(suggestion), c["task_id"], c["evidence_sha256"],
                                      scoped=True, delivery_event_id=delivery["event_id"])
        # 旧版无证直答只在路由完全没有任务行时兼容。导入行与 B 同名，主键不同。
        self.assertEqual(b, self.first_hit(route_id=route)["task_id"])
        a = self.import_without_submission(b, route)

        def snapshot():
            return (self.ledger_state(), read_dispositions(self.store, candidate_id=c["task_id"]),
                    read_dispositions(self.store, route_id=route),
                    read_dispositions(self.store, task_id=a), read_dispositions(self.store, task_id=b))

        for count in range(3):
            if count:
                self.backfill_submission(a, route)
            before = snapshot()
            row = self.first_hit(route_id=route)
            self.assertEqual(a if count else None, row["task_id"])
            self.assertEqual([], row["history"])
            self.assertEqual([], before[-1]["items"])
            for view in before[1:]:
                self.assertEqual([(old["event_id"], "unproven")],
                                 [(p["event_id"], p.get("attribution")) for p in view["problems"]
                                  if p.get("event_id") == old["event_id"]])
            replay = self.disposition(row, route_id=route, checked_by=old["checked_by"],
                                      reason=old["reason"], delivery_event_id=delivery["event_id"])
            for request in (replay, dict(replay, revises=old["disposition_id"]),
                            self.disposition(row, route_id=route, revises=old["disposition_id"])):
                with self.assertRaises(ValueError):
                    record_disposition(self.store, request)
                self.assertEqual(before, snapshot())

        value = self.disposition(row, route_id=route, reason="TEST new judgment for A")
        new = record_disposition(self.store, value)
        self.assertEqual(a, new["task_id"])
        self.assertTrue(record_disposition(self.store, value)["idempotent"])
        before = snapshot()
        with self.assertRaises(ValueError):
            record_disposition(self.store, dict(value, revises=old["disposition_id"]))
        self.assertEqual(before, snapshot())
        self.zero_application_task("second", route, "TEST-second")
        revised = record_disposition(self.store, dict(value, judgment="not_applicable",
                                                      revises=new["disposition_id"]))
        self.assertEqual(a, revised["task_id"])
        self.assertEqual([new["disposition_id"], revised["disposition_id"]],
                         [h["disposition_id"] for h in self.first_hit(route_id=route)["history"]])

    def test_r13_direct_witness_proves_only_its_own_revision(self):
        c = self.authored()
        route = "TEST-direct-revision"
        suggestion = self.suggestion_for_second_task(c)
        b, delivery = self.zero_application_task("prior-b", "TEST-other", "TEST-prior-b")
        record_hits(self.store, route_id=route, suggestions=[suggestion])
        old = self.legacy_disposition(route, b, "pending", "TEST no direct proof",
                                      hit_identity(suggestion), c["task_id"], c["evidence_sha256"])
        value = self.disposition(self.first_hit(route_id=route), route_id=route,
                                 judgment="not_applicable", revises=old["disposition_id"],
                                 delivery_event_id=delivery["event_id"])
        proven = record_disposition(self.store, value)
        self.assertTrue(proven["route_tasks_absent"])
        imported = self.import_without_submission(b, route)
        self.backfill_submission(imported, route)
        view = read_dispositions(self.store, route_id=route)
        self.assertEqual([old["event_id"]], [p["event_id"] for p in view["problems"]])
        self.assertEqual([proven["disposition_id"]],
                         [h["disposition_id"] for h in view["items"][0]["history"]])
        self.assertEqual(b, view["items"][0]["task_id"])
        before = self.ledger_state()
        self.assertTrue(record_disposition(self.store, value)["idempotent"])
        self.assertEqual(before, self.ledger_state())

    def test_r13_normal_submission_cannot_revalidate_legacy_direct_answer(self):
        c = self.authored()
        route = "TEST-normal-after-legacy"
        suggestion = self.suggestion_for_second_task(c)
        b, _ = self.zero_application_task("old-b", "TEST-other", "TEST-old-b")
        record_hits(self.store, route_id=route, suggestions=[suggestion])
        old = self.legacy_disposition(route, b, "pending", "TEST legacy direct",
                                      hit_identity(suggestion), c["task_id"], c["evidence_sha256"],
                                      scoped=True)
        self.assertEqual(b, self.first_hit(route_id=route)["task_id"])
        a, delivery = self.zero_application_task("new-a", route, "TEST-new-a")
        row = self.first_hit(route_id=route)
        self.assertEqual((a, []), (row["task_id"], row["history"]))
        self.assertEqual([old["event_id"]], [p["event_id"] for p in
                         read_dispositions(self.store, route_id=route)["problems"]])
        value = self.disposition(row, route_id=route, delivery_event_id=delivery["event_id"])
        self.assertEqual(a, record_disposition(self.store, value)["task_id"])
        self.assertTrue(record_disposition(self.store, value)["idempotent"])

    def test_r13_backfill_does_not_prove_older_same_task_claim(self):
        c = self.authored()
        route = "TEST-r13-normal"
        suggestion = self.suggestion_for_second_task(c)
        record_hits(self.store, route_id=route, suggestions=[suggestion])
        with self.store.read_only() as conn:
            anchor = conn.execute("SELECT event_id FROM events WHERE event_type=?",
                                  ("memory.advice_hit_recorded",)).fetchone()[0]
        # 同一 ID 的提交也必须位于回执之前。锚点只定位命中。
        b, _ = self.zero_application_task("source", "TEST-source", "TEST-b")
        a = self.import_without_submission(b, route)
        old = self.legacy_disposition(route, a, "pending", "TEST no submission yet",
                                      hit_identity(suggestion), c["task_id"], c["evidence_sha256"],
                                      hit_event_id=anchor)
        self.backfill_submission(a, route)
        self.legacy_disposition(route, a, "pending", "TEST invalid revision", hit_identity(suggestion),
                                c["task_id"], c["evidence_sha256"], hit_event_id=anchor,
                                revises=old["disposition_id"])
        row = self.first_hit(route_id=route)
        self.assertEqual((a, []), (row["task_id"], row["history"]))
        self.assertEqual(2, len(read_dispositions(self.store, route_id=route)["problems"]))
        before = self.ledger_state()
        with self.assertRaisesRegex(ValueError, "cannot be replayed"):
            record_disposition(self.store, self.disposition(
                row, route_id=route, checked_by=old["checked_by"], reason=old["reason"]))
        self.assertEqual(before, self.ledger_state())
        self.zero_application_task("normal", route, "TEST-normal")
        self.assertIsNone(self.first_hit(route_id=route)["task_id"])
        before = self.ledger_state()
        with self.assertRaisesRegex(ValueError, "several tasks"):
            record_disposition(self.store, self.disposition(row, route_id=route))
        self.assertEqual(before, self.ledger_state())

    def test_r12_clock_checks_only_possible_routes_and_tasks(self):
        c = self.authored()
        hit = hit_identity(self.suggestion_for_second_task(c))
        route = "TEST-r12-r"
        a, _ = self.zero_application_task("r12-a", route, "TEST-r12-a")
        b, _ = self.zero_application_task("r12-b", "TEST-r12-s", "TEST-r12-b")
        self.legacy_hit_event(c, route, None, hit, created_at=100)
        self.legacy_hit_event(c, "TEST-r12-s", None, hit, created_at=300)
        self.legacy_hit_event(c, None, b, hit, created_at=300)
        # 显式路由、仅任务列两种旧形态。后者必须靠任务排除另外两条命中。
        old = [self.bound_disposition(r, t, a, hit, c["task_id"], c["evidence_sha256"],
                                      "TEST clock " + str(i), created_at=200)
               for i, (r, t) in enumerate(((route, None), (None, a)))]
        row = self.first_hit(route_id=route)
        self.assertEqual([x["disposition_id"] for x in old],
                         [x["disposition_id"] for x in row["history"]])
        self.assertEqual([], read_dispositions(self.store, candidate_id=c["task_id"])["problems"])
        value = self.disposition(row, route_id=route, judgment="not_applicable",
                                 revises=old[-1]["disposition_id"])
        revised = record_disposition(self.store, value)
        before = self.ledger_state()
        self.assertTrue(record_disposition(self.store, value)["idempotent"])
        self.assertEqual(before, self.ledger_state())
        self.assertEqual(revised["disposition_id"], self.latest_judgment(route))
        # 另一条仍可能匹配 A 的命中乱序时，不能仅凭时钟把它排除后择一。
        self.legacy_hit_event(c, None, a, hit, created_at=300)
        conflict = self.bound_disposition(None, a, a, hit, c["task_id"], c["evidence_sha256"],
                                          "TEST plausible conflict", created_at=200)
        view = read_dispositions(self.store, candidate_id=c["task_id"])
        self.assertEqual([(conflict["event_id"], "unrecoverable-ordering")],
                         [(p["event_id"], p["attribution"]) for p in view["problems"]])
        self.assertEqual(revised["disposition_id"], self.latest_judgment(route))

    def test_r12_imported_only_legacy_claim_cannot_seed_an_anchor(self):
        c = self.authored()
        route = "TEST-r12-import"
        suggestion = self.suggestion_for_second_task(c)
        a, _ = self.zero_application_task("r12-source", "TEST-source", "TEST-r12-source")
        b, other = self.zero_application_task("r12-other", "TEST-other", "TEST-r12-other")
        self.import_without_submission(a, route)
        record_hits(self.store, route_id=route, suggestions=[suggestion])
        row = self.first_hit(route_id=route)
        with self.store.read_only() as conn:
            anchor = conn.execute("SELECT event_id FROM events WHERE event_type=?",
                                  ("memory.advice_hit_recorded",)).fetchone()[0]
        old = [self.legacy_disposition(route, b, "pending", "TEST legacy " + str(i),
                                       hit_identity(suggestion), c["task_id"], c["evidence_sha256"],
                                       **options)
               for i, options in enumerate(({}, {"scoped": True}, {"with_route": False},
                                             {"hit_event_id": anchor}))]
        before = self.ledger_state()
        view = read_dispositions(self.store, route_id=route)
        self.assertCountEqual([r["event_id"] for r in old], [p["event_id"] for p in view["problems"]
                                                            if p["attribution"] == "unproven"])
        self.assertIsNone(view["items"][0]["task_id"])
        self.assertEqual([], view["items"][0]["history"])
        self.assertEqual([], read_dispositions(self.store, task_id=b)["items"])
        for receipt in old:
            replay = self.disposition(row, route_id=route, reason=receipt["reason"],
                                      checked_by=receipt["checked_by"])
            for value in (replay, dict(replay, delivery_event_id=other["event_id"]),
                          dict(replay, route_tasks_absent=True, delivery_event_id=other["event_id"]),
                          dict(replay, revises=receipt["disposition_id"], judgment="not_applicable"),
                          dict(replay, task_id=b)):
                with self.assertRaises(ValueError):
                    record_disposition(self.store, value)
                self.assertEqual(before, self.ledger_state())
        # 后到正常提交只解决当前归属，不给旧回执补造提交证据。
        normal, delivery = self.zero_application_task("r12-new", route, "TEST-r12-new")
        current = self.first_hit(route_id=route)
        self.assertEqual((normal, []), (current["task_id"], current["history"]))
        written = record_disposition(self.store, self.disposition(
            current, route_id=route, delivery_event_id=delivery["event_id"]))
        self.assertEqual(normal, written["task_id"])

    def test_only_unsubmitted_route_cannot_take_delivery_from_another_route(self):
        c = self.authored()
        route = "TEST-only-import"
        a, copied = self.zero_application_task("import-a", "TEST-source", "TEST-import-a")
        b, other = self.zero_application_task("import-b", "TEST-other", "TEST-import-b")
        self.import_without_submission(a, route)
        record_hits(self.store, route_id=route, suggestions=[self.suggestion_for_second_task(c)])
        row = self.first_hit(route_id=route)
        self.assertIsNone(row["task_id"])
        before = self.ledger_state()
        for delivery in (other, copied, other):
            with self.assertRaisesRegex(ValueError, "task.submitted"):
                record_disposition(self.store, self.disposition(
                    row, route_id=route, delivery_event_id=delivery["event_id"]))
            self.assertEqual(before, self.ledger_state())
        with self.assertRaisesRegex(ValueError, "unknown hit"):
            record_disposition(self.store, self.disposition(row, route_id=route, task_id=b))
        self.assertEqual(before, self.ledger_state())
        self.assertEqual([], self.first_hit(route_id=route)["history"])

    def test_late_import_allows_unbound_replay_but_not_first_binding_by_revision(self):
        c = self.authored()
        route = "TEST-unbound-before-import"
        a, delivery = self.zero_application_task("unbound-a", "TEST-source", "TEST-unbound-a")
        record_hits(self.store, route_id=route, suggestions=[self.suggestion_for_second_task(c)])
        value = self.disposition(self.first_hit(route_id=route), route_id=route)
        first = record_disposition(self.store, value)
        self.assertIsNone(first["task_id"])
        self.import_without_submission(a, route)
        before = self.ledger_state()
        self.assertTrue(record_disposition(self.store, value)["idempotent"])
        with self.assertRaisesRegex(ValueError, "task.submitted"):
            record_disposition(self.store, dict(value, revises=first["disposition_id"],
                                               delivery_event_id=delivery["event_id"]))
        self.assertEqual(before, self.ledger_state())

    def test_late_unsubmitted_row_preserves_direct_history_retry_and_revision(self):
        c = self.authored()
        route = "TEST-direct-before-import"
        a, delivery = self.zero_application_task("direct-a", "TEST-source", "TEST-direct-a")
        record_hits(self.store, route_id=route, suggestions=[self.suggestion_for_second_task(c)])
        row = self.first_hit(route_id=route)
        value = self.disposition(row, route_id=route, delivery_event_id=delivery["event_id"])
        first = record_disposition(self.store, value)
        self.assertTrue(first["route_tasks_absent"])
        imported = self.import_without_submission(a, route)
        before = self.ledger_state()
        self.assertEqual(a, self.first_hit(route_id=route)["task_id"])
        self.assertTrue(record_disposition(self.store, value)["idempotent"])
        self.assertEqual(before, self.ledger_state())
        revision = self.disposition(row, route_id=route, judgment="not_applicable",
                                    revises=first["disposition_id"])
        revised = record_disposition(self.store, revision)
        self.assertNotIn("route_tasks_absent", revised)
        before = self.ledger_state()
        self.assertTrue(record_disposition(self.store, revision)["idempotent"])
        self.assertEqual(before, self.ledger_state())
        self.assertEqual(a, revised["task_id"])
        self.assertEqual(2, len(self.first_hit(route_id=route)["history"]))
        self.backfill_submission(imported, route)
        self.backfill_submission(imported, route)
        self.zero_application_task("later", route, "TEST-later")
        self.assertTrue(record_disposition(self.store, revision)["idempotent"])
        same = self.disposition(row, route_id=route, revises=revised["disposition_id"],
                                reason="TEST same established task after backfill")
        self.assertEqual(a, record_disposition(self.store, same)["task_id"])
        self.assertEqual(3, len(self.first_hit(route_id=route)["history"]))

    def test_second_submission_before_first_judgment_requires_task_only_hit(self):
        c = self.authored()
        route = "TEST-second-before-judgment"
        suggestion = self.suggestion_for_second_task(c)
        a, delivery = self.zero_application_task("multi-a", route, "TEST-multi-a")
        record_hits(self.store, route_id=route, suggestions=[suggestion])
        row = self.first_hit(route_id=route)
        self.assertEqual(a, row["task_id"])
        self.zero_application_task("multi-b", route, "TEST-multi-b")
        self.assertIsNone(self.first_hit(route_id=route)["task_id"])
        before = self.ledger_state()
        value = self.disposition(row, route_id=route, delivery_event_id=delivery["event_id"])
        with self.assertRaisesRegex(ValueError, "task_id.*不带 route_id"):
            record_disposition(self.store, value)
        with self.assertRaisesRegex(ValueError, "unknown hit"):
            record_disposition(self.store, dict(value, task_id=a))
        self.assertEqual(before, self.ledger_state())
        record_hits(self.store, task_id=a, suggestions=[suggestion])
        value.pop("route_id")
        written = record_disposition(self.store, dict(value, task_id=a))
        self.assertEqual(a, written["task_id"])
        self.assertEqual([], self.first_hit(route_id=route)["history"])

    def test_import_without_submission_does_not_occupy_route(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        route = "TEST-o2"
        a, delivery = self.zero_application_task("o2-a", route, "TEST-o2-a")
        self.import_without_submission(a, route)
        record_hits(self.store, route_id=route, suggestions=[suggestion])
        row = self.first_hit(route_id=route)
        self.assertEqual(a, row["task_id"])
        value = self.disposition(row, route_id=route, delivery_event_id=delivery["event_id"])
        self.assertEqual(a, record_disposition(self.store, value)["task_id"])
        self.assertTrue(record_disposition(self.store, value)["idempotent"])

    def test_legacy_history_keeps_its_task_attribution_when_new_routes_arrive(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        hit_id = hit_identity(suggestion)
        task_a, delivery_a = self.zero_application_task("attr-la", "TEST-attr-la", "TEST-attr-la")
        task_b, delivery_b = self.zero_application_task("attr-lb", "TEST-attr-lb", "TEST-attr-lb")
        record_hits(self.store, route_id="TEST-legacy-r1", suggestions=[suggestion])
        self.legacy_disposition("TEST-legacy-r1", task_a, "pending", "TEST 旧无绑定结论归 A",
                                hit_id, c["task_id"], c["evidence_sha256"])
        first = self.first_hit(route_id="TEST-legacy-r1")
        self.assertEqual("pending", first["judgment"])
        self.assertEqual(task_a, first["task_id"])
        self.assertEqual(1, len(first["history"]))
        # 新增路由之前先核对 A/B 两侧视图：A 看得见，B 看不见。
        self.assertIn("TEST-legacy-r1", [item["hit_binding"]["route_id"] for item in
                                         read_dispositions(self.store, task_id=task_a)["items"]])
        self.assertEqual([], [item["hit_binding"]["route_id"] for item in
                              read_dispositions(self.store, task_id=task_b)["items"]])
        # 同候选同关键词在另一条路由再命中一次：旧结论不再有“唯一命中”可靠依据。
        record_hits(self.store, route_id="TEST-legacy-r2", suggestions=[suggestion])
        kept = self.first_hit(route_id="TEST-legacy-r1")
        self.assertEqual("pending", kept["judgment"], "新路由出现后旧归属被读侧丢掉")
        self.assertEqual(task_a, kept["task_id"])
        self.assertEqual(1, len(kept["history"]))
        before = self.ledger_state()
        # 改判换成任务 B 的证据：写侧必须沿用同一条归属规则并原子拒绝。
        for judgment in ("pending", "not_applicable"):
            with self.subTest(judgment=judgment):
                with self.assertRaisesRegex(ValueError, "处置证据与命中实际绑定的任务不一致"):
                    record_disposition(self.store, self.disposition(
                        kept, route_id="TEST-legacy-r1", judgment=judgment,
                        delivery_event_id=delivery_b["event_id"], reason="TEST 想从 A 搬到 B"))
                self.assertEqual(before, self.ledger_state())
                self.assertEqual(task_a, self.first_hit(route_id="TEST-legacy-r1")["task_id"])
        self.assertIn(task_a, [item["task_id"] for item in
                               read_dispositions(self.store, task_id=task_a)["items"]])
        self.assertNotIn("TEST-legacy-r1", [item["hit_binding"]["route_id"] for item in
                                            read_dispositions(self.store, task_id=task_b)["items"]])
        # 同任务改判与重试照常。
        revised = record_disposition(self.store, self.disposition(
            kept, route_id="TEST-legacy-r1", judgment="not_applicable",
            delivery_event_id=delivery_a["event_id"], revises=kept["history"][-1]["disposition_id"],
            reason="TEST 复核后仍归 A"))
        self.assertEqual(task_a, revised["task_id"])
        replay_state = self.ledger_state()
        retry = self.disposition(
            kept, route_id="TEST-legacy-r1", judgment="not_applicable",
            delivery_event_id=delivery_a["event_id"], revises=revised["revises"],
            reason="TEST 复核后仍归 A")
        with self.assertRaisesRegex(ValueError, "revises"):
            record_disposition(self.store, dict(retry, revises=revised["disposition_id"]))
        replay = record_disposition(self.store, retry)
        self.assertTrue(replay["idempotent"])
        self.assertEqual(replay_state, self.ledger_state())
        # 跨命中隔离：新路由 R2 自己确立 B，不影响 R1 的归属。
        second = self.first_hit(route_id="TEST-legacy-r2")
        self.assertIsNone(second["judgment"])
        own = record_disposition(self.store, self.disposition(
            second, route_id="TEST-legacy-r2", judgment="pending",
            delivery_event_id=delivery_b["event_id"], reason="TEST R2 自己确立 B"))
        self.assertEqual(task_b, own["task_id"])
        self.assertEqual(task_a, self.first_hit(route_id="TEST-legacy-r1")["task_id"])
        self.assertEqual(0, self.count("memory_reuse"))

    def test_unattributable_legacy_history_is_diagnosed_and_never_rebound(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        hit_id = hit_identity(suggestion)
        task_a, delivery_a = self.zero_application_task("attr-ua", "TEST-attr-ua", "TEST-attr-ua")
        record_hits(self.store, route_id="TEST-unattr-r1", suggestions=[suggestion])
        record_hits(self.store, route_id="TEST-unattr-r2", suggestions=[suggestion])
        # 注入时两条命中都已在链上，而这条旧结论既无绑定列也无 route/task 证据。
        self.legacy_disposition("TEST-unattr-r1", task_a, "pending", "TEST 旧结论既无路由也无任务列",
                                hit_id, c["task_id"], c["evidence_sha256"],
                                with_route=False, with_task=False)
        view = read_dispositions(self.store, candidate_id=c["task_id"])
        diagnosed = [problem for problem in view["problems"]
                     if "cannot be attributed" in str(problem.get("reason") or "")]
        # 无法归属的旧历史按事件点名一次（不随命中条数重复刷屏），且仍留在链里。
        self.assertEqual(1, len(diagnosed), view["problems"])
        self.assertEqual(hit_id, diagnosed[0]["hit_id"])
        self.assertTrue(diagnosed[0]["event_id"])
        self.assertEqual(1, self.event_count("memory.advice_disposition_recorded"))
        state = self.ledger_state()
        row = self.first_hit(route_id="TEST-unattr-r1")
        self.assertIsNone(row["judgment"])
        before = self.ledger_state()
        # 归属为空且旧历史归不了：拒绝重绑，不能把它当成不存在。
        with self.assertRaisesRegex(ValueError, "cannot be attributed to this hit"):
            record_disposition(self.store, self.disposition(
                row, route_id="TEST-unattr-r1", judgment="pending", reason="TEST 空归属重绑"))
        self.assertEqual(before, self.ledger_state())
        self.assertEqual(state["events"], self.ledger_state()["events"])
        self.assertEqual(state["head"], self.ledger_state()["head"])
        self.assertEqual(1, self.event_count("memory.advice_disposition_recorded"))
        self.assertTrue(self.store.verify_event_chain()["ok"])
        # 带着别的任务的交付来更新也一样拒：这条命中自己没有可靠归属，
        # 而该 hit_id 上还有归不了的旧结论，不能靠新证据从空归属抢绑。
        for evidence in ({"delivery_event_id": delivery_a["event_id"]}, {}):
            with self.subTest(evidence=sorted(evidence)):
                with self.assertRaisesRegex(ValueError, "cannot be attributed to this hit"):
                    record_disposition(self.store, self.disposition(
                        row, route_id="TEST-unattr-r1", judgment="not_applicable",
                        reason="TEST 用交付抢绑空归属", **evidence))
                self.assertEqual(before, self.ledger_state())
        after = self.ledger_state()
        self.assertEqual(after["events"], before["events"])
        self.assertEqual(after["head"], before["head"])
        self.assertEqual(1, after["dispositions"])
        self.assertTrue(self.store.verify_event_chain()["ok"])

    def test_scoped_legacy_binding_without_task_still_locks_attribution(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        hit_id = hit_identity(suggestion)
        task_a, delivery_a = self.zero_application_task("attr-sa", "TEST-attr-sa", "TEST-attr-sa")
        task_b, delivery_b = self.zero_application_task("attr-sb", "TEST-attr-sb", "TEST-attr-sb")
        # r4/r5 期间写入的结论绑定列是 (route, None)：读写两侧都必须认这一条属于该命中。
        record_hits(self.store, route_id="TEST-scoped-r", suggestions=[suggestion])
        self.legacy_disposition("TEST-scoped-r", task_a, "pending", "TEST 旧绑定列是 (route,None)",
                                hit_id, c["task_id"], c["evidence_sha256"], scoped=True)
        self.legacy_disposition("TEST-scoped-r", task_a, "not_applicable", "TEST 同任务第二次改判",
                                hit_id, c["task_id"], c["evidence_sha256"], scoped=True)
        row = self.first_hit(route_id="TEST-scoped-r")
        self.assertEqual("not_applicable", row["judgment"])
        self.assertEqual(task_a, row["task_id"])
        self.assertEqual(2, len(row["history"]), row["history"])
        # 新路由再命中同一 hit_id：旧绑定行仍归 TEST-scoped-r，不能被别的命中吞掉。
        record_hits(self.store, route_id="TEST-scoped-r2", suggestions=[suggestion])
        kept = self.first_hit(route_id="TEST-scoped-r")
        self.assertEqual(2, len(kept["history"]))
        self.assertEqual(task_a, kept["task_id"])
        self.assertIsNone(self.first_hit(route_id="TEST-scoped-r2")["judgment"])
        before = self.ledger_state()
        with self.assertRaisesRegex(ValueError, "处置证据与命中实际绑定的任务不一致"):
            record_disposition(self.store, self.disposition(
                kept, route_id="TEST-scoped-r", judgment="pending",
                delivery_event_id=delivery_b["event_id"], reason="TEST 想搬到 B"))
        self.assertEqual(before, self.ledger_state())
        self.assertEqual("not_applicable", self.first_hit(route_id="TEST-scoped-r")["judgment"])
        revised = record_disposition(self.store, self.disposition(
            kept, route_id="TEST-scoped-r", judgment="pending",
            delivery_event_id=delivery_a["event_id"], revises=kept["history"][-1]["disposition_id"],
            reason="TEST 同任务继续改判"))
        self.assertEqual(task_a, revised["task_id"])
        self.assertEqual(3, len(self.first_hit(route_id="TEST-scoped-r")["history"]))
        self.assertEqual(0, self.count("memory_reuse"))

    def test_late_derived_route_task_cannot_overshadow_scoped_legacy_attribution(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        hit_id = hit_identity(suggestion)
        task_a, delivery_a = self.zero_application_task("attr-la2", "TEST-attr-la2", "TEST-attr-la2")
        # 先由写入事务证明直答绑定 A，再用旧格式登记同任务结论。
        record_hits(self.store, route_id="TEST-late-r", suggestions=[suggestion])
        first = record_disposition(self.store, self.disposition(
            self.first_hit(route_id="TEST-late-r"), route_id="TEST-late-r",
            delivery_event_id=delivery_a["event_id"]))
        self.assertTrue(first["route_tasks_absent"])
        old = self.legacy_disposition("TEST-late-r", task_a, "pending", "TEST 旧结论归 A",
                                      hit_id, c["task_id"], c["evidence_sha256"], scoped=True,
                                      revises=first["disposition_id"])
        # 之后该路由才派生出一个任务：读写都必须继续认这条旧历史。
        late_task, late_delivery = self.zero_application_task("attr-late", "TEST-late-r", "TEST-late-msg")
        self.assertEqual("TEST-late-r", self.store.get_task(late_task)["route_decision_id"])
        row = self.first_hit(route_id="TEST-late-r")
        self.assertEqual(2, len(row["history"]), row["history"])
        self.assertEqual("pending", row["judgment"])
        self.assertEqual(task_a, row["task_id"])
        # 归属优先级：历史已确立的任务胜过该路由后来才派生出的任务。
        self.assertEqual(task_a, row["task_id"])
        self.assertIsNone(row["hit_binding"]["task_id"], "hit_binding 必须是命中事件自己的绑定")
        before = self.ledger_state()
        retry = self.disposition(row, route_id="TEST-late-r", checked_by=old["checked_by"],
                                 reason=old["reason"], revises=first["disposition_id"])
        self.assertEqual(old["event_id"], record_disposition(self.store, retry)["event_id"])
        with self.assertRaises(ValueError):
            record_disposition(self.store, dict(retry, revises=old["disposition_id"]))
        self.assertEqual(before, self.ledger_state())
        # 拿该路由后来派生的任务改判：归属冲突，原子拒绝，旧结论原样保留。
        with self.assertRaisesRegex(ValueError, "处置证据与命中实际绑定的任务不一致"):
            record_disposition(self.store, self.disposition(
                row, route_id="TEST-late-r", judgment="not_applicable",
                delivery_event_id=late_delivery["event_id"],
                revises=row["history"][-1]["disposition_id"], reason="TEST 用派生任务覆盖旧归属"))
        self.assertEqual(before, self.ledger_state())
        held = self.first_hit(route_id="TEST-late-r")
        self.assertEqual("pending", held["judgment"])
        self.assertEqual(task_a, held["task_id"])
        self.assertEqual(2, len(held["history"]))
        # 同任务（A）改判照常可写。
        revised = record_disposition(self.store, self.disposition(
            held, route_id="TEST-late-r", judgment="not_applicable",
            delivery_event_id=delivery_a["event_id"], revises=held["history"][-1]["disposition_id"],
            reason="TEST 仍归 A 的改判"))
        self.assertEqual(task_a, revised["task_id"])
        self.assertEqual(3, len(self.first_hit(route_id="TEST-late-r")["history"]))
        self.assertEqual(0, self.count("memory_reuse"))

    def test_conflicting_legacy_attributions_are_refused_not_guessed(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        hit_id = hit_identity(suggestion)
        task_a, delivery_a = self.zero_application_task("attr-ca", "TEST-attr-ca", "TEST-attr-ca")
        task_b, delivery_b = self.zero_application_task("attr-cb", "TEST-attr-cb", "TEST-attr-cb")
        record_hits(self.store, route_id="TEST-conflict-r", suggestions=[suggestion])
        self.legacy_disposition("TEST-conflict-r", task_a, "pending", "TEST 旧结论归 A",
                                hit_id, c["task_id"], c["evidence_sha256"], scoped=True)
        self.legacy_disposition("TEST-conflict-r", task_b, "not_applicable", "TEST 旧结论归 B",
                                hit_id, c["task_id"], c["evidence_sha256"], scoped=True)
        before = self.ledger_state()
        # 同一条命中的旧历史互相矛盾：不猜、不覆盖，拒写并保留原历史。
        for evidence in ({"delivery_event_id": delivery_a["event_id"]},
                         {"delivery_event_id": delivery_b["event_id"]}, {}):
            with self.subTest(evidence=sorted(evidence)):
                with self.assertRaisesRegex(ValueError, "disagree on the task"):
                    record_disposition(self.store, self.disposition(
                        self.first_hit(route_id="TEST-conflict-r"), judgment="pending",
                        route_id="TEST-conflict-r", reason="TEST 历史自相矛盾", **evidence))
                self.assertEqual(before, self.ledger_state())
        view = read_dispositions(self.store, candidate_id=c["task_id"])
        rows = [item for item in view["items"] if item["hit_binding"]["route_id"] == "TEST-conflict-r"]
        self.assertEqual(1, len(rows))
        self.assertEqual(2, len(rows[0]["history"]))
        self.assertEqual({task_a, task_b}, {item["task_id"] for item in rows[0]["history"]})
        self.assertEqual(2, self.event_count("memory.advice_disposition_recorded"))
        self.assertTrue(self.store.verify_event_chain()["ok"])
        self.assertEqual(0, self.count("memory_reuse"))

    def test_same_task_pending_and_delivery_only_not_applicable_stay_legal(self):
        first = self.authored()
        suggestion = self.suggestion_for_second_task(first)
        # 单应用任务与多应用任务各一条，验证「同任务成功」的四种组合。
        single_task, single_delivery = self.zero_application_task(
            "cell-single", "TEST-cell-single", "TEST-cell-single")
        multi_task, multi_delivery = self.zero_application_task(
            "cell-multi", "TEST-cell-multi", "TEST-cell-multi")
        self.application_for(first, single_task, self.root / "zero-app-cell-single",
                             {"path": str(self.root / "zero-app-cell-single" / "product-cell-single.txt"),
                              "version": "v1",
                              "sha256": hashlib.sha256((self.root / "zero-app-cell-single" /
                                                        "product-cell-single.txt").read_bytes()).hexdigest()},
                             "TEST single app step")
        multi_workspace = self.root / "zero-app-cell-multi"
        multi_artifact = {"path": str(multi_workspace / "product-cell-multi.txt"), "version": "v1",
                          "sha256": hashlib.sha256((multi_workspace / "product-cell-multi.txt")
                                                   .read_bytes()).hexdigest()}
        for location in ("TEST multi app step one", "TEST multi app step two"):
            self.application_for(first, multi_task, multi_workspace, multi_artifact, location)
        # 重新登记交付，让 application_ids 覆盖单／多应用两种任务。
        single_delivery = record_delivery(self.store, self.delivery(
            message_id="TEST-cell-single-2", real_task_id=single_task, artifact=self.single_artifact_of("zero-app-cell-single", "product-cell-single.txt"),
            real_task={"id": single_task, "workspace": str(self.root / "zero-app-cell-single"),
                       "problem_key": AE_KEY, "task_type": "TEST ordinary",
                       "description": "TEST cell single", "authorization_ref": "TEST user request single"},
            delivery_record=self.file_in(self.root / "zero-app-cell-single", "delivery-cell-single.md",
                                         "TEST user acceptance single")))
        multi_delivery = record_delivery(self.store, self.delivery(
            message_id="TEST-cell-multi-2", real_task_id=multi_task, artifact=multi_artifact,
            real_task={"id": multi_task, "workspace": str(multi_workspace), "problem_key": AE_KEY,
                       "task_type": "TEST ordinary", "description": "TEST cell multi",
                       "authorization_ref": "TEST user request multi"},
            delivery_record=self.file_in(multi_workspace, "delivery-cell-multi.md",
                                         "TEST user acceptance multi")))
        self.assertEqual(1, len(single_delivery["application_ids"]))
        self.assertEqual(2, len(multi_delivery["application_ids"]))
        record_hits(self.store, route_id="TEST-cell-single-r", task_id=single_task, suggestions=[suggestion])
        record_hits(self.store, route_id="TEST-cell-multi-r", task_id=multi_task, suggestions=[suggestion])
        for label, route, task, delivery in (
                ("single", "TEST-cell-single-r", single_task, single_delivery),
                ("multi", "TEST-cell-multi-r", multi_task, multi_delivery)):
            for judgment in ("pending", "not_applicable"):
                with self.subTest(task=label, judgment=judgment):
                    row = self.first_hit(route_id=route)
                    before = self.ledger_state()
                    ok = record_disposition(self.store, self.disposition(
                        row, route_id=route, judgment=judgment,
                        delivery_event_id=delivery["event_id"],
                        revises=(row["history"][-1]["disposition_id"] if row["history"] else None),
                        reason="TEST 同任务 %s/%s" % (label, judgment)))
                    self.assertEqual(task, ok["task_id"])
                    after = self.first_hit(route_id=route)
                    self.assertEqual(JUDGMENTS[judgment], after["judgment_label"])
                    self.assertEqual(delivery["event_id"], after["evidence"]["delivery"]["event_id"])
                    self.assertIsNone(after["evidence"]["application"])
                    self.assertGreater(self.ledger_state()["events"], before["events"])
        # 旧无绑定历史（按 route_id 可归属）：同任务改判仍然合法。
        legacy_hit = self.first_hit(route_id="TEST-cell-single-r")
        hit_id = legacy_hit["hit"]["hit_id"]
        self.legacy_disposition("TEST-cell-single-r", single_task, "pending", "TEST 旧无绑定历史",
                                hit_id, first["task_id"], first["evidence_sha256"])
        kept = self.first_hit(route_id="TEST-cell-single-r")
        self.assertEqual(single_task, kept["task_id"])
        revised = record_disposition(self.store, self.disposition(
            kept, route_id="TEST-cell-single-r", judgment="not_applicable",
            delivery_event_id=single_delivery["event_id"],
            revises=kept["history"][-1]["disposition_id"], reason="TEST 旧历史同任务改判"))
        self.assertEqual(single_task, revised["task_id"])
        self.assertEqual(0, revised["legacy_history_unattributed"])
        self.assertEqual(0, self.count("memory_reuse"))
        self.assertEqual(0, self.event_count("memory.reuse_scored"))

    def bound_disposition(self, hit_route, hit_task, task_id, hit_id, candidate_id, sha256,
                          reason, judgment="pending", created_at=None):
        """落一条带绑定列的历史结论（可刻意让绑定列与任何命中都对不上）。"""
        from xiaoba_agentos.experience_workflow import digest
        core = {"version": 1, "hit_id": hit_id, "candidate_id": candidate_id,
                "candidate_sha256": sha256, "hit_route_id": hit_route, "hit_task_id": hit_task,
                "task_id": task_id, "judgment": judgment, "checked_by": "TEST-bound-executor",
                "reason": reason, "missing_conditions": [], "verification_task_id": None,
                "application_id": None, "delivery_event_id": None}
        value = dict(core, disposition_id=digest(core), route_id=hit_route, revises=None,
                     counts_as_formal_reuse=False, normal_retrieval=False)
        if created_at is None:
            with self.store.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                event_id = self.store._append_event_tx(conn, candidate_id,
                                                       "memory.advice_disposition_recorded", value)
            return dict(value, event_id=event_id)
        # 时间戳落在命中之前（导入／时钟不可靠形态）：仍按正式入口的哈希式落链。
        import hashlib
        import uuid
        event_id = str(uuid.uuid4())
        payload_json = json.dumps(value, ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":"))
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            last = conn.execute("SELECT event_hash FROM events ORDER BY sequence DESC LIMIT 1").fetchone()
            prev_hash = last[0] if last else "0" * 64
            material = "%s|%s|%s|%s|%s|%.6f" % (prev_hash, event_id, candidate_id,
                                                "memory.advice_disposition_recorded",
                                                payload_json, created_at)
            conn.execute("INSERT INTO events(event_id,task_id,event_type,payload_json,created_at,"
                         "prev_hash,event_hash) VALUES(?,?,?,?,?,?,?)",
                         (event_id, candidate_id, "memory.advice_disposition_recorded",
                          payload_json, created_at, prev_hash,
                          hashlib.sha256(material.encode()).hexdigest()))
        return dict(value, event_id=event_id)

    def test_bound_event_without_a_matching_hit_stays_unattributable(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        hit_id = hit_identity(suggestion)
        task_a, delivery_a = self.zero_application_task("bnd-a", "TEST-bnd-a", "TEST-bnd-a")
        task_other = self.store.submit("TEST orphan owner task", 1, snapshot={
            "task_purpose": "user_task",
            "experience_policy": {"version": 1, "kind": "method", "problem_key": AE_KEY}})
        self.store.complete_manually(task_other, "TEST orphan owner completed")
        # 命中一：显式绑定任务；命中二：纯路由（无任务、也派生不出任务）。
        record_hits(self.store, route_id="TEST-bnd-r1", task_id=task_a, suggestions=[suggestion])
        record_hits(self.store, route_id="TEST-bnd-r2", suggestions=[suggestion])
        orphan = self.bound_disposition(None, task_other, task_other, hit_id, c["task_id"],
                                        c["evidence_sha256"], "TEST 绑定列对不上任何命中")
        view = read_dispositions(self.store, candidate_id=c["task_id"])
        diagnosed = [problem for problem in view["problems"] if problem.get("event_id") == orphan["event_id"]]
        self.assertEqual(1, len(diagnosed), view["problems"])
        rows = {item["hit_binding"]["route_id"]: item for item in view["items"]}
        self.assertEqual({"TEST-bnd-r1", "TEST-bnd-r2"}, set(rows))
        for route in rows:
            self.assertNotIn(orphan["disposition_id"],
                             [entry["disposition_id"] for entry in rows[route]["history"]],
                             "对不上任何命中的绑定列被错归到 " + route)
            self.assertIsNone(rows[route]["judgment"])
        before = self.ledger_state()
        # 两条命中都拿不出可靠归属时，不得靠孤立事件抢绑；带证据的写也因归属未定被拦。
        with self.assertRaisesRegex(ValueError, "cannot be attributed to this hit"):
            record_disposition(self.store, self.disposition(
                rows["TEST-bnd-r2"], route_id="TEST-bnd-r2", judgment="pending",
                reason="TEST 空归属抢绑"))
        self.assertEqual(before, self.ledger_state())
        # 已显式绑定任务的命中照常可核对，不受孤立事件影响。
        ok = record_disposition(self.store, self.disposition(
            rows["TEST-bnd-r1"], route_id="TEST-bnd-r1", judgment="pending",
            delivery_event_id=delivery_a["event_id"], reason="TEST 本命中自己的结论"))
        self.assertEqual(task_a, ok["task_id"])
        self.assertEqual(1, ok["legacy_history_unattributed"])

    def test_task_only_binding_lands_on_the_right_hit_only(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        hit_id = hit_identity(suggestion)
        task_one, _ = self.zero_application_task("slot-1", "TEST-slot-1", "TEST-slot-1")
        task_two, delivery_two = self.zero_application_task("slot-2", "TEST-slot-r2", "TEST-slot-2")
        # 命中一有显式任务；命中二是纯路由，但它的路由派生出 task_two。
        record_hits(self.store, route_id="TEST-slot-r1", task_id=task_one, suggestions=[suggestion])
        record_hits(self.store, route_id="TEST-slot-r2", suggestions=[suggestion])
        event = self.bound_disposition(None, task_two, task_two, hit_id, c["task_id"],
                                       c["evidence_sha256"], "TEST 只带任务列的绑定")
        view = read_dispositions(self.store, candidate_id=c["task_id"])
        rows = {item["hit_binding"]["route_id"]: item for item in view["items"]}
        self.assertIn(event["disposition_id"],
                      [entry["disposition_id"] for entry in rows["TEST-slot-r2"]["history"]])
        self.assertEqual([], rows["TEST-slot-r1"]["history"], "跨命中串绑")
        self.assertIsNone(rows["TEST-slot-r1"]["judgment"])
        self.assertEqual(task_two, rows["TEST-slot-r2"]["task_id"])
        self.assertEqual([], [problem for problem in view["problems"]
                              if problem.get("event_id") == event["event_id"]])
        # 归属已确立的命中改判换任务照样被拦；同任务改判可写。
        before = self.ledger_state()
        with self.assertRaisesRegex(ValueError, "处置证据与命中实际绑定的任务不一致"):
            record_disposition(self.store, self.disposition(
                rows["TEST-slot-r2"], route_id="TEST-slot-r2", judgment="pending",
                delivery_event_id=record_delivery(self.store, self.delivery(
                    message_id="TEST-slot-cross", real_task_id=task_one,
                    artifact=self.single_artifact_of("zero-app-slot-1", "product-slot-1.txt"),
                    real_task={"id": task_one, "workspace": str(self.root / "zero-app-slot-1"),
                               "problem_key": AE_KEY, "task_type": "TEST ordinary",
                               "description": "TEST slot one", "authorization_ref": "TEST slot one"},
                    delivery_record=self.file_in(self.root / "zero-app-slot-1", "delivery-slot-1.md",
                                                 "TEST slot one acceptance")))["event_id"],
                reason="TEST 串到另一条任务"))
        self.assertEqual(before, self.ledger_state())
        revised = record_disposition(self.store, self.disposition(
            rows["TEST-slot-r2"], route_id="TEST-slot-r2", judgment="not_applicable",
            delivery_event_id=delivery_two["event_id"], revises=event["disposition_id"],
            reason="TEST 同任务改判"))
        self.assertEqual(task_two, revised["task_id"])

    def test_route_with_several_derived_tasks_keeps_reliable_attribution(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        hit_id = hit_identity(suggestion)
        # 情形一：命中事件本身就带着明确任务绑定 → 同路由后来再派生任务也不影响写。
        bound_task, bound_delivery = self.zero_application_task("mt-1", "TEST-mt-shared", "TEST-mt-1")
        record_hits(self.store, route_id="TEST-mt-shared", task_id=bound_task, suggestions=[suggestion])
        second_task, _ = self.zero_application_task("mt-2", "TEST-mt-shared", "TEST-mt-2")
        row = self.first_hit(route_id="TEST-mt-shared")
        ok = record_disposition(self.store, self.disposition(
            row, route_id="TEST-mt-shared", judgment="pending",
            delivery_event_id=bound_delivery["event_id"], reason="TEST 自带绑定优先"))
        self.assertEqual(bound_task, ok["task_id"])
        # 情形二：纯路由命中先由交付确立归属，之后同路由再多派生一个任务。
        solo_task, solo_delivery = self.zero_application_task("mt-3", "TEST-mt-late", "TEST-mt-3")
        record_hits(self.store, route_id="TEST-mt-late", suggestions=[suggestion])
        early = self.first_hit(route_id="TEST-mt-late")
        established = record_disposition(self.store, self.disposition(
            early, route_id="TEST-mt-late", judgment="pending",
            delivery_event_id=solo_delivery["event_id"], reason="TEST 先确立归属"))
        later_task, _ = self.zero_application_task("mt-4", "TEST-mt-late", "TEST-mt-4")
        self.assertEqual(solo_task, established["task_id"])
        revised = record_disposition(self.store, self.disposition(
            self.first_hit(route_id="TEST-mt-late"), route_id="TEST-mt-late",
            judgment="not_applicable", delivery_event_id=solo_delivery["event_id"],
            revises=established["disposition_id"], reason="TEST 路由多派生后同任务改判"))
        self.assertEqual(solo_task, revised["task_id"])
        self.assertEqual(2, len(self.first_hit(route_id="TEST-mt-late")["history"]))
        # 两条派生任务谁都没被历史确立过的新命中：仍然拒绝在纯路由命中上写入。
        fresh = self.store.submit("TEST fresh shared route task", 1,
                                  route_decision_id="TEST-mt-fresh",
                                  snapshot={"task_purpose": "user_task",
                                            "experience_policy": {"version": 1, "kind": "method",
                                                                  "problem_key": AE_KEY}})
        self.store.complete_manually(fresh, "TEST fresh shared route completed")
        second_fresh_task, second_fresh_delivery = self.zero_application_task(
            "mt-5", "TEST-mt-fresh", "TEST-mt-5")
        record_hits(self.store, route_id="TEST-mt-fresh", suggestions=[suggestion])
        ambiguous = self.first_hit(route_id="TEST-mt-fresh")
        before = self.ledger_state()
        with self.assertRaisesRegex(ValueError, "hit route maps to several tasks"):
            record_disposition(self.store, self.disposition(
                ambiguous, route_id="TEST-mt-fresh", judgment="pending",
                reason="TEST 派生不唯一且无既有归属"))
        self.assertEqual(before, self.ledger_state())
        # 真正无法确定时拒写：不猜、不连坐同一路由上已有明确绑定的其他命中。
        recheck = self.ledger_state()
        self.assertEqual(before, recheck)
        self.assertTrue(self.store.verify_event_chain()["ok"])
        rows_after = read_dispositions(self.store, candidate_id=c["task_id"])["items"]
        fresh_rows = [item for item in rows_after if item["hit_binding"]["route_id"] == "TEST-mt-fresh"]
        self.assertEqual(1, len(fresh_rows), [item["hit_binding"] for item in rows_after])
        self.assertEqual([None], [item["judgment"] for item in fresh_rows])
        self.assertEqual(bound_task, [item["task_id"] for item in rows_after
                                      if item["hit_binding"]["route_id"] == "TEST-mt-shared"][0])
        self.assertEqual(solo_task, [item["task_id"] for item in rows_after
                                     if item["hit_binding"]["route_id"] == "TEST-mt-late"][0])
        self.assertEqual(0, self.count("memory_reuse"))

    def test_two_plausible_hits_are_never_resolved_by_guessing(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        hit_id = hit_identity(suggestion)
        # 同一个任务既能以「带任务、无路由」的命中登记，也能被另一条纯路由命中派生出来。
        task_x, delivery_x = self.zero_application_task("amb-x", "TEST-amb-route", "TEST-amb-x")
        record_hits(self.store, task_id=task_x, suggestions=[suggestion])
        record_hits(self.store, route_id="TEST-amb-route", suggestions=[suggestion])
        event = self.bound_disposition(None, task_x, task_x, hit_id, c["task_id"],
                                       c["evidence_sha256"], "TEST 两条命中都合理")
        view = read_dispositions(self.store, candidate_id=c["task_id"])
        rows = [item for item in view["items"] if item["hit"]["hit_id"] == hit_id]
        self.assertEqual(2, len(rows), [item["hit_binding"] for item in rows])
        for item in rows:
            self.assertEqual([], [entry["disposition_id"] for entry in item["history"]],
                             "多解时不得把旧回执静默塞给某一条命中")
        diagnosed = [problem for problem in view["problems"] if problem.get("event_id") == event["event_id"]]
        self.assertEqual(1, len(diagnosed), view["problems"])
        self.assertEqual(2, diagnosed[0].get("match_count"), diagnosed)
        # 本命中的可靠归属来自命中自己的派生任务时，仍可正常写入，且不会继承那条多解旧回执。
        routed = [item for item in rows if item["hit_binding"]["route_id"] == "TEST-amb-route"][0]
        self.assertEqual(task_x, routed["task_id"])
        # 两条命中共享同一 hit_id：写结论必须显式指认是哪一条。
        before = self.ledger_state()
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            record_disposition(self.store, self.disposition(
                routed, judgment="pending", delivery_event_id=delivery_x["event_id"],
                reason="TEST 不带选择器"))
        self.assertEqual(before, self.ledger_state())
        written = record_disposition(self.store, self.disposition(
            routed, route_id="TEST-amb-route", judgment="pending",
            delivery_event_id=delivery_x["event_id"], reason="TEST 派生归属下的写入"))
        self.assertEqual(task_x, written["task_id"])
        after = self.first_hit(route_id="TEST-amb-route")
        self.assertEqual(1, len(after["history"]))
        self.assertEqual(written["disposition_id"], after["history"][-1]["disposition_id"])
        self.assertEqual(0, self.count("memory_reuse"))

    def test_legacy_attribution_survives_later_route_derivation(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        hit_id = hit_identity(suggestion)
        route = "TEST-grow-route"
        task_a, delivery_a = self.zero_application_task("grow-a", route, "TEST-grow-a")
        record_hits(self.store, route_id=route, suggestions=[suggestion])
        row = self.first_hit(route_id=route)
        self.assertEqual([], row["history"])
        with self.store.read_only() as conn:
            raw = json.loads(conn.execute(
                "SELECT payload_json FROM events WHERE event_type=? AND "
                "json_extract(payload_json,'$.route_id')=?",
                ("memory.advice_hit_recorded", route)).fetchone()[0])
        self.assertIsNone(raw["task_id"], "命中事件本身没有任务绑定")
        # 旧回执只带任务绑定位；记录时该路由唯一派生 A，因此可靠归于这条命中。
        event = self.bound_disposition(None, task_a, task_a, hit_id, c["task_id"],
                                       c["evidence_sha256"], "TEST 当时唯一派生 A", judgment="pending")
        kept = self.first_hit(route_id=route)
        self.assertEqual([event["disposition_id"]],
                         [entry["disposition_id"] for entry in kept["history"]])
        self.assertEqual(task_a, kept["task_id"])
        self.assertEqual([], [problem for problem in
                              read_dispositions(self.store, candidate_id=c["task_id"])["problems"]
                              if "cannot be attributed" in str(problem.get("reason") or "")])
        # 该路由后来又派生出任务 B：已确立的归属和历史都不得丢失。
        task_b, delivery_b = self.zero_application_task("grow-b", route, "TEST-grow-b")
        after_b = self.first_hit(route_id=route)
        self.assertEqual(task_a, after_b["task_id"], "后来派生的任务顶掉了已确立归属")
        self.assertEqual(1, len(after_b["history"]))
        before = self.ledger_state()
        # 跨任务改判仍然被拦：新派生的任务不能借用旧归属。
        with self.assertRaisesRegex(ValueError, "处置证据与命中实际绑定的任务不一致"):
            record_disposition(self.store, self.disposition(
                after_b, route_id=route, judgment="pending",
                delivery_event_id=delivery_b["event_id"],
                revises=event["disposition_id"], reason="TEST 借用后派生任务改绑"))
        self.assertEqual(before, self.ledger_state())
        # 同任务改判合法，且重放幂等。
        revised = record_disposition(self.store, self.disposition(
            after_b, route_id=route, judgment="not_applicable",
            delivery_event_id=delivery_a["event_id"], revises=event["disposition_id"],
            reason="TEST 同任务改判"))
        self.assertEqual(task_a, revised["task_id"])
        replay_state = self.ledger_state()
        retry = self.disposition(
            after_b, route_id=route, judgment="not_applicable",
            delivery_event_id=delivery_a["event_id"], revises=revised["revises"],
            reason="TEST 同任务改判")
        with self.assertRaisesRegex(ValueError, "revises"):
            record_disposition(self.store, dict(retry, revises=revised["disposition_id"]))
        replay = record_disposition(self.store, retry)
        self.assertTrue(replay["idempotent"])
        self.assertEqual(replay_state, self.ledger_state())
        final = self.first_hit(route_id=route)
        self.assertEqual(2, len(final["history"]))
        self.assertEqual("not_applicable", final["judgment"])
        self.assertEqual(task_a, final["task_id"])
        self.assertEqual(0, self.count("memory_reuse"))
        self.assertEqual(0, self.event_count("memory.reuse_scored"))

    def test_unrecoverable_timing_never_guesses_but_leaves_hits_usable(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        hit_id = hit_identity(suggestion)
        task_a, delivery_a = self.zero_application_task("time-a", "TEST-time-route", "TEST-time-a")
        record_hits(self.store, route_id="TEST-time-route", task_id=task_a, suggestions=[suggestion])
        # 旧回执的时间戳落在命中登记之前：当时状态无法恢复，不许猜归属。
        event = self.bound_disposition(None, task_a, task_a, hit_id, c["task_id"],
                                       c["evidence_sha256"], "TEST 时序不可恢复", created_at=1.0)
        view = read_dispositions(self.store, candidate_id=c["task_id"])
        self.assertIn(event["event_id"], [problem.get("event_id") for problem in view["problems"]])
        row = self.first_hit(route_id="TEST-time-route")
        self.assertEqual([], [entry["disposition_id"] for entry in row["history"]])
        self.assertTrue(self.store.verify_event_chain()["ok"])
        before = self.ledger_state()
        # 也不能拿它当改判依据。
        with self.assertRaisesRegex(ValueError, "revises does not name a current judgment"):
            record_disposition(self.store, self.disposition(
                row, route_id="TEST-time-route", judgment="not_applicable",
                delivery_event_id=delivery_a["event_id"], revises=event["disposition_id"],
                reason="TEST 借不可归属旧回执改判"))
        self.assertEqual(before, self.ledger_state())
        # 命中自带任务绑定，仍可独立写自己的结论并且幂等重放。
        written = record_disposition(self.store, self.disposition(
            row, route_id="TEST-time-route", judgment="pending",
            delivery_event_id=delivery_a["event_id"], reason="TEST 自带绑定的合法写入"))
        after = self.ledger_state()
        self.assertEqual(before["events"] + 1, after["events"])
        self.assertNotEqual(before["head"], after["head"])
        self.assertEqual(task_a, written["task_id"])
        retry = self.disposition(row, route_id="TEST-time-route", judgment="pending",
                                 delivery_event_id=delivery_a["event_id"], reason="TEST 自带绑定的合法写入")
        with self.assertRaisesRegex(ValueError, "revises"):
            record_disposition(self.store, dict(retry, revises=written["disposition_id"]))
        replay = record_disposition(self.store, retry)
        self.assertTrue(replay["idempotent"])
        self.assertEqual(after, self.ledger_state())
        self.assertIn(after["head"], [replay["event_chain_head"]])
        final = self.first_hit(route_id="TEST-time-route")
        self.assertEqual([written["disposition_id"]],
                         [entry["disposition_id"] for entry in final["history"]])
        self.assertIn(event["event_id"], [problem.get("event_id") for problem in
                                          read_dispositions(self.store, candidate_id=c["task_id"])["problems"]],
                      "合法写入不得收编不可归属的旧回执")
        self.assertEqual(0, self.count("memory_reuse"))

    def backdate_task(self, task_id, created_at):
        with self.store.connect() as conn:
            conn.execute("UPDATE tasks SET created_at=? WHERE id=?", (created_at, task_id))

    def test_event_predating_the_only_hit_is_diagnosed_not_guessed(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        hit_id = hit_identity(suggestion)
        task_a, delivery_a = self.zero_application_task("pre-a", "TEST-pre-route", "TEST-pre-a")
        record_hits(self.store, route_id="TEST-pre-route", suggestions=[suggestion])
        # 无绑定列的旧事件，时间戳早于唯一命中：链位序与壁钟互相矛盾，先后不可重建。
        event = self.legacy_disposition("TEST-pre-route", task_a, "pending", "TEST 时序不可重建",
                                        hit_id, c["task_id"], c["evidence_sha256"],
                                        with_route=False, with_task=False)
        self.backdate_disposition_event(event["event_id"], 1.0)
        view = read_dispositions(self.store, candidate_id=c["task_id"])
        diagnosed = [problem for problem in view["problems"] if problem.get("event_id") == event["event_id"]]
        self.assertEqual(1, len(diagnosed), view["problems"])
        self.assertEqual("unrecoverable-ordering", diagnosed[0]["attribution"])
        row = self.first_hit(route_id="TEST-pre-route")
        self.assertEqual([], [entry["disposition_id"] for entry in row["history"]])
        before = self.ledger_state()
        # 也不得被当成改判依据。
        with self.assertRaisesRegex(ValueError, "revises does not name a current judgment"):
            record_disposition(self.store, self.disposition(
                row, route_id="TEST-pre-route", judgment="not_applicable",
                delivery_event_id=delivery_a["event_id"], revises=event["disposition_id"],
                reason="TEST 借不可归属旧回执改判"))
        self.assertEqual(before, self.ledger_state())
        self.assertTrue(self.store.verify_event_chain()["ok"])

    def backdate_disposition_event(self, event_id, created_at):
        """只改这条历史事件的时间戳，并按同样的哈希式重建链（测试用注入形态）。"""
        import hashlib
        with self.store.connect() as conn:
            rows = conn.execute("SELECT * FROM events ORDER BY sequence").fetchall()
            previous = "0" * 64
            for row in rows:
                stamp = created_at if row["event_id"] == event_id else row["created_at"]
                material = "%s|%s|%s|%s|%s|%.6f" % (
                    previous, row["event_id"], row["task_id"] or "", row["event_type"],
                    row["payload_json"], stamp)
                new_hash = hashlib.sha256(material.encode()).hexdigest()
                conn.execute("UPDATE events SET prev_hash=?,event_hash=?,created_at=? WHERE sequence=?",
                             (previous, new_hash, stamp, row["sequence"]))
                previous = new_hash

    def test_contradicting_legacy_event_never_attaches_and_hit_stays_writable(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        hit_id = hit_identity(suggestion)
        task_a, delivery_a = self.zero_application_task("con-a", "TEST-con-route", "TEST-con-a")
        task_b, _ = self.zero_application_task("con-b", "TEST-con-other", "TEST-con-b")
        record_hits(self.store, route_id="TEST-con-route", suggestions=[suggestion])
        event = self.legacy_disposition("TEST-con-other", task_b, "pending", "TEST 自带矛盾路由",
                                        hit_id, c["task_id"], c["evidence_sha256"])
        view = read_dispositions(self.store, candidate_id=c["task_id"])
        diagnosed = [problem for problem in view["problems"] if problem.get("event_id") == event["event_id"]]
        self.assertEqual(1, len(diagnosed), view["problems"])
        self.assertEqual(0, diagnosed[0]["match_count"])
        row = self.first_hit(route_id="TEST-con-route")
        self.assertEqual([], [entry["disposition_id"] for entry in row["history"]])
        # 本命中自己的合法写入照常成立，且不会收编那条矛盾历史。
        written = record_disposition(self.store, self.disposition(
            row, route_id="TEST-con-route", judgment="pending",
            delivery_event_id=delivery_a["event_id"], reason="TEST 本命中自己的结论"))
        self.assertEqual(task_a, written["task_id"])
        after = self.first_hit(route_id="TEST-con-route")
        self.assertEqual([written["disposition_id"]],
                         [entry["disposition_id"] for entry in after["history"]])
        self.assertEqual(1, len([problem for problem in
                                 read_dispositions(self.store, candidate_id=c["task_id"])["problems"]
                                 if problem.get("event_id") == event["event_id"]]))

    def test_direct_route_first_binding_is_readable_and_replay_is_idempotent(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        task_a, delivery_a = self.zero_application_task("direct-a") \
            if False else self.zero_application_task("direct-a", "TEST-direct-elsewhere", "TEST-direct-a")
        record_hits(self.store, route_id="TEST-direct-route", suggestions=[suggestion])
        row = self.first_hit(route_id="TEST-direct-route")
        receipt = self.disposition(row, route_id="TEST-direct-route", judgment="pending",
                                   delivery_event_id=delivery_a["event_id"],
                                   reason="TEST 直答首次绑定任务")
        first = record_disposition(self.store, receipt)
        self.assertEqual(task_a, first["task_id"])
        state = self.ledger_state()
        replay = record_disposition(self.store, receipt)
        self.assertTrue(replay["idempotent"])
        self.assertEqual(first["disposition_id"], replay["disposition_id"])
        self.assertEqual(state, self.ledger_state())
        viewed = self.first_hit(route_id="TEST-direct-route")
        self.assertEqual([first["disposition_id"]],
                         [entry["disposition_id"] for entry in viewed["history"]])
        self.assertEqual(task_a, viewed["task_id"])
        revised = record_disposition(self.store, self.disposition(
            viewed, route_id="TEST-direct-route", judgment="not_applicable",
            delivery_event_id=delivery_a["event_id"], revises=first["disposition_id"],
            reason="TEST 同任务改判"))
        self.assertEqual(task_a, revised["task_id"])
        self.assertEqual(2, len(self.first_hit(route_id="TEST-direct-route")["history"]))

    def test_task_bound_and_route_hit_coexistence_keeps_writes_addressable(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        task_a, delivery_a = self.zero_application_task("co-a", "TEST-co-route", "TEST-co-a")
        record_hits(self.store, route_id="TEST-co-route", suggestions=[suggestion])
        record_hits(self.store, route_id=None, task_id=task_a, suggestions=[suggestion])
        view = read_dispositions(self.store, candidate_id=c["task_id"])
        self.assertEqual(2, len(view["items"]), view["items"])
        bound = [item for item in view["items"] if item["hit_binding"]["task_id"] == task_a][0]
        written = record_disposition(self.store, self.disposition(
            bound, task_id=task_a, judgment="pending", delivery_event_id=delivery_a["event_id"],
            reason="TEST 任务型命中写入"))
        self.assertEqual(task_a, written["task_id"])
        state = self.ledger_state()
        replay = record_disposition(self.store, self.disposition(
            bound, task_id=task_a, judgment="pending", delivery_event_id=delivery_a["event_id"],
            reason="TEST 任务型命中写入"))
        self.assertTrue(replay["idempotent"])
        self.assertEqual(state, self.ledger_state())
        after = [item for item in read_dispositions(self.store, candidate_id=c["task_id"])["items"]
                 if item["hit_binding"]["task_id"] == task_a][0]
        self.assertEqual([written["disposition_id"]],
                         [entry["disposition_id"] for entry in after["history"]])
        revised = record_disposition(self.store, self.disposition(
            after, task_id=task_a, judgment="not_applicable",
            delivery_event_id=delivery_a["event_id"], revises=written["disposition_id"],
            reason="TEST 任务型命中改判"))
        self.assertEqual(task_a, revised["task_id"])
        self.assertEqual(2, len([item for item in
                                 read_dispositions(self.store, candidate_id=c["task_id"])["items"]
                                 if item["hit_binding"]["task_id"] == task_a][0]["history"]))

    def test_clock_rollback_on_later_task_keeps_established_attribution(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        task_a, delivery_a = self.zero_application_task("rb-a", "TEST-rb-route", "TEST-rb-a")
        record_hits(self.store, route_id="TEST-rb-route", suggestions=[suggestion])
        row = self.first_hit(route_id="TEST-rb-route")
        first = record_disposition(self.store, self.disposition(
            row, route_id="TEST-rb-route", judgment="pending",
            delivery_event_id=delivery_a["event_id"], reason="TEST 先确立 A"))
        self.assertEqual(task_a, first["task_id"])
        # 后来派生 B，并把 B 的时间戳改到结论之前（模拟系统时钟回拨）。
        task_b, _ = self.zero_application_task("rb-b", "TEST-rb-route", "TEST-rb-b")
        self.backdate_task(task_b, 1.0)
        kept = self.first_hit(route_id="TEST-rb-route")
        self.assertEqual(task_a, kept["task_id"])
        self.assertEqual(1, len(kept["history"]))
        revised = record_disposition(self.store, self.disposition(
            kept, route_id="TEST-rb-route", judgment="not_applicable",
            delivery_event_id=delivery_a["event_id"], revises=first["disposition_id"],
            reason="TEST 时钟回拨后的同任务改判"))
        self.assertEqual(task_a, revised["task_id"])
        self.assertEqual(2, len(self.first_hit(route_id="TEST-rb-route")["history"]))

    def test_later_route_may_own_its_task_when_legacy_event_already_has_an_owner(self):
        """r9-B3 口径：旧结论在链上已可靠归于原命中时，后来的命中仍可核对并绑定自己的任务；
        原命中的归属、历史与按任务查询都不得被顶掉（不再是 r6 的一律封锁）。"""
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        hit_id = hit_identity(suggestion)
        task_a, delivery_a = self.zero_application_task("late-a", "TEST-late-own-a", "TEST-late-own-a")
        task_b, delivery_b = self.zero_application_task("late-b", "TEST-late-own-b", "TEST-late-own-b")
        record_hits(self.store, route_id="TEST-late-own-a", suggestions=[suggestion])
        legacy = self.legacy_disposition(None, task_a, "pending", "TEST 当时唯一命中 A",
                                        hit_id, c["task_id"], c["evidence_sha256"])
        record_hits(self.store, route_id="TEST-late-own-b", suggestions=[suggestion])
        origin = self.first_hit(route_id="TEST-late-own-a")
        self.assertEqual([legacy["disposition_id"]],
                         [entry["disposition_id"] for entry in origin["history"]])
        self.assertEqual(task_a, origin["task_id"])
        self.assertEqual([], [problem for problem in
                              read_dispositions(self.store, candidate_id=c["task_id"])["problems"]
                              if problem.get("event_id") == legacy["event_id"]])
        newer = self.first_hit(route_id="TEST-late-own-b")
        written = record_disposition(self.store, self.disposition(
            newer, route_id="TEST-late-own-b", judgment="pending",
            delivery_event_id=delivery_b["event_id"], reason="TEST 后来的命中绑自己的任务"))
        self.assertEqual(task_b, written["task_id"])
        kept = self.first_hit(route_id="TEST-late-own-a")
        self.assertEqual(task_a, kept["task_id"])
        self.assertEqual([legacy["disposition_id"]],
                         [entry["disposition_id"] for entry in kept["history"]])
        self.assertEqual(["TEST-late-own-a"], [item["hit_binding"]["route_id"] for item in
                                               read_dispositions(self.store, task_id=task_a)["items"]])
        self.assertEqual(["TEST-late-own-b"], [item["hit_binding"]["route_id"] for item in
                                               read_dispositions(self.store, task_id=task_b)["items"]])
        # 跨任务改判仍然被拦：后来的命中不得借用原任务证据，反之亦然。
        before = self.ledger_state()
        with self.assertRaisesRegex(ValueError, "处置证据与命中实际绑定的任务不一致"):
            record_disposition(self.store, self.disposition(
                self.first_hit(route_id="TEST-late-own-b"), route_id="TEST-late-own-b",
                judgment="not_applicable", delivery_event_id=delivery_a["event_id"],
                revises=written["disposition_id"], reason="TEST 借用原命中任务"))
        self.assertEqual(before, self.ledger_state())
        self.assertEqual(0, self.count("memory_reuse"))

    def legacy_hit_event(self, candidate, route_id, task_id, hit_id, sha256=None, created_at=None):
        """按旧库形态补一条同时带路由与任务的命中事件（现行入口写不出这种形状）。"""
        import hashlib
        import uuid
        value = {"version": 1, "hit_id": hit_id, "candidate_id": candidate["task_id"],
                 "candidate_sha256": sha256 or candidate["evidence_sha256"],
                 "delivery_review_id": "TEST-legacy-review", "problem_key": AE_KEY,
                 "match_basis": "keywords", "match_reason": "TEST 旧命中形态",
                 "matched_keywords": ["字幕"], "negated_keywords": [], "missing_conditions": [],
                 "classification": "pending_candidate", "validation_state": "awaiting_trial",
                 "route_id": route_id, "task_id": task_id, "message_id": None,
                 "normal_retrieval": False, "counts_as_formal_reuse": False}
        stamp = created_at if created_at is not None else __import__("time").time()
        event_id = str(uuid.uuid4())
        payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            last = conn.execute("SELECT event_hash FROM events ORDER BY sequence DESC LIMIT 1").fetchone()
            prev = last[0] if last else "0" * 64
            material = "%s|%s|%s|%s|%s|%.6f" % (prev, event_id, candidate["task_id"],
                                                "memory.advice_hit_recorded", payload, stamp)
            conn.execute("INSERT INTO events(event_id,task_id,event_type,payload_json,created_at,"
                         "prev_hash,event_hash) VALUES(?,?,?,?,?,?,?)",
                         (event_id, candidate["task_id"], "memory.advice_hit_recorded", payload,
                          stamp, prev, hashlib.sha256(material.encode()).hexdigest()))
        return dict(value, event_id=event_id)

    def test_hit_with_both_route_and_task_never_borrow_route_derived_other_task(self):
        """AGY-M1：命中已经写明任务 B 时，同路由当时唯一派生的 A 的旧结论不得挂到它身上。"""
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        task_a, _ = self.zero_application_task("m1-a", "TEST-m1-route", "TEST-m1-a")
        task_b, _ = self.zero_application_task("m1-b", "TEST-m1-other", "TEST-m1-b")
        record_hits(self.store, route_id=None, task_id=task_b, suggestions=[suggestion])
        self.legacy_hit_event(c, "TEST-m1-route", task_b,
                              hit_identity(suggestion))  # 旧库形态：同时带路由与任务 B
        event = self.bound_disposition(None, task_a, task_a, hit_identity(suggestion),
                                       c["task_id"], c["evidence_sha256"], "TEST A 的无路由旧回执")
        view = read_dispositions(self.store, candidate_id=c["task_id"])
        for item in view["items"]:
            self.assertNotIn(event["disposition_id"],
                             [entry["disposition_id"] for entry in item["history"]],
                             "任务 B 的命中借用了任务 A 的旧结论")
            self.assertNotEqual(task_a, item["task_id"])
        diagnosed = [problem for problem in view["problems"] if problem.get("event_id") == event["event_id"]]
        self.assertEqual(1, len(diagnosed), view["problems"])
        self.assertEqual(0, diagnosed[0]["match_count"])
        self.assertTrue(self.store.verify_event_chain()["ok"])

    def test_r17_cli_legacy_current_retry_and_return_to_previous_content(self):
        from xiaoba_agentos.experience_workflow import digest

        c = self.authored()
        route = "TEST-r17"
        task, delivery = self.zero_application_task("r17", route, "TEST-r17")
        suggestion = self.suggestion_for_second_task(c)
        record_hits(self.store, route_id=route, suggestions=[suggestion])
        row = self.first_hit(route_id=route)
        foreign_route = "TEST-r17-other"
        record_hits(self.store, route_id=foreign_route, suggestions=[suggestion])
        foreign = record_disposition(self.store, self.disposition(row, route_id=foreign_route))

        def state():
            with self.store.read_only() as conn:
                raw = [tuple(r) for r in conn.execute(
                    "SELECT event_id, payload_json, event_hash FROM events WHERE event_type IN (?,?) "
                    "ORDER BY sequence", ("memory.advice_hit_recorded", "memory.advice_disposition_recorded"))]
            return (self.ledger_state(), raw, self.count("memory_reuse"),
                    read_dispositions(self.store, candidate_id=c["task_id"]),
                    read_dispositions(self.store, route_id=route),
                    read_dispositions(self.store, task_id=task))

        def submit(request, *, blocked=False):
            code, result = _run_cli(["--config", str(self.cfg.path), "memory-advice-record",
                                     "--receipt", self.receipt("r17", request)])
            self.assertEqual(1 if blocked else 0, code, result)
            if blocked:
                self.assertEqual("blocked", result["status"])
                self.assertFalse({"event_id", "disposition_id", "idempotent"} & result.keys())
            return result

        def check_current(request, old):
            before = state()
            replay = submit(request)
            self.assertTrue(replay["idempotent"])
            for key in ("event_id", "disposition_id", "revises"):
                self.assertEqual(old.get(key), replay.get(key))
            self.assertEqual(before[0]["head"], replay["event_chain_head"])
            for ref in {None, old["disposition_id"], foreign["disposition_id"], "unknown"} - {old.get("revises")}:
                wrong = dict(request, revises=ref)
                if ref is None:
                    wrong.pop("revises")
                submit(wrong, blocked=True)
            self.assertEqual(before, state())

        # 旧首条缺父引用、条件及可选证据字段。真实旧摘要也不含命中锚点。
        first = self.disposition(row, route_id=route, reason="TEST old A")
        old = dict(first, task_id=task, candidate_sha256=c["evidence_sha256"])
        old["disposition_id"] = digest(old)
        with self.store.connect() as conn:
            old["event_id"] = self.store._append_event_tx(
                conn, c["task_id"], "memory.advice_disposition_recorded", old)
        check_current(dict(first, missing_conditions=[], delivery_event_id=None), old)

        second = self.legacy_disposition(route, task, "pending", "TEST old B", hit_identity(suggestion),
                                         c["task_id"], c["evidence_sha256"], scoped=True,
                                         delivery_event_id=delivery["event_id"], missing_conditions=["TEST confirm"],
                                         revises=old["disposition_id"])
        value = dict(first, reason=second["reason"], checked_by=second["checked_by"],
                     delivery_event_id=delivery["event_id"], missing_conditions=["TEST confirm"],
                     revises=old["disposition_id"])
        check_current(value, second)
        before = state()
        for change in ({"delivery_event_id": None}, {"checked_by": "TEST other"},
                       {"missing_conditions": []}, {"judgment": "not_applicable"}):
            submit(dict(value, **change), blocked=True)
        self.assertEqual(before, state())
        # B → A → B。两次都是改判，不得把旧历史的相同正文当成现行重放。
        a = dict(first, revises=second["disposition_id"])
        new_a = submit(a)
        self.assertFalse(new_a["idempotent"])
        self.assertNotEqual(old["disposition_id"], new_a["disposition_id"])
        check_current(a, new_a)
        b = dict(value, revises=new_a["disposition_id"])
        new_b = submit(b)
        self.assertFalse(new_b["idempotent"])
        check_current(b, new_b)
        submit(value, blocked=True)
        self.assertEqual([x["disposition_id"] for x in (old, second, new_a, new_b)],
                         [x["disposition_id"] for x in self.first_hit(route_id=route)["history"]])

    def test_r17_legacy_retry_keeps_task_and_requires_valid_evidence(self):
        c = self.authored()
        suggestion = self.suggestion_for_second_task(c)
        task, delivery = self.zero_application_task("r17-a", "TEST-source", "TEST-r17-a")
        other, wrong = self.zero_application_task("r17-b", "TEST-other", "TEST-r17-b")
        record_hits(self.store, task_id=task, suggestions=[suggestion])
        row = self.first_hit(task_id=task)
        old = self.legacy_disposition(None, task, "pending", "TEST task", hit_identity(suggestion),
                                      c["task_id"], c["evidence_sha256"], with_task=False,
                                      hit_task_id=task, delivery_event_id=delivery["event_id"])
        request = self.disposition(row, task_id=task, reason=old["reason"], checked_by=old["checked_by"],
                                   delivery_event_id=delivery["event_id"])
        before = self.ledger_state()
        retry = record_disposition(self.store, request)
        self.assertEqual(old["event_id"], retry["event_id"])
        self.assertTrue(retry["idempotent"])
        for change in ({"task_id": other}, {"delivery_event_id": wrong["event_id"]},
                       {"revises": old["disposition_id"]}):
            with self.assertRaises(ValueError):
                record_disposition(self.store, dict(request, **change))
        self.assertEqual(before, self.ledger_state())

    def test_r17_legacy_delivery_only_retry_uses_verified_unique_application(self):
        c = self.authored()
        route = self.intake(AE_VERBATIM, "TEST-r17-delivery")["route_id"]
        row = self.first_hit(route_id=route)
        value = self.application(c)
        value["real_task"]["problem_key"] = AE_KEY
        app = record_application(self.store, value)
        delivery = record_delivery(self.store, self.delivery())
        old = self.legacy_disposition(route, self.real_task_id, "applicable", "TEST delivery only",
                                      row["hit"]["hit_id"], c["task_id"], c["evidence_sha256"],
                                      delivery_event_id=delivery["event_id"])
        request = self.disposition(row, route_id=route, checked_by=old["checked_by"],
                                   reason=old["reason"], judgment="applicable",
                                   delivery_event_id=delivery["event_id"])
        before = self.ledger_state()
        for receipt in (request, dict(request, application_id=app["application_id"])):
            retry = record_disposition(self.store, receipt)
            self.assertEqual(old["event_id"], retry["event_id"])
            self.assertEqual(old["disposition_id"], retry["disposition_id"])
            self.assertTrue(retry["idempotent"])
            with self.assertRaises(ValueError):
                record_disposition(self.store, dict(receipt, revises=old["disposition_id"]))
        with self.assertRaises(ValueError):
            record_disposition(self.store, dict(request, application_id="TEST-unknown"))
        self.assertEqual(before, self.ledger_state())

    def test_r17_same_digest_different_content_remains_blocked(self):
        c = self.authored()
        route = "TEST-r17-collision"
        record_hits(self.store, route_id=route, suggestions=[self.suggestion_for_second_task(c)])
        request = self.disposition(self.first_hit(route_id=route), route_id=route)
        saved = record_disposition(self.store, request)
        before = self.ledger_state()
        with patch("xiaoba_agentos.experience_workflow.digest", return_value=saved["disposition_id"]):
            for ref in (None, saved["disposition_id"]):
                with self.assertRaises(ValueError):
                    record_disposition(self.store, dict(request, reason="TEST different", revises=ref))
        self.assertEqual(before, self.ledger_state())

    def test_r16_cli_retry_requires_current_content_and_original_parent(self):
        c = self.authored()
        route = "TEST-r16"
        task, delivery = self.zero_application_task("r16", route, "TEST-r16")
        suggestion = self.suggestion_for_second_task(c)
        record_hits(self.store, route_id=route, suggestions=[suggestion])
        row = self.first_hit(route_id=route)
        other = "TEST-r16-other"
        record_hits(self.store, route_id=other, suggestions=[suggestion])
        foreign = record_disposition(self.store, self.disposition(row, route_id=other))

        def state():
            with self.store.read_only() as conn:
                raw = [tuple(r) for r in conn.execute(
                    "SELECT event_id, payload_json, event_hash FROM events WHERE event_type IN (?,?) "
                    "ORDER BY sequence", ("memory.advice_hit_recorded", "memory.advice_disposition_recorded"))]
            return (self.ledger_state(), raw, self.count("memory_reuse"),
                    read_dispositions(self.store, candidate_id=c["task_id"]),
                    read_dispositions(self.store, route_id=route),
                    read_dispositions(self.store, task_id=task))

        def submit(request, *, blocked=False):
            code, result = _run_cli(["--config", str(self.cfg.path), "memory-advice-record",
                                     "--receipt", self.receipt("r16", request)])
            self.assertEqual(1 if blocked else 0, code, result)
            if blocked:
                self.assertEqual("blocked", result["status"])
                self.assertNotIn("idempotent", result)
            return result

        ids, events = [], []
        # A → B → C → A → B：同一正文再次成为现行时，摘要相同，事件身份不同。
        for label in "ABCAB":
            request = self.disposition(row, route_id=route, reason="TEST judgment " + label,
                                       delivery_event_id=delivery["event_id"],
                                       revises=ids[-1] if ids else None)
            before = state()
            if not ids:
                submit(dict(request, revises=foreign["disposition_id"]), blocked=True)
                self.assertEqual(before, state())
            saved = submit(request)
            self.assertFalse(saved["idempotent"])
            self.assertEqual(ids[-1] if ids else None, saved["revises"])
            ids.append(saved["disposition_id"])
            events.append(saved["event_id"])
            after = state()
            self.assertEqual(before[0]["events"] + 1, after[0]["events"])
            retry = submit(request)
            self.assertTrue(retry["idempotent"])
            self.assertEqual(events[-1], retry["event_id"])
            self.assertEqual(saved["revises"], retry["revises"])
            for ref in {None, "0" * 64, foreign["disposition_id"], *ids} - {saved["revises"]}:
                with self.subTest(step=len(ids), wrong_parent=ref):
                    wrong = dict(request, revises=ref)
                    if ref is None:
                        wrong.pop("revises")
                    submit(wrong, blocked=True)
                    self.assertEqual(after, state())
            self.assertEqual(after, state())
        self.assertEqual(3, len(set(ids)))
        self.assertEqual(ids[:2], ids[3:])
        self.assertEqual(5, len(set(events)))
        history = self.first_hit(route_id=route)["history"]
        self.assertEqual(ids, [item["disposition_id"] for item in history])
        self.assertEqual([None] + ids[:-1], [item["revises"] for item in history])

    def test_cli_records_and_reads_back_the_advice_ledger(self):
        c = self.authored()
        payload = self.intake(AE_PARAPHRASE, "TEST-ae-cli")
        item = self.first_hit(route_id=payload["route_id"])
        code, blocked = _run_cli(["--config", str(self.cfg.path), "memory-advice-record", "--receipt",
            self.receipt("bad", self.disposition(item, hit_id="0" * 64, reason="TEST unknown hit"))])
        self.assertEqual(1, code)
        self.assertEqual("blocked", blocked["status"])
        self.assertIn("unknown hit", blocked["error"])
        code, out = _run_cli(["--config", str(self.cfg.path), "memory-advice-record", "--receipt",
            self.receipt("ok", self.disposition(item, reason="需要人工核对适用条件",
                                                missing_conditions=["applicability_conditions"]))])
        self.assertEqual(0, code, out)
        self.assertEqual("待核对", out["judgment_label"])
        code, view = _run_cli(["--config", str(self.cfg.path), "memory-advice-view", "--json",
                               "--candidate-id", c["task_id"]])
        self.assertEqual(0, code, view)
        self.assertEqual("待核对", view["items"][0]["judgment_label"])
        self.assertEqual(1, view["summary"]["pending"])
        self.assertFalse(view["summary"]["counts_as_formal_reuse"])
        self.assertFalse(view["summary"]["normal_retrieval"])
        self.assertFalse(view["items"][0]["normal_retrieval"])
        self.assertFalse(view["items"][0]["counts_as_formal_reuse"])
        self.assertEqual(0, view["summary"]["applicable"])
        self.assertTrue(view["ledger_sha256"])

    def test_advice_ledger_break_never_blocks_daily_intake(self):
        self.authored()
        with patch("xiaoba_agentos.advice_ledger.record_hits", side_effect=ValueError("TEST ledger down")):
            code, out = _run_cli(["--config", str(self.cfg.path), "intake", AE_VERBATIM,
                                  "--message-id", "TEST-ae-degraded"])
        self.assertEqual(0, code, out)
        self.assertTrue(out["trial_suggestions"])
        self.assertEqual("unavailable", out["advice_ledger"]["status"])
        self.assertEqual(0, self.event_count("memory.advice_hit_recorded"))

    def test_read_and_write_fail_closed_on_broken_event_chain(self):
        c = self.authored()
        payload = self.intake(AE_VERBATIM, "TEST-ae-chain")
        item = self.first_hit(route_id=payload["route_id"])
        with self.store.connect() as conn:
            conn.execute("UPDATE events SET payload_json='{}' WHERE sequence=(SELECT MAX(sequence) FROM events)")
        self.assertFalse(self.store.verify_event_chain()["ok"])
        with self.assertRaisesRegex(ValueError, "verifiable event chain"):
            read_dispositions(self.store, candidate_id=c["task_id"])
        with self.assertRaisesRegex(ValueError, "verifiable event chain"):
            record_disposition(self.store, self.disposition(item, reason="TEST broken chain"))
        with self.assertRaisesRegex(ValueError, "verifiable event chain"):
            record_hits(self.store, route_id=payload["route_id"], suggestions=payload["trial_suggestions"])


if __name__ == "__main__":
    unittest.main()
