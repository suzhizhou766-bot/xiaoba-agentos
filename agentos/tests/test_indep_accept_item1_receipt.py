"""独立验收用例（第一项）——候选匹配处理回执 + AE 卡三例召回。

本文件由独立验收方新建，只读实现、只写事件链，不修改 advice_ledger.py /
pending_matching.py / experience_workflow.py 等任何实现文件，也不改动他人测试。

验收口径（本次派单）：
1. 任务回执要串起「命中原因 → 待核对／适用／不适用 → 适用时绑定验证任务或交付证据」；
2. 模糊案例只建议、不自动采用：登记命中不写审批、不改候选状态、不计正式复用；
   同一 hit_id 跨任务时必须显式指明路由／任务，不得把一条任务的判断带到另一条；
3. AE 卡 b272d636 三种查询：原话（正例，须召回）、改述（须召回）、
   仅字幕无装饰（反例，须正确排除）。

AE 卡标题取自只读生产卡
`.runtime/memory-outbox/b272d636-3f1a-44e7-9be8-5488d11ca148.md`，
策略沿用该卡真实快照 `{"kind":"method","problem_key":"","version":1}`。
本文件不读生产库，只在临时目录里重建一张同标题、同策略的候选。

运行：
  <pinned-python3.14> -B -m unittest test_indep_accept_item1_receipt -v   （在 tests 目录）
  <pinned-python3.14> -B development/integrated-candidate/scripts/run_parallel_suites.py . --suite core
"""
import hashlib
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / "src"
for path in (str(SRC), str(HERE)):
    if path not in sys.path:
        sys.path.insert(0, path)

import test_experience_loop as loop  # noqa: E402
from fixtures_review import _admit_authored_candidate, _run_cli  # noqa: E402
from fixtures_validation import native_trial  # noqa: E402
from test_experience_loop import record_delivery  # noqa: E402
from xiaoba_agentos.advice_ledger import (  # noqa: E402
    JUDGMENTS, UNJUDGED, hit_identity, read_dispositions, record_disposition, record_hits,
)
from xiaoba_agentos.experience_loop import record_application  # noqa: E402
from xiaoba_agentos.experience_workflow import digest, match_trials  # noqa: E402

# 真实 AE 卡标题与真实策略（problem_key 为空，只有标题可参与词面匹配）。
AE_TITLE = "AE 动态字幕装饰：挂在文字上、跟文字动画联动，交付前查表达式错误"
AE_POLICY = {"version": 1, "kind": "method", "problem_key": ""}

VERBATIM = "给采访提问做逐字字幕，让光点跟着文字出现"
PARAPHRASE = "采访提问的字幕要做逐字动画，光点跟着字一起出来"
SUBTITLE_ONLY = "给这条采访视频加个字幕"
SUBTITLE_EXPORT = "把字幕导成SRT文件"
NO_DECORATION = "这条片子只要干净字幕，不要任何装饰效果"


class Item1Base(unittest.TestCase):
    """沿用经验闭环测试的临时库夹具，不改其实现。"""

    setUp = loop.ExperienceLoopTests.setUp
    file = loop.ExperienceLoopTests.file
    count = loop.ExperienceLoopTests.count
    event_count = loop.ExperienceLoopTests.event_count
    application = loop.ExperienceLoopTests.application
    delivery = loop.ExperienceLoopTests.delivery

    def ae_candidate(self):
        candidate = self.store.create_authored_candidate(
            AE_TITLE, "TEST AE 卡片正文，仅用于独立验收召回与回执",
            self.cfg.runtime_dir / "memory-outbox",
            author="TEST-acceptance-author", experience_kind="method", problem_key="")
        candidate = _admit_authored_candidate(self.store, candidate)
        self.store.review_memory(candidate["task_id"], "delivery", "approve",
                                 "TEST 独立验收初审", candidate["evidence_sha256"])
        return candidate

    def ordinary_task(self, prompt):
        task_id = self.store.submit(prompt, 1, snapshot={
            "task_purpose": "user_task",
            "experience_policy": {"version": 1, "kind": "method", "problem_key": "ae-subtitle-decor"},
        })
        self.store.complete_manually(task_id, "TEST 独立验收普通任务已完成")
        return task_id

    def review_task(self):
        """审查壳任务：不得进命中账，也不得充当核对来源。"""
        return self.store.submit("TEST 独立审查壳任务", 1, snapshot={
            "task_purpose": "review",
            "experience_policy": {"version": 1, "kind": "audit"},
        })

    def suggestions(self, query):
        """走真实匹配链路（pending_index → explain）取回建议条目。"""
        return match_trials(self.store, None, query)

    def register(self, entries, *, route_id=None, task_id=None):
        return record_hits(self.store, route_id=route_id, task_id=task_id, suggestions=entries)

    def rows(self, candidate_id):
        view = read_dispositions(self.store, candidate_id=candidate_id)
        self.assertTrue(view["ok"], view)
        return view["items"]

    def ledger_rows(self, candidate_id):
        """只取命中账条目；历史应用回退条目（legacy_application）不算本次命中。"""
        return [row for row in self.rows(candidate_id) if row["hit_source"] == "ledger"]

    def disposition(self, item, judgment, **changes):
        value = {"version": 1, "hit_id": item["hit"]["hit_id"],
                 "candidate_id": item["candidate_id"], "judgment": judgment,
                 "checked_by": "TEST-acceptance-executor",
                 "reason": "TEST 独立验收：执行者核对了本次命中"}
        value.update(changes)
        return value


class AeRecallAcceptance(Item1Base):
    """AE 卡三种查询：原话正例 / 改述 / 仅字幕无装饰反例。"""

    def test_verbatim_query_recalls_the_ae_candidate(self):
        candidate = self.ae_candidate()
        hits = self.suggestions(VERBATIM)
        self.assertEqual(1, len(hits), hits)
        self.assertEqual(candidate["task_id"], hits[0]["candidate_id"])
        self.assertEqual("keywords", hits[0]["match_basis"])
        self.assertTrue(hits[0]["matched_keywords"])
        self.assertFalse(hits[0]["normal_retrieval"])
        self.assertTrue(hits[0]["missing_conditions"],
                        "策略缺少适用条件时必须提示仍需核实")

    def test_paraphrased_query_recalls_the_ae_candidate(self):
        candidate = self.ae_candidate()
        hits = self.suggestions(PARAPHRASE)
        self.assertEqual(1, len(hits), hits)
        self.assertEqual(candidate["task_id"], hits[0]["candidate_id"])
        self.assertEqual("keywords", hits[0]["match_basis"])

    def test_subtitle_only_query_is_excluded(self):
        self.ae_candidate()
        for query in (SUBTITLE_ONLY, SUBTITLE_EXPORT):
            self.assertEqual([], self.suggestions(query),
                             "只提到字幕、不需要装饰的任务不得召回 AE 装饰卡：" + query)

    def test_explicit_no_decoration_query_is_excluded(self):
        """反例：明确声明不要装饰的任务不得被召回。"""
        self.ae_candidate()
        self.assertEqual([], self.suggestions(NO_DECORATION),
                         "明确不要装饰的查询仍被召回，违反“仅字幕无装饰须正确排除”")

    def test_negation_does_not_block_unrelated_decoration_requests(self):
        """否定只削弱被否定的那一项，不得误伤同类正例。"""
        candidate = self.ae_candidate()
        for query in ("字幕装饰照旧做，但不要全屏氛围层",
                      "给文字加粒子装饰，不要铺满全屏",
                      "采访提问字幕要逐字动画，光点跟着字出来，不需要全屏光斑"):
            hits = self.suggestions(query)
            self.assertEqual(1, len(hits), "同类正例被误排除：" + query)
            self.assertEqual(candidate["task_id"], hits[0]["candidate_id"])
            self.assertTrue(hits[0]["matched_keywords"])


class ReceiptChainAcceptance(Item1Base):
    """命中原因 → 三态结论 → 证据绑定；只建议不自动采用。"""

    def test_hit_reason_is_carried_from_real_matching_into_the_receipt(self):
        candidate = self.ae_candidate()
        task_id = self.ordinary_task("TEST 独立验收：采访提问逐字字幕与光点")
        entries = self.suggestions(VERBATIM)
        self.assertEqual(1, len(entries), entries)
        result = self.register(entries, task_id=task_id)
        self.assertEqual("recorded", result["status"], result)
        self.assertFalse(result["normal_retrieval"])
        self.assertFalse(result["counts_as_formal_reuse"])
        [row] = self.ledger_rows(candidate["task_id"])
        self.assertEqual(entries[0]["match_reason"], row["hit"]["match_reason"])
        self.assertEqual(entries[0]["matched_keywords"], row["hit"]["matched_keywords"])
        self.assertEqual(entries[0]["match_basis"], row["hit"]["match_basis"])
        self.assertEqual(UNJUDGED, row["judgment_label"])
        self.assertEqual("ledger", row["hit_source"])
        self.assertEqual(task_id, row["hit_binding"]["task_id"])

    def test_pending_applicable_and_not_applicable_round_trip(self):
        candidate = self.ae_candidate()
        task_id = self.ordinary_task("TEST 独立验收：三态结论")
        self.register(self.suggestions(VERBATIM), task_id=task_id)
        [row] = self.ledger_rows(candidate["task_id"])

        pending = record_disposition(self.store, self.disposition(row, "pending"))
        self.assertEqual(JUDGMENTS["pending"], pending["judgment_label"])
        self.assertEqual("待核对", self.ledger_rows(candidate["task_id"])[0]["judgment_label"])

        with self.assertRaisesRegex(ValueError, "适用结论必须绑定"):
            record_disposition(self.store, self.disposition(row, "applicable"))

        application = self.application(candidate)
        application["real_task"] = dict(application["real_task"], id=task_id,
                                        problem_key="ae-subtitle-decor")
        recorded = record_application(self.store, application)
        applicable = record_disposition(self.store, self.disposition(
            row, "applicable", application_id=recorded["application_id"],
            revises=pending["disposition_id"]))
        self.assertEqual("适用", applicable["judgment_label"])
        viewed = self.ledger_rows(candidate["task_id"])[0]
        self.assertEqual("applicable", viewed["judgment"])
        self.assertEqual(recorded["application_id"],
                         viewed["evidence"]["application"]["application_id"])
        self.assertEqual(2, len(viewed["history"]))

        with self.assertRaisesRegex(ValueError, "不适用结论不能同时声明"):
            record_disposition(self.store, self.disposition(
                row, "not_applicable", application_id=recorded["application_id"],
                revises=applicable["disposition_id"]))

    def test_applicable_binds_accepted_delivery_evidence(self):
        candidate = self.ae_candidate()
        task_id = self.ordinary_task("TEST 独立验收：交付证据绑定")
        self.register(self.suggestions(VERBATIM), task_id=task_id)
        [row] = self.ledger_rows(candidate["task_id"])
        application = self.application(candidate)
        application["real_task"] = dict(application["real_task"], id=task_id,
                                        problem_key="ae-subtitle-decor")
        record_application(self.store, application)
        delivery = record_delivery(self.store, self.delivery(real_task_id=task_id))
        result = record_disposition(self.store, self.disposition(
            row, "applicable", delivery_event_id=delivery["event_id"], task_id=task_id))
        self.assertEqual("适用", result["judgment_label"])
        viewed = self.ledger_rows(candidate["task_id"])[0]
        self.assertEqual(delivery["event_id"], viewed["evidence"]["delivery"]["event_id"])
        self.assertEqual("accept", viewed["evidence"]["delivery"]["decision"])
        self.assertTrue(viewed["evidence"]["delivery"]["accepted"])

    def test_verification_task_must_be_an_isolated_trial_of_the_candidate(self):
        candidate = self.ae_candidate()
        task_id = self.ordinary_task("TEST 独立验收：验证任务绑定")
        self.register(self.suggestions(VERBATIM), task_id=task_id)
        [row] = self.ledger_rows(candidate["task_id"])
        with self.assertRaisesRegex(ValueError, "isolated trial"):
            record_disposition(self.store, self.disposition(
                row, "pending", verification_task_id=task_id))
        trial = native_trial(self.store, candidate, True,
                             card={"problem_key": "ae-subtitle-decor"},
                             runtime=self.cfg.runtime_dir)
        record_disposition(self.store, self.disposition(
            row, "pending", verification_task_id=trial["task_id"]))
        viewed = self.ledger_rows(candidate["task_id"])[0]
        self.assertEqual(trial["task_id"], viewed["verification_task_id"])
        self.assertTrue(any(item["task_id"] == trial["task_id"] and item["referenced"]
                            for item in viewed["evidence"]["verification_tasks"]))

    def test_registering_a_hit_never_adopts_the_candidate(self):
        candidate = self.ae_candidate()
        task_id = self.ordinary_task("TEST 独立验收：只建议不自动采用")
        before_reviews = self.count("memory_reviews")
        before_status = self.store.get_memory_candidate(candidate["task_id"])["status"]
        self.register(self.suggestions(VERBATIM), task_id=task_id)
        [row] = self.ledger_rows(candidate["task_id"])
        self.assertEqual(UNJUDGED, row["judgment_label"])
        self.assertFalse(row["counts_as_formal_reuse"])
        self.assertEqual(0, row["formal_reuse_score_readonly"])
        self.assertEqual(before_reviews, self.count("memory_reviews"))
        self.assertEqual(before_status,
                         self.store.get_memory_candidate(candidate["task_id"])["status"])
        self.assertEqual(0, self.count("memory_reuse"))
        self.assertEqual(0, self.event_count("memory.reuse_scored"))
        self.assertEqual(0, self.event_count("memory.application_recorded"))

    def test_review_task_can_neither_register_a_hit_nor_be_the_checking_source(self):
        candidate = self.ae_candidate()
        review_task = self.review_task()
        entries = self.suggestions(VERBATIM)
        result = self.register(entries, task_id=review_task)
        self.assertEqual("skipped_review_task", result["status"], result)
        self.assertEqual([], self.ledger_rows(candidate["task_id"]))
        with self.assertRaisesRegex(ValueError, "真实日常任务"):
            record_disposition(self.store, {
                "version": 1, "hit_id": "TEST-hit", "candidate_id": candidate["task_id"],
                "judgment": "pending", "checked_by": "TEST-acceptance-executor",
                "reason": "TEST 审查任务不得作为核对来源", "task_id": review_task})

    def test_two_tasks_hitting_the_same_candidate_keep_separate_judgments(self):
        candidate = self.ae_candidate()
        task_a = self.ordinary_task("TEST 独立验收：任务 A 需要字幕装饰")
        task_b = self.ordinary_task("TEST 独立验收：任务 B 只要干净字幕")
        entries = self.suggestions(VERBATIM)
        self.assertEqual("recorded", self.register(entries, task_id=task_a)["status"])
        self.assertEqual("recorded", self.register(entries, task_id=task_b)["status"])
        rows = self.ledger_rows(candidate["task_id"])
        self.assertEqual(2, len(rows), rows)
        self.assertEqual({task_a, task_b}, {row["hit_binding"]["task_id"] for row in rows})
        self.assertEqual(1, len({row["hit"]["hit_id"] for row in rows}),
                         "同候选同关键词的命中身份相同，结论必须按任务分域")

        by_task = {row["hit_binding"]["task_id"]: row for row in rows}
        application = self.application(candidate)
        application["real_task"] = dict(application["real_task"], id=task_a,
                                        problem_key="ae-subtitle-decor")
        recorded = record_application(self.store, application)
        record_disposition(self.store, self.disposition(
            by_task[task_a], "applicable", application_id=recorded["application_id"],
            task_id=task_a))
        record_disposition(self.store, self.disposition(
            by_task[task_b], "not_applicable", task_id=task_b,
            reason="TEST 任务 B 只要干净字幕，不需要装饰"))

        after = {row["hit_binding"]["task_id"]: row for row in self.ledger_rows(candidate["task_id"])}
        self.assertEqual("applicable", after[task_a]["judgment"])
        self.assertEqual("not_applicable", after[task_b]["judgment"])
        self.assertEqual("适用", after[task_a]["judgment_label"])
        self.assertEqual("不适用", after[task_b]["judgment_label"])
        self.assertIsNone(after[task_b]["evidence"]["application"])
        self.assertEqual(1, len(after[task_a]["history"]))
        self.assertEqual(1, len(after[task_b]["history"]))

    def test_ambiguous_hit_cannot_be_judged_without_its_route_or_task(self):
        candidate = self.ae_candidate()
        task_a = self.ordinary_task("TEST 独立验收：模糊命中 A")
        task_b = self.ordinary_task("TEST 独立验收：模糊命中 B")
        entries = self.suggestions(VERBATIM)
        self.register(entries, task_id=task_a)
        self.register(entries, task_id=task_b)
        rows = self.ledger_rows(candidate["task_id"])
        self.assertEqual(2, len(rows), rows)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            record_disposition(self.store, self.disposition(rows[0], "pending"))


class CrossCandidateDeliveryAcceptance(Item1Base):
    """A/B 两个候选在同一任务上各有一条应用，一次已验收交付同时接受两条应用。

    交付接受的其它同任务候选应用必须一并重核：只按本候选限定应用集合时，
    改动或删除 B 的独立执行证据后仍能写出「适用」结论（r3 正式审查阻断点一）。

    全部写操作走正式业务入口（memory-application-record / memory-delivery-record
    --user-decision / memory-advice-record），只在临时库与临时工作区里进行。
    """

    # ---------- 夹具 ----------

    def candidate(self, title):
        candidate = self.store.create_authored_candidate(
            title, "TEST 独立验收候选正文：" + title,
            self.cfg.runtime_dir / "memory-outbox",
            author="TEST-acceptance-author", experience_kind="method",
            problem_key="parse-fixture")
        candidate = _admit_authored_candidate(self.store, candidate)
        self.store.review_memory(candidate["task_id"], "delivery", "approve",
                                 "TEST 独立验收初审", candidate["evidence_sha256"])
        return candidate

    def cli(self, *argv):
        return _run_cli(["--config", str(self.cfg.path), *argv])

    def receipt(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def file_in(self, workspace, name, content):
        path = Path(workspace) / name
        path.write_text(content)
        return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    def application_for(self, candidate, *, task_id, workspace, artifact, evidence):
        with self.store.read_only() as conn:
            review = conn.execute(
                "SELECT id FROM memory_reviews WHERE task_id=? ORDER BY rowid DESC LIMIT 1",
                (candidate["task_id"],)).fetchone()[0]
        return {
            "candidate_id": candidate["task_id"],
            "candidate_sha256": candidate["evidence_sha256"],
            "delivery_review_id": review,
            "real_task": {"id": task_id, "problem_key": "parse-fixture",
                          "task_type": "TEST parsing",
                          "description": "TEST similar real task, not the candidate-authoring task",
                          "workspace": str(workspace),
                          "authorization_ref": "TEST user request 1"},
            "conditions_checked": {"applicability": "TEST same input format",
                                   "exclusions": "TEST no excluded conditions",
                                   "environment": "TEST local fixture environment"},
            "artifact": artifact,
            "application_location": "TEST parser step 2",
            "steps_applied": "TEST applied the candidate normalization steps",
            "deviations": "TEST no deviations",
            "execution_evidence": [evidence],
            "method_claims": [{"claim": "TEST run the normalization steps", "class": "code"}],
        }

    def record_application_via_cli(self, name, value):
        code, payload = self.cli("memory-application-record", "--receipt", self.receipt(name, value))
        self.assertEqual(0, code, payload)
        return payload["application_id"]

    def record_delivery_via_cli(self, name, *, task_id, artifact, delivery_record, message_id):
        code, payload = self.cli(
            "memory-delivery-record", "--receipt",
            self.receipt(name, {"real_task_id": task_id, "artifact": artifact,
                                "message_id": message_id,
                                "source_ref": "TEST explicit human event",
                                "user_message": "交付",
                                "delivery_record": delivery_record}),
            "--user-decision")
        self.assertEqual(0, code, payload)
        self.assertTrue(payload.get("ok"), payload)
        return payload["receipt"]

    def advise(self, name, value):
        return self.cli("memory-advice-record", "--receipt", self.receipt(name, value))

    def register_hits(self, task_id, candidates):
        wanted = {candidate["task_id"] for candidate in candidates}
        entries = [item for item in match_trials(self.store, "parse-fixture")
                   if item["candidate_id"] in wanted]
        self.assertEqual(len(wanted), len(entries), entries)
        result = record_hits(self.store, task_id=task_id, suggestions=entries)
        self.assertEqual("recorded", result["status"], result)
        return {candidate["task_id"]: self.ledger_rows(candidate["task_id"])[0]
                for candidate in candidates}

    def disposition_for(self, hit, candidate, *, task_id, judgment="applicable",
                        delivery_event_id=None, application_id=None, revises=None):
        value = {"version": 1, "hit_id": hit["hit"]["hit_id"],
                 "candidate_id": candidate["task_id"], "judgment": judgment,
                 "checked_by": "TEST-acceptance-executor",
                 "reason": "TEST 独立验收：执行者核对了本次命中",
                 "task_id": task_id}
        if delivery_event_id:
            value["delivery_event_id"] = delivery_event_id
        if application_id:
            value["application_id"] = application_id
        if revises:
            value["revises"] = revises
        return value

    def scenario(self):
        """A/B 两候选、同一真实任务、同一成品，一次已验收交付同时接受两条应用。"""
        cand_a = self.candidate("TEST 独立验收候选 A")
        cand_b = self.candidate("TEST 独立验收候选 B")
        hits = self.register_hits(self.real_task_id, [cand_a, cand_b])
        app_a = self.application_for(cand_a, task_id=self.real_task_id, workspace=self.project,
                                     artifact=self.artifact, evidence=self.evidence)
        evidence_b = self.file_in(self.project, "execution-b.txt",
                                  "TEST B independent execution evidence")
        app_b = self.application_for(cand_b, task_id=self.real_task_id, workspace=self.project,
                                     artifact=self.artifact, evidence=evidence_b)
        id_a = self.record_application_via_cli("application-a.json", app_a)
        id_b = self.record_application_via_cli("application-b.json", app_b)
        receipt = self.record_delivery_via_cli(
            "delivery.json", task_id=self.real_task_id, artifact=self.artifact,
            delivery_record=self.delivery_record, message_id="TEST-message-1")
        self.assertEqual(sorted([id_a, id_b]), sorted(receipt["application_ids"]),
                         "一次交付必须同时接受 A、B 两条应用记录")
        return {"cand_a": cand_a, "cand_b": cand_b,
                "hit_a": hits[cand_a["task_id"]], "hit_b": hits[cand_b["task_id"]],
                "application_a": id_a, "application_b": id_b,
                "delivery_event_id": receipt["event_id"], "evidence_b": evidence_b}

    def snapshot(self, candidates):
        return {
            "chain": self.store.verify_event_chain(),
            "events": self.count("events"),
            "dispositions": self.event_count("memory.advice_disposition_recorded"),
            "applications": self.event_count("memory.application_recorded"),
            "deliveries": self.event_count("task.delivery_recorded"),
            "reviews": self.count("memory_reviews"),
            "reuse": self.count("memory_reuse"),
            "views": {c["task_id"]: read_dispositions(self.store, candidate_id=c["task_id"])
                      for c in candidates},
            "artifact_sha256": hashlib.sha256(Path(self.artifact["path"]).read_bytes()).hexdigest(),
        }

    def assert_untouched(self, before, after):
        """拒写必须是原子的：真实事件数、链头哈希、旧结论、成品文件全部不变。"""
        self.assertTrue(after["chain"]["ok"], after["chain"])
        self.assertEqual(before["chain"]["events"], after["chain"]["events"], "真实事件数变了")
        self.assertEqual(before["chain"]["head"], after["chain"]["head"], "链头哈希变了")
        self.assertEqual(before["events"], after["events"])
        self.assertEqual(before["dispositions"], after["dispositions"])
        self.assertEqual(before["applications"], after["applications"])
        self.assertEqual(before["deliveries"], after["deliveries"])
        self.assertEqual(before["reviews"], after["reviews"])
        self.assertEqual(before["reuse"], after["reuse"])
        self.assertEqual(before["views"], after["views"], "旧结论被改动了")
        self.assertEqual(self.artifact["sha256"], after["artifact_sha256"], "成品文件必须保持完好")

    def pending_first(self, scene):
        code, pending = self.advise("advice-pending.json", self.disposition_for(
            scene["hit_a"], scene["cand_a"], task_id=self.real_task_id, judgment="pending"))
        self.assertEqual(0, code, pending)
        return pending["disposition_id"]

    # ---------- 完好证据：两条路径都必须通过 ----------

    def test_intact_evidence_accepts_the_explicit_application_plus_delivery_path(self):
        scene = self.scenario()
        code, payload = self.advise("advice-explicit.json", self.disposition_for(
            scene["hit_a"], scene["cand_a"], task_id=self.real_task_id,
            delivery_event_id=scene["delivery_event_id"],
            application_id=scene["application_a"]))
        self.assertEqual(0, code, payload)
        self.assertEqual("applicable", payload["judgment"])
        self.assertEqual("适用", payload["judgment_label"])
        self.assertEqual(scene["application_a"], payload["application_id"])
        viewed = self.ledger_rows(scene["cand_a"]["task_id"])[0]
        self.assertEqual(scene["delivery_event_id"], viewed["evidence"]["delivery"]["event_id"])
        self.assertEqual("accept", viewed["evidence"]["delivery"]["decision"])

    def test_intact_evidence_accepts_the_delivery_only_path(self):
        scene = self.scenario()
        code, payload = self.advise("advice-delivery-only.json", self.disposition_for(
            scene["hit_a"], scene["cand_a"], task_id=self.real_task_id,
            delivery_event_id=scene["delivery_event_id"]))
        self.assertEqual(0, code, payload)
        self.assertEqual(scene["application_a"], payload["application_id"],
                         "只传交付时必须唯一反查到本候选在该任务上的应用")

    # ---------- 改动 B 的独立执行证据：两条路径都必须拒写 ----------

    def test_tampered_other_candidate_evidence_blocks_the_explicit_path(self):
        scene = self.scenario()
        revises = self.pending_first(scene)
        Path(scene["evidence_b"]["path"]).write_text("TEST B evidence tampered after delivery")
        before = self.snapshot([scene["cand_a"], scene["cand_b"]])
        code, payload = self.advise("advice-explicit.json", self.disposition_for(
            scene["hit_a"], scene["cand_a"], task_id=self.real_task_id,
            delivery_event_id=scene["delivery_event_id"],
            application_id=scene["application_a"], revises=revises))
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assertRegex(payload["error"],
                         r"execution evidence|regular file inside the authorized task workspace")
        self.assert_untouched(before, self.snapshot([scene["cand_a"], scene["cand_b"]]))

    def test_tampered_other_candidate_evidence_blocks_the_delivery_only_path(self):
        scene = self.scenario()
        revises = self.pending_first(scene)
        Path(scene["evidence_b"]["path"]).write_text("TEST B evidence tampered after delivery")
        before = self.snapshot([scene["cand_a"], scene["cand_b"]])
        code, payload = self.advise("advice-delivery-only.json", self.disposition_for(
            scene["hit_a"], scene["cand_a"], task_id=self.real_task_id,
            delivery_event_id=scene["delivery_event_id"], revises=revises))
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assertRegex(payload["error"],
                         r"execution evidence|regular file inside the authorized task workspace")
        self.assert_untouched(before, self.snapshot([scene["cand_a"], scene["cand_b"]]))

    def test_deleted_other_candidate_evidence_blocks_both_paths(self):
        scene = self.scenario()
        revises = self.pending_first(scene)
        Path(scene["evidence_b"]["path"]).unlink()
        before = self.snapshot([scene["cand_a"], scene["cand_b"]])
        for name, application_id in (("advice-explicit.json", scene["application_a"]),
                                     ("advice-delivery-only.json", None)):
            code, payload = self.advise(name, self.disposition_for(
                scene["hit_a"], scene["cand_a"], task_id=self.real_task_id,
                delivery_event_id=scene["delivery_event_id"],
                application_id=application_id, revises=revises))
            self.assertEqual(1, code, payload)
            self.assertEqual("blocked", payload["status"], payload)
            self.assertRegex(payload["error"],
                             r"execution evidence|regular file inside the authorized task workspace")
        self.assert_untouched(before, self.snapshot([scene["cand_a"], scene["cand_b"]]))

    # ---------- 无关交付不得连坐 ----------

    def test_unrelated_delivery_is_not_affected_by_broken_evidence_elsewhere(self):
        scene = self.scenario()
        other_task = self.store.submit("TEST 独立验收无关任务", 1, snapshot={
            "task_purpose": "user_task",
            "experience_policy": {"version": 1, "kind": "method", "problem_key": "parse-fixture"},
        })
        self.store.complete_manually(other_task, "TEST 独立验收无关任务已完成")
        workspace = self.root / "real-task-2"
        workspace.mkdir()
        cand_c = self.candidate("TEST 独立验收候选 C")
        hits_c = self.register_hits(other_task, [cand_c])
        artifact = dict(self.file_in(workspace, "product2.txt", "TEST unrelated delivered product"),
                        version="v1")
        evidence = self.file_in(workspace, "execution-c.txt", "TEST C independent execution evidence")
        delivery_record = self.file_in(workspace, "delivery2.md", "TEST unrelated delivery record")
        app_c = self.application_for(cand_c, task_id=other_task, workspace=workspace,
                                     artifact=artifact, evidence=evidence)
        id_c = self.record_application_via_cli("application-c.json", app_c)
        receipt = self.record_delivery_via_cli(
            "delivery-2.json", task_id=other_task, artifact=artifact,
            delivery_record=delivery_record, message_id="TEST-message-2")
        self.assertEqual([id_c], receipt["application_ids"])
        self.assertNotIn(scene["application_b"], receipt["application_ids"])

        Path(scene["evidence_b"]["path"]).write_text("TEST B evidence tampered after delivery")
        before_events = self.count("events")
        code, payload = self.advise("advice-unrelated.json", self.disposition_for(
            hits_c[cand_c["task_id"]], cand_c, task_id=other_task,
            delivery_event_id=receipt["event_id"], application_id=id_c))
        self.assertEqual(0, code, payload)
        self.assertEqual("applicable", payload["judgment"], payload)
        self.assertEqual(before_events + 1, self.count("events"))
        row_a = self.ledger_rows(scene["cand_a"]["task_id"])[0]
        self.assertEqual(UNJUDGED, row_a["judgment_label"], "无关交付不得给候选 A 留下结论")
        self.assertEqual([], row_a["history"])


class ZeroApplicationDeliveryAcceptance(Item1Base):
    """已验收交付的任务身份：应用数 0／1／多 × 待核对／适用／不适用 × 同任务合法／跨任务拒绝。

    r4 正式审查阻断（AGY-Flash 与池 Codex 独立给出一致结论）：被引用的已验收交付
    自身不带可解析 real_task_id 时不参与一致性判定，零应用交付（application_ids=[]）
    可跨任务写入另一条任务命中的核对回执；纯路由命中在本地无任务行时结论任务为空，
    绕开普通任务判定。

    全部业务写操作走正式入口（task-result-register / memory-application-record /
    memory-delivery-record --user-decision / memory-advice-record），只在临时库与
    临时工作区内进行；命中登记沿用日常链路调用的 record_hits。
    """

    # ---------- 夹具 ----------

    def candidate(self, title):
        candidate = self.store.create_authored_candidate(
            title, "TEST 独立验收候选正文：" + title,
            self.cfg.runtime_dir / "memory-outbox",
            author="TEST-acceptance-author", experience_kind="method",
            problem_key="parse-fixture")
        candidate = _admit_authored_candidate(self.store, candidate)
        self.store.review_memory(candidate["task_id"], "delivery", "approve",
                                 "TEST 独立验收初审", candidate["evidence_sha256"])
        return candidate

    def cli(self, *argv):
        return _run_cli(["--config", str(self.cfg.path), *argv])

    def receipt(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def file_in(self, workspace, name, content):
        path = Path(workspace) / name
        path.write_text(content)
        return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    def new_task(self, name, *, route_id=None):
        task = self.store.submit("TEST 独立验收普通任务 " + name, 1, route_decision_id=route_id,
                                 snapshot={"task_purpose": "user_task",
                                           "experience_policy": {"version": 1, "kind": "method",
                                                                 "problem_key": "parse-fixture"}})
        result = "TEST 独立验收普通任务已完成 " + name
        self.store.complete_manually(task, result)
        return task, result

    def application_for(self, candidate, *, task_id, workspace, artifact, evidence):
        with self.store.read_only() as conn:
            review = conn.execute(
                "SELECT id FROM memory_reviews WHERE task_id=? ORDER BY rowid DESC LIMIT 1",
                (candidate["task_id"],)).fetchone()[0]
        return {
            "candidate_id": candidate["task_id"],
            "candidate_sha256": candidate["evidence_sha256"],
            "delivery_review_id": review,
            "real_task": {"id": task_id, "problem_key": "parse-fixture",
                          "task_type": "TEST parsing",
                          "description": "TEST similar real task, not the candidate-authoring task",
                          "workspace": str(workspace),
                          "authorization_ref": "TEST user request " + task_id[:8]},
            "conditions_checked": {"applicability": "TEST same input format",
                                   "exclusions": "TEST no excluded conditions",
                                   "environment": "TEST local fixture environment"},
            "artifact": artifact,
            "application_location": "TEST parser step 2",
            "steps_applied": "TEST applied the candidate normalization steps",
            "deviations": "TEST no deviations",
            "execution_evidence": [evidence],
            "method_claims": [{"claim": "TEST run the normalization steps", "class": "code"}],
        }

    def record_application_via_cli(self, name, value):
        code, payload = self.cli("memory-application-record", "--receipt", self.receipt(name, value))
        self.assertEqual(0, code, payload)
        return payload["application_id"]

    def record_delivery_via_cli(self, name, *, task_id, artifact, delivery_record, message_id):
        code, payload = self.cli(
            "memory-delivery-record", "--receipt",
            self.receipt(name, {"real_task_id": task_id, "artifact": artifact,
                                "message_id": message_id,
                                "source_ref": "TEST explicit human event",
                                "user_message": "交付",
                                "delivery_record": delivery_record}),
            "--user-decision")
        self.assertEqual(0, code, payload)
        self.assertTrue(payload.get("ok"), payload)
        return payload["receipt"]

    def advise(self, name, value):
        return self.cli("memory-advice-record", "--receipt", self.receipt(name, value))

    def register_hit(self, candidate, *, task_id=None, route_id=None):
        entries = [item for item in match_trials(self.store, "parse-fixture")
                   if item["candidate_id"] == candidate["task_id"]]
        self.assertEqual(1, len(entries), entries)
        result = record_hits(self.store, route_id=route_id, task_id=task_id, suggestions=entries)
        self.assertEqual("recorded", result["status"], result)
        return entries[0]

    def hit_row(self, candidate, *, task_id=None, route_id=None):
        rows = [row for row in self.ledger_rows(candidate["task_id"])
                if (task_id is None or row["hit_binding"]["task_id"] == task_id)
                and (route_id is None or row["hit_binding"]["route_id"] == route_id)]
        self.assertEqual(1, len(rows), rows)
        return rows[0]

    def zero_application_delivery(self, name):
        """合法普通任务 + 已验收交付，但交付里没有任何应用记录（application_ids=[]）。"""
        task, result = self.new_task(name)
        workspace = self.root / ("zero-" + name)
        workspace.mkdir()
        artifact = dict(self.file_in(workspace, "product-%s.txt" % name,
                                     "TEST delivered product " + name), version="v1")
        real = {"id": task, "workspace": str(workspace), "problem_key": "parse-fixture",
                "task_type": "TEST ordinary", "description": "TEST zero-app task " + name,
                "authorization_ref": "TEST user request " + name}
        code, out = self.cli("task-result-register", "--receipt", self.receipt(
            "register-%s.json" % name,
            {"version": 1, "real_task": real, "artifact": artifact,
             "result": self.file_in(workspace, "result-%s.txt" % name, result)}))
        self.assertEqual(0, code, out)
        receipt = self.record_delivery_via_cli(
            "delivery-%s.json" % name, task_id=task, artifact=artifact,
            delivery_record=self.file_in(workspace, "delivery-%s.md" % name,
                                         "TEST user acceptance " + name),
            message_id="TEST-zero-message-" + name)
        self.assertEqual([], receipt["application_ids"], "零应用交付不得带应用编号")
        return {"task_id": task, "workspace": workspace, "artifact": artifact, "receipt": receipt}

    def applied_delivery(self, name, candidates):
        """合法普通任务 + 已验收交付，交付接受给定候选在该任务上的全部应用。"""
        task, _ = self.new_task(name)
        workspace = self.root / ("applied-" + name)
        workspace.mkdir()
        artifact = dict(self.file_in(workspace, "product-%s.txt" % name,
                                     "TEST delivered product " + name), version="v1")
        application_ids, evidence = [], {}
        for index, candidate in enumerate(candidates):
            ref = self.file_in(workspace, "evidence-%s-%d.txt" % (name, index),
                               "TEST execution evidence %s %d" % (name, index))
            value = self.application_for(candidate, task_id=task, workspace=workspace,
                                         artifact=artifact, evidence=ref)
            application_ids.append(self.record_application_via_cli(
                "application-%s-%d.json" % (name, index), value))
            evidence[candidate["task_id"]] = ref
        receipt = self.record_delivery_via_cli(
            "delivery-%s.json" % name, task_id=task, artifact=artifact,
            delivery_record=self.file_in(workspace, "delivery-%s.md" % name,
                                         "TEST user acceptance " + name),
            message_id="TEST-applied-message-" + name)
        self.assertEqual(sorted(application_ids), sorted(receipt["application_ids"]))
        return {"task_id": task, "workspace": workspace, "artifact": artifact,
                "receipt": receipt, "application_ids": application_ids, "evidence": evidence}

    def disposition_for(self, hit, candidate, *, judgment, task_id=None, route_id=None,
                        delivery_event_id=None, application_id=None, revises=None):
        value = {"version": 1, "hit_id": hit["hit"]["hit_id"],
                 "candidate_id": candidate["task_id"], "judgment": judgment,
                 "checked_by": "TEST-acceptance-executor",
                 "reason": "TEST 独立验收：执行者核对了本次命中"}
        if task_id:
            value["task_id"] = task_id
        if route_id:
            value["route_id"] = route_id
        if delivery_event_id:
            value["delivery_event_id"] = delivery_event_id
        if application_id:
            value["application_id"] = application_id
        if revises:
            value["revises"] = revises
        return value

    def snapshot(self, candidates):
        return {
            "chain": self.store.verify_event_chain(),
            "events": self.count("events"),
            "hits": self.event_count("memory.advice_hit_recorded"),
            "dispositions": self.event_count("memory.advice_disposition_recorded"),
            "applications": self.event_count("memory.application_recorded"),
            "deliveries": self.event_count("task.delivery_recorded"),
            "reviews": self.count("memory_reviews"),
            "reuse": self.count("memory_reuse"),
            "views": {c["task_id"]: read_dispositions(self.store, candidate_id=c["task_id"])
                      for c in candidates},
        }

    def assert_untouched(self, before, after):
        """拒写必须是原子的：真实事件数、链头哈希、旧结论全部不变。"""
        self.assertTrue(after["chain"]["ok"], after["chain"])
        self.assertEqual(before["chain"]["events"], after["chain"]["events"], "真实事件数变了")
        self.assertEqual(before["chain"]["head"], after["chain"]["head"], "链头哈希变了")
        self.assertEqual(before["events"], after["events"])
        self.assertEqual(before["hits"], after["hits"])
        self.assertEqual(before["dispositions"], after["dispositions"])
        self.assertEqual(before["applications"], after["applications"])
        self.assertEqual(before["deliveries"], after["deliveries"])
        self.assertEqual(before["reviews"], after["reviews"])
        self.assertEqual(before["reuse"], after["reuse"])
        self.assertEqual(before["views"], after["views"], "旧结论被改动了")

    def scene(self):
        """同一候选在五条绑定上的命中 + 零／一／多应用三种已验收交付。"""
        cand_a = self.candidate("TEST 独立验收候选 A")
        cand_b = self.candidate("TEST 独立验收候选 B")
        task_a = self.real_task_id
        # 命中一：显式绑定任务 A。
        self.register_hit(cand_a, task_id=task_a)
        # 命中二：纯路由命中，该路由唯一派生普通任务 C。
        task_c, _ = self.new_task("c", route_id="TEST-route-c")
        self.register_hit(cand_a, route_id="TEST-route-c")
        # 命中三：直答路由，本地没有任何任务行。
        self.register_hit(cand_a, route_id="TEST-route-direct")
        # 任务 B：零应用交付；任务 D：一应用交付；任务 E：多应用交付。
        zero_b = self.zero_application_delivery("b")
        self.register_hit(cand_a, task_id=zero_b["task_id"])
        one_d = self.applied_delivery("d", [cand_a])
        self.register_hit(cand_a, task_id=one_d["task_id"])
        many_e = self.applied_delivery("e", [cand_a, cand_b])
        self.register_hit(cand_a, task_id=many_e["task_id"])
        return {
            "cand_a": cand_a, "cand_b": cand_b, "task_a": task_a, "task_c": task_c,
            "zero_b": zero_b, "one_d": one_d, "many_e": many_e,
            "hit_a": self.hit_row(cand_a, task_id=task_a),
            "hit_route_c": self.hit_row(cand_a, route_id="TEST-route-c"),
            "hit_route_direct": self.hit_row(cand_a, route_id="TEST-route-direct"),
            "hit_b": self.hit_row(cand_a, task_id=zero_b["task_id"]),
            "hit_d": self.hit_row(cand_a, task_id=one_d["task_id"]),
            "hit_e": self.hit_row(cand_a, task_id=many_e["task_id"]),
        }

    # ---------- 零应用交付：跨任务一律拒写 ----------

    def test_zero_application_delivery_cannot_cross_tasks_for_pending_or_not_applicable(self):
        scene = self.scene()
        candidates = [scene["cand_a"], scene["cand_b"]]
        before = self.snapshot(candidates)
        for judgment in ("pending", "not_applicable"):
            for label, hit, selectors in (
                    ("explicit-task", scene["hit_a"], {"task_id": scene["task_a"]}),
                    ("route-only", scene["hit_route_c"], {"route_id": "TEST-route-c"})):
                with self.subTest(judgment=judgment, locate=label):
                    code, payload = self.advise(
                        "advice-cross-%s-%s.json" % (judgment, label),
                        self.disposition_for(
                            hit, scene["cand_a"], judgment=judgment,
                            delivery_event_id=scene["zero_b"]["receipt"]["event_id"], **selectors))
                    self.assertEqual(1, code, payload)
                    self.assertEqual("blocked", payload["status"], payload)
                    self.assertRegex(payload["error"], r"处置证据与命中实际绑定的任务不一致")
        self.assert_untouched(before, self.snapshot(candidates))

    def test_zero_application_delivery_cannot_cross_tasks_for_applicable(self):
        scene = self.scene()
        candidates = [scene["cand_a"], scene["cand_b"]]
        before = self.snapshot(candidates)
        for label, hit, selectors in (
                ("explicit-task", scene["hit_a"], {"task_id": scene["task_a"]}),
                ("route-only", scene["hit_route_c"], {"route_id": "TEST-route-c"})):
            with self.subTest(locate=label):
                code, payload = self.advise(
                    "advice-cross-applicable-%s.json" % label,
                    self.disposition_for(
                        hit, scene["cand_a"], judgment="applicable",
                        delivery_event_id=scene["zero_b"]["receipt"]["event_id"], **selectors))
                self.assertEqual(1, code, payload)
                self.assertEqual("blocked", payload["status"], payload)
                # 零应用交付既进不了跨任务一致性判定，也无法唯一反查本候选应用：
                # 两条理由都是合法拒写，但绝不能写出结论。
                self.assertRegex(payload["error"],
                                 r"处置证据与命中实际绑定的任务不一致|实际应用记录（唯一）")
        self.assert_untouched(before, self.snapshot(candidates))

    # ---------- 零应用交付：同任务仍合法，适用仍须实际应用 ----------

    def test_zero_application_delivery_is_legal_only_on_its_own_task(self):
        scene = self.scene()
        zero = scene["zero_b"]
        code, pending = self.advise("advice-own-pending.json", self.disposition_for(
            scene["hit_b"], scene["cand_a"], judgment="pending",
            task_id=zero["task_id"], delivery_event_id=zero["receipt"]["event_id"]))
        self.assertEqual(0, code, pending)
        self.assertEqual("待核对", pending["judgment_label"])
        self.assertEqual(zero["task_id"], pending["task_id"])
        code, declined = self.advise("advice-own-not-applicable.json", self.disposition_for(
            scene["hit_b"], scene["cand_a"], judgment="not_applicable",
            task_id=zero["task_id"], delivery_event_id=zero["receipt"]["event_id"],
            revises=pending["disposition_id"]))
        self.assertEqual(0, code, declined)
        self.assertEqual("不适用", declined["judgment_label"])
        self.assertEqual(zero["task_id"], declined["task_id"])
        viewed = self.hit_row(scene["cand_a"], task_id=zero["task_id"])
        self.assertEqual(zero["receipt"]["event_id"], viewed["evidence"]["delivery"]["event_id"])
        self.assertEqual("accept", viewed["evidence"]["delivery"]["decision"])
        self.assertIsNone(viewed["evidence"]["application"])
        # 既有语义：零应用交付无法唯一反查本候选应用，适用仍必须拒写。
        before = self.snapshot([scene["cand_a"], scene["cand_b"]])
        code, payload = self.advise("advice-own-applicable.json", self.disposition_for(
            scene["hit_b"], scene["cand_a"], judgment="applicable",
            task_id=zero["task_id"], delivery_event_id=zero["receipt"]["event_id"],
            revises=declined["disposition_id"]))
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assertRegex(payload["error"], r"实际应用记录（唯一）")
        self.assert_untouched(before, self.snapshot([scene["cand_a"], scene["cand_b"]]))

    # ---------- 一应用交付：跨任务拒写，同任务合法 ----------

    def test_one_application_delivery_cannot_cross_tasks_but_binds_on_its_own_task(self):
        scene = self.scene()
        one = scene["one_d"]
        candidates = [scene["cand_a"], scene["cand_b"]]
        before = self.snapshot(candidates)
        for judgment in ("pending", "applicable", "not_applicable"):
            with self.subTest(judgment=judgment):
                code, payload = self.advise(
                    "advice-one-cross-%s.json" % judgment,
                    self.disposition_for(
                        scene["hit_a"], scene["cand_a"], judgment=judgment, task_id=scene["task_a"],
                        delivery_event_id=one["receipt"]["event_id"]))
                self.assertEqual(1, code, payload)
                self.assertEqual("blocked", payload["status"], payload)
                self.assertRegex(payload["error"], r"处置证据与命中实际绑定的任务不一致")
        self.assert_untouched(before, self.snapshot(candidates))

        code, payload = self.advise("advice-one-own.json", self.disposition_for(
            scene["hit_d"], scene["cand_a"], judgment="applicable",
            task_id=one["task_id"], delivery_event_id=one["receipt"]["event_id"]))
        self.assertEqual(0, code, payload)
        self.assertEqual("适用", payload["judgment_label"])
        self.assertEqual(one["application_ids"][0], payload["application_id"],
                         "只传交付时必须唯一反查到本候选在该任务上的应用")
        self.assertEqual(one["task_id"], payload["task_id"])

    # ---------- 多应用交付：跨任务拒写，同任务仍逐条联合核验 ----------

    def test_multi_application_delivery_cannot_cross_tasks_but_still_reverifies_on_its_own_task(self):
        scene = self.scene()
        many = scene["many_e"]
        candidates = [scene["cand_a"], scene["cand_b"]]
        before = self.snapshot(candidates)
        for judgment in ("pending", "applicable", "not_applicable"):
            with self.subTest(judgment=judgment):
                code, payload = self.advise(
                    "advice-many-cross-%s.json" % judgment,
                    self.disposition_for(
                        scene["hit_a"], scene["cand_a"], judgment=judgment, task_id=scene["task_a"],
                        delivery_event_id=many["receipt"]["event_id"]))
                self.assertEqual(1, code, payload)
                self.assertEqual("blocked", payload["status"], payload)
                self.assertRegex(payload["error"], r"处置证据与命中实际绑定的任务不一致")
        self.assert_untouched(before, self.snapshot(candidates))

        code, payload = self.advise("advice-many-own.json", self.disposition_for(
            scene["hit_e"], scene["cand_a"], judgment="applicable",
            task_id=many["task_id"], delivery_event_id=many["receipt"]["event_id"]))
        self.assertEqual(0, code, payload)
        self.assertEqual("适用", payload["judgment_label"])
        self.assertEqual(many["evidence"][scene["cand_a"]["task_id"]]["sha256"],
                         self.hit_row(scene["cand_a"], task_id=many["task_id"])
                         ["evidence"]["application"]["execution_evidence"][0]["sha256"])
        # 既有语义：同一次交付接受的另一候选证据坏了，本候选的改判必须拒写。
        other = many["evidence"][scene["cand_b"]["task_id"]]
        Path(other["path"]).write_text("TEST other candidate evidence tampered after delivery")
        before = self.snapshot(candidates)
        code, payload = self.advise("advice-many-own-revise.json", self.disposition_for(
            scene["hit_e"], scene["cand_a"], judgment="applicable",
            task_id=many["task_id"], delivery_event_id=many["receipt"]["event_id"],
            revises=payload["disposition_id"]))
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assertRegex(payload["error"],
                         r"execution evidence|regular file inside the authorized task workspace")
        self.assert_untouched(before, self.snapshot(candidates))

    # ---------- 纯路由命中：结论任务必须落到交付所属任务并过普通任务判定 ----------

    def test_route_only_hit_without_local_task_row_keeps_the_delivery_task_identity(self):
        scene = self.scene()
        zero = scene["zero_b"]
        code, payload = self.advise("advice-route-direct.json", self.disposition_for(
            scene["hit_route_direct"], scene["cand_a"], judgment="pending",
            route_id="TEST-route-direct", delivery_event_id=zero["receipt"]["event_id"]))
        self.assertEqual(0, code, payload)
        self.assertEqual("待核对", payload["judgment_label"])
        self.assertEqual(zero["task_id"], payload["task_id"],
                         "直答路由命中写结论时必须落到交付所属任务，不能留空绕过普通任务判定")
        viewed = self.hit_row(scene["cand_a"], route_id="TEST-route-direct")
        self.assertEqual(zero["task_id"], viewed["task_id"])
        self.assertEqual(zero["receipt"]["event_id"], viewed["evidence"]["delivery"]["event_id"])

    def test_review_tasks_stay_out_of_hits_and_cannot_be_a_checking_source(self):
        candidate = self.candidate("TEST 独立验收候选 审查隔离")
        review = self.store.submit("TEST 独立审查壳任务", 1, route_decision_id="TEST-route-review",
                                   snapshot={"task_purpose": "review",
                                             "experience_policy": {"version": 1, "kind": "audit"}})
        entries = [item for item in match_trials(self.store, "parse-fixture")
                   if item["candidate_id"] == candidate["task_id"]]
        self.assertEqual(1, len(entries), entries)
        skipped = record_hits(self.store, route_id="TEST-route-review", suggestions=entries)
        self.assertEqual("skipped_review_task", skipped["status"], skipped)
        self.assertEqual(0, self.event_count("memory.advice_hit_recorded"))

        self.register_hit(candidate, task_id=self.real_task_id)
        hit = self.hit_row(candidate, task_id=self.real_task_id)
        before = self.snapshot([candidate])
        code, payload = self.advise("advice-review-source.json", self.disposition_for(
            hit, candidate, judgment="pending", task_id=review))
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assertRegex(payload["error"], r"真实日常任务")
        self.assert_untouched(before, self.snapshot([candidate]))

    # ---------- 交付自身缺任务身份：不可引用 ----------

    def test_delivery_without_its_own_task_identity_cannot_be_cited(self):
        candidate = self.candidate("TEST 独立验收候选 交付身份")
        self.register_hit(candidate, task_id=self.real_task_id)
        hit = self.hit_row(candidate, task_id=self.real_task_id)
        # 业务入口不会产出缺 real_task_id 的交付；这是唯一能构造该畸形事件的写法。
        orphan = {"decision": "accept", "real_task_id": "", "message_id": "TEST-orphan-delivery",
                  "source_ref": "TEST orphan", "artifact": self.artifact,
                  "application_ids": [], "input_sha256": "0" * 64,
                  "origin": "user", "user_message": "交付"}
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            orphan_id = self.store._append_event_tx(conn, None, "task.delivery_recorded", orphan)
        before = self.snapshot([candidate])
        for judgment in ("pending", "applicable", "not_applicable"):
            with self.subTest(judgment=judgment):
                code, payload = self.advise(
                    "advice-orphan-%s.json" % judgment,
                    self.disposition_for(hit, candidate, judgment=judgment,
                                         task_id=self.real_task_id, delivery_event_id=orphan_id))
                self.assertEqual(1, code, payload)
                self.assertEqual("blocked", payload["status"], payload)
                self.assertRegex(payload["error"], r"needs its own real_task_id")
        self.assert_untouched(before, self.snapshot([candidate]))

    # ---------- 既有语义不被修复破坏 ----------

    def test_existing_judgment_semantics_are_preserved(self):
        scene = self.scene()
        cand_a, zero, many = scene["cand_a"], scene["zero_b"], scene["many_e"]
        candidates = [cand_a, scene["cand_b"]]
        before = self.snapshot(candidates)
        # 适用必须绑定既有应用记录或已验收交付事件。
        code, payload = self.advise("advice-bare-applicable.json", self.disposition_for(
            scene["hit_a"], cand_a, judgment="applicable", task_id=scene["task_a"]))
        self.assertEqual(1, code, payload)
        self.assertRegex(payload["error"], r"适用结论必须绑定")
        # 不适用不能同时声明实际应用记录。
        code, payload = self.advise("advice-declined-with-application.json", self.disposition_for(
            scene["hit_e"], cand_a, judgment="not_applicable", task_id=many["task_id"],
            application_id=many["application_ids"][0],
            delivery_event_id=many["receipt"]["event_id"]))
        self.assertEqual(1, code, payload)
        self.assertRegex(payload["error"], r"不适用结论不能同时声明")
        # 交付没有接受被显式绑定的应用：拒写。
        code, payload = self.advise("advice-unaccepted-application.json", self.disposition_for(
            scene["hit_e"], cand_a, judgment="applicable", task_id=many["task_id"],
            application_id=many["application_ids"][0],
            delivery_event_id=zero["receipt"]["event_id"]))
        self.assertEqual(1, code, payload)
        self.assertRegex(payload["error"], r"处置证据与命中实际绑定的任务不一致|delivery did not accept")
        self.assert_untouched(before, self.snapshot(candidates))
        # 建议账永远不写审批、不计正式复用。
        self.assertEqual(0, self.count("memory_reuse"))
        self.assertEqual(0, self.event_count("memory.reuse_scored"))


class RouteOnlyRevisionOwnershipAcceptance(Item1Base):
    """无本地任务行的直答路由命中：首次从交付取得任务身份后，改判不得转移或抹除归属。

    r5 正式审查阻断（池 Codex 提出，独立探针在 r5 冻结代码上实测成立）：直答路由命中
    本地没有任务行时命中分域为空，改判只核对 revises 号，不核对已记录的任务归属。
    同一命中可以先绑定任务 A 的已验收交付，再用任务 B 的已验收交付改判，结论归属被
    转到任务 B，历史同时含两个任务，按任务 A 查询仍可见该命中。

    本类只断言行为不变量，不绑定任何实现文案：换任务必须原子拒写（事件数、真实链头、
    旧结论全不变）；省略新任务信息时不得把已记录的归属抹成空或换成别的任务。

    全部业务写操作走正式入口（task-result-register / memory-delivery-record
    --user-decision / memory-advice-record），只在临时库与临时工作区内进行；
    命中登记沿用日常链路调用的 record_hits。
    """

    ROUTE = "TEST-route-direct"
    OTHER_ROUTE = "TEST-route-other"

    # ---------- 夹具 ----------

    def candidate(self, title):
        candidate = self.store.create_authored_candidate(
            title, "TEST 独立验收候选正文：" + title,
            self.cfg.runtime_dir / "memory-outbox",
            author="TEST-acceptance-author", experience_kind="method",
            problem_key="parse-fixture")
        candidate = _admit_authored_candidate(self.store, candidate)
        self.store.review_memory(candidate["task_id"], "delivery", "approve",
                                 "TEST 独立验收初审", candidate["evidence_sha256"])
        return candidate

    def cli(self, *argv):
        return _run_cli(["--config", str(self.cfg.path), *argv])

    def receipt(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def file_in(self, workspace, name, content):
        path = Path(workspace) / name
        path.write_text(content)
        return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    def record_delivery_via_cli(self, name, *, task_id, artifact, delivery_record, message_id):
        code, payload = self.cli(
            "memory-delivery-record", "--receipt",
            self.receipt(name, {"real_task_id": task_id, "artifact": artifact,
                                "message_id": message_id,
                                "source_ref": "TEST explicit human event",
                                "user_message": "交付",
                                "delivery_record": delivery_record}),
            "--user-decision")
        self.assertEqual(0, code, payload)
        self.assertTrue(payload.get("ok"), payload)
        return payload["receipt"]

    def advise(self, name, value):
        return self.cli("memory-advice-record", "--receipt", self.receipt(name, value))

    def register_hit(self, candidate, *, route_id):
        entries = [item for item in match_trials(self.store, "parse-fixture")
                   if item["candidate_id"] == candidate["task_id"]]
        self.assertEqual(1, len(entries), entries)
        result = record_hits(self.store, route_id=route_id, suggestions=entries)
        self.assertEqual("recorded", result["status"], result)
        return self.hit_row(candidate, route_id=route_id)

    def hit_row(self, candidate, *, route_id):
        rows = [row for row in self.ledger_rows(candidate["task_id"])
                if row["hit_binding"]["route_id"] == route_id]
        self.assertEqual(1, len(rows), rows)
        return rows[0]

    def rows_for_task(self, candidate, task_id):
        """按任务查询：这条命中上的结论该不该出现在这个任务的视图里。"""
        view = read_dispositions(self.store, candidate_id=candidate["task_id"], task_id=task_id)
        self.assertTrue(view["ok"], view)
        return [row for row in view["items"] if row["hit_source"] == "ledger"]

    def zero_application_delivery(self, name):
        """合法普通任务 + 已验收交付，交付不带任何应用记录（application_ids=[]）。

        任务不带 route_decision_id：直答路由命中必须保持“本地没有任何任务行”。
        """
        task = self.store.submit("TEST 独立验收普通任务 " + name, 1, snapshot={
            "task_purpose": "user_task",
            "experience_policy": {"version": 1, "kind": "method", "problem_key": "parse-fixture"}})
        result = "TEST 独立验收普通任务已完成 " + name
        self.store.complete_manually(task, result)
        workspace = self.root / ("owner-" + name)
        workspace.mkdir()
        artifact = dict(self.file_in(workspace, "product-%s.txt" % name,
                                     "TEST delivered product " + name), version="v1")
        real = {"id": task, "workspace": str(workspace), "problem_key": "parse-fixture",
                "task_type": "TEST ordinary", "description": "TEST zero-app task " + name,
                "authorization_ref": "TEST user request " + name}
        code, out = self.cli("task-result-register", "--receipt", self.receipt(
            "register-%s.json" % name,
            {"version": 1, "real_task": real, "artifact": artifact,
             "result": self.file_in(workspace, "result-%s.txt" % name, result)}))
        self.assertEqual(0, code, out)
        receipt = self.record_delivery_via_cli(
            "delivery-%s.json" % name, task_id=task, artifact=artifact,
            delivery_record=self.file_in(workspace, "delivery-%s.md" % name,
                                         "TEST user acceptance " + name),
            message_id="TEST-owner-message-" + name)
        self.assertEqual([], receipt["application_ids"], "零应用交付不得带应用编号")
        return {"task_id": task, "workspace": workspace, "artifact": artifact, "receipt": receipt}

    def disposition_for(self, hit, candidate, *, judgment, route_id, delivery_event_id=None,
                        revises=None):
        value = {"version": 1, "hit_id": hit["hit"]["hit_id"],
                 "candidate_id": candidate["task_id"], "judgment": judgment,
                 "checked_by": "TEST-acceptance-executor",
                 "reason": "TEST 独立验收：执行者核对了本次命中",
                 "route_id": route_id}
        if delivery_event_id:
            value["delivery_event_id"] = delivery_event_id
        if revises:
            value["revises"] = revises
        return value

    def snapshot(self, candidates):
        return {
            "chain": self.store.verify_event_chain(),
            "events": self.count("events"),
            "hits": self.event_count("memory.advice_hit_recorded"),
            "dispositions": self.event_count("memory.advice_disposition_recorded"),
            "applications": self.event_count("memory.application_recorded"),
            "deliveries": self.event_count("task.delivery_recorded"),
            "reviews": self.count("memory_reviews"),
            "reuse": self.count("memory_reuse"),
            "views": {c["task_id"]: read_dispositions(self.store, candidate_id=c["task_id"])
                      for c in candidates},
            "by_task": {c["task_id"]: {
                task: read_dispositions(self.store, candidate_id=c["task_id"], task_id=task)
                for task in self.task_ids} for c in candidates},
        }

    def assert_untouched(self, before, after):
        """拒写必须是原子的：真实事件数、链头哈希、旧结论、按任务视图全部不变。"""
        self.assertTrue(after["chain"]["ok"], after["chain"])
        self.assertEqual(before["chain"]["events"], after["chain"]["events"], "真实事件数变了")
        self.assertEqual(before["chain"]["head"], after["chain"]["head"], "链头哈希变了")
        self.assertEqual(before["events"], after["events"])
        self.assertEqual(before["hits"], after["hits"])
        self.assertEqual(before["dispositions"], after["dispositions"])
        self.assertEqual(before["applications"], after["applications"])
        self.assertEqual(before["deliveries"], after["deliveries"])
        self.assertEqual(before["reviews"], after["reviews"])
        self.assertEqual(before["reuse"], after["reuse"])
        self.assertEqual(before["views"], after["views"], "旧结论被改动了")
        self.assertEqual(before["by_task"], after["by_task"], "按任务查询的归属被改动了")

    def scene(self):
        cand_a = self.candidate("TEST 独立验收候选 A")
        cand_b = self.candidate("TEST 独立验收候选 B")
        hit_a = self.register_hit(cand_a, route_id=self.ROUTE)
        hit_b = self.register_hit(cand_b, route_id=self.OTHER_ROUTE)
        zero_a = self.zero_application_delivery("a")
        zero_b = self.zero_application_delivery("b")
        self.task_ids = (zero_a["task_id"], zero_b["task_id"])
        # 两条路由本地都没有任何任务行：直答命中分域为空。
        with self.store.read_only() as conn:
            for route in (self.ROUTE, self.OTHER_ROUTE):
                rows = conn.execute(
                    "SELECT count(*) FROM tasks WHERE route_decision_id=?", (route,)).fetchone()
                self.assertEqual(0, rows[0], "直答路由必须没有本地任务行")
        return {"cand_a": cand_a, "cand_b": cand_b,
                "hit_a": hit_a, "hit_b": hit_b,
                "zero_a": zero_a, "zero_b": zero_b}

    def first_pending_on(self, name, scene, *, hit, candidate, route_id, delivery):
        code, payload = self.advise(name, self.disposition_for(
            hit, candidate, judgment="pending", route_id=route_id,
            delivery_event_id=delivery["receipt"]["event_id"]))
        self.assertEqual(0, code, payload)
        self.assertEqual("待核对", payload["judgment_label"])
        self.assertEqual(delivery["task_id"], payload["task_id"],
                         "直答路由命中首次写结论时必须落到交付所属任务")
        return payload

    # ---------- 首次绑定：合法取得任务身份 ----------

    def test_first_judgment_on_a_route_only_hit_binds_its_own_delivery_task(self):
        scene = self.scene()
        before = self.count("events")
        payload = self.first_pending_on(
            "advice-first-a.json", scene, hit=scene["hit_a"], candidate=scene["cand_a"],
            route_id=self.ROUTE, delivery=scene["zero_a"])
        self.assertEqual(before + 1, self.count("events"))
        viewed = self.hit_row(scene["cand_a"], route_id=self.ROUTE)
        self.assertEqual(scene["zero_a"]["task_id"], viewed["task_id"])
        self.assertEqual(scene["zero_a"]["receipt"]["event_id"],
                         viewed["evidence"]["delivery"]["event_id"])
        self.assertEqual(1, len(viewed["history"]))
        self.assertEqual([scene["zero_a"]["task_id"]],
                         [item["task_id"] for item in viewed["history"]])

    # ---------- 同任务改判：成功且归属不变 ----------

    def test_same_task_revision_succeeds_and_keeps_the_task_ownership(self):
        scene = self.scene()
        first = self.first_pending_on(
            "advice-first-a.json", scene, hit=scene["hit_a"], candidate=scene["cand_a"],
            route_id=self.ROUTE, delivery=scene["zero_a"])
        before = self.count("events")
        code, payload = self.advise("advice-revise-same.json", self.disposition_for(
            scene["hit_a"], scene["cand_a"], judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=scene["zero_a"]["receipt"]["event_id"],
            revises=first["disposition_id"]))
        self.assertEqual(0, code, payload)
        self.assertEqual("不适用", payload["judgment_label"])
        self.assertEqual(scene["zero_a"]["task_id"], payload["task_id"])
        self.assertEqual(before + 1, self.count("events"))
        viewed = self.hit_row(scene["cand_a"], route_id=self.ROUTE)
        self.assertEqual("not_applicable", viewed["judgment"])
        self.assertEqual(2, len(viewed["history"]))
        self.assertEqual({scene["zero_a"]["task_id"]},
                         {item["task_id"] for item in viewed["history"]})

    def test_a_chain_of_same_task_revisions_keeps_one_owner(self):
        scene = self.scene()
        first = self.first_pending_on(
            "advice-first-a.json", scene, hit=scene["hit_a"], candidate=scene["cand_a"],
            route_id=self.ROUTE, delivery=scene["zero_a"])
        ids = [first["disposition_id"]]
        for step, judgment in enumerate(("not_applicable", "pending", "not_applicable")):
            code, payload = self.advise("advice-chain-%d.json" % step, self.disposition_for(
                scene["hit_a"], scene["cand_a"], judgment=judgment, route_id=self.ROUTE,
                delivery_event_id=scene["zero_a"]["receipt"]["event_id"], revises=ids[-1]))
            self.assertEqual(0, code, payload)
            self.assertEqual(scene["zero_a"]["task_id"], payload["task_id"])
            ids.append(payload["disposition_id"])
        viewed = self.hit_row(scene["cand_a"], route_id=self.ROUTE)
        self.assertEqual(4, len(viewed["history"]))
        self.assertEqual({scene["zero_a"]["task_id"]},
                         {item["task_id"] for item in viewed["history"]})
        # 换任务的改判在链的任意一环都必须原子拒写。
        candidates = [scene["cand_a"], scene["cand_b"]]
        before = self.snapshot(candidates)
        code, payload = self.advise("advice-chain-cross.json", self.disposition_for(
            scene["hit_a"], scene["cand_a"], judgment="pending", route_id=self.ROUTE,
            delivery_event_id=scene["zero_b"]["receipt"]["event_id"], revises=ids[-1]))
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, self.snapshot(candidates))

    # ---------- 换任务改判：原子拒绝，归属与历史不变 ----------

    def test_cross_task_revision_is_atomically_rejected(self):
        scene = self.scene()
        first = self.first_pending_on(
            "advice-first-a.json", scene, hit=scene["hit_a"], candidate=scene["cand_a"],
            route_id=self.ROUTE, delivery=scene["zero_a"])
        candidates = [scene["cand_a"], scene["cand_b"]]
        before = self.snapshot(candidates)
        for judgment in ("pending", "not_applicable", "applicable"):
            with self.subTest(judgment=judgment):
                code, payload = self.advise("advice-revise-cross-%s.json" % judgment,
                                            self.disposition_for(
                    scene["hit_a"], scene["cand_a"], judgment=judgment, route_id=self.ROUTE,
                    delivery_event_id=scene["zero_b"]["receipt"]["event_id"],
                    revises=first["disposition_id"]))
                self.assertEqual(1, code, payload)
                self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, self.snapshot(candidates))

        viewed = self.hit_row(scene["cand_a"], route_id=self.ROUTE)
        self.assertEqual(scene["zero_a"]["task_id"], viewed["task_id"],
                         "归属不得被改判转到任务 B")
        self.assertEqual("pending", viewed["judgment"])
        self.assertEqual(1, len(viewed["history"]))
        self.assertEqual({scene["zero_a"]["task_id"]},
                         {item["task_id"] for item in viewed["history"]})

        rows_a = self.rows_for_task(scene["cand_a"], scene["zero_a"]["task_id"])
        self.assertEqual(1, len(rows_a), rows_a)
        self.assertEqual(scene["zero_a"]["task_id"], rows_a[0]["task_id"])
        rows_b = self.rows_for_task(scene["cand_a"], scene["zero_b"]["task_id"])
        self.assertEqual([], rows_b, "任务 B 不得看见任务 A 命中上的结论")

    # ---------- 省略新任务信息：不得抹除已记录归属 ----------

    def test_revision_without_new_task_information_never_erases_the_ownership(self):
        scene = self.scene()
        first = self.first_pending_on(
            "advice-first-a.json", scene, hit=scene["hit_a"], candidate=scene["cand_a"],
            route_id=self.ROUTE, delivery=scene["zero_a"])
        candidates = [scene["cand_a"], scene["cand_b"]]
        before = self.snapshot(candidates)
        code, payload = self.advise("advice-revise-bare.json", self.disposition_for(
            scene["hit_a"], scene["cand_a"], judgment="not_applicable", route_id=self.ROUTE,
            revises=first["disposition_id"]))
        after = self.snapshot(candidates)
        if code == 0:
            # 允许沿用已记录归属继续改判，但绝不能把归属抹成空或换成别的任务。
            self.assertEqual(scene["zero_a"]["task_id"], payload["task_id"],
                             "省略新任务信息时改判不得抹除已记录的任务归属")
            self.assertEqual(before["chain"]["events"] + 1, after["chain"]["events"])
            self.assertNotEqual(before["chain"]["head"], after["chain"]["head"])
        else:
            self.assertEqual(1, code, payload)
            self.assertEqual("blocked", payload["status"], payload)
            self.assert_untouched(before, after)
        viewed = self.hit_row(scene["cand_a"], route_id=self.ROUTE)
        self.assertEqual(scene["zero_a"]["task_id"], viewed["task_id"],
                         "改判后归属必须仍是任务 A，不得为空")
        self.assertNotIn(None, {item["task_id"] for item in viewed["history"]})
        self.assertEqual({scene["zero_a"]["task_id"]},
                         {item["task_id"] for item in viewed["history"]})
        self.assertEqual([], self.rows_for_task(scene["cand_a"], scene["zero_b"]["task_id"]))

    # ---------- 独立命中不受连坐 ----------

    def test_rejected_cross_task_revision_does_not_disturb_an_independent_hit(self):
        scene = self.scene()
        first = self.first_pending_on(
            "advice-first-a.json", scene, hit=scene["hit_a"], candidate=scene["cand_a"],
            route_id=self.ROUTE, delivery=scene["zero_a"])
        own = self.first_pending_on(
            "advice-other-first.json", scene, hit=scene["hit_b"], candidate=scene["cand_b"],
            route_id=self.OTHER_ROUTE, delivery=scene["zero_b"])
        candidates = [scene["cand_a"], scene["cand_b"]]
        before = self.snapshot(candidates)
        code, payload = self.advise("advice-revise-cross.json", self.disposition_for(
            scene["hit_a"], scene["cand_a"], judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=scene["zero_b"]["receipt"]["event_id"],
            revises=first["disposition_id"]))
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, self.snapshot(candidates))

        # 独立命中仍可继续同任务改判，不受被拒写入影响。
        code, revised = self.advise("advice-other-revise.json", self.disposition_for(
            scene["hit_b"], scene["cand_b"], judgment="not_applicable", route_id=self.OTHER_ROUTE,
            delivery_event_id=scene["zero_b"]["receipt"]["event_id"],
            revises=own["disposition_id"]))
        self.assertEqual(0, code, revised)
        self.assertEqual(scene["zero_b"]["task_id"], revised["task_id"])
        viewed = self.hit_row(scene["cand_b"], route_id=self.OTHER_ROUTE)
        self.assertEqual({scene["zero_b"]["task_id"]},
                         {item["task_id"] for item in viewed["history"]})
        # 独立命中的归属没有被任务 A 的结论污染。
        self.assertEqual([], self.rows_for_task(scene["cand_b"], scene["zero_a"]["task_id"]))


class LegacyUnscopedRebindingAcceptance(Item1Base):
    """旧无绑定结论在第二条命中出现后不得被换任务改绑（r6 正式审查阻断）。

    r6 正式审查阻断（池 Codex 提出，独立探针在 r6 冻结代码上用真实 CLI 与临时库实测成立）：
    写事务只在「按绑定匹配不到记录、且该 hit_id 全库命中唯一」时才把旧无绑定结论并入历史。
    同一候选版本与关键词被第二条路由再次命中后唯一性不再成立，旧结论从写历史中消失；
    此时对原路由用任务 B 的已验收零应用交付提交待核对并省略 revises，claims 只含 B、
    latest 为空，事件被追加，原路由归属由 A 变为 B。另有读写不一致：已有带绑定结论时
    写侧跳过全部无绑定历史，读侧仍合并它。

    本类只断言行为不变量，不绑定任何实现文案：旧无绑定结论记录过的任务归属不得被任何
    后续写入改绑到别的任务，拒写必须原子（真实事件数、真实链头、旧结论原始载荷、按任务
    A／B 查询全部不变）；旧结论必须始终可诊断（出现在历史里或被 problems 明确点名）；
    唯一命中下的同任务改判与幂等重试、没有旧无绑定历史时两条路由各自合法独立，都不得被误伤。

    旧无绑定结论是历史数据形态，现行正式入口写不出带绑定列的相反形态，因此只有这一条
    历史事件按旧库原样补进临时事件链；其余全部业务写操作走正式入口
    （task-result-register / memory-delivery-record --user-decision / memory-advice-record），
    命中登记沿用日常链路调用的 record_hits。
    """

    ROUTE = "TEST-route-legacy"
    OTHER_ROUTE = "TEST-route-legacy-2"

    # ---------- 夹具 ----------

    def candidate(self, title):
        candidate = self.store.create_authored_candidate(
            title, "TEST 独立验收候选正文：" + title,
            self.cfg.runtime_dir / "memory-outbox",
            author="TEST-acceptance-author", experience_kind="method",
            problem_key="parse-fixture")
        candidate = _admit_authored_candidate(self.store, candidate)
        self.store.review_memory(candidate["task_id"], "delivery", "approve",
                                 "TEST 独立验收初审", candidate["evidence_sha256"])
        return candidate

    def cli(self, *argv):
        return _run_cli(["--config", str(self.cfg.path), *argv])

    def receipt(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def file_in(self, workspace, name, content):
        path = Path(workspace) / name
        path.write_text(content)
        return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    def record_delivery_via_cli(self, name, *, task_id, artifact, delivery_record, message_id):
        code, payload = self.cli(
            "memory-delivery-record", "--receipt",
            self.receipt(name, {"real_task_id": task_id, "artifact": artifact,
                                "message_id": message_id,
                                "source_ref": "TEST explicit human event",
                                "user_message": "交付",
                                "delivery_record": delivery_record}),
            "--user-decision")
        self.assertEqual(0, code, payload)
        self.assertTrue(payload.get("ok"), payload)
        return payload["receipt"]

    def advise(self, name, value):
        return self.cli("memory-advice-record", "--receipt", self.receipt(name, value))

    def register_hit(self, candidate, *, route_id):
        entries = [item for item in match_trials(self.store, "parse-fixture")
                   if item["candidate_id"] == candidate["task_id"]]
        self.assertEqual(1, len(entries), entries)
        result = record_hits(self.store, route_id=route_id, suggestions=entries)
        self.assertEqual("recorded", result["status"], result)
        return self.hit_row(candidate, route_id=route_id)

    def hit_row(self, candidate, *, route_id):
        rows = [row for row in self.ledger_rows(candidate["task_id"])
                if row["hit_binding"]["route_id"] == route_id]
        self.assertEqual(1, len(rows), rows)
        return rows[0]

    def rows_for_task(self, candidate, task_id):
        view = read_dispositions(self.store, candidate_id=candidate["task_id"], task_id=task_id)
        self.assertTrue(view["ok"], view)
        return [row for row in view["items"] if row["hit_source"] == "ledger"]

    def zero_application_delivery(self, name):
        """合法普通任务 + 已验收交付，交付不带任何应用记录（application_ids=[]）。

        任务不带 route_decision_id：直答路由命中必须保持「本地没有任何任务行」。
        """
        task = self.store.submit("TEST 独立验收普通任务 " + name, 1, snapshot={
            "task_purpose": "user_task",
            "experience_policy": {"version": 1, "kind": "method", "problem_key": "parse-fixture"}})
        result = "TEST 独立验收普通任务已完成 " + name
        self.store.complete_manually(task, result)
        workspace = self.root / ("legacy-owner-" + name)
        workspace.mkdir()
        artifact = dict(self.file_in(workspace, "product-%s.txt" % name,
                                     "TEST delivered product " + name), version="v1")
        real = {"id": task, "workspace": str(workspace), "problem_key": "parse-fixture",
                "task_type": "TEST ordinary", "description": "TEST legacy task " + name,
                "authorization_ref": "TEST user request " + name}
        code, out = self.cli("task-result-register", "--receipt", self.receipt(
            "register-%s.json" % name,
            {"version": 1, "real_task": real, "artifact": artifact,
             "result": self.file_in(workspace, "result-%s.txt" % name, result)}))
        self.assertEqual(0, code, out)
        receipt = self.record_delivery_via_cli(
            "delivery-%s.json" % name, task_id=task, artifact=artifact,
            delivery_record=self.file_in(workspace, "delivery-%s.md" % name,
                                         "TEST user acceptance " + name),
            message_id="TEST-legacy-message-" + name)
        self.assertEqual([], receipt["application_ids"], "零应用交付不得带应用编号")
        return {"task_id": task, "workspace": workspace, "artifact": artifact, "receipt": receipt}

    def disposition_for(self, hit, candidate, *, judgment, route_id,
                        delivery_event_id=None, revises=None):
        value = {"version": 1, "hit_id": hit["hit"]["hit_id"],
                 "candidate_id": candidate["task_id"], "judgment": judgment,
                 "checked_by": "TEST-acceptance-executor",
                 "reason": "TEST 独立验收：执行者核对了本次命中",
                 "route_id": route_id}
        if delivery_event_id:
            value["delivery_event_id"] = delivery_event_id
        if revises:
            value["revises"] = revises
        return value

    def legacy_unscoped(self, candidate, row, *, task_id, delivery_event_id, judgment="pending"):
        """按旧库形态补一条没有 hit_route_id / hit_task_id 的历史结论事件。"""
        core = {"version": 1, "hit_id": row["hit"]["hit_id"],
                "candidate_id": candidate["task_id"],
                "candidate_sha256": row["candidate_sha256"],
                "task_id": task_id, "judgment": judgment,
                "checked_by": "TEST-legacy-executor",
                "reason": "TEST 独立验收：旧库无绑定结论",
                "missing_conditions": [], "verification_task_id": None,
                "application_id": None, "delivery_event_id": delivery_event_id,
                "revises": None, "counts_as_formal_reuse": False, "normal_retrieval": False}
        value = dict(core, disposition_id=digest(core), route_id=None)
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            event_id = self.store._append_event_tx(
                conn, candidate["task_id"], "memory.advice_disposition_recorded", value)
        return dict(value, event_id=event_id)

    def legacy_events(self):
        """事件链里仍然没有绑定列的结论原始载荷；用来证明旧结论没有被改写或消失。"""
        with self.store.read_only() as conn:
            rows = conn.execute(
                "SELECT event_id, payload_json FROM events WHERE event_type=? ORDER BY sequence",
                ("memory.advice_disposition_recorded",)).fetchall()
        result = []
        for row in rows:
            value = json.loads(row["payload_json"])
            if value.get("hit_route_id") is None and value.get("hit_task_id") is None:
                result.append((row["event_id"], row["payload_json"]))
        return result

    def hit_count(self, hit_id):
        with self.store.read_only() as conn:
            return conn.execute(
                "SELECT count(*) FROM events WHERE event_type=? AND "
                "json_extract(payload_json,'$.hit_id')=?",
                ("memory.advice_hit_recorded", hit_id)).fetchone()[0]

    def snapshot(self, candidates):
        return {
            "chain": self.store.verify_event_chain(),
            "events": self.count("events"),
            "hits": self.event_count("memory.advice_hit_recorded"),
            "dispositions": self.event_count("memory.advice_disposition_recorded"),
            "applications": self.event_count("memory.application_recorded"),
            "deliveries": self.event_count("task.delivery_recorded"),
            "reviews": self.count("memory_reviews"),
            "reuse": self.count("memory_reuse"),
            "views": {c["task_id"]: read_dispositions(self.store, candidate_id=c["task_id"])
                      for c in candidates},
            "by_task": {c["task_id"]: {
                task: read_dispositions(self.store, candidate_id=c["task_id"], task_id=task)
                for task in self.task_ids} for c in candidates},
            "legacy": self.legacy_events(),
        }

    def assert_untouched(self, before, after):
        """拒写必须是原子的：真实事件数、链头哈希、旧结论原始载荷、按任务视图全部不变。"""
        self.assertTrue(after["chain"]["ok"], after["chain"])
        self.assertEqual(before["chain"]["events"], after["chain"]["events"], "真实事件数变了")
        self.assertEqual(before["chain"]["head"], after["chain"]["head"], "链头哈希变了")
        self.assertEqual(before["events"], after["events"])
        self.assertEqual(before["hits"], after["hits"])
        self.assertEqual(before["dispositions"], after["dispositions"])
        self.assertEqual(before["applications"], after["applications"])
        self.assertEqual(before["deliveries"], after["deliveries"])
        self.assertEqual(before["reviews"], after["reviews"])
        self.assertEqual(before["reuse"], after["reuse"])
        self.assertEqual(before["views"], after["views"], "旧结论被改动了")
        self.assertEqual(before["by_task"], after["by_task"], "按任务查询的归属被改动了")
        self.assertEqual(before["legacy"], after["legacy"], "旧无绑定结论的原始载荷被改动了")

    def assert_legacy_diagnosable(self, candidate, legacy):
        """旧无绑定结论必须仍然可诊断：出现在某条命中的历史里，或被 problems 明确点名。"""
        view = read_dispositions(self.store, candidate_id=candidate["task_id"])
        self.assertTrue(view["ok"], view)
        in_history = any(entry["disposition_id"] == legacy["disposition_id"]
                         for item in view["items"] for entry in item["history"])
        in_problems = any(problem.get("event_id") == legacy["event_id"]
                          for problem in view["problems"])
        self.assertTrue(in_history or in_problems,
                        "旧无绑定结论既不在历史里也不在 problems 里，等于被静默丢弃")

    def assert_never_owned_by(self, candidate, task_id):
        """任何视图、任何历史条目都不得把这条命中记到被禁止的任务上。"""
        view = read_dispositions(self.store, candidate_id=candidate["task_id"])
        for item in view["items"]:
            self.assertNotEqual(task_id, item["task_id"], "结论归属被改到了被禁止的任务")
            for entry in item["history"]:
                self.assertNotEqual(task_id, entry["task_id"], "历史里出现了被禁止任务的结论")

    def scene(self):
        cand_a = self.candidate("TEST 独立验收候选 A")
        hit_a = self.register_hit(cand_a, route_id=self.ROUTE)
        zero_a = self.zero_application_delivery("a")
        zero_b = self.zero_application_delivery("b")
        self.task_ids = (zero_a["task_id"], zero_b["task_id"])
        with self.store.read_only() as conn:
            for route in (self.ROUTE, self.OTHER_ROUTE):
                rows = conn.execute(
                    "SELECT count(*) FROM tasks WHERE route_decision_id=?", (route,)).fetchone()
                self.assertEqual(0, rows[0], "直答路由必须没有本地任务行")
        return {"cand_a": cand_a, "hit_a": hit_a, "zero_a": zero_a, "zero_b": zero_b}

    # ---------- 核心阻断：第二条命中出现后不得换任务改绑 ----------

    def test_legacy_unscoped_conclusion_cannot_be_rebound_after_a_second_route_hit(self):
        scene = self.scene()
        legacy = self.legacy_unscoped(
            scene["cand_a"], scene["hit_a"], task_id=scene["zero_a"]["task_id"],
            delivery_event_id=scene["zero_a"]["receipt"]["event_id"])
        self.assertEqual(1, self.hit_count(legacy["hit_id"]))

        # 新增第二条路由命中：合法写入只允许多一条命中事件，旧结论不得被改写或丢弃。
        before_route = self.snapshot([scene["cand_a"]])
        self.register_hit(scene["cand_a"], route_id=self.OTHER_ROUTE)
        after_route = self.snapshot([scene["cand_a"]])
        self.assertEqual(2, self.hit_count(legacy["hit_id"]), "第二条路由必须真的落下一条命中")
        self.assertEqual(before_route["hits"] + 1, after_route["hits"])
        self.assertEqual(before_route["dispositions"], after_route["dispositions"])
        self.assertEqual(before_route["legacy"], after_route["legacy"],
                         "登记第二条命中不得改写旧无绑定结论")
        self.assert_legacy_diagnosable(scene["cand_a"], legacy)

        # 尝试把原路由上的结论改绑到任务 B：省略 revises 与带 revises 两种写法都必须原子拒写。
        candidates = [scene["cand_a"]]
        before = self.snapshot(candidates)
        for label, revises in (("bare", None), ("revises", legacy["disposition_id"])):
            with self.subTest(shape=label):
                code, payload = self.advise("advice-legacy-cross-%s.json" % label,
                                            self.disposition_for(
                    scene["hit_a"], scene["cand_a"], judgment="pending", route_id=self.ROUTE,
                    delivery_event_id=scene["zero_b"]["receipt"]["event_id"], revises=revises))
                self.assertEqual(1, code, payload)
                self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, self.snapshot(candidates))
        self.assert_legacy_diagnosable(scene["cand_a"], legacy)
        self.assert_never_owned_by(scene["cand_a"], scene["zero_b"]["task_id"])

        # 原路由的归属不得变成任务 B；旧结论记录的任务 A 也不得被抹掉。
        viewed = self.hit_row(scene["cand_a"], route_id=self.ROUTE)
        self.assertNotEqual(scene["zero_b"]["task_id"], viewed["task_id"])
        self.assert_never_owned_by(scene["cand_a"], scene["zero_b"]["task_id"])

    def test_legacy_unscoped_conclusion_cannot_be_rebound_on_the_new_route_either(self):
        """第二条路由本身是空的，但旧无绑定结论无法可靠归属，不得从空归属改绑到别的任务。"""
        scene = self.scene()
        legacy = self.legacy_unscoped(
            scene["cand_a"], scene["hit_a"], task_id=scene["zero_a"]["task_id"],
            delivery_event_id=scene["zero_a"]["receipt"]["event_id"])
        self.register_hit(scene["cand_a"], route_id=self.OTHER_ROUTE)
        hit_b = self.hit_row(scene["cand_a"], route_id=self.OTHER_ROUTE)
        self.assertEqual([], hit_b["history"], "新路由本身没有自己的结论历史")

        candidates = [scene["cand_a"]]
        before = self.snapshot(candidates)
        code, payload = self.advise("advice-legacy-new-route.json", self.disposition_for(
            hit_b, scene["cand_a"], judgment="pending", route_id=self.OTHER_ROUTE,
            delivery_event_id=scene["zero_b"]["receipt"]["event_id"]))
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, self.snapshot(candidates))
        self.assert_legacy_diagnosable(scene["cand_a"], legacy)
        self.assert_never_owned_by(scene["cand_a"], scene["zero_b"]["task_id"])

    # ---------- 唯一可归属：命中仍唯一时旧结论照常可用 ----------

    def test_unique_legacy_unscoped_conclusion_keeps_its_owner_and_still_allows_same_task(self):
        scene = self.scene()
        legacy = self.legacy_unscoped(
            scene["cand_a"], scene["hit_a"], task_id=scene["zero_a"]["task_id"],
            delivery_event_id=scene["zero_a"]["receipt"]["event_id"])
        self.assertEqual(1, self.hit_count(legacy["hit_id"]))

        viewed = self.hit_row(scene["cand_a"], route_id=self.ROUTE)
        self.assertEqual(scene["zero_a"]["task_id"], viewed["task_id"],
                         "唯一命中时旧无绑定结论必须仍归属任务 A")
        self.assertEqual(1, len(viewed["history"]))
        self.assertEqual(legacy["disposition_id"], viewed["history"][0]["disposition_id"])

        # 同任务改判仍然成功，归属不变。
        before_events = self.count("events")
        code, payload = self.advise("advice-legacy-same.json", self.disposition_for(
            scene["hit_a"], scene["cand_a"], judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=scene["zero_a"]["receipt"]["event_id"],
            revises=legacy["disposition_id"]))
        self.assertEqual(0, code, payload)
        self.assertEqual(scene["zero_a"]["task_id"], payload["task_id"])
        self.assertEqual(before_events + 1, self.count("events"))
        viewed = self.hit_row(scene["cand_a"], route_id=self.ROUTE)
        self.assertEqual("not_applicable", viewed["judgment"])
        self.assertEqual({scene["zero_a"]["task_id"]},
                         {item["task_id"] for item in viewed["history"]})

        # 换任务改判在唯一命中下同样必须原子拒写。
        candidates = [scene["cand_a"]]
        before = self.snapshot(candidates)
        code, payload = self.advise("advice-legacy-unique-cross.json", self.disposition_for(
            scene["hit_a"], scene["cand_a"], judgment="pending", route_id=self.ROUTE,
            delivery_event_id=scene["zero_b"]["receipt"]["event_id"],
            revises=payload["disposition_id"]))
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, self.snapshot(candidates))
        self.assert_never_owned_by(scene["cand_a"], scene["zero_b"]["task_id"])

    # ---------- 已有绑定与无绑定混合：读写口径必须一致 ----------

    def test_mixed_scoped_and_unscoped_history_cannot_be_rebound_on_either_route(self):
        scene = self.scene()
        legacy = self.legacy_unscoped(
            scene["cand_a"], scene["hit_a"], task_id=scene["zero_a"]["task_id"],
            delivery_event_id=scene["zero_a"]["receipt"]["event_id"])
        code, scoped = self.advise("advice-legacy-scoped.json", self.disposition_for(
            scene["hit_a"], scene["cand_a"], judgment="pending", route_id=self.ROUTE,
            delivery_event_id=scene["zero_a"]["receipt"]["event_id"],
            revises=legacy["disposition_id"]))
        self.assertEqual(0, code, scoped)
        self.assertEqual(scene["zero_a"]["task_id"], scoped["task_id"])
        self.register_hit(scene["cand_a"], route_id=self.OTHER_ROUTE)
        hit_b = self.hit_row(scene["cand_a"], route_id=self.OTHER_ROUTE)

        candidates = [scene["cand_a"]]
        before = self.snapshot(candidates)
        for label, hit, route in (("origin", scene["hit_a"], self.ROUTE),
                                  ("new", hit_b, self.OTHER_ROUTE)):
            for shape, revises in (("bare", None), ("revises", scoped["disposition_id"])):
                with self.subTest(route=label, shape=shape):
                    code, payload = self.advise(
                        "advice-mixed-cross-%s-%s.json" % (label, shape),
                        self.disposition_for(
                            hit, scene["cand_a"], judgment="pending", route_id=route,
                            delivery_event_id=scene["zero_b"]["receipt"]["event_id"],
                            revises=revises))
                    self.assertEqual(1, code, payload)
                    self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, self.snapshot(candidates))
        self.assert_legacy_diagnosable(scene["cand_a"], legacy)
        self.assert_never_owned_by(scene["cand_a"], scene["zero_b"]["task_id"])

    # ---------- 防误伤：没有旧无绑定历史时两条路由各自合法独立 ----------

    def test_routes_stay_independent_when_there_is_no_legacy_unscoped_history(self):
        scene = self.scene()
        self.register_hit(scene["cand_a"], route_id=self.OTHER_ROUTE)
        hit_b = self.hit_row(scene["cand_a"], route_id=self.OTHER_ROUTE)

        code, own_a = self.advise("advice-own-a.json", self.disposition_for(
            scene["hit_a"], scene["cand_a"], judgment="pending", route_id=self.ROUTE,
            delivery_event_id=scene["zero_a"]["receipt"]["event_id"]))
        self.assertEqual(0, code, own_a)
        self.assertEqual(scene["zero_a"]["task_id"], own_a["task_id"])
        code, own_b = self.advise("advice-own-b.json", self.disposition_for(
            hit_b, scene["cand_a"], judgment="pending", route_id=self.OTHER_ROUTE,
            delivery_event_id=scene["zero_b"]["receipt"]["event_id"]))
        self.assertEqual(0, code, own_b)
        self.assertEqual(scene["zero_b"]["task_id"], own_b["task_id"])

        # 换任务改判在原路由被原子拒写，且不连坐另一条路由。
        candidates = [scene["cand_a"]]
        before = self.snapshot(candidates)
        code, payload = self.advise("advice-independent-cross.json", self.disposition_for(
            scene["hit_a"], scene["cand_a"], judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=scene["zero_b"]["receipt"]["event_id"],
            revises=own_a["disposition_id"]))
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, self.snapshot(candidates))

        code, revised = self.advise("advice-independent-b-revise.json", self.disposition_for(
            hit_b, scene["cand_a"], judgment="not_applicable", route_id=self.OTHER_ROUTE,
            delivery_event_id=scene["zero_b"]["receipt"]["event_id"],
            revises=own_b["disposition_id"]))
        self.assertEqual(0, code, revised)
        self.assertEqual(scene["zero_b"]["task_id"], revised["task_id"])
        viewed_a = self.hit_row(scene["cand_a"], route_id=self.ROUTE)
        viewed_b = self.hit_row(scene["cand_a"], route_id=self.OTHER_ROUTE)
        self.assertEqual("pending", viewed_a["judgment"], "原路由结论不得被连坐改写")
        self.assertEqual("not_applicable", viewed_b["judgment"])
        self.assertEqual({scene["zero_a"]["task_id"]},
                         {item["task_id"] for item in viewed_a["history"]})
        self.assertEqual({scene["zero_b"]["task_id"]},
                         {item["task_id"] for item in viewed_b["history"]})

    # ---------- 正常改判与重试：旧历史在场时不得被误伤 ----------

    def test_same_task_revision_and_idempotent_retry_still_work_with_legacy_history(self):
        scene = self.scene()
        legacy = self.legacy_unscoped(
            scene["cand_a"], scene["hit_a"], task_id=scene["zero_a"]["task_id"],
            delivery_event_id=scene["zero_a"]["receipt"]["event_id"])
        code, first = self.advise("advice-retry-first.json", self.disposition_for(
            scene["hit_a"], scene["cand_a"], judgment="pending", route_id=self.ROUTE,
            delivery_event_id=scene["zero_a"]["receipt"]["event_id"],
            revises=legacy["disposition_id"]))
        self.assertEqual(0, code, first)

        # 同一份回执重试：幂等返回，不得再追加事件，也不得改动链头。
        before = self.snapshot([scene["cand_a"]])
        code, again = self.advise("advice-retry-again.json", self.disposition_for(
            scene["hit_a"], scene["cand_a"], judgment="pending", route_id=self.ROUTE,
            delivery_event_id=scene["zero_a"]["receipt"]["event_id"],
            revises=legacy["disposition_id"]))
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([scene["cand_a"]]))

        # 同任务连续改判仍然成功且归属始终是任务 A。
        ids = [first["disposition_id"]]
        for step, judgment in enumerate(("not_applicable", "pending")):
            code, payload = self.advise("advice-retry-chain-%d.json" % step,
                                        self.disposition_for(
                scene["hit_a"], scene["cand_a"], judgment=judgment, route_id=self.ROUTE,
                delivery_event_id=scene["zero_a"]["receipt"]["event_id"], revises=ids[-1]))
            self.assertEqual(0, code, payload)
            self.assertEqual(scene["zero_a"]["task_id"], payload["task_id"])
            ids.append(payload["disposition_id"])
        viewed = self.hit_row(scene["cand_a"], route_id=self.ROUTE)
        self.assertEqual("pending", viewed["judgment"])
        self.assertEqual({scene["zero_a"]["task_id"]},
                         {item["task_id"] for item in viewed["history"]})
        self.assert_never_owned_by(scene["cand_a"], scene["zero_b"]["task_id"])


class NoRouteBindingAndManyTasksAcceptance(Item1Base):
    """r7 正式审查两项阻断的独立验收（r8）。

    r7-B1：带绑定列但没有路由（hit_route_id=None）的旧回执，其任务对不上任何命中时，
    必须保留诊断（problems 点名）且不得被错挂进任何命中的历史或归属。
    r7-B2：一条路由派生出多个任务时，命中已明确绑定任务、或历史已确立归属的合法写入
    必须成功；真正歧义（既无命中绑定也无历史归属）与显式跨任务冲突仍必须原子拒写。

    本类只断言行为不变量，不绑定任何实现文案。所有业务写操作走正式入口
    （task-result-register / memory-delivery-record --user-decision / memory-advice-record），
    命中登记沿用日常链路调用的 record_hits；带绑定列但没有路由的旧回执是历史数据形态，
    现行正式入口写不出这种形态，只有注入的这几条历史事件按旧库原样补进临时事件链。
    """

    ROUTE = "TEST-route-binding"
    OTHER_ROUTE = "TEST-route-binding-2"

    # ---------- 夹具 ----------

    def candidate(self, title):
        candidate = self.store.create_authored_candidate(
            title, "TEST 独立验收候选正文：" + title,
            self.cfg.runtime_dir / "memory-outbox",
            author="TEST-acceptance-author", experience_kind="method",
            problem_key="parse-fixture")
        candidate = _admit_authored_candidate(self.store, candidate)
        self.store.review_memory(candidate["task_id"], "delivery", "approve",
                                 "TEST 独立验收初审", candidate["evidence_sha256"])
        return candidate

    def cli(self, *argv):
        return _run_cli(["--config", str(self.cfg.path), *argv])

    def receipt(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def file_in(self, workspace, name, content):
        path = Path(workspace) / name
        path.write_text(content)
        return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    def record_delivery_via_cli(self, name, *, task_id, artifact, delivery_record, message_id):
        code, payload = self.cli(
            "memory-delivery-record", "--receipt",
            self.receipt(name, {"real_task_id": task_id, "artifact": artifact,
                                "message_id": message_id,
                                "source_ref": "TEST explicit human event",
                                "user_message": "交付",
                                "delivery_record": delivery_record}),
            "--user-decision")
        self.assertEqual(0, code, payload)
        self.assertTrue(payload.get("ok"), payload)
        return payload["receipt"]

    def advise(self, name, value):
        return self.cli("memory-advice-record", "--receipt", self.receipt(name, value))

    def task_with_delivery(self, name, *, route_id=None):
        """合法普通任务 + 已验收零应用交付；给出 route_id 时该任务由这条路由派生。"""
        task = self.store.submit(
            "TEST 独立验收普通任务 " + name, 1,
            snapshot={"task_purpose": "user_task",
                      "experience_policy": {"version": 1, "kind": "method",
                                            "problem_key": "parse-fixture"}},
            route_decision_id=route_id)
        result = "TEST 独立验收普通任务已完成 " + name
        self.store.complete_manually(task, result)
        workspace = self.root / ("binding-owner-" + name)
        workspace.mkdir()
        artifact = dict(self.file_in(workspace, "product-%s.txt" % name,
                                     "TEST delivered product " + name), version="v1")
        real = {"id": task, "workspace": str(workspace), "problem_key": "parse-fixture",
                "task_type": "TEST ordinary", "description": "TEST binding task " + name,
                "authorization_ref": "TEST user request " + name}
        code, out = self.cli("task-result-register", "--receipt", self.receipt(
            "register-%s.json" % name,
            {"version": 1, "real_task": real, "artifact": artifact,
             "result": self.file_in(workspace, "result-%s.txt" % name, result)}))
        self.assertEqual(0, code, out)
        receipt = self.record_delivery_via_cli(
            "delivery-%s.json" % name, task_id=task, artifact=artifact,
            delivery_record=self.file_in(workspace, "delivery-%s.md" % name,
                                         "TEST user acceptance " + name),
            message_id="TEST-binding-message-" + name)
        self.assertEqual([], receipt["application_ids"], "零应用交付不得带应用编号")
        return {"task_id": task, "workspace": workspace, "artifact": artifact, "receipt": receipt}

    def register_hit(self, candidate, *, route_id, task_id=None):
        entries = [item for item in match_trials(self.store, "parse-fixture")
                   if item["candidate_id"] == candidate["task_id"]]
        self.assertEqual(1, len(entries), entries)
        result = record_hits(self.store, route_id=route_id, task_id=task_id, suggestions=entries)
        self.assertEqual("recorded", result["status"], result)
        return self.hit_row(candidate, route_id=route_id)

    def hit_row(self, candidate, *, route_id):
        rows = [row for row in self.ledger_rows(candidate["task_id"])
                if row["hit_binding"]["route_id"] == route_id]
        self.assertEqual(1, len(rows), rows)
        return rows[0]

    def disposition_for(self, hit, candidate, *, judgment, route_id, task_id=None,
                        delivery_event_id=None, revises=None):
        value = {"version": 1, "hit_id": hit["hit"]["hit_id"],
                 "candidate_id": candidate["task_id"], "judgment": judgment,
                 "checked_by": "TEST-acceptance-executor",
                 "reason": "TEST 独立验收：执行者核对了本次命中",
                 "route_id": route_id}
        if task_id:
            value["task_id"] = task_id
        if delivery_event_id:
            value["delivery_event_id"] = delivery_event_id
        if revises:
            value["revises"] = revises
        return value

    def scoped_without_route(self, candidate, row, *, hit_task_id, task_id,
                             delivery_event_id=None, judgment="pending"):
        """按历史数据形态补一条带绑定列、但没有路由（hit_route_id=None）的结论事件。"""
        core = {"version": 1, "hit_id": row["hit"]["hit_id"],
                "candidate_id": candidate["task_id"],
                "candidate_sha256": row["candidate_sha256"],
                "task_id": task_id, "judgment": judgment,
                "checked_by": "TEST-legacy-executor",
                "reason": "TEST 独立验收：无路由绑定列的旧回执",
                "missing_conditions": [], "verification_task_id": None,
                "application_id": None, "delivery_event_id": delivery_event_id,
                "revises": None, "counts_as_formal_reuse": False, "normal_retrieval": False}
        value = dict(core, disposition_id=digest(core), route_id=None,
                     hit_route_id=None, hit_task_id=hit_task_id)
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            event_id = self.store._append_event_tx(
                conn, candidate["task_id"], "memory.advice_disposition_recorded", value)
        return dict(value, event_id=event_id)

    def injected_events(self):
        """事件链里本类注入的历史结论原始载荷；用来证明它们没有被改写或消失。"""
        with self.store.read_only() as conn:
            rows = conn.execute(
                "SELECT event_id, payload_json FROM events WHERE event_type=? ORDER BY sequence",
                ("memory.advice_disposition_recorded",)).fetchall()
        result = []
        for row in rows:
            value = json.loads(row["payload_json"])
            if value.get("checked_by") == "TEST-legacy-executor":
                result.append((row["event_id"], row["payload_json"]))
        return result

    def task_ids(self):
        with self.store.read_only() as conn:
            return [row[0] for row in conn.execute("SELECT id FROM tasks ORDER BY created_at")]

    def snapshot(self, candidates):
        return {
            "chain": self.store.verify_event_chain(),
            "events": self.count("events"),
            "hits": self.event_count("memory.advice_hit_recorded"),
            "dispositions": self.event_count("memory.advice_disposition_recorded"),
            "applications": self.event_count("memory.application_recorded"),
            "deliveries": self.event_count("task.delivery_recorded"),
            "reviews": self.count("memory_reviews"),
            "reuse": self.count("memory_reuse"),
            "views": {c["task_id"]: read_dispositions(self.store, candidate_id=c["task_id"])
                      for c in candidates},
            "by_task": {c["task_id"]: {
                task: read_dispositions(self.store, candidate_id=c["task_id"], task_id=task)
                for task in self.task_ids()} for c in candidates},
            "injected": self.injected_events(),
        }

    def assert_untouched(self, before, after):
        """拒写必须是原子的：真实事件数、链头哈希、历史结论原始载荷、查询视图全部不变。"""
        self.assertTrue(after["chain"]["ok"], after["chain"])
        self.assertEqual(before["chain"]["events"], after["chain"]["events"], "真实事件数变了")
        self.assertEqual(before["chain"]["head"], after["chain"]["head"], "链头哈希变了")
        self.assertEqual(before["events"], after["events"])
        self.assertEqual(before["hits"], after["hits"])
        self.assertEqual(before["dispositions"], after["dispositions"])
        self.assertEqual(before["applications"], after["applications"])
        self.assertEqual(before["deliveries"], after["deliveries"])
        self.assertEqual(before["reviews"], after["reviews"])
        self.assertEqual(before["reuse"], after["reuse"])
        self.assertEqual(before["views"], after["views"], "查询归属被改动了")
        self.assertEqual(before["by_task"], after["by_task"], "按任务查询的归属被改动了")
        self.assertEqual(before["injected"], after["injected"], "历史结论的原始载荷被改动了")

    def assert_diagnosable(self, candidate, event):
        """对不上任何命中的旧回执必须保留诊断：problems 里点名它的事件。"""
        view = read_dispositions(self.store, candidate_id=candidate["task_id"])
        self.assertTrue(view["ok"], view)
        self.assertIn(event["event_id"], [item.get("event_id") for item in view["problems"]],
                      "对不上任何命中的旧回执既没有归属也没有进 problems，等于被静默丢弃")

    def assert_not_attached(self, candidate, event, *, forbidden_task):
        """这条旧回执不得被错挂：任何命中的历史与归属里都不得出现它或它声称的任务。"""
        view = read_dispositions(self.store, candidate_id=candidate["task_id"])
        self.assertTrue(view["ok"], view)
        for item in view["items"]:
            self.assertNotEqual(forbidden_task, item.get("task_id"),
                                "命中归属被错挂到了对不上的任务")
            self.assertNotEqual(forbidden_task, (item.get("hit_binding") or {}).get("task_id"),
                                "命中绑定被错挂到了对不上的任务")
            for entry in item.get("history") or []:
                self.assertNotEqual(event["disposition_id"], entry.get("disposition_id"),
                                    "对不上任何命中的旧回执被错挂进了命中历史")
                self.assertNotEqual(forbidden_task, entry.get("task_id"),
                                    "命中历史里出现了对不上的任务")

    def assert_never_owned(self, candidate, task_id):
        view = read_dispositions(self.store, candidate_id=candidate["task_id"])
        self.assertTrue(view["ok"], view)
        for item in view["items"]:
            self.assertNotEqual(task_id, item.get("task_id"), "命中归属被改到了被禁止的任务")
            for entry in item.get("history") or []:
                self.assertNotEqual(task_id, entry.get("task_id"),
                                    "命中历史里出现了被禁止任务的结论")

    # ---------- r7-B1：无路由绑定列的旧回执对不上任何命中 ----------

    def test_no_route_binding_that_matches_no_hit_is_kept_diagnosable_and_never_attached(self):
        cand = self.candidate("TEST 无路由孤儿候选")
        hit = self.register_hit(cand, route_id=self.ROUTE)
        with self.store.read_only() as conn:
            self.assertEqual(0, conn.execute(
                "SELECT count(*) FROM tasks WHERE route_decision_id=?",
                (self.ROUTE,)).fetchone()[0], "直答路由必须没有本地任务行")
        orphan = "TEST-ORPHAN-TASK"
        event = self.scoped_without_route(cand, hit, hit_task_id=orphan, task_id=orphan)

        self.assert_diagnosable(cand, event)
        self.assert_not_attached(cand, event, forbidden_task=orphan)
        viewed = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([], viewed["history"], "对不上的旧回执不得进入命中历史")
        self.assertNotEqual(orphan, viewed["task_id"])

        # 写侧同样不得把这条旧回执当作本命中的历史或已确立的归属：这条命中既没有自带
        # 任务、没有已确立归属，直答路由也没有派生，拿不出任何可靠归属依据，而该 hit_id
        # 上还挂着对不上任何命中的旧回执 —— 必须明确原子拒写，不允许「意外成功」。
        task_a = self.task_with_delivery("orphan-a")
        before = self.snapshot([cand])
        code, payload = self.advise("advice-orphan.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        self.assert_diagnosable(cand, event)
        self.assert_not_attached(cand, event, forbidden_task=orphan)

    def test_no_route_binding_is_not_attached_to_another_hit_when_several_hits_exist(self):
        cand = self.candidate("TEST 无路由多命中候选")
        hit_direct = self.register_hit(cand, route_id=self.ROUTE)
        task_a = self.task_with_delivery("multi-a", route_id=self.OTHER_ROUTE)
        task_b = self.task_with_delivery("multi-b", route_id=self.OTHER_ROUTE)
        hit_bound = self.register_hit(cand, route_id=self.OTHER_ROUTE,
                                      task_id=task_a["task_id"])
        self.assertEqual(task_a["task_id"], hit_bound["hit_binding"]["task_id"])

        event = self.scoped_without_route(cand, hit_direct, hit_task_id=task_b["task_id"],
                                          task_id=task_b["task_id"])
        self.assert_diagnosable(cand, event)
        self.assert_not_attached(cand, event, forbidden_task=task_b["task_id"])

        viewed_direct = self.hit_row(cand, route_id=self.ROUTE)
        viewed_bound = self.hit_row(cand, route_id=self.OTHER_ROUTE)
        self.assertEqual([], viewed_direct["history"], "直答命中不得被串绑上别的任务")
        self.assertEqual([], viewed_bound["history"], "自带任务的命中不得被串绑上别的任务")
        self.assertIsNone(viewed_direct["hit_binding"]["task_id"])
        self.assertEqual(task_a["task_id"], viewed_bound["hit_binding"]["task_id"])
        self.assertEqual(task_a["task_id"], viewed_bound["task_id"])
        self.assert_never_owned(cand, task_b["task_id"])

    def test_no_route_binding_that_names_the_hit_task_still_attaches_to_that_hit(self):
        """防误伤：绑定列没有路由但任务正好对得上时，照常归属，不得被当成无法归属。"""
        cand = self.candidate("TEST 无路由可归属候选")
        task_a = self.task_with_delivery("attach-a", route_id=self.ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE, task_id=task_a["task_id"])
        event = self.scoped_without_route(cand, hit, hit_task_id=task_a["task_id"],
                                          task_id=task_a["task_id"])

        view = read_dispositions(self.store, candidate_id=cand["task_id"])
        self.assertNotIn(event["event_id"], [item.get("event_id") for item in view["problems"]],
                         "对得上命中的旧回执不得被误报成无法归属")
        viewed = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual(1, len(viewed["history"]))
        self.assertEqual(event["disposition_id"], viewed["history"][0]["disposition_id"])
        self.assertEqual(task_a["task_id"], viewed["task_id"])

    # ---------- r7-B2：路由派生多任务时已明确绑定或已确立归属的合法操作 ----------

    def test_many_tasks_route_accepts_a_hit_that_carries_its_own_task(self):
        cand = self.candidate("TEST 多任务自带绑定候选")
        task_a = self.task_with_delivery("own-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("own-b", route_id=self.ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE, task_id=task_a["task_id"])
        self.assertEqual(task_a["task_id"], hit["hit_binding"]["task_id"])

        before = self.snapshot([cand])
        code, payload = self.advise("advice-many-own.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE, task_id=task_a["task_id"],
            delivery_event_id=task_a["receipt"]["event_id"]))
        self.assertEqual(0, code, payload)
        self.assertEqual(task_a["task_id"], payload["task_id"])
        after = self.snapshot([cand])
        self.assertEqual(before["events"] + 1, after["events"], "合法写入必须真的落下一条事件")
        self.assertNotEqual(before["chain"]["head"], after["chain"]["head"], "链头必须前进")

        viewed = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual(task_a["task_id"], viewed["task_id"])
        self.assertEqual("pending", viewed["judgment"])
        self.assertEqual(1, len(viewed["history"]))

        # 同任务改判在多任务路由下仍然成功，归属不变。
        code, revised = self.advise("advice-many-own-revise.json", self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.ROUTE,
            task_id=task_a["task_id"], delivery_event_id=task_a["receipt"]["event_id"],
            revises=payload["disposition_id"]))
        self.assertEqual(0, code, revised)
        self.assertEqual(task_a["task_id"], revised["task_id"])
        viewed = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual("not_applicable", viewed["judgment"])
        self.assertEqual({task_a["task_id"]}, {item["task_id"] for item in viewed["history"]})
        self.assert_never_owned(cand, task_b["task_id"])

    def test_many_tasks_route_accepts_a_revision_once_history_established_the_task(self):
        cand = self.candidate("TEST 多任务已确立候选")
        task_a = self.task_with_delivery("est-a", route_id=self.ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)
        code, first = self.advise("advice-est-first.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"]))
        self.assertEqual(0, code, first)
        self.assertEqual(task_a["task_id"], first["task_id"])

        # 同一条路由随后派生出第二个任务：历史已确立归属，改判必须仍然成功。
        task_b = self.task_with_delivery("est-b", route_id=self.ROUTE)
        before = self.snapshot([cand])
        code, revised = self.advise("advice-est-revise.json", self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"],
            revises=first["disposition_id"]))
        self.assertEqual(0, code, revised)
        self.assertEqual(task_a["task_id"], revised["task_id"])
        after = self.snapshot([cand])
        self.assertEqual(before["events"] + 1, after["events"])
        self.assertNotEqual(before["chain"]["head"], after["chain"]["head"])

        viewed = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual("not_applicable", viewed["judgment"])
        self.assertEqual({task_a["task_id"]}, {item["task_id"] for item in viewed["history"]})
        self.assert_never_owned(cand, task_b["task_id"])

    # ---------- 防误伤：真正歧义与显式冲突仍必须原子拒写 ----------

    def test_many_tasks_route_still_refuses_when_neither_hit_nor_history_names_a_task(self):
        cand = self.candidate("TEST 多任务歧义候选")
        task_a = self.task_with_delivery("amb-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("amb-b", route_id=self.ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)

        before = self.snapshot([cand])
        code, payload = self.advise("advice-ambiguous.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"]))
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, self.snapshot([cand]))
        viewed = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([], viewed["history"])
        self.assertIsNone(viewed["judgment"])
        self.assert_never_owned(cand, task_a["task_id"])
        self.assert_never_owned(cand, task_b["task_id"])

    def test_many_tasks_route_still_refuses_an_explicit_cross_task_conflict(self):
        cand = self.candidate("TEST 多任务冲突候选")
        task_a = self.task_with_delivery("conf-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("conf-b", route_id=self.ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE, task_id=task_a["task_id"])

        before = self.snapshot([cand])
        code, payload = self.advise("advice-conflict.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE, task_id=task_a["task_id"],
            delivery_event_id=task_b["receipt"]["event_id"]))
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, self.snapshot([cand]))
        viewed = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([], viewed["history"])
        self.assertIsNone(viewed["judgment"])
        self.assert_never_owned(cand, task_b["task_id"])


class LegacyTimingAttributionAcceptance(Item1Base):
    """r8 正式审查两项阻断的独立验收（r9）：按「写入当时」判定归属，不猜。

    r8-B1：没有路由绑定列的旧回执，在它写入的当时就已经有两解（任务型命中与纯路由命中
            都能接住它）时，不得被静默归入其中一条；必须保留诊断、不得错挂。
    r8-B2：写入当时唯一可归属、已经确立归属的旧回执，不得因为后来才增加的派生而丢失归属；
            同任务合法改判必须仍然成功，跨任务仍然原子拒写。
    时序证据不可恢复的旧数据（事件时间戳与命中／任务先后矛盾）不得被猜测归属。

    「当时」指该历史事件写入的那一刻：只有当时已经存在的命中与派生才算数，后来才出现的
    命中／派生不得把已确立的归属顶掉，也不得让当时唯一的历史变成歧义。

    本类只断言行为不变量，不绑定任何实现文案。所有业务写操作走正式入口
    （task-result-register / memory-delivery-record --user-decision / memory-advice-record），
    命中登记沿用日常链路调用的 record_hits；带绑定列但没有路由的旧回执是历史数据形态，
    现行正式入口写不出这种形态，只有注入的这几条历史事件按旧库原样补进临时事件链。
    """

    ROUTE = "TEST-route-timing"
    OTHER_ROUTE = "TEST-route-timing-2"
    LEGACY_BY = "TEST-timing-legacy-executor"

    # ---------- 夹具 ----------

    def candidate(self, title):
        candidate = self.store.create_authored_candidate(
            title, "TEST 独立验收候选正文：" + title,
            self.cfg.runtime_dir / "memory-outbox",
            author="TEST-acceptance-author", experience_kind="method",
            problem_key="parse-fixture")
        candidate = _admit_authored_candidate(self.store, candidate)
        self.store.review_memory(candidate["task_id"], "delivery", "approve",
                                 "TEST 独立验收初审", candidate["evidence_sha256"])
        return candidate

    def cli(self, *argv):
        return _run_cli(["--config", str(self.cfg.path), *argv])

    def receipt(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def file_in(self, workspace, name, content):
        path = Path(workspace) / name
        path.write_text(content)
        return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    def record_delivery_via_cli(self, name, *, task_id, artifact, delivery_record, message_id):
        code, payload = self.cli(
            "memory-delivery-record", "--receipt",
            self.receipt(name, {"real_task_id": task_id, "artifact": artifact,
                                "message_id": message_id,
                                "source_ref": "TEST explicit human event",
                                "user_message": "交付",
                                "delivery_record": delivery_record}),
            "--user-decision")
        self.assertEqual(0, code, payload)
        self.assertTrue(payload.get("ok"), payload)
        return payload["receipt"]

    def advise(self, name, value):
        return self.cli("memory-advice-record", "--receipt", self.receipt(name, value))

    def task_with_delivery(self, name, *, route_id=None):
        """合法普通任务 + 已验收零应用交付；给出 route_id 时该任务由这条路由派生。"""
        task = self.store.submit(
            "TEST 独立验收普通任务 " + name, 1,
            snapshot={"task_purpose": "user_task",
                      "experience_policy": {"version": 1, "kind": "method",
                                            "problem_key": "parse-fixture"}},
            route_decision_id=route_id)
        result = "TEST 独立验收普通任务已完成 " + name
        self.store.complete_manually(task, result)
        workspace = self.root / ("timing-owner-" + name)
        workspace.mkdir()
        artifact = dict(self.file_in(workspace, "product-%s.txt" % name,
                                     "TEST delivered product " + name), version="v1")
        real = {"id": task, "workspace": str(workspace), "problem_key": "parse-fixture",
                "task_type": "TEST ordinary", "description": "TEST timing task " + name,
                "authorization_ref": "TEST user request " + name}
        code, out = self.cli("task-result-register", "--receipt", self.receipt(
            "register-%s.json" % name,
            {"version": 1, "real_task": real, "artifact": artifact,
             "result": self.file_in(workspace, "result-%s.txt" % name, result)}))
        self.assertEqual(0, code, out)
        receipt = self.record_delivery_via_cli(
            "delivery-%s.json" % name, task_id=task, artifact=artifact,
            delivery_record=self.file_in(workspace, "delivery-%s.md" % name,
                                         "TEST user acceptance " + name),
            message_id="TEST-timing-message-" + name)
        self.assertEqual([], receipt["application_ids"], "零应用交付不得带应用编号")
        return {"task_id": task, "workspace": workspace, "artifact": artifact, "receipt": receipt}

    def register_hit(self, candidate, *, route_id=None, task_id=None):
        entries = [item for item in match_trials(self.store, "parse-fixture")
                   if item["candidate_id"] == candidate["task_id"]]
        self.assertEqual(1, len(entries), entries)
        result = record_hits(self.store, route_id=route_id, task_id=task_id, suggestions=entries)
        self.assertEqual("recorded", result["status"], result)
        return self.hit_row(candidate, route_id=route_id)

    def hit_row(self, candidate, *, route_id):
        rows = [row for row in self.ledger_rows(candidate["task_id"])
                if row["hit_binding"]["route_id"] == route_id]
        self.assertEqual(1, len(rows), rows)
        return rows[0]

    def hit_events(self, candidate):
        """事件链里本候选的命中原始载荷；断言命中自己登记的绑定，不受读侧归属解析影响。"""
        with self.store.read_only() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM events WHERE event_type=? ORDER BY sequence",
                ("memory.advice_hit_recorded",)).fetchall()
        result = []
        for row in rows:
            value = json.loads(row["payload_json"])
            if value.get("candidate_id") == candidate["task_id"]:
                result.append(value)
        return result

    def disposition_for(self, hit, candidate, *, judgment, route_id=None, task_id=None,
                        delivery_event_id=None, revises=None):
        value = {"version": 1, "hit_id": hit["hit"]["hit_id"],
                 "candidate_id": candidate["task_id"], "judgment": judgment,
                 "checked_by": "TEST-acceptance-executor",
                 "reason": "TEST 独立验收：执行者核对了本次命中"}
        if route_id:
            value["route_id"] = route_id
        if task_id:
            value["task_id"] = task_id
        if delivery_event_id:
            value["delivery_event_id"] = delivery_event_id
        if revises:
            value["revises"] = revises
        return value

    def legacy_event(self, candidate, row, *, hit_task_id, task_id,
                     delivery_event_id=None, judgment="pending", created_at=None):
        """按历史数据形态补一条带绑定列、但没有路由（hit_route_id=None）的结论事件。

        created_at 给定时按该时间戳落链（旧库导入／时钟不可靠形态），不给时取当前时间；
        两种写法都保持事件链可校验（prev_hash / event_hash 与正式入口同式）。
        """
        import time
        import uuid
        core = {"version": 1, "hit_id": row["hit"]["hit_id"],
                "candidate_id": candidate["task_id"],
                "candidate_sha256": row["candidate_sha256"],
                "task_id": task_id, "judgment": judgment,
                "checked_by": self.LEGACY_BY,
                "reason": "TEST 独立验收：无路由绑定列的旧回执",
                "missing_conditions": [], "verification_task_id": None,
                "application_id": None, "delivery_event_id": delivery_event_id,
                "revises": None, "counts_as_formal_reuse": False, "normal_retrieval": False}
        value = dict(core, disposition_id=digest(core), route_id=None,
                     hit_route_id=None, hit_task_id=hit_task_id)
        stamp = time.time() if created_at is None else created_at
        event_id = str(uuid.uuid4())
        payload_json = json.dumps(value, ensure_ascii=False, sort_keys=True)
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            last = conn.execute(
                "SELECT event_hash FROM events ORDER BY sequence DESC LIMIT 1").fetchone()
            prev_hash = last[0] if last else "0" * 64
            material = "%s|%s|%s|%s|%s|%.6f" % (
                prev_hash, event_id, candidate["task_id"],
                "memory.advice_disposition_recorded", payload_json, stamp)
            event_hash = hashlib.sha256(material.encode("utf-8")).hexdigest()
            conn.execute(
                "INSERT INTO events(event_id,task_id,event_type,payload_json,created_at,"
                "prev_hash,event_hash) VALUES(?,?,?,?,?,?,?)",
                (event_id, candidate["task_id"], "memory.advice_disposition_recorded",
                 payload_json, stamp, prev_hash, event_hash))
        return dict(value, event_id=event_id, created_at=stamp)

    def injected_events(self):
        """事件链里本类注入的历史结论原始载荷；用来证明它们没有被改写或消失。"""
        with self.store.read_only() as conn:
            rows = conn.execute(
                "SELECT event_id, payload_json FROM events WHERE event_type=? ORDER BY sequence",
                ("memory.advice_disposition_recorded",)).fetchall()
        result = []
        for row in rows:
            value = json.loads(row["payload_json"])
            if value.get("checked_by") == self.LEGACY_BY:
                result.append((row["event_id"], row["payload_json"]))
        return result

    def task_ids(self):
        with self.store.read_only() as conn:
            return [row[0] for row in conn.execute("SELECT id FROM tasks ORDER BY created_at")]

    def snapshot(self, candidates):
        return {
            "chain": self.store.verify_event_chain(),
            "events": self.count("events"),
            "hits": self.event_count("memory.advice_hit_recorded"),
            "dispositions": self.event_count("memory.advice_disposition_recorded"),
            "applications": self.event_count("memory.application_recorded"),
            "deliveries": self.event_count("task.delivery_recorded"),
            "reviews": self.count("memory_reviews"),
            "reuse": self.count("memory_reuse"),
            "views": {c["task_id"]: read_dispositions(self.store, candidate_id=c["task_id"])
                      for c in candidates},
            "by_task": {c["task_id"]: {
                task: read_dispositions(self.store, candidate_id=c["task_id"], task_id=task)
                for task in self.task_ids()} for c in candidates},
            "injected": self.injected_events(),
        }

    def assert_untouched(self, before, after):
        """拒写必须是原子的：真实事件数、链头哈希、历史结论原始载荷、查询视图全部不变。"""
        self.assertTrue(after["chain"]["ok"], after["chain"])
        self.assertEqual(before["chain"]["events"], after["chain"]["events"], "真实事件数变了")
        self.assertEqual(before["chain"]["head"], after["chain"]["head"], "链头哈希变了")
        self.assertEqual(before["events"], after["events"])
        self.assertEqual(before["hits"], after["hits"])
        self.assertEqual(before["dispositions"], after["dispositions"])
        self.assertEqual(before["applications"], after["applications"])
        self.assertEqual(before["deliveries"], after["deliveries"])
        self.assertEqual(before["reviews"], after["reviews"])
        self.assertEqual(before["reuse"], after["reuse"])
        self.assertEqual(before["views"], after["views"], "查询归属被改动了")
        self.assertEqual(before["by_task"], after["by_task"], "按任务查询的归属被改动了")
        self.assertEqual(before["injected"], after["injected"], "历史结论的原始载荷被改动了")

    def assert_written(self, before, after):
        """合法写入必须真的落下一条事件并让链头前进。"""
        self.assertTrue(after["chain"]["ok"], after["chain"])
        self.assertEqual(before["chain"]["events"] + 1, after["chain"]["events"],
                         "合法写入必须正好落下一条事件")
        self.assertEqual(before["events"] + 1, after["events"])
        self.assertEqual(before["dispositions"] + 1, after["dispositions"])
        self.assertNotEqual(before["chain"]["head"], after["chain"]["head"], "链头必须前进")
        self.assertEqual(before["injected"], after["injected"], "历史结论的原始载荷不得被改写")

    def view(self, candidate):
        result = read_dispositions(self.store, candidate_id=candidate["task_id"])
        self.assertTrue(result["ok"], result)
        return result

    def problem_ids(self, candidate):
        return [item.get("event_id") for item in self.view(candidate)["problems"]]

    def assert_diagnosable(self, candidate, event, message):
        self.assertIn(event["event_id"], self.problem_ids(candidate), message)

    def assert_not_diagnosable(self, candidate, event, message):
        self.assertNotIn(event["event_id"], self.problem_ids(candidate), message)

    def assert_not_attached(self, candidate, event, message):
        """这条旧回执不得出现在任何命中的历史里（命中自带绑定不算错挂）。"""
        for item in self.view(candidate)["items"]:
            for entry in item.get("history") or []:
                self.assertNotEqual(event["disposition_id"], entry.get("disposition_id"), message)

    def assert_history(self, candidate, *, route_id, disposition_ids, task_id, message):
        row = self.hit_row(candidate, route_id=route_id)
        self.assertEqual([item["disposition_id"] for item in row["history"]],
                         disposition_ids, message)
        self.assertEqual(task_id, row["task_id"], message)
        self.assertEqual({task_id} if task_id else set(),
                         {item["task_id"] for item in row["history"]}, message)

    def assert_never_owned(self, candidate, task_id, message):
        for item in self.view(candidate)["items"]:
            self.assertNotEqual(task_id, item.get("task_id"), message)
            for entry in item.get("history") or []:
                self.assertNotEqual(task_id, entry.get("task_id"), message)

    # ---------- 当时已有两解：不得静默择一 ----------

    def test_two_solutions_at_the_time_are_never_silently_picked(self):
        cand = self.candidate("TEST 当时两解候选")
        task_a = self.task_with_delivery("two-a", route_id=self.ROUTE)
        hit_route = self.register_hit(cand, route_id=self.ROUTE)
        hit_task = self.register_hit(cand, route_id=None, task_id=task_a["task_id"])
        self.assertEqual({(self.ROUTE, None), (None, task_a["task_id"])},
                         {(item.get("route_id"), item.get("task_id")) for item in self.hit_events(cand)},
                         "两条命中自己登记的绑定必须一条是纯路由、一条是任务型")

        # 两条命中都已存在之后，这条旧回执才写入：写入当时就已经有两解。
        event = self.legacy_event(cand, hit_route, hit_task_id=task_a["task_id"],
                                 task_id=task_a["task_id"])

        self.assert_diagnosable(cand, event, "写入当时已有两解的旧回执必须保留诊断")
        self.assert_not_attached(cand, event, "写入当时已有两解的旧回执被静默归入了一条命中")
        self.assertEqual([], self.hit_row(cand, route_id=self.ROUTE)["history"])
        self.assertEqual([], self.hit_row(cand, route_id=None)["history"])

        # 任何一条命中都不得把它当成自己的当前结论来改判：必须明确原子拒写。
        for label, hit, route, task in (("route", hit_route, self.ROUTE, None),
                                        ("task", hit_task, None, task_a["task_id"])):
            with self.subTest(hit=label):
                before = self.snapshot([cand])
                code, payload = self.advise(
                    "timing-two-revise-%s.json" % label,
                    self.disposition_for(hit, cand, judgment="not_applicable", route_id=route,
                                         task_id=task,
                                         delivery_event_id=task_a["receipt"]["event_id"],
                                         revises=event["disposition_id"]))
                after = self.snapshot([cand])
                self.assertEqual(1, code, payload)
                self.assertEqual("blocked", payload["status"], payload)
                self.assert_untouched(before, after)
                self.assert_diagnosable(cand, event, "拒写不得让两解历史变成可归属")
                self.assert_not_attached(cand, event, "拒写不得把两解历史错挂进命中")

    def test_two_solutions_at_the_time_stay_ambiguous_after_a_fresh_judgment(self):
        """新增一条合法结论也不得让两解的旧回执被顺带归入命中。"""
        cand = self.candidate("TEST 两解后写入候选")
        task_a = self.task_with_delivery("two2-a", route_id=self.ROUTE)
        hit_route = self.register_hit(cand, route_id=self.ROUTE)
        self.register_hit(cand, route_id=None, task_id=task_a["task_id"])
        event = self.legacy_event(cand, hit_route, hit_task_id=task_a["task_id"],
                                 task_id=task_a["task_id"])
        self.assert_diagnosable(cand, event, "写入当时已有两解的旧回执必须保留诊断")

        # 纯路由命中按唯一派生写一条合法结论：写入成功，但不得把旧回执一并收编。
        before = self.snapshot([cand])
        code, payload = self.advise("timing-two-fresh.json", self.disposition_for(
            hit_route, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"]))
        after = self.snapshot([cand])
        self.assertEqual(0, code, payload)
        self.assertEqual(task_a["task_id"], payload["task_id"])
        self.assert_written(before, after)
        self.assert_diagnosable(cand, event, "新增结论不得让两解的旧回执变成可归属")
        self.assert_not_attached(cand, event, "新增结论不得把两解的旧回执错挂进命中")
        self.assert_history(cand, route_id=self.ROUTE, disposition_ids=[payload["disposition_id"]],
                            task_id=task_a["task_id"], message="纯路由命中的历史只含本次新结论")

    # ---------- 当时唯一、后来才增加派生：归属不得被顶掉 ----------

    def test_owner_established_under_a_unique_derivation_survives_a_later_derivation(self):
        cand = self.candidate("TEST 后来派生候选")
        task_a = self.task_with_delivery("uni-a", route_id=self.ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)

        # 写入当时该路由只派生出任务 A：唯一可归属。
        event = self.legacy_event(cand, hit, hit_task_id=task_a["task_id"],
                                 task_id=task_a["task_id"])
        self.assert_not_diagnosable(cand, event, "当时唯一的旧回执不得被误报成无法归属")
        self.assert_history(cand, route_id=self.ROUTE, disposition_ids=[event["disposition_id"]],
                            task_id=task_a["task_id"], message="当时唯一的旧回执必须归属该命中")

        # 后来该路由才派生出第二个任务：已确立的归属不得因此丢失或变成歧义。
        task_b = self.task_with_delivery("uni-b", route_id=self.ROUTE)
        self.assert_not_diagnosable(cand, event, "后来才增加的派生不得把已确立归属变成歧义")
        self.assert_history(cand, route_id=self.ROUTE, disposition_ids=[event["disposition_id"]],
                            task_id=task_a["task_id"], message="后来才增加的派生不得顶掉已确立归属")

        # 同任务合法改判必须仍然成功，并真的落事件。
        before = self.snapshot([cand])
        code, revised = self.advise("timing-uni-revise.json", self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=event["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assertEqual(task_a["task_id"], revised["task_id"])
        self.assert_written(before, after)
        self.assert_history(cand, route_id=self.ROUTE,
                            disposition_ids=[event["disposition_id"], revised["disposition_id"]],
                            task_id=task_a["task_id"], message="同任务改判不得改变归属")

        # 同一份回执重试：幂等返回，不再追加事件。
        before = self.snapshot([cand])
        code, again = self.advise("timing-uni-retry.json", self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=event["disposition_id"]))
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        # 跨任务改判仍然原子拒写，任务 B 永远拿不到这条命中。
        before = self.snapshot([cand])
        code, payload = self.advise("timing-uni-cross.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_b["receipt"]["event_id"], revises=revised["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        self.assert_never_owned(cand, task_b["task_id"], "后来派生的任务不得拿到已确立归属的命中")

    def test_owner_established_under_a_unique_hit_survives_a_later_hit(self):
        cand = self.candidate("TEST 后来命中候选")
        task_a = self.task_with_delivery("late-a", route_id=self.ROUTE)
        hit_route = self.register_hit(cand, route_id=self.ROUTE)

        # 写入当时该 hit_id 只有纯路由命中一条：唯一可归属。
        event = self.legacy_event(cand, hit_route, hit_task_id=task_a["task_id"],
                                 task_id=task_a["task_id"])
        self.assert_not_diagnosable(cand, event, "当时唯一的旧回执不得被误报成无法归属")
        self.assert_history(cand, route_id=self.ROUTE, disposition_ids=[event["disposition_id"]],
                            task_id=task_a["task_id"], message="当时唯一的旧回执必须归属该命中")

        # 后来才登记第二条（任务型）命中：已确立归属不得被搬走。
        hit_task = self.register_hit(cand, route_id=None, task_id=task_a["task_id"])
        self.assertEqual(task_a["task_id"], hit_task["hit_binding"]["task_id"])
        self.assert_not_diagnosable(cand, event, "后来才登记的命中不得把已确立归属变成歧义")
        self.assert_history(cand, route_id=self.ROUTE, disposition_ids=[event["disposition_id"]],
                            task_id=task_a["task_id"], message="后来才登记的命中不得搬走已确立归属")
        self.assertEqual([], self.hit_row(cand, route_id=None)["history"],
                         "后来才登记的命中不得接手更早的历史")

        # 原命中同任务改判成功；新命中不得凭这条旧回执改判。
        before = self.snapshot([cand])
        code, revised = self.advise("timing-late-revise.json", self.disposition_for(
            hit_route, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=event["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assertEqual(task_a["task_id"], revised["task_id"])
        self.assert_written(before, after)

        before = self.snapshot([cand])
        code, payload = self.advise("timing-late-steal.json", self.disposition_for(
            hit_task, cand, judgment="not_applicable", route_id=None,
            task_id=task_a["task_id"], delivery_event_id=task_a["receipt"]["event_id"],
            revises=event["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        self.assert_history(cand, route_id=self.ROUTE,
                            disposition_ids=[event["disposition_id"], revised["disposition_id"]],
                            task_id=task_a["task_id"], message="原命中的归属与历史不得被新命中改写")

    # ---------- 时序证据不可恢复：不得猜测 ----------

    def test_unrecoverable_timing_never_licenses_guessing(self):
        """旧数据时间戳与命中／任务先后矛盾时，不得凭现有状态猜一条命中挂上去。"""
        cand = self.candidate("TEST 时序不可恢复候选")
        task_a = self.task_with_delivery("lost-a", route_id=self.ROUTE)
        hit_route = self.register_hit(cand, route_id=self.ROUTE)
        hit_task = self.register_hit(cand, route_id=None, task_id=task_a["task_id"])

        # 时间戳落在所有命中与任务之前（导入／时钟不可靠形态）：当时状态无法恢复。
        event = self.legacy_event(cand, hit_route, hit_task_id=task_a["task_id"],
                                 task_id=task_a["task_id"], created_at=1.0)

        self.assert_diagnosable(cand, event, "时序证据不可恢复的旧回执不得被猜测归属")
        self.assert_not_attached(cand, event, "时序证据不可恢复的旧回执被错挂进命中")
        self.assertEqual([], self.hit_row(cand, route_id=self.ROUTE)["history"])
        self.assertEqual([], self.hit_row(cand, route_id=None)["history"])

        # 任何一条命中都不得把它当作自己的当前结论来改判。
        for label, hit, route, task in (("route", hit_route, self.ROUTE, None),
                                        ("task", hit_task, None, task_a["task_id"])):
            with self.subTest(hit=label):
                before = self.snapshot([cand])
                code, payload = self.advise(
                    "timing-lost-revise-%s.json" % label,
                    self.disposition_for(hit, cand, judgment="not_applicable", route_id=route,
                                         task_id=task,
                                         delivery_event_id=task_a["receipt"]["event_id"],
                                         revises=event["disposition_id"]))
                after = self.snapshot([cand])
                self.assertEqual(1, code, payload)
                self.assertEqual("blocked", payload["status"], payload)
                self.assert_untouched(before, after)
                self.assert_diagnosable(cand, event, "拒写不得让不可恢复的历史变成可归属")

    def test_unrecoverable_timing_does_not_block_a_hit_with_its_own_binding(self):
        """防误伤：旧回执不可归属时，自带任务绑定的命中仍可独立写自己的结论并被读回。"""
        cand = self.candidate("TEST 时序不可恢复防误伤候选")
        task_a = self.task_with_delivery("lost2-a", route_id=self.ROUTE)
        hit_task = self.register_hit(cand, route_id=None, task_id=task_a["task_id"])
        event = self.legacy_event(cand, hit_task, hit_task_id=task_a["task_id"],
                                 task_id=task_a["task_id"], created_at=1.0)
        self.assert_diagnosable(cand, event, "时序证据不可恢复的旧回执不得被猜测归属")
        self.assertEqual([], self.hit_row(cand, route_id=None)["history"])

        before = self.snapshot([cand])
        code, payload = self.advise("timing-lost2-own.json", self.disposition_for(
            hit_task, cand, judgment="pending", route_id=None, task_id=task_a["task_id"],
            delivery_event_id=task_a["receipt"]["event_id"]))
        after = self.snapshot([cand])
        self.assertEqual(0, code, payload)
        self.assertEqual(task_a["task_id"], payload["task_id"])
        self.assert_written(before, after)
        self.assert_diagnosable(cand, event, "自带绑定的合法写入不得顺带收编不可归属的旧回执")
        self.assert_not_attached(cand, event, "自带绑定的合法写入不得把不可归属的旧回执错挂进命中")
        self.assert_history(cand, route_id=None, disposition_ids=[payload["disposition_id"]],
                            task_id=task_a["task_id"], message="任务型命中的历史只含本次新结论")

        # 同一份回执重试仍然幂等，不会因为旧回执在场而多落事件。
        before = self.snapshot([cand])
        code, again = self.advise("timing-lost2-retry.json", self.disposition_for(
            hit_task, cand, judgment="pending", route_id=None, task_id=task_a["task_id"],
            delivery_event_id=task_a["receipt"]["event_id"]))
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

    # ---------- 防误伤：没有旧歧义时一切照常 ----------

    def test_no_legacy_ambiguity_keeps_every_normal_operation_working(self):
        cand = self.candidate("TEST 无旧歧义候选")
        task_a = self.task_with_delivery("plain-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("plain-b", route_id=self.OTHER_ROUTE)
        hit_a = self.register_hit(cand, route_id=self.ROUTE)
        hit_b = self.register_hit(cand, route_id=self.OTHER_ROUTE)
        self.assertEqual([], self.problem_ids(cand), "没有旧回执时不得凭空报问题")

        before = self.snapshot([cand])
        code, first = self.advise("timing-plain-a.json", self.disposition_for(
            hit_a, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"]))
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertEqual(task_a["task_id"], first["task_id"])
        self.assert_written(before, after)

        code, second = self.advise("timing-plain-b.json", self.disposition_for(
            hit_b, cand, judgment="pending", route_id=self.OTHER_ROUTE,
            delivery_event_id=task_b["receipt"]["event_id"]))
        self.assertEqual(0, code, second)
        self.assertEqual(task_b["task_id"], second["task_id"])

        # 同任务改判与幂等重试照常。
        code, revised = self.advise("timing-plain-revise.json", self.disposition_for(
            hit_a, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=first["disposition_id"]))
        self.assertEqual(0, code, revised)
        self.assertEqual(task_a["task_id"], revised["task_id"])
        before = self.snapshot([cand])
        code, again = self.advise("timing-plain-retry.json", self.disposition_for(
            hit_a, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=first["disposition_id"]))
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        # 另一条路由保持独立：跨任务改判被拒，且不连坐。
        before = self.snapshot([cand])
        code, payload = self.advise("timing-plain-cross.json", self.disposition_for(
            hit_a, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_b["receipt"]["event_id"], revises=revised["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        self.assertEqual("not_applicable", self.hit_row(cand, route_id=self.ROUTE)["judgment"])
        self.assertEqual("pending", self.hit_row(cand, route_id=self.OTHER_ROUTE)["judgment"])


class R9FormalBlockerAcceptance(Item1Base):
    """r10 独立验收：r9 正式审查四项阻断 + 一项旧库中危（AGY-M1）。

    事件序列与 rounds/v1627-r9/probes/probe_r9_findings.py 一致。全部业务写操作走真实
    CLI 入口（task-result-register / memory-delivery-record --user-decision /
    memory-advice-record），命中登记走日常链路调用的 record_hits；只有现行入口写不出的
    历史数据形态（旧回执、旧命中）才按旧库原样补进临时事件链，哈希与正式入口同式，
    链保持可校验。

    每条结论都按「写入 → 读取 → 幂等重放 → 改判」走完，并比对真实事件数、真实链头、
    历史结论原始载荷、按候选与按任务两套视图。三类结果必须分清：
    - 必须拒写：跨任务、凭无法归属的旧回执改判、证据任务与命中绑定矛盾；
    - 合法幂等：同一份回执原样重放必须成功且不再落事件；
    - 历史确实不可判定：先于命中存在、当时两解、证据互相矛盾的旧回执留在 problems，
      不得被挂进任何命中历史，也不得阻止别的合法写入。
    """

    ROUTE = "TEST-route-r10"
    OTHER_ROUTE = "TEST-route-r10-2"
    DIRECT_ROUTE = "TEST-route-r10-direct"
    LEGACY_BY = "TEST-r10-legacy-executor"

    # ---------- 夹具 ----------

    def candidate(self, title):
        candidate = self.store.create_authored_candidate(
            title, "TEST 独立验收候选正文：" + title,
            self.cfg.runtime_dir / "memory-outbox",
            author="TEST-acceptance-author", experience_kind="method",
            problem_key="parse-fixture")
        candidate = _admit_authored_candidate(self.store, candidate)
        self.store.review_memory(candidate["task_id"], "delivery", "approve",
                                 "TEST 独立验收初审", candidate["evidence_sha256"])
        return candidate

    def cli(self, *argv):
        return _run_cli(["--config", str(self.cfg.path), *argv])

    def receipt(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def file_in(self, workspace, name, content):
        path = Path(workspace) / name
        path.write_text(content)
        return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    def task_with_delivery(self, name, *, route_id=None):
        """合法普通任务 + 已验收零应用交付；给出 route_id 时该任务由这条路由派生。"""
        task = self.store.submit(
            "TEST 独立验收普通任务 " + name, 1,
            snapshot={"task_purpose": "user_task",
                      "experience_policy": {"version": 1, "kind": "method",
                                            "problem_key": "parse-fixture"}},
            route_decision_id=route_id)
        result = "TEST 独立验收普通任务已完成 " + name
        self.store.complete_manually(task, result)
        workspace = self.root / ("r10-owner-" + name)
        workspace.mkdir()
        artifact = dict(self.file_in(workspace, "product-%s.txt" % name,
                                     "TEST delivered product " + name), version="v1")
        real = {"id": task, "workspace": str(workspace), "problem_key": "parse-fixture",
                "task_type": "TEST ordinary", "description": "TEST r10 task " + name,
                "authorization_ref": "TEST user request " + name}
        code, out = self.cli("task-result-register", "--receipt", self.receipt(
            "r10-register-%s.json" % name,
            {"version": 1, "real_task": real, "artifact": artifact,
             "result": self.file_in(workspace, "result-%s.txt" % name, result)}))
        self.assertEqual(0, code, out)
        code, payload = self.cli(
            "memory-delivery-record", "--receipt",
            self.receipt("r10-delivery-%s.json" % name,
                         {"real_task_id": task, "artifact": artifact,
                          "message_id": "TEST-r10-message-" + name,
                          "source_ref": "TEST explicit human event",
                          "user_message": "交付",
                          "delivery_record": self.file_in(workspace, "delivery-%s.md" % name,
                                                         "TEST user acceptance " + name)}),
            "--user-decision")
        self.assertEqual(0, code, payload)
        self.assertTrue(payload.get("ok"), payload)
        self.assertEqual([], payload["receipt"]["application_ids"],
                         "零应用交付不得带应用编号")
        return {"task_id": task, "workspace": workspace, "artifact": artifact,
                "receipt": payload["receipt"]}

    def advise(self, name, value):
        return self.cli("memory-advice-record", "--receipt", self.receipt(name, value))

    def suggestion_entry(self, candidate):
        entries = [item for item in match_trials(self.store, "parse-fixture")
                   if item["candidate_id"] == candidate["task_id"]]
        self.assertEqual(1, len(entries), entries)
        return entries[0]

    def register_hit(self, candidate, *, route_id=None, task_id=None):
        result = record_hits(self.store, route_id=route_id, task_id=task_id,
                             suggestions=[self.suggestion_entry(candidate)])
        self.assertEqual("recorded", result["status"], result)
        return self.hit_row(candidate, route_id=route_id)

    def ledger_rows(self, candidate_id):
        view = read_dispositions(self.store, candidate_id=candidate_id)
        self.assertTrue(view["ok"], view)
        return [row for row in view["items"] if row["hit_source"] == "ledger"]

    def hit_row(self, candidate, *, route_id):
        rows = [row for row in self.ledger_rows(candidate["task_id"])
                if row["hit_binding"]["route_id"] == route_id]
        self.assertEqual(1, len(rows), rows)
        return rows[0]

    def hit_events(self, candidate):
        """事件链里本候选的命中原始载荷；断言命中自己登记的绑定，不受读侧解析影响。"""
        with self.store.read_only() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM events WHERE event_type=? ORDER BY sequence",
                ("memory.advice_hit_recorded",)).fetchall()
        result = []
        for row in rows:
            value = json.loads(row["payload_json"])
            if value.get("candidate_id") == candidate["task_id"]:
                result.append(value)
        return result

    def hit_event_payload(self, event_id):
        with self.store.read_only() as conn:
            row = conn.execute("SELECT payload_json FROM events WHERE event_id=?",
                               (event_id,)).fetchone()
        return row[0] if row else None

    def disposition_for(self, hit, candidate, *, judgment, route_id=None, task_id=None,
                        delivery_event_id=None, revises=None):
        value = {"version": 1, "hit_id": hit["hit"]["hit_id"],
                 "candidate_id": candidate["task_id"], "judgment": judgment,
                 "checked_by": "TEST-acceptance-executor",
                 "reason": "TEST 独立验收：执行者核对了本次命中"}
        if route_id:
            value["route_id"] = route_id
        if task_id:
            value["task_id"] = task_id
        if delivery_event_id:
            value["delivery_event_id"] = delivery_event_id
        if revises:
            value["revises"] = revises
        return value

    def legacy_record(self, candidate, *, hit_id, candidate_sha256, hit_route_id=None,
                      hit_task_id=None, route_id=None, task_id=None, delivery_event_id=None,
                      judgment="pending", created_at=None):
        """按历史数据形态补一条结论事件；created_at 给定时按该时间戳落链。

        两种绑定形态都覆盖：带绑定列但没有路由（hit_route_id=None / hit_task_id 有值），
        以及完全没有绑定列（两列皆空、只靠事件自带 route_id / task_id）。
        """
        import time
        import uuid
        core = {"version": 1, "hit_id": hit_id,
                "candidate_id": candidate["task_id"],
                "candidate_sha256": candidate_sha256,
                "task_id": task_id, "judgment": judgment,
                "checked_by": self.LEGACY_BY,
                "reason": "TEST 独立验收：历史形态旧回执",
                "missing_conditions": [], "verification_task_id": None,
                "application_id": None, "delivery_event_id": delivery_event_id,
                "revises": None, "counts_as_formal_reuse": False, "normal_retrieval": False}
        value = dict(core, disposition_id=digest(core), route_id=route_id,
                     hit_route_id=hit_route_id, hit_task_id=hit_task_id)
        stamp = time.time() if created_at is None else created_at
        event_id = str(uuid.uuid4())
        payload_json = json.dumps(value, ensure_ascii=False, sort_keys=True)
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            last = conn.execute(
                "SELECT event_hash FROM events ORDER BY sequence DESC LIMIT 1").fetchone()
            prev_hash = last[0] if last else "0" * 64
            material = "%s|%s|%s|%s|%s|%.6f" % (
                prev_hash, event_id, candidate["task_id"],
                "memory.advice_disposition_recorded", payload_json, stamp)
            event_hash = hashlib.sha256(material.encode("utf-8")).hexdigest()
            conn.execute(
                "INSERT INTO events(event_id,task_id,event_type,payload_json,created_at,"
                "prev_hash,event_hash) VALUES(?,?,?,?,?,?,?)",
                (event_id, candidate["task_id"], "memory.advice_disposition_recorded",
                 payload_json, stamp, prev_hash, event_hash))
        return dict(value, event_id=event_id, created_at=stamp)

    def legacy_hit_record(self, candidate, *, route_id, task_id, created_at=None):
        """按旧库形态补一条命中事件：同一 hit_id，绑定改成指定路由／任务。

        现行 record_hits 在「路由＋任务」组合里要求该任务确由该路由提交，所以
        「命中自带任务 B、而同路由当时唯一派生的是 A」这种组合只能来自旧库数据。
        """
        import time
        import uuid
        source = self.hit_events(candidate)[0]
        value = dict(source, route_id=route_id, task_id=task_id)
        stamp = time.time() if created_at is None else created_at
        event_id = str(uuid.uuid4())
        payload_json = json.dumps(value, ensure_ascii=False, sort_keys=True)
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            last = conn.execute(
                "SELECT event_hash FROM events ORDER BY sequence DESC LIMIT 1").fetchone()
            prev_hash = last[0] if last else "0" * 64
            material = "%s|%s|%s|%s|%s|%.6f" % (
                prev_hash, event_id, candidate["task_id"],
                "memory.advice_hit_recorded", payload_json, stamp)
            event_hash = hashlib.sha256(material.encode("utf-8")).hexdigest()
            conn.execute(
                "INSERT INTO events(event_id,task_id,event_type,payload_json,created_at,"
                "prev_hash,event_hash) VALUES(?,?,?,?,?,?,?)",
                (event_id, candidate["task_id"], "memory.advice_hit_recorded",
                 payload_json, stamp, prev_hash, event_hash))
        return dict(value, event_id=event_id, created_at=stamp, payload_json=payload_json)

    def backdate_task(self, task_id, created_at):
        """模拟时钟回拨：把某个任务的落库时刻改到指定时间。"""
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("UPDATE tasks SET created_at=? WHERE id=?", (created_at, task_id))

    def injected_events(self):
        with self.store.read_only() as conn:
            rows = conn.execute(
                "SELECT event_id, payload_json FROM events WHERE event_type=? ORDER BY sequence",
                ("memory.advice_disposition_recorded",)).fetchall()
        result = []
        for row in rows:
            value = json.loads(row["payload_json"])
            if value.get("checked_by") == self.LEGACY_BY:
                result.append((row["event_id"], row["payload_json"]))
        return result

    def task_ids(self):
        with self.store.read_only() as conn:
            return [row[0] for row in conn.execute("SELECT id FROM tasks ORDER BY created_at")]

    def snapshot(self, candidates):
        return {
            "chain": self.store.verify_event_chain(),
            "events": self.count("events"),
            "hits": self.event_count("memory.advice_hit_recorded"),
            "dispositions": self.event_count("memory.advice_disposition_recorded"),
            "applications": self.event_count("memory.application_recorded"),
            "deliveries": self.event_count("task.delivery_recorded"),
            "reviews": self.count("memory_reviews"),
            "reuse": self.count("memory_reuse"),
            "views": {c["task_id"]: read_dispositions(self.store, candidate_id=c["task_id"])
                      for c in candidates},
            "by_task": {c["task_id"]: {
                task: read_dispositions(self.store, candidate_id=c["task_id"], task_id=task)
                for task in self.task_ids()} for c in candidates},
            "injected": self.injected_events(),
            "hit_payloads": [self.hit_events(c) for c in candidates],
        }

    def assert_untouched(self, before, after):
        """拒写与幂等重放必须是原子的：真实事件数、链头、历史原始载荷、两套视图全不变。"""
        self.assertTrue(after["chain"]["ok"], after["chain"])
        self.assertEqual(before["chain"]["events"], after["chain"]["events"], "真实事件数变了")
        self.assertEqual(before["chain"]["head"], after["chain"]["head"], "链头哈希变了")
        self.assertEqual(before["events"], after["events"])
        self.assertEqual(before["hits"], after["hits"])
        self.assertEqual(before["dispositions"], after["dispositions"])
        self.assertEqual(before["applications"], after["applications"])
        self.assertEqual(before["deliveries"], after["deliveries"])
        self.assertEqual(before["reviews"], after["reviews"])
        self.assertEqual(before["reuse"], after["reuse"])
        self.assertEqual(before["views"], after["views"], "查询归属被改动了")
        self.assertEqual(before["by_task"], after["by_task"], "按任务查询的归属被改动了")
        self.assertEqual(before["injected"], after["injected"], "历史结论的原始载荷被改动了")
        self.assertEqual(before["hit_payloads"], after["hit_payloads"], "命中原始载荷被改动了")

    def assert_written(self, before, after):
        """合法写入必须真的落下一条事件并让链头前进，历史载荷不得被改写。"""
        self.assertTrue(after["chain"]["ok"], after["chain"])
        self.assertEqual(before["chain"]["events"] + 1, after["chain"]["events"],
                         "合法写入必须正好落下一条事件")
        self.assertEqual(before["events"] + 1, after["events"])
        self.assertEqual(before["dispositions"] + 1, after["dispositions"])
        self.assertNotEqual(before["chain"]["head"], after["chain"]["head"], "链头必须前进")
        self.assertEqual(before["injected"], after["injected"], "历史结论的原始载荷不得被改写")
        self.assertEqual(before["hit_payloads"], after["hit_payloads"], "命中原始载荷不得被改写")

    def view(self, candidate):
        result = read_dispositions(self.store, candidate_id=candidate["task_id"])
        self.assertTrue(result["ok"], result)
        return result

    def view_by_task(self, candidate, task_id):
        result = read_dispositions(self.store, candidate_id=candidate["task_id"], task_id=task_id)
        self.assertTrue(result["ok"], result)
        return [row for row in result["items"] if row["hit_source"] == "ledger"]

    def problem_ids(self, candidate):
        return [item.get("event_id") for item in self.view(candidate)["problems"]]

    def assert_diagnosable(self, candidate, event, message):
        self.assertIn(event["event_id"], self.problem_ids(candidate), message)

    def assert_not_diagnosable(self, candidate, event, message):
        self.assertNotIn(event["event_id"], self.problem_ids(candidate), message)

    def assert_not_attached(self, candidate, event, message):
        for item in self.view(candidate)["items"]:
            for entry in item.get("history") or []:
                self.assertNotEqual(event["disposition_id"], entry.get("disposition_id"), message)

    def assert_history(self, candidate, *, route_id, disposition_ids, task_id, message):
        row = self.hit_row(candidate, route_id=route_id)
        self.assertEqual([item["disposition_id"] for item in row["history"]],
                         disposition_ids, message)
        self.assertEqual(task_id, row["task_id"], message)
        self.assertEqual({task_id} if task_id else set(),
                         {item["task_id"] for item in row["history"]}, message)

    def assert_never_owned(self, candidate, task_id, message):
        for item in self.view(candidate)["items"]:
            self.assertNotEqual(task_id, item.get("task_id"), message)
            for entry in item.get("history") or []:
                self.assertNotEqual(task_id, entry.get("task_id"), message)

    # ---------- r9-B1：先于命中存在的无绑定列旧回执不得被猜测归属 ----------

    def test_unscoped_legacy_recorded_before_the_only_hit_is_never_guessed(self):
        cand = self.candidate("TEST r10 先于命中的无绑定旧回执")
        task_a = self.task_with_delivery("pre-a", route_id=self.ROUTE)
        entry = self.suggestion_entry(cand)
        event = self.legacy_record(
            cand, hit_id=hit_identity(entry), candidate_sha256=entry["candidate_sha256"],
            hit_route_id=None, hit_task_id=None, route_id=None, task_id=task_a["task_id"])

        # 命中在这条旧回执之后才登记：结论记录的那一刻它还不存在。
        hit = self.register_hit(cand, route_id=self.ROUTE)

        self.assert_diagnosable(cand, event, "先于命中存在的旧回执不得被猜测归属")
        self.assert_not_attached(cand, event, "先于命中存在的旧回执被错挂进命中")
        self.assertEqual([], self.hit_row(cand, route_id=self.ROUTE)["history"])

        # 必须拒写：不得凭这条旧回执改判。
        before = self.snapshot([cand])
        code, payload = self.advise("r10-pre-revise-legacy.json", self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=event["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)

        # 合法写入照常：写入 → 读取 → 幂等重放 → 改判。
        before = self.snapshot([cand])
        code, first = self.advise("r10-pre-first.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"]))
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertEqual(task_a["task_id"], first["task_id"])
        self.assert_written(before, after)
        self.assert_diagnosable(cand, event, "合法写入不得顺带收编先于命中的旧回执")
        self.assert_not_attached(cand, event, "合法写入不得把先于命中的旧回执错挂进命中")
        self.assert_history(cand, route_id=self.ROUTE, disposition_ids=[first["disposition_id"]],
                            task_id=task_a["task_id"], message="命中历史只含本次新结论")

        before = self.snapshot([cand])
        code, again = self.advise("r10-pre-retry.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"]))
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        before = self.snapshot([cand])
        code, revised = self.advise("r10-pre-revise.json", self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=first["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assert_written(before, after)
        self.assert_history(cand, route_id=self.ROUTE,
                            disposition_ids=[first["disposition_id"], revised["disposition_id"]],
                            task_id=task_a["task_id"], message="同任务改判不得改变归属")
        self.assert_diagnosable(cand, event, "改判不得让先于命中的旧回执变成可归属")
        self.assert_not_attached(cand, event, "改判不得把先于命中的旧回执错挂进命中")

    # ---------- r9-B1：自带矛盾 route/task 的无绑定列旧回执不得错挂 ----------

    def test_unscoped_legacy_with_contradicting_route_and_task_never_takes_the_hit(self):
        cand = self.candidate("TEST r10 矛盾旧回执")
        task_a = self.task_with_delivery("contra-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("contra-b", route_id=self.OTHER_ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)
        event = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=None, hit_task_id=None, route_id=self.OTHER_ROUTE,
            task_id=task_b["task_id"])

        self.assert_diagnosable(cand, event, "自带矛盾 route/task 的旧回执必须保留诊断")
        self.assert_not_attached(cand, event, "自带矛盾 route/task 的旧回执被错挂进命中")
        self.assertEqual([], self.hit_row(cand, route_id=self.ROUTE)["history"])
        self.assert_never_owned(cand, task_b["task_id"], "矛盾旧回执不得把命中归属改成别的任务")

        # 命中不得被锁死：合法写入 → 读取 → 幂等重放 → 改判。
        value = self.disposition_for(hit, cand, judgment="pending", route_id=self.ROUTE,
                                     delivery_event_id=task_a["receipt"]["event_id"])
        before = self.snapshot([cand])
        code, first = self.advise("r10-contra-first.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertEqual(task_a["task_id"], first["task_id"])
        self.assert_written(before, after)
        self.assert_history(cand, route_id=self.ROUTE, disposition_ids=[first["disposition_id"]],
                            task_id=task_a["task_id"], message="命中历史只含本次新结论")
        self.assert_diagnosable(cand, event, "合法写入不得顺带收编矛盾旧回执")
        self.assert_not_attached(cand, event, "合法写入不得把矛盾旧回执错挂进命中")

        before = self.snapshot([cand])
        code, again = self.advise("r10-contra-retry.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        revise_value = self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=first["disposition_id"])
        before = self.snapshot([cand])
        code, revised = self.advise("r10-contra-revise.json", revise_value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assert_written(before, after)
        self.assert_history(cand, route_id=self.ROUTE,
                            disposition_ids=[first["disposition_id"], revised["disposition_id"]],
                            task_id=task_a["task_id"], message="同任务改判不得改变归属")

        # 必须拒写：跨任务交付证据。
        before = self.snapshot([cand])
        code, payload = self.advise("r10-contra-cross.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_b["receipt"]["event_id"], revises=revised["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        self.assert_never_owned(cand, task_b["task_id"], "跨任务写入不得让别的任务拿到这条命中")

    # ---------- r9-B2：直答路由首次绑定后原样重放必须幂等 ----------

    def test_direct_route_first_binding_replays_idempotently(self):
        cand = self.candidate("TEST r10 直答首次绑定")
        task_a = self.task_with_delivery("direct-a")
        task_b = self.task_with_delivery("direct-b")
        hit = self.register_hit(cand, route_id=self.DIRECT_ROUTE)
        with self.store.read_only() as conn:
            rows = conn.execute("SELECT COUNT(*) FROM tasks WHERE route_decision_id=?",
                                (self.DIRECT_ROUTE,)).fetchone()[0]
        self.assertEqual(0, rows, "直答路由在本地不得有任务行")

        value = self.disposition_for(hit, cand, judgment="pending", route_id=self.DIRECT_ROUTE,
                                     delivery_event_id=task_a["receipt"]["event_id"])
        before = self.snapshot([cand])
        code, first = self.advise("r10-direct-first.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertEqual(task_a["task_id"], first["task_id"])
        self.assert_written(before, after)
        self.assert_history(cand, route_id=self.DIRECT_ROUTE,
                            disposition_ids=[first["disposition_id"]],
                            task_id=task_a["task_id"], message="首次写入必须可读回")

        # 合法幂等：同一份回执原样重放必须成功且不再落事件。
        before = self.snapshot([cand])
        code, again = self.advise("r10-direct-replay.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assertEqual(first["disposition_id"], again.get("disposition_id"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        revise_value = self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.DIRECT_ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=first["disposition_id"])
        before = self.snapshot([cand])
        code, revised = self.advise("r10-direct-revise.json", revise_value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assert_written(before, after)
        self.assert_history(cand, route_id=self.DIRECT_ROUTE,
                            disposition_ids=[first["disposition_id"], revised["disposition_id"]],
                            task_id=task_a["task_id"], message="同任务改判不得改变归属")

        before = self.snapshot([cand])
        code, replay = self.advise("r10-direct-revise-replay.json", revise_value)
        self.assertEqual(0, code, replay)
        self.assertTrue(replay.get("idempotent"), replay)
        self.assert_untouched(before, self.snapshot([cand]))

        # 必须拒写：换任务。
        before = self.snapshot([cand])
        code, payload = self.advise("r10-direct-cross.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.DIRECT_ROUTE,
            delivery_event_id=task_b["receipt"]["event_id"], revises=revised["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        self.assert_never_owned(cand, task_b["task_id"], "直答命中不得被换到别的任务")

    # ---------- r9-B3：任务型命中写入后必须可读回、可幂等重放、可改判 ----------

    def test_task_bound_hit_write_is_readable_replayable_and_revisable_next_to_a_route_hit(self):
        cand = self.candidate("TEST r10 任务型命中并存")
        task_a = self.task_with_delivery("dual-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("dual-b", route_id=self.OTHER_ROUTE)
        hit_route = self.register_hit(cand, route_id=self.ROUTE)
        hit_task = self.register_hit(cand, route_id=None, task_id=task_a["task_id"])
        self.assertEqual({(self.ROUTE, None), (None, task_a["task_id"])},
                         {(item.get("route_id"), item.get("task_id"))
                          for item in self.hit_events(cand)},
                         "两条命中自己登记的绑定必须一条纯路由、一条任务型")

        value = self.disposition_for(hit_task, cand, judgment="pending", route_id=None,
                                     task_id=task_a["task_id"])
        before = self.snapshot([cand])
        code, first = self.advise("r10-dual-first.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertEqual(task_a["task_id"], first["task_id"])
        self.assert_written(before, after)

        # 读取：必须落在任务型命中自己身上，且不得污染纯路由命中。
        self.assertEqual([], self.problem_ids(cand), "成功写入的结论不得被报成无法归属")
        self.assert_history(cand, route_id=None, disposition_ids=[first["disposition_id"]],
                            task_id=task_a["task_id"], message="任务型命中必须读回本次结论")
        self.assertEqual([], self.hit_row(cand, route_id=self.ROUTE)["history"],
                         "纯路由命中不得接手任务型命中的结论")

        # 合法幂等：原样重试不得重复追加事件。
        before = self.snapshot([cand])
        code, again = self.advise("r10-dual-replay.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        revise_value = self.disposition_for(
            hit_task, cand, judgment="not_applicable", route_id=None,
            task_id=task_a["task_id"], revises=first["disposition_id"])
        before = self.snapshot([cand])
        code, revised = self.advise("r10-dual-revise.json", revise_value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assert_written(before, after)
        self.assert_history(cand, route_id=None,
                            disposition_ids=[first["disposition_id"], revised["disposition_id"]],
                            task_id=task_a["task_id"], message="任务型命中必须能改判")
        self.assertEqual("not_applicable", self.hit_row(cand, route_id=None)["judgment"])
        self.assertEqual([], self.hit_row(cand, route_id=self.ROUTE)["history"])

        # 任务视图：按任务 A 查得到这条命中与两条历史，按任务 B 查不到它。
        rows_a = self.view_by_task(cand, task_a["task_id"])
        self.assertTrue(any(row["hit_binding"]["task_id"] == task_a["task_id"]
                            and len(row["history"]) == 2 for row in rows_a), rows_a)
        for row in self.view_by_task(cand, task_b["task_id"]):
            self.assertNotEqual(task_a["task_id"], row["hit_binding"].get("task_id"),
                                "按任务 B 查询不得返回任务 A 的命中")

        # 必须拒写：跨任务交付证据。
        before = self.snapshot([cand])
        code, payload = self.advise("r10-dual-cross.json", self.disposition_for(
            hit_task, cand, judgment="pending", route_id=None, task_id=task_a["task_id"],
            delivery_event_id=task_b["receipt"]["event_id"], revises=revised["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        self.assert_never_owned(cand, task_b["task_id"], "任务型命中不得被换到别的任务")

    # ---------- r9-B4：时钟回拨不得顶掉已确立归属 ----------

    def test_clock_rollback_cannot_steal_an_established_owner(self):
        cand = self.candidate("TEST r10 时钟回拨")
        task_a = self.task_with_delivery("clock-a", route_id=self.ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)
        event = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=None, hit_task_id=task_a["task_id"], route_id=None,
            task_id=task_a["task_id"])
        self.assert_not_diagnosable(cand, event, "当时唯一可归属的旧回执不得被误报成无法归属")
        self.assert_history(cand, route_id=self.ROUTE, disposition_ids=[event["disposition_id"]],
                            task_id=task_a["task_id"], message="当时唯一的旧回执必须归属该命中")

        # 后来派生第二个任务，并把它的落库时刻改到结论之前（时钟回拨形态）。
        task_b = self.task_with_delivery("clock-b", route_id=self.ROUTE)
        self.backdate_task(task_b["task_id"], event["created_at"] - 1.0)

        self.assert_not_diagnosable(cand, event, "时钟回拨不得把已确立归属变成无法归属")
        self.assert_history(cand, route_id=self.ROUTE, disposition_ids=[event["disposition_id"]],
                            task_id=task_a["task_id"], message="时钟回拨不得顶掉已确立归属")
        self.assert_never_owned(cand, task_b["task_id"], "时钟回拨不得让后来派生的任务拿到这条命中")

        revise_value = self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=event["disposition_id"])
        before = self.snapshot([cand])
        code, revised = self.advise("r10-clock-revise.json", revise_value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assert_written(before, after)
        self.assert_history(cand, route_id=self.ROUTE,
                            disposition_ids=[event["disposition_id"], revised["disposition_id"]],
                            task_id=task_a["task_id"], message="回拨后同任务改判必须仍然成功")

        before = self.snapshot([cand])
        code, again = self.advise("r10-clock-retry.json", revise_value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        # 必须拒写：换任务。
        before = self.snapshot([cand])
        code, payload = self.advise("r10-clock-cross.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_b["receipt"]["event_id"], revises=revised["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        self.assert_never_owned(cand, task_b["task_id"], "跨任务写入不得让回拨任务拿到这条命中")

    # ---------- AGY-M1：旧库绑定矛盾的命中不得接手别的任务的旧结论 ----------

    def test_legacy_hit_bound_to_a_task_the_route_never_derived_never_takes_another_task(self):
        cand = self.candidate("TEST r10 旧库绑定矛盾命中")
        task_a = self.task_with_delivery("m1-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("m1-b")
        hit_task = self.register_hit(cand, route_id=None, task_id=task_b["task_id"])
        legacy_hit = self.legacy_hit_record(cand, route_id=self.ROUTE, task_id=task_b["task_id"])
        event = self.legacy_record(
            cand, hit_id=hit_task["hit"]["hit_id"], candidate_sha256=hit_task["candidate_sha256"],
            hit_route_id=None, hit_task_id=task_a["task_id"], route_id=None,
            task_id=task_a["task_id"])

        self.assert_diagnosable(cand, event, "自带任务绑定的命中不得接手别的任务的旧结论")
        self.assert_not_attached(cand, event, "别的任务的旧结论被错挂进自带绑定的命中")
        self.assertEqual([], self.hit_row(cand, route_id=self.ROUTE)["history"])
        self.assertEqual([], self.hit_row(cand, route_id=None)["history"])
        self.assert_never_owned(cand, task_a["task_id"], "旧库绑定矛盾的命中不得把归属改成别的任务")
        self.assertEqual(legacy_hit["payload_json"], self.hit_event_payload(legacy_hit["event_id"]),
                         "旧命中的原始载荷不得被改写")

        # 自带绑定的命中仍可独立写入：写入 → 读取 → 幂等重放 → 改判。
        hit_route_row = self.hit_row(cand, route_id=self.ROUTE)
        value = self.disposition_for(
            hit_route_row, cand, judgment="pending", route_id=self.ROUTE,
            task_id=task_b["task_id"], delivery_event_id=task_b["receipt"]["event_id"])
        before = self.snapshot([cand])
        code, first = self.advise("r10-m1-first.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertEqual(task_b["task_id"], first["task_id"])
        self.assert_written(before, after)
        self.assert_history(cand, route_id=self.ROUTE, disposition_ids=[first["disposition_id"]],
                            task_id=task_b["task_id"], message="旧命中必须保持自带绑定")
        self.assert_diagnosable(cand, event, "合法写入不得顺带收编别的任务的旧结论")
        self.assert_not_attached(cand, event, "合法写入不得把别的任务的旧结论错挂进命中")

        before = self.snapshot([cand])
        code, again = self.advise("r10-m1-retry.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        revise_value = self.disposition_for(
            hit_route_row, cand, judgment="not_applicable", route_id=self.ROUTE,
            task_id=task_b["task_id"], delivery_event_id=task_b["receipt"]["event_id"],
            revises=first["disposition_id"])
        before = self.snapshot([cand])
        code, revised = self.advise("r10-m1-revise.json", revise_value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assert_written(before, after)
        self.assert_history(cand, route_id=self.ROUTE,
                            disposition_ids=[first["disposition_id"], revised["disposition_id"]],
                            task_id=task_b["task_id"], message="同任务改判不得改变归属")

        # 必须拒写：凭旧回执改判；跨任务（任务 A 的交付）。
        before = self.snapshot([cand])
        code, payload = self.advise("r10-m1-revise-legacy.json", self.disposition_for(
            hit_route_row, cand, judgment="pending", route_id=self.ROUTE,
            task_id=task_b["task_id"], delivery_event_id=task_b["receipt"]["event_id"],
            revises=event["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)

        before = self.snapshot([cand])
        code, payload = self.advise("r10-m1-cross.json", self.disposition_for(
            hit_route_row, cand, judgment="pending", route_id=self.ROUTE,
            task_id=task_b["task_id"], delivery_event_id=task_a["receipt"]["event_id"],
            revises=revised["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        self.assert_never_owned(cand, task_a["task_id"], "旧库绑定矛盾的命中不得被换到别的任务")

    # ---------- 历史确实不可判定 + 新旧记录混合：三类结果必须分清 ----------

    def test_undecidable_legacy_history_stays_diagnosable_while_new_records_work(self):
        cand = self.candidate("TEST r10 新旧混合")
        task_a = self.task_with_delivery("mix-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("mix-b", route_id=self.OTHER_ROUTE)
        hit_route = self.register_hit(cand, route_id=self.ROUTE)
        hit_task = self.register_hit(cand, route_id=None, task_id=task_a["task_id"])
        event = self.legacy_record(
            cand, hit_id=hit_route["hit"]["hit_id"], candidate_sha256=hit_route["candidate_sha256"],
            hit_route_id=None, hit_task_id=task_a["task_id"], route_id=None,
            task_id=task_a["task_id"])

        # 写入当时已有两解：历史确实不可判定。
        self.assert_diagnosable(cand, event, "当时已有两解的旧回执必须保留诊断")
        self.assert_not_attached(cand, event, "当时已有两解的旧回执被静默归入了一条命中")
        self.assertEqual([], self.hit_row(cand, route_id=self.ROUTE)["history"])
        self.assertEqual([], self.hit_row(cand, route_id=None)["history"])

        # 新记录照常工作，且各归各的命中。
        route_value = self.disposition_for(
            hit_route, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"])
        before = self.snapshot([cand])
        code, first = self.advise("r10-mix-route.json", route_value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assert_written(before, after)
        self.assert_history(cand, route_id=self.ROUTE, disposition_ids=[first["disposition_id"]],
                            task_id=task_a["task_id"], message="纯路由命中的历史只含本次新结论")
        self.assertEqual([], self.hit_row(cand, route_id=None)["history"],
                         "纯路由命中的新结论不得串到任务型命中")

        task_value = self.disposition_for(hit_task, cand, judgment="pending", route_id=None,
                                          task_id=task_a["task_id"])
        before = self.snapshot([cand])
        code, second = self.advise("r10-mix-task.json", task_value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, second)
        self.assert_written(before, after)
        self.assert_history(cand, route_id=None, disposition_ids=[second["disposition_id"]],
                            task_id=task_a["task_id"], message="任务型命中必须读回本次结论")
        self.assert_history(cand, route_id=self.ROUTE, disposition_ids=[first["disposition_id"]],
                            task_id=task_a["task_id"], message="任务型写入不得改写纯路由命中历史")

        # 合法幂等：原样重放不再落事件。
        before = self.snapshot([cand])
        code, again = self.advise("r10-mix-task-replay.json", task_value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        # 旧回执仍然不可判定，没有被新记录顺带收编。
        self.assert_diagnosable(cand, event, "新记录不得让两解旧回执变成可归属")
        self.assert_not_attached(cand, event, "新记录不得把两解旧回执错挂进命中")

        # 必须拒写：任何一条命中都不得凭这条旧回执改判。
        for label, hit, route, task in (("route", hit_route, self.ROUTE, None),
                                        ("task", hit_task, None, task_a["task_id"])):
            with self.subTest(hit=label):
                before = self.snapshot([cand])
                code, payload = self.advise(
                    "r10-mix-revise-legacy-%s.json" % label,
                    self.disposition_for(hit, cand, judgment="not_applicable", route_id=route,
                                         task_id=task,
                                         delivery_event_id=task_a["receipt"]["event_id"],
                                         revises=event["disposition_id"]))
                after = self.snapshot([cand])
                self.assertEqual(1, code, payload)
                self.assertEqual("blocked", payload["status"], payload)
                self.assert_untouched(before, after)
                self.assert_diagnosable(cand, event, "拒写不得让两解历史变成可归属")

        # 必须拒写：跨任务交付证据。
        before = self.snapshot([cand])
        code, payload = self.advise("r10-mix-cross.json", self.disposition_for(
            hit_task, cand, judgment="pending", route_id=None, task_id=task_a["task_id"],
            delivery_event_id=task_b["receipt"]["event_id"], revises=second["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        self.assert_never_owned(cand, task_b["task_id"], "跨任务写入不得让别的任务拿到这条命中")


class R11FormalBlockerAcceptance(Item1Base):
    """r11 独立验收：r10 正式审查四项阻断（C1a / C1b / C2 / O1 / O2）。

    事件序列与 rounds/v1627-r11/probes 下的探针一致；全部业务写操作走真实 CLI 入口
    （task-result-register / memory-delivery-record --user-decision / memory-advice-record），
    命中登记走日常链路调用的 record_hits；只有现行入口写不出的历史数据形态（旧回执、
    旧命中、缺 task.submitted 的异常导入任务行、指向未知 hit_id 的孤立结论）才按旧库
    原样补进临时事件链，哈希与正式入口同式，链保持可校验。

    每条结论都按「写入 → 读取 → 幂等重放 → 改判」走完，并比对真实事件数、真实链头、
    历史结论原始载荷、按候选与按任务两套视图。三类结果必须分清：
    - 必须拒写：跨任务、凭无法归属的旧回执改判、证据任务与命中绑定矛盾；
    - 合法幂等：同一份回执原样重放必须成功且不再落事件；
    - 历史确实不可判定：证据与当时可证任务冲突的旧回执留在 problems，不得被挂进任何
      命中历史，也不得阻止别的合法写入。
    """

    ROUTE = "TEST-route-r11"
    OTHER_ROUTE = "TEST-route-r11-2"
    IMPORT_ROUTE = "TEST-route-r11-import"
    LEGACY_BY = "TEST-r11-legacy-executor"

    legacy_application = loop.ExperienceLoopTests.legacy_application

    # ---------- 夹具 ----------

    def candidate(self, title):
        candidate = self.store.create_authored_candidate(
            title, "TEST 独立验收候选正文：" + title,
            self.cfg.runtime_dir / "memory-outbox",
            author="TEST-acceptance-author", experience_kind="method",
            problem_key="parse-fixture")
        candidate = _admit_authored_candidate(self.store, candidate)
        self.store.review_memory(candidate["task_id"], "delivery", "approve",
                                 "TEST 独立验收初审", candidate["evidence_sha256"])
        return candidate

    def cli(self, *argv):
        return _run_cli(["--config", str(self.cfg.path), *argv])

    def receipt(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def file_in(self, workspace, name, content):
        path = Path(workspace) / name
        path.write_text(content)
        return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    def task_with_delivery(self, name, *, route_id=None):
        """合法普通任务 + 已验收零应用交付；给出 route_id 时该任务由这条路由派生。"""
        task = self.store.submit(
            "TEST 独立验收普通任务 " + name, 1,
            snapshot={"task_purpose": "user_task",
                      "experience_policy": {"version": 1, "kind": "method",
                                            "problem_key": "parse-fixture"}},
            route_decision_id=route_id)
        result = "TEST 独立验收普通任务已完成 " + name
        self.store.complete_manually(task, result)
        workspace = self.root / ("r11-owner-" + name)
        workspace.mkdir()
        artifact = dict(self.file_in(workspace, "product-%s.txt" % name,
                                     "TEST delivered product " + name), version="v1")
        real = {"id": task, "workspace": str(workspace), "problem_key": "parse-fixture",
                "task_type": "TEST ordinary", "description": "TEST r11 task " + name,
                "authorization_ref": "TEST user request " + name}
        code, out = self.cli("task-result-register", "--receipt", self.receipt(
            "r11-register-%s.json" % name,
            {"version": 1, "real_task": real, "artifact": artifact,
             "result": self.file_in(workspace, "result-%s.txt" % name, result)}))
        self.assertEqual(0, code, out)
        code, payload = self.cli(
            "memory-delivery-record", "--receipt",
            self.receipt("r11-delivery-%s.json" % name,
                         {"real_task_id": task, "artifact": artifact,
                          "message_id": "TEST-r11-message-" + name,
                          "source_ref": "TEST explicit human event",
                          "user_message": "交付",
                          "delivery_record": self.file_in(workspace, "delivery-%s.md" % name,
                                                         "TEST user acceptance " + name)}),
            "--user-decision")
        self.assertEqual(0, code, payload)
        self.assertTrue(payload.get("ok"), payload)
        self.assertEqual([], payload["receipt"]["application_ids"],
                         "零应用交付不得带应用编号")
        return {"task_id": task, "workspace": workspace, "artifact": artifact,
                "receipt": payload["receipt"]}

    def advise(self, name, value):
        return self.cli("memory-advice-record", "--receipt", self.receipt(name, value))

    def suggestion_entry(self, candidate):
        entries = [item for item in match_trials(self.store, "parse-fixture")
                   if item["candidate_id"] == candidate["task_id"]]
        self.assertEqual(1, len(entries), entries)
        return entries[0]

    def register_hit(self, candidate, *, route_id=None, task_id=None):
        result = record_hits(self.store, route_id=route_id, task_id=task_id,
                             suggestions=[self.suggestion_entry(candidate)])
        self.assertEqual("recorded", result["status"], result)
        return self.hit_row(candidate, route_id=route_id, task_id=task_id)

    def ledger_rows(self, candidate_id):
        view = read_dispositions(self.store, candidate_id=candidate_id)
        self.assertTrue(view["ok"], view)
        return [row for row in view["items"] if row["hit_source"] == "ledger"]

    def hit_row(self, candidate, *, route_id, task_id=None):
        """按命中自己的绑定精确取行：纯路由命中是 (route, None)，任务型命中是 (None, task)。"""
        rows = [row for row in self.ledger_rows(candidate["task_id"])
                if row["hit_binding"]["route_id"] == route_id
                and row["hit_binding"]["task_id"] == task_id]
        self.assertEqual(1, len(rows), rows)
        return rows[0]

    def hit_events(self, candidate):
        with self.store.read_only() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM events WHERE event_type=? ORDER BY sequence",
                ("memory.advice_hit_recorded",)).fetchall()
        result = []
        for row in rows:
            value = json.loads(row["payload_json"])
            if value.get("candidate_id") == candidate["task_id"]:
                result.append(value)
        return result

    def disposition_for(self, hit, candidate, *, judgment, route_id=None, task_id=None,
                        delivery_event_id=None, revises=None):
        value = {"version": 1, "hit_id": hit["hit"]["hit_id"],
                 "candidate_id": candidate["task_id"], "judgment": judgment,
                 "checked_by": "TEST-acceptance-executor",
                 "reason": "TEST 独立验收：执行者核对了本次命中"}
        if route_id:
            value["route_id"] = route_id
        if task_id:
            value["task_id"] = task_id
        if delivery_event_id:
            value["delivery_event_id"] = delivery_event_id
        if revises:
            value["revises"] = revises
        return value

    def _append_legacy_event(self, candidate, event_type, value, created_at=None):
        """按旧库形态补一条事件；哈希与正式入口同式，链保持可校验。"""
        import time
        import uuid
        stamp = time.time() if created_at is None else created_at
        event_id = str(uuid.uuid4())
        payload_json = json.dumps(value, ensure_ascii=False, sort_keys=True)
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            last = conn.execute(
                "SELECT event_hash FROM events ORDER BY sequence DESC LIMIT 1").fetchone()
            prev_hash = last[0] if last else "0" * 64
            material = "%s|%s|%s|%s|%s|%.6f" % (
                prev_hash, event_id, candidate["task_id"], event_type, payload_json, stamp)
            event_hash = hashlib.sha256(material.encode("utf-8")).hexdigest()
            conn.execute(
                "INSERT INTO events(event_id,task_id,event_type,payload_json,created_at,"
                "prev_hash,event_hash) VALUES(?,?,?,?,?,?,?)",
                (event_id, candidate["task_id"], event_type, payload_json, stamp,
                 prev_hash, event_hash))
        return dict(value, event_id=event_id, created_at=stamp, payload_json=payload_json)

    def legacy_record(self, candidate, *, hit_id, candidate_sha256, hit_route_id=None,
                      hit_task_id=None, route_id=None, task_id=None, delivery_event_id=None,
                      application_id=None, judgment="pending", created_at=None):
        """按历史数据形态补一条结论事件。"""
        core = {"version": 1, "hit_id": hit_id,
                "candidate_id": candidate["task_id"],
                "candidate_sha256": candidate_sha256,
                "task_id": task_id, "judgment": judgment,
                "checked_by": self.LEGACY_BY,
                "reason": "TEST 独立验收：历史形态旧回执",
                "missing_conditions": [], "verification_task_id": None,
                "application_id": application_id, "delivery_event_id": delivery_event_id,
                "revises": None, "counts_as_formal_reuse": False, "normal_retrieval": False}
        value = dict(core, disposition_id=digest(core), route_id=route_id,
                     hit_route_id=hit_route_id, hit_task_id=hit_task_id)
        return self._append_legacy_event(
            candidate, "memory.advice_disposition_recorded", value, created_at=created_at)

    def legacy_hit_record(self, candidate, *, route_id, task_id, created_at=None):
        """按旧库形态补一条命中事件：同一 hit_id，绑定改成指定路由／任务。"""
        source = self.hit_events(candidate)[0]
        value = dict(source, route_id=route_id, task_id=task_id)
        return self._append_legacy_event(
            candidate, "memory.advice_hit_recorded", value, created_at=created_at)

    def import_task_without_submitted(self, source_task_id, route_id):
        """历史导入形态：复制任务行并改挂路由，但不补 task.submitted 事件。"""
        import uuid
        new_id = str(uuid.uuid4())
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            columns = [row[1] for row in conn.execute("PRAGMA table_info(tasks)")]
            row = conn.execute("SELECT %s FROM tasks WHERE id=?" % ", ".join(columns),
                               (source_task_id,)).fetchone()
            values = list(row)
            values[columns.index("id")] = new_id
            values[columns.index("route_decision_id")] = route_id
            conn.execute("INSERT INTO tasks(%s) VALUES(%s)"
                         % (", ".join(columns), ", ".join(["?"] * len(columns))), values)
        return new_id

    def injected_events(self):
        with self.store.read_only() as conn:
            rows = conn.execute(
                "SELECT event_id, payload_json FROM events WHERE event_type=? ORDER BY sequence",
                ("memory.advice_disposition_recorded",)).fetchall()
        result = []
        for row in rows:
            value = json.loads(row["payload_json"])
            if value.get("checked_by") == self.LEGACY_BY:
                result.append((row["event_id"], row["payload_json"]))
        return result

    def task_ids(self):
        with self.store.read_only() as conn:
            return [row[0] for row in conn.execute("SELECT id FROM tasks ORDER BY created_at")]

    def snapshot(self, candidates):
        return {
            "chain": self.store.verify_event_chain(),
            "events": self.count("events"),
            "hits": self.event_count("memory.advice_hit_recorded"),
            "dispositions": self.event_count("memory.advice_disposition_recorded"),
            "applications": self.event_count("memory.application_recorded"),
            "deliveries": self.event_count("task.delivery_recorded"),
            "reviews": self.count("memory_reviews"),
            "reuse": self.count("memory_reuse"),
            "views": {c["task_id"]: read_dispositions(self.store, candidate_id=c["task_id"])
                      for c in candidates},
            "by_task": {c["task_id"]: {
                task: read_dispositions(self.store, candidate_id=c["task_id"], task_id=task)
                for task in self.task_ids()} for c in candidates},
            "injected": self.injected_events(),
            "hit_payloads": [self.hit_events(c) for c in candidates],
        }

    def assert_untouched(self, before, after):
        """拒写与幂等重放必须是原子的：真实事件数、链头、历史原始载荷、两套视图全不变。"""
        self.assertTrue(after["chain"]["ok"], after["chain"])
        self.assertEqual(before["chain"]["events"], after["chain"]["events"], "真实事件数变了")
        self.assertEqual(before["chain"]["head"], after["chain"]["head"], "链头哈希变了")
        self.assertEqual(before["events"], after["events"])
        self.assertEqual(before["hits"], after["hits"])
        self.assertEqual(before["dispositions"], after["dispositions"])
        self.assertEqual(before["applications"], after["applications"])
        self.assertEqual(before["deliveries"], after["deliveries"])
        self.assertEqual(before["reviews"], after["reviews"])
        self.assertEqual(before["reuse"], after["reuse"])
        self.assertEqual(before["views"], after["views"], "查询归属被改动了")
        self.assertEqual(before["by_task"], after["by_task"], "按任务查询的归属被改动了")
        self.assertEqual(before["injected"], after["injected"], "历史结论的原始载荷被改动了")
        self.assertEqual(before["hit_payloads"], after["hit_payloads"], "命中原始载荷被改动了")

    def assert_written(self, before, after):
        """合法写入必须真的落下一条事件并让链头前进，历史载荷不得被改写。"""
        self.assertTrue(after["chain"]["ok"], after["chain"])
        self.assertEqual(before["chain"]["events"] + 1, after["chain"]["events"],
                         "合法写入必须正好落下一条事件")
        self.assertEqual(before["events"] + 1, after["events"])
        self.assertEqual(before["dispositions"] + 1, after["dispositions"])
        self.assertNotEqual(before["chain"]["head"], after["chain"]["head"], "链头必须前进")
        self.assertEqual(before["injected"], after["injected"], "历史结论的原始载荷不得被改写")
        self.assertEqual(before["hit_payloads"], after["hit_payloads"], "命中原始载荷不得被改写")

    def view(self, candidate):
        result = read_dispositions(self.store, candidate_id=candidate["task_id"])
        self.assertTrue(result["ok"], result)
        return result

    def problem_ids(self, candidate):
        return [item.get("event_id") for item in self.view(candidate)["problems"]]

    def assert_diagnosable(self, candidate, event, message):
        self.assertIn(event["event_id"], self.problem_ids(candidate), message)

    def assert_not_diagnosable(self, candidate, event, message):
        self.assertNotIn(event["event_id"], self.problem_ids(candidate), message)

    def assert_not_attached(self, candidate, event, message):
        for item in self.view(candidate)["items"]:
            for entry in item.get("history") or []:
                self.assertNotEqual(event["disposition_id"], entry.get("disposition_id"), message)

    def assert_never_owned(self, candidate, task_id, message):
        for item in self.view(candidate)["items"]:
            self.assertNotEqual(task_id, item.get("task_id"), message)
            for entry in item.get("history") or []:
                self.assertNotEqual(task_id, entry.get("task_id"), message)

    def history_ids(self, row):
        return [entry["disposition_id"] for entry in row["history"]]

    # ---------- r10-C1a：自带绑定列指向别的任务的旧回执不得锁死命中归属 ----------

    def test_legacy_receipt_whose_binding_names_another_task_never_locks_the_hit(self):
        cand = self.candidate("TEST r11 旧回执自带绑定指向别的任务")
        task_a = self.task_with_delivery("c1a-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("c1a-b", route_id=self.OTHER_ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)
        event = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=self.ROUTE, hit_task_id=task_b["task_id"],
            route_id=self.ROUTE, task_id=task_b["task_id"])

        # 旧回执声明的绑定任务 B 与当时可证的任务 A 冲突：必须留诊断、不得挂进命中历史。
        self.assert_diagnosable(cand, event, "绑定与当时可证任务冲突的旧回执必须留诊断")
        self.assert_not_attached(cand, event, "冲突旧回执被错挂进命中历史")
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([], row["history"], "冲突旧回执不得进入命中历史")
        self.assert_never_owned(cand, task_b["task_id"], "冲突旧回执不得把归属锁成别的任务")

        # 合法写入必须照常成功，且归属是命中实际绑定的任务 A。
        value = self.disposition_for(hit, cand, judgment="pending", route_id=self.ROUTE,
                                     delivery_event_id=task_a["receipt"]["event_id"])
        before = self.snapshot([cand])
        code, first = self.advise("r11-c1a-first.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertEqual(task_a["task_id"], first["task_id"], first)
        self.assert_written(before, after)
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([first["disposition_id"]], self.history_ids(row))
        self.assertEqual(task_a["task_id"], row["task_id"])
        self.assert_diagnosable(cand, event, "合法写入不得顺带收编冲突旧回执")
        self.assert_not_attached(cand, event, "合法写入不得把冲突旧回执挂进命中历史")

        # 合法幂等重放与同任务改判。
        before = self.snapshot([cand])
        code, again = self.advise("r11-c1a-retry.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        revise_value = self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=first["disposition_id"])
        before = self.snapshot([cand])
        code, revised = self.advise("r11-c1a-revise.json", revise_value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assert_written(before, after)
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([first["disposition_id"], revised["disposition_id"]],
                         self.history_ids(row))
        self.assertEqual(task_a["task_id"], row["task_id"])

        # 必须拒写：凭冲突旧回执改判；跨任务证据。
        for label, payload_value in (
                ("legacy", self.disposition_for(
                    hit, cand, judgment="pending", route_id=self.ROUTE,
                    delivery_event_id=task_a["receipt"]["event_id"],
                    revises=event["disposition_id"])),
                ("cross", self.disposition_for(
                    hit, cand, judgment="pending", route_id=self.ROUTE,
                    delivery_event_id=task_b["receipt"]["event_id"],
                    revises=revised["disposition_id"]))):
            with self.subTest(blocked=label):
                before = self.snapshot([cand])
                code, payload = self.advise("r11-c1a-blocked-%s.json" % label, payload_value)
                after = self.snapshot([cand])
                self.assertEqual(1, code, payload)
                self.assertEqual("blocked", payload["status"], payload)
                self.assert_untouched(before, after)
        self.assert_never_owned(cand, task_b["task_id"], "拒写不得让别的任务拿到这条命中")

    # ---------- r10-C1b：只声明任务列的旧回执同样不得锁死命中归属 ----------

    def test_legacy_receipt_task_column_naming_another_task_never_locks_the_hit(self):
        cand = self.candidate("TEST r11 旧回执任务列指向别的任务")
        task_a = self.task_with_delivery("c1b-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("c1b-b", route_id=self.OTHER_ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)
        event = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=None, hit_task_id=None, route_id=None, task_id=task_b["task_id"])

        self.assert_diagnosable(cand, event, "任务列与当时可证任务冲突的旧回执必须留诊断")
        self.assert_not_attached(cand, event, "冲突旧回执被错挂进命中历史")
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([], row["history"], "冲突旧回执不得进入命中历史")
        self.assert_never_owned(cand, task_b["task_id"], "冲突旧回执不得把归属锁成别的任务")

        value = self.disposition_for(hit, cand, judgment="pending", route_id=self.ROUTE,
                                     delivery_event_id=task_a["receipt"]["event_id"])
        before = self.snapshot([cand])
        code, first = self.advise("r11-c1b-first.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertEqual(task_a["task_id"], first["task_id"], first)
        self.assert_written(before, after)
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([first["disposition_id"]], self.history_ids(row))
        self.assertEqual(task_a["task_id"], row["task_id"])
        self.assert_diagnosable(cand, event, "合法写入不得顺带收编冲突旧回执")

        before = self.snapshot([cand])
        code, again = self.advise("r11-c1b-retry.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        # 必须拒写：跨任务证据。
        before = self.snapshot([cand])
        code, payload = self.advise("r11-c1b-cross.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_b["receipt"]["event_id"], revises=first["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        self.assert_never_owned(cand, task_b["task_id"], "跨任务写入不得让别的任务拿到这条命中")

    # ---------- r10-C2：后到命中事件的时钟回拨不得清空已确立的历史 ----------

    def test_late_hit_with_rolled_back_clock_keeps_the_history_and_allows_revision(self):
        cand = self.candidate("TEST r11 后到命中时钟回拨")
        task_a = self.task_with_delivery("c2-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("c2-b", route_id=self.OTHER_ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)
        event = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=None, hit_task_id=task_a["task_id"], route_id=None,
            task_id=task_a["task_id"])

        # 结论落链时链上只有这一条命中，且证据任务与当时可证任务一致：必须可归属。
        self.assert_not_diagnosable(cand, event, "当时唯一可归属的旧回执不得被误报成无法归属")
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([event["disposition_id"]], self.history_ids(row))
        self.assertEqual(task_a["task_id"], row["task_id"])

        # 后来才落链的命中事件，壁钟时间被回拨到结论之前：不得影响已有归属。
        late = self.legacy_hit_record(cand, route_id=self.OTHER_ROUTE,
                                      task_id=task_b["task_id"],
                                      created_at=event["created_at"] - 100.0)
        self.assert_not_diagnosable(cand, event, "后到命中的时钟回拨不得把已确立归属变成无法归属")
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([event["disposition_id"]], self.history_ids(row),
                         "后到命中的时钟回拨不得清空命中历史")
        self.assertEqual(task_a["task_id"], row["task_id"])
        self.assertNotIn(task_b["task_id"],
                         [entry.get("task_id") for entry in row["history"]],
                         "后到命中不得让别的任务进入本命中历史")
        self.assertEqual(late["payload_json"], self._hit_payload(late["event_id"]),
                         "后到命中的原始载荷不得被改写")

        # 同任务改判必须仍然成功。
        revise_value = self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=event["disposition_id"])
        before = self.snapshot([cand])
        code, revised = self.advise("r11-c2-revise.json", revise_value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assert_written(before, after)
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([event["disposition_id"], revised["disposition_id"]],
                         self.history_ids(row))
        self.assertEqual(task_a["task_id"], row["task_id"])

        before = self.snapshot([cand])
        code, again = self.advise("r11-c2-retry.json", revise_value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        # 必须拒写：换任务。
        before = self.snapshot([cand])
        code, payload = self.advise("r11-c2-cross.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_b["receipt"]["event_id"], revises=revised["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual(task_a["task_id"], row["task_id"],
                         "跨任务写入不得让回拨任务拿到这条命中")
        self.assertNotIn(task_b["task_id"],
                         [entry.get("task_id") for entry in row["history"]],
                         "跨任务写入不得让回拨任务进入本命中历史")

    def _hit_payload(self, event_id):
        with self.store.read_only() as conn:
            row = conn.execute("SELECT payload_json FROM events WHERE event_id=?",
                               (event_id,)).fetchone()
        return row[0] if row else None

    # ---------- r10-O1：孤立结论必须被诊断，且不得遮掉有效的旧应用 ----------

    def test_orphaned_conclusion_is_diagnosed_and_keeps_the_valid_legacy_application_readable(self):
        cand = self.candidate("TEST r11 孤立结论")
        application = self.legacy_application(cand)
        event = self.legacy_record(
            cand, hit_id="0" * 64, candidate_sha256=cand["evidence_sha256"],
            hit_route_id=None, hit_task_id=None, route_id="TEST-r11-orphan-route",
            task_id=self.real_task_id, application_id=application["application_id"],
            judgment="applicable")

        view = self.view(cand)
        self.assertIn(event["event_id"], [item.get("event_id") for item in view["problems"]],
                      "指向未知命中的孤立结论必须被只读诊断点名，不得静默消失")
        legacy_items = [item for item in view["items"]
                        if item["hit_source"] == "legacy_application"]
        self.assertEqual(1, len(legacy_items),
                         "孤立结论不得遮掉同一候选下仍然有效的旧应用条目")
        self.assertEqual(self.real_task_id, legacy_items[0]["task_id"])
        self.assertEqual(0, self.count("memory_reuse"), "诊断不得计正式复用")

    # ---------- r10-O2：缺 task.submitted 的历史导入不得参与派生槽位 ----------

    def test_anomalous_import_never_makes_a_single_task_route_ambiguous(self):
        cand = self.candidate("TEST r11 异常导入不制造多解")
        task_a = self.task_with_delivery("o2-a", route_id=self.ROUTE)
        imported = self.import_task_without_submitted(task_a["task_id"], self.ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)

        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual(task_a["task_id"], row["task_id"],
                         "只有任务行的异常导入不得占据派生槽位")
        self.assert_never_owned(cand, imported, "异常导入任务不得成为命中归属")

        value = self.disposition_for(hit, cand, judgment="pending", route_id=self.ROUTE,
                                     delivery_event_id=task_a["receipt"]["event_id"])
        before = self.snapshot([cand])
        code, first = self.advise("r11-o2-first.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertEqual(task_a["task_id"], first["task_id"], first)
        self.assert_written(before, after)
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([first["disposition_id"]], self.history_ids(row))
        self.assertEqual(task_a["task_id"], row["task_id"])

        before = self.snapshot([cand])
        code, again = self.advise("r11-o2-retry.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        revise_value = self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=first["disposition_id"])
        before = self.snapshot([cand])
        code, revised = self.advise("r11-o2-revise.json", revise_value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assert_written(before, after)
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([first["disposition_id"], revised["disposition_id"]],
                         self.history_ids(row))
        self.assertEqual(task_a["task_id"], row["task_id"])
        self.assert_never_owned(cand, imported, "改判不得把归属换成异常导入任务")

    def test_route_with_only_an_anomalous_import_never_resolves_to_it(self):
        cand = self.candidate("TEST r11 只有异常导入的路由")
        task_a = self.task_with_delivery("o2r-a", route_id=self.ROUTE)
        imported = self.import_task_without_submitted(task_a["task_id"], self.IMPORT_ROUTE)
        self.register_hit(cand, route_id=self.IMPORT_ROUTE)

        row = self.hit_row(cand, route_id=self.IMPORT_ROUTE)
        self.assertIsNone(row["task_id"], "没有提交事件的导入任务不得被当成派生归属")
        self.assertEqual([], row["history"])
        self.assert_never_owned(cand, imported, "异常导入任务不得出现在任何归属或历史里")

    # ---------- 多任务路由：仍必须显式指认，任务型命中是可行入口 ----------

    def test_many_task_route_still_refuses_and_a_task_only_hit_is_the_way_in(self):
        cand = self.candidate("TEST r11 多任务路由")
        task_a = self.task_with_delivery("mt-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("mt-b", route_id=self.ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)

        # 派生不唯一：只传路由必须原子拒写。
        before = self.snapshot([cand])
        code, payload = self.advise("r11-mt-route.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)

        # 纯路由命中自己不带任务：按「路由＋任务」也定位不到它，同样原子拒写。
        before = self.snapshot([cand])
        code, payload = self.advise("r11-mt-explicit.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE, task_id=task_a["task_id"],
            delivery_event_id=task_a["receipt"]["event_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        self.assert_never_owned(cand, task_a["task_id"], "拒写不得让任何任务拿到这条命中")
        self.assert_never_owned(cand, task_b["task_id"], "拒写不得让任何任务拿到这条命中")

        # 可行入口：另行登记一条任务型命中，再按任务写结论。
        hit_task = self.register_hit(cand, route_id=None, task_id=task_a["task_id"])
        value = self.disposition_for(hit_task, cand, judgment="pending", route_id=None,
                                     task_id=task_a["task_id"],
                                     delivery_event_id=task_a["receipt"]["event_id"])
        before = self.snapshot([cand])
        code, first = self.advise("r11-mt-task.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertEqual(task_a["task_id"], first["task_id"], first)
        self.assert_written(before, after)
        row = self.hit_row(cand, route_id=None, task_id=task_a["task_id"])
        self.assertEqual([first["disposition_id"]], self.history_ids(row))
        self.assertEqual([], self.hit_row(cand, route_id=self.ROUTE)["history"],
                         "任务型写入不得改写纯路由命中的历史")
        self.assert_never_owned(cand, task_b["task_id"], "任务型写入不得波及同路由的另一个任务")

    # ---------- r11-F2：只有异常导入行的路由不得借其他路由的交付证据 ----------

    DIRECT_ROUTE = "TEST-route-r11-direct"

    def _route_shape(self, route_id):
        """这条路由本地有几条任务行、其中有几条带 task.submitted 事件。"""
        with self.store.read_only() as conn:
            rows = conn.execute("SELECT count(*) FROM tasks WHERE route_decision_id=?",
                                (route_id,)).fetchone()[0]
            submitted = conn.execute(
                "SELECT count(*) FROM events e JOIN tasks t ON t.id=e.task_id "
                "WHERE t.route_decision_id=? AND e.event_type='task.submitted'",
                (route_id,)).fetchone()[0]
        return int(rows), int(submitted)

    def test_route_with_only_anomalous_imports_cannot_borrow_another_routes_delivery(self):
        """F2（发版阻断）：路由上只有缺 task.submitted 的异常导入行时，不得被当成零派生直答，
        更不得凭另一条路由上无关任务的已验收交付取得归属。拒写必须是原子的：真实事件数、
        真实链头、命中原始载荷与两套视图全不变，且没有任何任务拿到这条命中。
        """
        cand = self.candidate("TEST r11 F2 异常导入独占路由")
        task_a = self.task_with_delivery("f2-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("f2-b", route_id=self.OTHER_ROUTE)
        imported = self.import_task_without_submitted(task_a["task_id"], self.IMPORT_ROUTE)
        hit = self.register_hit(cand, route_id=self.IMPORT_ROUTE)

        # 现场事实：这条路由本地只有异常导入行，没有任何 task.submitted 事件。
        self.assertEqual((1, 0), self._route_shape(self.IMPORT_ROUTE),
                         "夹具必须只有异常导入行、没有提交事件")
        row = self.hit_row(cand, route_id=self.IMPORT_ROUTE)
        self.assertIsNone(row["task_id"], "没有提交事件的导入任务不得被当成派生归属")
        self.assertEqual([], row["history"])

        attempts = (
            ("other-route-delivery", self.disposition_for(
                hit, cand, judgment="pending", route_id=self.IMPORT_ROUTE,
                delivery_event_id=task_b["receipt"]["event_id"])),
            ("copied-source-delivery", self.disposition_for(
                hit, cand, judgment="pending", route_id=self.IMPORT_ROUTE,
                delivery_event_id=task_a["receipt"]["event_id"])),
            ("explicit-other-task", self.disposition_for(
                hit, cand, judgment="pending", route_id=self.IMPORT_ROUTE,
                task_id=task_b["task_id"], delivery_event_id=task_b["receipt"]["event_id"])),
            ("explicit-imported-row", self.disposition_for(
                hit, cand, judgment="pending", route_id=self.IMPORT_ROUTE,
                task_id=imported, delivery_event_id=task_a["receipt"]["event_id"])),
        )
        for label, value in attempts:
            with self.subTest(blocked=label):
                before = self.snapshot([cand])
                code, payload = self.advise("r11-f2-blocked-%s.json" % label, value)
                after = self.snapshot([cand])
                self.assertEqual(1, code, payload)
                self.assertEqual("blocked", payload["status"], payload)
                self.assert_untouched(before, after)

        self.assertEqual(0, self.event_count("memory.advice_disposition_recorded"),
                         "拒写不得落下任何结论事件")
        row = self.hit_row(cand, route_id=self.IMPORT_ROUTE)
        self.assertEqual([], row["history"], "拒写不得留下任何结论")
        self.assertIsNone(row["task_id"], "拒写不得让这条命中取得归属")
        self.assert_never_owned(cand, task_a["task_id"], "异常导入独占路由不得借被复制任务的交付")
        self.assert_never_owned(cand, task_b["task_id"], "异常导入独占路由不得借无关路由任务的交付")
        self.assert_never_owned(cand, imported, "异常导入任务不得成为命中归属")
        self.assertEqual(0, self.count("memory_reuse"), "拒写不得计正式复用")

    def test_true_direct_answer_route_still_binds_its_own_delivery_task(self):
        """正常直答不回退：路由本地没有任何任务行时，首次仍可凭已验收交付取得任务身份，
        原样重放幂等、同任务改判可写、换任务原子拒写。
        """
        cand = self.candidate("TEST r11 F2 正常直答不回退")
        hit = self.register_hit(cand, route_id=self.DIRECT_ROUTE)
        self.assertEqual((0, 0), self._route_shape(self.DIRECT_ROUTE),
                         "直答路由必须没有任何本地任务行")
        task_a = self.task_with_delivery("f2d-a")
        task_b = self.task_with_delivery("f2d-b")

        value = self.disposition_for(hit, cand, judgment="pending", route_id=self.DIRECT_ROUTE,
                                     delivery_event_id=task_a["receipt"]["event_id"])
        before = self.snapshot([cand])
        code, first = self.advise("r11-f2d-first.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertEqual(task_a["task_id"], first["task_id"], first)
        self.assert_written(before, after)
        row = self.hit_row(cand, route_id=self.DIRECT_ROUTE)
        self.assertEqual([first["disposition_id"]], self.history_ids(row))
        self.assertEqual(task_a["task_id"], row["task_id"])

        before = self.snapshot([cand])
        code, again = self.advise("r11-f2d-retry.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        revise_value = self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.DIRECT_ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=first["disposition_id"])
        before = self.snapshot([cand])
        code, revised = self.advise("r11-f2d-revise.json", revise_value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assert_written(before, after)
        row = self.hit_row(cand, route_id=self.DIRECT_ROUTE)
        self.assertEqual([first["disposition_id"], revised["disposition_id"]],
                         self.history_ids(row))
        self.assertEqual(task_a["task_id"], row["task_id"])

        before = self.snapshot([cand])
        code, payload = self.advise("r11-f2d-cross.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.DIRECT_ROUTE,
            delivery_event_id=task_b["receipt"]["event_id"], revises=revised["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        self.assert_never_owned(cand, task_b["task_id"], "直答命中不得被换到别的任务")

    def test_route_with_real_derivation_plus_anomalous_import_keeps_the_real_task(self):
        """混合合法派生不回退：路由上既有真实派生任务又有异常导入行时，派生槽位仍归真实任务，
        另一条路由的交付证据必须原子拒写，真实任务的证据照常可写、可重放、可改判。
        """
        cand = self.candidate("TEST r11 F2 混合合法派生不回退")
        task_a = self.task_with_delivery("f2m-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("f2m-b", route_id=self.OTHER_ROUTE)
        imported = self.import_task_without_submitted(task_a["task_id"], self.ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)

        self.assertEqual((2, 1), self._route_shape(self.ROUTE),
                         "夹具必须是一条真实派生加一条异常导入")
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual(task_a["task_id"], row["task_id"], "真实派生任务必须继续占据派生槽位")
        self.assert_never_owned(cand, imported, "异常导入任务不得成为命中归属")

        for label, value in (
                ("cross-route-delivery", self.disposition_for(
                    hit, cand, judgment="pending", route_id=self.ROUTE,
                    delivery_event_id=task_b["receipt"]["event_id"])),
                ("explicit-other-task", self.disposition_for(
                    hit, cand, judgment="pending", route_id=self.ROUTE,
                    task_id=task_b["task_id"], delivery_event_id=task_b["receipt"]["event_id"]))):
            with self.subTest(blocked=label):
                before = self.snapshot([cand])
                code, payload = self.advise("r11-f2m-blocked-%s.json" % label, value)
                after = self.snapshot([cand])
                self.assertEqual(1, code, payload)
                self.assertEqual("blocked", payload["status"], payload)
                self.assert_untouched(before, after)

        value = self.disposition_for(hit, cand, judgment="pending", route_id=self.ROUTE,
                                     delivery_event_id=task_a["receipt"]["event_id"])
        before = self.snapshot([cand])
        code, first = self.advise("r11-f2m-first.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertEqual(task_a["task_id"], first["task_id"], first)
        self.assert_written(before, after)

        before = self.snapshot([cand])
        code, again = self.advise("r11-f2m-retry.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        revise_value = self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=first["disposition_id"])
        before = self.snapshot([cand])
        code, revised = self.advise("r11-f2m-revise.json", revise_value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assert_written(before, after)
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([first["disposition_id"], revised["disposition_id"]],
                         self.history_ids(row))
        self.assertEqual(task_a["task_id"], row["task_id"])
        self.assert_never_owned(cand, imported, "改判不得把归属换成异常导入任务")
        self.assert_never_owned(cand, task_b["task_id"], "改判不得把归属换成别的路由任务")

    # ---------- r11-F3：命中冻结后同路由再派生第二个任务，仍必须拒写 ----------

    def test_hit_frozen_before_a_second_derivation_still_refuses_and_owns_nobody(self):
        """保留现状的多任务拒写：命中在路由只派生 A 时冻结，之后同路由再提交 B，且尚无任何
        结论时，写入必须继续被拒，命中不得被任何任务取得。本用例锁定拒写行为，不为现状背书。
        """
        cand = self.candidate("TEST r11 F3 后到派生")
        task_a = self.task_with_delivery("f3-a", route_id=self.ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)
        task_b = self.task_with_delivery("f3-b", route_id=self.ROUTE)
        self.assertEqual((2, 2), self._route_shape(self.ROUTE),
                         "夹具必须是命中冻结后才出现的第二个真实派生")

        before = self.snapshot([cand])
        code, payload = self.advise("r11-f3-route.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)

        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([], row["history"], "拒写不得留下任何结论")
        self.assert_never_owned(cand, task_a["task_id"], "多解路由上的命中不得被先冻结的任务取得")
        self.assert_never_owned(cand, task_b["task_id"], "多解路由上的命中不得被后提交的任务取得")


class R12FormalBlockerAcceptance(Item1Base):
    """r12 独立验收：r11 池 Codex 两项阻断（C1 / C2）与全部对照场景。

    C1：同一 hit_id 的另一条命中若能先按路由或按任务明确排除，它的壁钟乱序不得让
        仍然有效的历史消失；过滤之后真正剩下的候选行壁钟更晚（时序不明）必须继续拒绝。
    C2：只有缺 task.submitted 异常导入行的路由，即使库里已存在带该路由的旧回执，
        也不得确立归属、不得改判、不得借原样重放洗出带稳定锚点的新结论；拒写必须原子，
        真实事件数、真实链头、按候选／按任务／按路由三套视图与诊断全不变。
    对照：正常直答、有效绑定之后才出现异常导入（真实派生与直答两种）、混合派生、
        _find_hit 严格 AND、多解、幂等重放。

    全部业务写操作走真实 CLI 入口（task-result-register / memory-delivery-record
    --user-decision / memory-advice-record），命中登记走日常链路 record_hits；只有现行
    入口写不出的历史数据形态（旧回执、旧命中、缺 task.submitted 的异常导入任务行）才按
    旧库原样补进临时事件链，哈希与正式入口同式，链保持可校验。
    """

    ROUTE = "TEST-route-r12"
    OTHER_ROUTE = "TEST-route-r12-2"
    IMPORT_ROUTE = "TEST-route-r12-import"
    DIRECT_ROUTE = "TEST-route-r12-direct"
    LEGACY_BY = "TEST-r12-legacy-executor"
    ROUTES = (ROUTE, OTHER_ROUTE, IMPORT_ROUTE, DIRECT_ROUTE)

    legacy_application = loop.ExperienceLoopTests.legacy_application

    # ---------- 夹具：与 r11 同一套临时库与真实 CLI ----------
    candidate = R11FormalBlockerAcceptance.candidate
    cli = R11FormalBlockerAcceptance.cli
    receipt = R11FormalBlockerAcceptance.receipt
    file_in = R11FormalBlockerAcceptance.file_in
    task_with_delivery = R11FormalBlockerAcceptance.task_with_delivery
    advise = R11FormalBlockerAcceptance.advise
    suggestion_entry = R11FormalBlockerAcceptance.suggestion_entry
    register_hit = R11FormalBlockerAcceptance.register_hit
    ledger_rows = R11FormalBlockerAcceptance.ledger_rows
    hit_row = R11FormalBlockerAcceptance.hit_row
    hit_events = R11FormalBlockerAcceptance.hit_events
    disposition_for = R11FormalBlockerAcceptance.disposition_for
    _append_legacy_event = R11FormalBlockerAcceptance._append_legacy_event
    legacy_record = R11FormalBlockerAcceptance.legacy_record
    legacy_hit_record = R11FormalBlockerAcceptance.legacy_hit_record
    import_task_without_submitted = R11FormalBlockerAcceptance.import_task_without_submitted
    injected_events = R11FormalBlockerAcceptance.injected_events
    task_ids = R11FormalBlockerAcceptance.task_ids
    view = R11FormalBlockerAcceptance.view
    problem_ids = R11FormalBlockerAcceptance.problem_ids
    assert_diagnosable = R11FormalBlockerAcceptance.assert_diagnosable
    assert_not_diagnosable = R11FormalBlockerAcceptance.assert_not_diagnosable
    assert_not_attached = R11FormalBlockerAcceptance.assert_not_attached
    assert_never_owned = R11FormalBlockerAcceptance.assert_never_owned
    history_ids = R11FormalBlockerAcceptance.history_ids
    _hit_payload = R11FormalBlockerAcceptance._hit_payload
    _route_shape = R11FormalBlockerAcceptance._route_shape

    # ---------- r12 扩展：按路由视图与行级归属 ----------

    def snapshot(self, candidates):
        """在 r11 快照之上增加按路由视图，拒写核验必须覆盖候选／任务／路由三套视图。"""
        base = R11FormalBlockerAcceptance.snapshot(self, candidates)
        base["by_route"] = {route: read_dispositions(self.store, route_id=route)
                            for route in self.ROUTES}
        return base

    def assert_untouched(self, before, after):
        R11FormalBlockerAcceptance.assert_untouched(self, before, after)
        self.assertEqual(before["by_route"], after["by_route"], "按路由查询的归属被改动了")

    def assert_written(self, before, after):
        R11FormalBlockerAcceptance.assert_written(self, before, after)
        self.assertEqual(before["injected"], after["injected"])

    def _hit_created_at(self, candidate, *, route_id=None, task_id=None):
        with self.store.read_only() as conn:
            for row in conn.execute(
                    "SELECT payload_json, created_at FROM events WHERE task_id=? AND event_type=? "
                    "ORDER BY sequence", (candidate["task_id"], "memory.advice_hit_recorded")):
                value = json.loads(row["payload_json"])
                if value.get("route_id") == route_id and value.get("task_id") == task_id:
                    return float(row["created_at"])
        raise AssertionError("命中行不存在：%r/%r" % (route_id, task_id))

    def assert_row_never_owned(self, candidate, *, route_id, task_id, message):
        """只针对这一条命中行：读侧按别的路由正常派生出的任务不算这条命中的归属。"""
        row = self.hit_row(candidate, route_id=route_id)
        self.assertNotEqual(task_id, row["task_id"], message)
        for entry in row["history"]:
            self.assertNotEqual(task_id, entry.get("task_id"), message)

    def assert_row_not_attached(self, candidate, *, route_id, disposition_id, message):
        row = self.hit_row(candidate, route_id=route_id)
        self.assertNotIn(disposition_id, self.history_ids(row), message)

    # ---------- r12-C1-A：异路由命中壁钟更晚，可先按路由排除 ----------

    def test_other_route_hit_with_a_later_wallclock_keeps_the_scoped_legacy_history(self):
        """同一 hit_id 的另一条路由命中能先按路由排除时，它的壁钟乱序不得清空有效历史。"""
        import time
        cand = self.candidate("TEST r12 C1A 同名异路由壁钟乱序")
        task_a = self.task_with_delivery("r12-c1a-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("r12-c1a-b", route_id=self.OTHER_ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)
        stamp = time.time()
        # 另一条路由的命中落链在结论之前，壁钟更晚；它可以从路由字段直接排除。
        self.legacy_hit_record(cand, route_id=self.OTHER_ROUTE, task_id=None,
                               created_at=stamp + 300.0)
        event = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=self.ROUTE, hit_task_id=task_a["task_id"],
            route_id=self.ROUTE, task_id=task_a["task_id"],
            delivery_event_id=task_a["receipt"]["event_id"], created_at=stamp + 200.0)

        self.assert_not_diagnosable(cand, event,
                                    "可先按路由排除的异路由命中不得让有效历史变成无法归属")
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([event["disposition_id"]], self.history_ids(row),
                         "有效历史不得消失")
        self.assertEqual(task_a["task_id"], row["task_id"])
        self.assert_row_not_attached(cand, route_id=self.OTHER_ROUTE,
                                     disposition_id=event["disposition_id"],
                                     message="旧回执不得被挂到别的路由命中上")

        value = self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=event["disposition_id"])
        before = self.snapshot([cand])
        code, revised = self.advise("r12-c1a-revise.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assertEqual(task_a["task_id"], revised["task_id"], revised)
        self.assert_written(before, after)
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([event["disposition_id"], revised["disposition_id"]],
                         self.history_ids(row))

        before = self.snapshot([cand])
        code, again = self.advise("r12-c1a-replay.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        before = self.snapshot([cand])
        code, payload = self.advise("r12-c1a-cross.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_b["receipt"]["event_id"],
            revises=revised["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        self.assert_row_never_owned(cand, route_id=self.ROUTE, task_id=task_b["task_id"],
                                    message="换任务写入不得让别的任务拿到这条命中")

    # ---------- r12-C1-B：只声明任务列的旧回执，另一条命中按任务排除 ----------

    def test_task_conflict_hit_with_a_later_wallclock_keeps_the_task_scoped_history(self):
        """旧回执只声明任务列时，能按任务明确排除的命中行壁钟乱序同样不得清空历史。"""
        import time
        cand = self.candidate("TEST r12 C1B 任务列排除后壁钟乱序")
        task_a = self.task_with_delivery("r12-c1b-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("r12-c1b-b", route_id=self.OTHER_ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)
        stamp = time.time()
        self.legacy_hit_record(cand, route_id=self.OTHER_ROUTE, task_id=None,
                               created_at=stamp + 300.0)
        event = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=None, hit_task_id=None, route_id=None, task_id=task_a["task_id"],
            delivery_event_id=task_a["receipt"]["event_id"], created_at=stamp + 200.0)

        self.assert_not_diagnosable(cand, event,
                                    "可按任务排除的命中行不得让有效历史变成无法归属")
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([event["disposition_id"]], self.history_ids(row),
                         "有效历史不得消失")
        self.assertEqual(task_a["task_id"], row["task_id"])
        self.assert_row_not_attached(cand, route_id=self.OTHER_ROUTE,
                                     disposition_id=event["disposition_id"],
                                     message="旧回执不得被挂到按任务排除的命中上")

        value = self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=event["disposition_id"])
        before = self.snapshot([cand])
        code, revised = self.advise("r12-c1b-revise.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assertEqual(task_a["task_id"], revised["task_id"], revised)
        self.assert_written(before, after)

        before = self.snapshot([cand])
        code, again = self.advise("r12-c1b-replay.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        before = self.snapshot([cand])
        code, payload = self.advise("r12-c1b-cross.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_b["receipt"]["event_id"],
            revises=revised["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        self.assert_row_never_owned(cand, route_id=self.ROUTE, task_id=task_b["task_id"],
                                    message="换任务写入不得让别的任务拿到这条命中")

    # ---------- r12-C1 对照：真正时序不明必须继续拒绝 ----------

    def test_only_candidate_hit_with_a_later_wallclock_is_still_undecidable(self):
        """过滤之后唯一剩下的候选行自己壁钟更晚：时序真正不明，必须继续拒绝。"""
        cand = self.candidate("TEST r12 C1C 真正时序不明")
        task_a = self.task_with_delivery("r12-c1c-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("r12-c1c-b", route_id=self.OTHER_ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)
        stamp = self._hit_created_at(cand, route_id=self.ROUTE)
        event = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=self.ROUTE, hit_task_id=task_a["task_id"],
            route_id=self.ROUTE, task_id=task_a["task_id"],
            delivery_event_id=task_a["receipt"]["event_id"], created_at=stamp - 100.0)

        self.assert_diagnosable(cand, event, "真正时序不明的旧回执必须留诊断")
        self.assert_not_attached(cand, event, "真正时序不明的旧回执不得挂进任何命中历史")
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([], row["history"])

        before = self.snapshot([cand])
        code, payload = self.advise("r12-c1c-revise.json", self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"],
            revises=event["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)

        value = self.disposition_for(hit, cand, judgment="pending", route_id=self.ROUTE,
                                     delivery_event_id=task_a["receipt"]["event_id"])
        before = self.snapshot([cand])
        code, first = self.advise("r12-c1c-first.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assert_written(before, after)
        self.assert_diagnosable(cand, event, "合法写入不得顺带收编不可判定的旧回执")
        self.assert_not_attached(cand, event, "合法写入不得把不可判定的旧回执挂进历史")

        before = self.snapshot([cand])
        code, payload = self.advise("r12-c1c-cross.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_b["receipt"]["event_id"], revises=first["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)

    def test_unscoped_legacy_with_two_candidate_hits_is_never_silently_picked(self):
        """无绑定列旧回执遇上两条都可能是候选的命中：不得择一，且不得阻止合法写入。"""
        import time
        cand = self.candidate("TEST r12 C1D 两条候选不得择一")
        task_a = self.task_with_delivery("r12-c1d-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("r12-c1d-b", route_id=self.OTHER_ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)
        stamp = time.time()
        self.legacy_hit_record(cand, route_id=self.OTHER_ROUTE, task_id=None,
                               created_at=stamp + 300.0)
        event = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=None, hit_task_id=None, route_id=None, task_id=None,
            delivery_event_id=task_a["receipt"]["event_id"], created_at=stamp + 200.0)

        self.assert_diagnosable(cand, event, "两条候选的旧回执必须留诊断，不得静默择一")
        self.assert_not_attached(cand, event, "旧回执不得挂进任何命中历史")
        self.assertEqual([], self.hit_row(cand, route_id=self.ROUTE)["history"])
        self.assertEqual([], self.hit_row(cand, route_id=self.OTHER_ROUTE)["history"])

        before = self.snapshot([cand])
        code, payload = self.advise("r12-c1d-revise.json", self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"],
            revises=event["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)

        value = self.disposition_for(hit, cand, judgment="pending", route_id=self.ROUTE,
                                     delivery_event_id=task_a["receipt"]["event_id"])
        before = self.snapshot([cand])
        code, first = self.advise("r12-c1d-first.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assert_written(before, after)
        self.assert_diagnosable(cand, event, "合法写入不得顺带收编不可判定的旧回执")
        self.assertEqual([], self.hit_row(cand, route_id=self.OTHER_ROUTE)["history"],
                         "合法写入不得波及另一条路由命中的历史")

        before = self.snapshot([cand])
        code, again = self.advise("r12-c1d-replay.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

    def test_late_hit_with_a_rolled_back_clock_still_keeps_the_established_history(self):
        """命中冻结之后才落链、壁钟被回拨的命中不得清空已确立的历史。"""
        cand = self.candidate("TEST r12 C1E 后到命中时钟回拨")
        task_a = self.task_with_delivery("r12-c1e-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("r12-c1e-b", route_id=self.OTHER_ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)
        event = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=None, hit_task_id=task_a["task_id"], route_id=None,
            task_id=task_a["task_id"], delivery_event_id=task_a["receipt"]["event_id"])
        late = self.legacy_hit_record(cand, route_id=self.OTHER_ROUTE,
                                      task_id=task_b["task_id"],
                                      created_at=event["created_at"] - 100.0)

        self.assert_not_diagnosable(cand, event, "后到命中的时钟回拨不得把已确立归属变成无法归属")
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([event["disposition_id"]], self.history_ids(row))
        self.assertEqual(task_a["task_id"], row["task_id"])
        self.assertEqual(late["payload_json"], self._hit_payload(late["event_id"]),
                         "后到命中的原始载荷不得被改写")

        value = self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=event["disposition_id"])
        before = self.snapshot([cand])
        code, revised = self.advise("r12-c1e-revise.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assert_written(before, after)

        before = self.snapshot([cand])
        code, payload = self.advise("r12-c1e-cross.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_b["receipt"]["event_id"], revises=revised["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        self.assert_row_never_owned(cand, route_id=self.ROUTE, task_id=task_b["task_id"],
                                    message="跨任务写入不得让回拨任务拿到这条命中")

    # ---------- r12-C2：仅异常导入行的路由 + 已有旧回执 ----------

    def test_anomalous_only_route_with_a_cross_route_legacy_receipt_never_owns_the_hit(self):
        """只有异常导入行的路由，库里已有带该路由、任务来自别的路由的旧回执：
        不得确立归属、不得改判、不得借原样重放洗出带稳定锚点的新结论。
        """
        cand = self.candidate("TEST r12 C2A 异常导入路由与跨路由旧回执")
        task_a = self.task_with_delivery("r12-c2a-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("r12-c2a-b", route_id=self.OTHER_ROUTE)
        imported = self.import_task_without_submitted(task_a["task_id"], self.IMPORT_ROUTE)
        hit = self.register_hit(cand, route_id=self.IMPORT_ROUTE)
        self.assertEqual((1, 0), self._route_shape(self.IMPORT_ROUTE),
                         "夹具必须只有异常导入行、没有提交事件")
        event = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=None, hit_task_id=None, route_id=self.IMPORT_ROUTE,
            task_id=task_b["task_id"], delivery_event_id=task_b["receipt"]["event_id"])

        row = self.hit_row(cand, route_id=self.IMPORT_ROUTE)
        self.assertIsNone(row["task_id"], "仅异常导入行的路由不得凭旧回执确立归属")
        self.assertEqual([], row["history"], "旧回执不得进入命中历史")
        self.assert_diagnosable(cand, event, "无法确认归属的旧回执必须留诊断")
        self.assert_not_attached(cand, event, "旧回执不得被挂进命中历史")
        self.assert_never_owned(cand, task_a["task_id"], "不得借被复制任务的交付取得归属")
        self.assert_never_owned(cand, task_b["task_id"], "不得借别的路由的任务取得归属")
        self.assert_never_owned(cand, imported, "异常导入任务不得成为命中归属")

        attempts = (
            ("revise-by-legacy-id", self.disposition_for(
                hit, cand, judgment="not_applicable", route_id=self.IMPORT_ROUTE,
                delivery_event_id=task_b["receipt"]["event_id"],
                revises=event["disposition_id"])),
            ("fresh-route-only", self.disposition_for(
                hit, cand, judgment="pending", route_id=self.IMPORT_ROUTE,
                delivery_event_id=task_b["receipt"]["event_id"])),
            ("explicit-cross-route-task", self.disposition_for(
                hit, cand, judgment="pending", route_id=self.IMPORT_ROUTE,
                task_id=task_b["task_id"], delivery_event_id=task_b["receipt"]["event_id"])),
            ("explicit-imported-row", self.disposition_for(
                hit, cand, judgment="pending", route_id=self.IMPORT_ROUTE,
                task_id=imported, delivery_event_id=task_a["receipt"]["event_id"])),
            ("replay-revise", self.disposition_for(
                hit, cand, judgment="not_applicable", route_id=self.IMPORT_ROUTE,
                delivery_event_id=task_b["receipt"]["event_id"],
                revises=event["disposition_id"])),
        )
        for label, value in attempts:
            with self.subTest(blocked=label):
                before = self.snapshot([cand])
                code, payload = self.advise("r12-c2a-blocked-%s.json" % label, value)
                after = self.snapshot([cand])
                self.assertEqual(1, code, payload)
                self.assertEqual("blocked", payload["status"], payload)
                self.assert_untouched(before, after)

        self.assertEqual(1, self.event_count("memory.advice_disposition_recorded"),
                         "拒写不得落下任何新结论事件")
        row = self.hit_row(cand, route_id=self.IMPORT_ROUTE)
        self.assertEqual([], row["history"], "拒写不得洗出带稳定锚点的新结论")
        self.assertIsNone(row["task_id"], "拒写不得让这条命中取得归属")
        self.assert_never_owned(cand, task_b["task_id"], "重放不得把别的路由任务洗成归属")
        self.assert_never_owned(cand, imported, "重放不得把异常导入行洗成归属")
        self.assertEqual(0, self.count("memory_reuse"), "拒写不得计正式复用")

    def test_anomalous_only_route_with_a_legacy_receipt_naming_the_imported_row_never_owns_it(self):
        """旧回执直接点名那条异常导入行本身时，同样不得确立归属。"""
        cand = self.candidate("TEST r12 C2B 旧回执点名异常导入行")
        task_a = self.task_with_delivery("r12-c2b-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("r12-c2b-b", route_id=self.OTHER_ROUTE)
        imported = self.import_task_without_submitted(task_a["task_id"], self.IMPORT_ROUTE)
        hit = self.register_hit(cand, route_id=self.IMPORT_ROUTE)
        self.assertEqual((1, 0), self._route_shape(self.IMPORT_ROUTE))
        event = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=None, hit_task_id=None, route_id=self.IMPORT_ROUTE,
            task_id=imported, delivery_event_id=task_a["receipt"]["event_id"])

        row = self.hit_row(cand, route_id=self.IMPORT_ROUTE)
        self.assertIsNone(row["task_id"], "异常导入行不得被旧回执确立为归属")
        self.assertEqual([], row["history"])
        self.assert_diagnosable(cand, event, "点名异常导入行的旧回执必须留诊断")
        self.assert_not_attached(cand, event, "点名异常导入行的旧回执不得挂进命中历史")
        self.assert_never_owned(cand, imported, "异常导入任务不得成为命中归属")

        for label, value in (
                ("revise-by-legacy-id", self.disposition_for(
                    hit, cand, judgment="not_applicable", route_id=self.IMPORT_ROUTE,
                    delivery_event_id=task_a["receipt"]["event_id"],
                    revises=event["disposition_id"])),
                ("fresh-route-only", self.disposition_for(
                    hit, cand, judgment="pending", route_id=self.IMPORT_ROUTE,
                    delivery_event_id=task_a["receipt"]["event_id"])),
                ("explicit-imported-row", self.disposition_for(
                    hit, cand, judgment="pending", route_id=self.IMPORT_ROUTE,
                    task_id=imported, delivery_event_id=task_a["receipt"]["event_id"])),
                ("explicit-other-task", self.disposition_for(
                    hit, cand, judgment="pending", route_id=self.IMPORT_ROUTE,
                    task_id=task_b["task_id"], delivery_event_id=task_b["receipt"]["event_id"]))):
            with self.subTest(blocked=label):
                before = self.snapshot([cand])
                code, payload = self.advise("r12-c2b-blocked-%s.json" % label, value)
                after = self.snapshot([cand])
                self.assertEqual(1, code, payload)
                self.assertEqual("blocked", payload["status"], payload)
                self.assert_untouched(before, after)
        self.assert_never_owned(cand, imported, "拒写后异常导入行仍不得成为归属")

    # ---------- r12 对照：有效绑定之后才出现异常导入 ----------

    def test_binding_established_on_a_real_derivation_survives_a_later_anomalous_import(self):
        """真实派生上先建立有效绑定，之后同路由才出现异常导入：归属不得被夺走。"""
        cand = self.candidate("TEST r12 N2A 绑定后异常导入")
        task_a = self.task_with_delivery("r12-n2a-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("r12-n2a-b", route_id=self.OTHER_ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)
        value = self.disposition_for(hit, cand, judgment="pending", route_id=self.ROUTE,
                                     delivery_event_id=task_a["receipt"]["event_id"])
        before = self.snapshot([cand])
        code, first = self.advise("r12-n2a-first.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertEqual(task_a["task_id"], first["task_id"], first)
        self.assert_written(before, after)

        imported = self.import_task_without_submitted(task_a["task_id"], self.ROUTE)
        self.assertEqual((2, 1), self._route_shape(self.ROUTE),
                         "夹具必须是绑定确立后才出现异常导入")
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual(task_a["task_id"], row["task_id"], "已确立归属不得被异常导入夺走")
        self.assertEqual([first["disposition_id"]], self.history_ids(row))
        self.assert_never_owned(cand, imported, "异常导入任务不得成为命中归属")

        before = self.snapshot([cand])
        code, again = self.advise("r12-n2a-replay.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        revise = self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=first["disposition_id"])
        before = self.snapshot([cand])
        code, revised = self.advise("r12-n2a-revise.json", revise)
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assert_written(before, after)

        before = self.snapshot([cand])
        code, payload = self.advise("r12-n2a-cross.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_b["receipt"]["event_id"], revises=revised["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        self.assert_never_owned(cand, imported, "改判不得把归属换成异常导入任务")

    def test_direct_answer_binding_established_before_an_anomalous_import_is_kept(self):
        """直答路由上先建立有效绑定，之后才出现异常导入行：已确立归属必须保留。"""
        cand = self.candidate("TEST r12 N2B 直答先绑定后异常导入")
        hit = self.register_hit(cand, route_id=self.DIRECT_ROUTE)
        self.assertEqual((0, 0), self._route_shape(self.DIRECT_ROUTE),
                         "直答路由必须没有任何本地任务行")
        task_a = self.task_with_delivery("r12-n2b-a")
        task_b = self.task_with_delivery("r12-n2b-b")
        value = self.disposition_for(hit, cand, judgment="pending", route_id=self.DIRECT_ROUTE,
                                     delivery_event_id=task_a["receipt"]["event_id"])
        before = self.snapshot([cand])
        code, first = self.advise("r12-n2b-first.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertEqual(task_a["task_id"], first["task_id"], first)
        self.assert_written(before, after)

        imported = self.import_task_without_submitted(task_a["task_id"], self.DIRECT_ROUTE)
        self.assertEqual((1, 0), self._route_shape(self.DIRECT_ROUTE),
                         "夹具必须是绑定确立后才出现异常导入")
        row = self.hit_row(cand, route_id=self.DIRECT_ROUTE)
        self.assertEqual(task_a["task_id"], row["task_id"], "已确立的直答归属必须保留")
        self.assertEqual([first["disposition_id"]], self.history_ids(row))
        self.assert_never_owned(cand, imported, "异常导入任务不得成为命中归属")

        before = self.snapshot([cand])
        code, again = self.advise("r12-n2b-replay.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        revise = self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.DIRECT_ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=first["disposition_id"])
        before = self.snapshot([cand])
        code, revised = self.advise("r12-n2b-revise.json", revise)
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assert_written(before, after)

        before = self.snapshot([cand])
        code, payload = self.advise("r12-n2b-cross.json", self.disposition_for(
            hit, cand, judgment="pending", route_id=self.DIRECT_ROUTE,
            delivery_event_id=task_b["receipt"]["event_id"], revises=revised["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        self.assert_never_owned(cand, imported, "改判不得把归属换成异常导入任务")
        self.assert_never_owned(cand, task_b["task_id"], "改判不得把归属换成别的任务")

    # ---------- r12 对照：严格 AND、多解与幂等 ----------

    def test_strict_and_selectors_and_idempotent_replay_are_unchanged(self):
        """_find_hit 选择器仍是严格 AND：落不到同一条命中或多解都原子拒写；幂等重放不变。"""
        cand = self.candidate("TEST r12 N4 严格 AND 与幂等")
        task_a = self.task_with_delivery("r12-n4-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("r12-n4-b", route_id=self.OTHER_ROUTE)
        hit_route = self.register_hit(cand, route_id=self.ROUTE)
        hit_task = self.register_hit(cand, route_id=None, task_id=task_a["task_id"])
        self.assertEqual(hit_route["hit"]["hit_id"], hit_task["hit"]["hit_id"],
                         "两条命中共享同一 hit_id")

        # 路由＋任务落不到同一条命中：原子拒写。
        before = self.snapshot([cand])
        code, payload = self.advise("r12-n4-and.json", self.disposition_for(
            hit_route, cand, judgment="pending", route_id=self.ROUTE,
            task_id=task_a["task_id"], delivery_event_id=task_a["receipt"]["event_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)

        # 不给选择器、同一 hit_id 有两条命中：多解原子拒写。
        before = self.snapshot([cand])
        code, payload = self.advise("r12-n4-ambiguous.json", self.disposition_for(
            hit_route, cand, judgment="pending", delivery_event_id=task_a["receipt"]["event_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)

        # 只传路由：可写、可原样重放、可同任务改判。
        route_value = self.disposition_for(
            hit_route, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"])
        before = self.snapshot([cand])
        code, first = self.advise("r12-n4-route.json", route_value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertEqual(task_a["task_id"], first["task_id"], first)
        self.assert_written(before, after)

        before = self.snapshot([cand])
        code, again = self.advise("r12-n4-route-replay.json", route_value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        # 只传任务：任务型命中独立可写，且不互相改写历史。
        task_value = self.disposition_for(
            hit_task, cand, judgment="pending", task_id=task_a["task_id"],
            delivery_event_id=task_a["receipt"]["event_id"])
        before = self.snapshot([cand])
        code, task_first = self.advise("r12-n4-task.json", task_value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, task_first)
        self.assert_written(before, after)
        self.assertEqual([first["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))
        self.assertEqual([task_first["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=None,
                                                       task_id=task_a["task_id"])))

        before = self.snapshot([cand])
        code, payload = self.advise("r12-n4-cross.json", self.disposition_for(
            hit_route, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_b["receipt"]["event_id"], revises=first["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)

    def test_many_task_route_still_refuses_and_the_task_only_hit_is_idempotent(self):
        """多解路由仍必须显式指认；任务型命中写入后可原样重放，纯路由命中历史不被改写。"""
        cand = self.candidate("TEST r12 N5 多解与任务型入口")
        task_a = self.task_with_delivery("r12-n5-a", route_id=self.ROUTE)
        task_b = self.task_with_delivery("r12-n5-b", route_id=self.ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)
        self.assertEqual((2, 2), self._route_shape(self.ROUTE))

        for label, value in (
                ("route-only", self.disposition_for(
                    hit, cand, judgment="pending", route_id=self.ROUTE,
                    delivery_event_id=task_a["receipt"]["event_id"])),
                ("route-plus-task", self.disposition_for(
                    hit, cand, judgment="pending", route_id=self.ROUTE,
                    task_id=task_a["task_id"], delivery_event_id=task_a["receipt"]["event_id"]))):
            with self.subTest(blocked=label):
                before = self.snapshot([cand])
                code, payload = self.advise("r12-n5-blocked-%s.json" % label, value)
                after = self.snapshot([cand])
                self.assertEqual(1, code, payload)
                self.assertEqual("blocked", payload["status"], payload)
                self.assert_untouched(before, after)
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([], row["history"])
        self.assert_never_owned(cand, task_a["task_id"], "多解拒写不得让任何任务拿到这条命中")
        self.assert_never_owned(cand, task_b["task_id"], "多解拒写不得让任何任务拿到这条命中")

        hit_task = self.register_hit(cand, route_id=None, task_id=task_a["task_id"])
        value = self.disposition_for(
            hit_task, cand, judgment="pending", task_id=task_a["task_id"],
            delivery_event_id=task_a["receipt"]["event_id"])
        before = self.snapshot([cand])
        code, first = self.advise("r12-n5-task.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertEqual(task_a["task_id"], first["task_id"], first)
        self.assert_written(before, after)

        before = self.snapshot([cand])
        code, again = self.advise("r12-n5-task-replay.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        self.assertEqual([], self.hit_row(cand, route_id=self.ROUTE)["history"],
                         "任务型写入不得改写纯路由命中的历史")
        self.assert_never_owned(cand, task_b["task_id"], "任务型写入不得波及同路由的另一个任务")


class R13FormalBlockerAcceptance(Item1Base):
    """r13 独立验收：补录 task.submitted 前后，旧回执都不得恢复归属。

    r12 池 Codex 的阻断：给异常导入行补上 task.submitted 之后，被隔离的跨路由旧回执
    恢复了归属，并且可以凭它改判出带稳定锚点的新结论。本轮验收锁定「补录只改变提交
    序列，不改变先前归属」：
    - A1 跨路由旧回执：补录前后都在诊断中、不挂历史；凭它改判、原样重放、借当前派生
      任务 A 的证据引用它，一律原子拒写；真实事件数、真实链头、按候选／按任务／按路由
      三套视图与诊断全不变。
    - A2 旧回执点名导入行本身：补录后仍不恢复归属；原样重放不得洗成新锚点；另起一份
      新判断才是合法入口，且合法新写、重放、改判照常可用。
    - B  多个后到任务：逐个补录后旧回执始终不恢复归属；多解时写入继续拒写，任务型命中
      是入口，且任务型写入不得改写纯路由命中的历史与归属。
    - C  带直答证据与旧缺证对照：写事务自证的 route_tasks_absent 只证明本事件；同一命中
      上缺证据的旧回执在路由出现任务行后转诊断，带证据的新结论保留；调用方声明该字段
      一律拒收，该字段不进入幂等摘要。

    全部业务写操作走真实 CLI 入口（task-result-register / memory-delivery-record
    --user-decision / memory-advice-record），命中登记走日常链路 record_hits；只有现行
    入口写不出的历史数据形态（旧回执、缺 task.submitted 的异常导入任务行、以及给该行
    补录的 task.submitted）才按旧库原样补进临时事件链，哈希与正式入口同式，链保持可校验。
    """

    ROUTE = "TEST-route-r13"
    OTHER_ROUTE = "TEST-route-r13-2"
    IMPORT_ROUTE = "TEST-route-r13-import"
    DIRECT_ROUTE = "TEST-route-r13-direct"
    LEGACY_BY = "TEST-r13-legacy-executor"
    ROUTES = (ROUTE, OTHER_ROUTE, IMPORT_ROUTE, DIRECT_ROUTE)

    legacy_application = loop.ExperienceLoopTests.legacy_application

    # ---------- 夹具：沿用 r12 同一套临时库与真实 CLI ----------
    candidate = R12FormalBlockerAcceptance.candidate
    cli = R12FormalBlockerAcceptance.cli
    receipt = R12FormalBlockerAcceptance.receipt
    file_in = R12FormalBlockerAcceptance.file_in
    task_with_delivery = R12FormalBlockerAcceptance.task_with_delivery
    advise = R12FormalBlockerAcceptance.advise
    suggestion_entry = R12FormalBlockerAcceptance.suggestion_entry
    register_hit = R12FormalBlockerAcceptance.register_hit
    ledger_rows = R12FormalBlockerAcceptance.ledger_rows
    hit_row = R12FormalBlockerAcceptance.hit_row
    hit_events = R12FormalBlockerAcceptance.hit_events
    disposition_for = R12FormalBlockerAcceptance.disposition_for
    _append_legacy_event = R12FormalBlockerAcceptance._append_legacy_event
    legacy_record = R12FormalBlockerAcceptance.legacy_record
    legacy_hit_record = R12FormalBlockerAcceptance.legacy_hit_record
    import_task_without_submitted = R12FormalBlockerAcceptance.import_task_without_submitted
    injected_events = R12FormalBlockerAcceptance.injected_events
    task_ids = R12FormalBlockerAcceptance.task_ids
    view = R12FormalBlockerAcceptance.view
    problem_ids = R12FormalBlockerAcceptance.problem_ids
    assert_diagnosable = R12FormalBlockerAcceptance.assert_diagnosable
    assert_not_diagnosable = R12FormalBlockerAcceptance.assert_not_diagnosable
    assert_not_attached = R12FormalBlockerAcceptance.assert_not_attached
    assert_never_owned = R12FormalBlockerAcceptance.assert_never_owned
    history_ids = R12FormalBlockerAcceptance.history_ids
    _hit_payload = R12FormalBlockerAcceptance._hit_payload
    _route_shape = R12FormalBlockerAcceptance._route_shape
    snapshot = R12FormalBlockerAcceptance.snapshot
    assert_untouched = R12FormalBlockerAcceptance.assert_untouched
    assert_written = R12FormalBlockerAcceptance.assert_written
    assert_row_never_owned = R12FormalBlockerAcceptance.assert_row_never_owned
    assert_row_not_attached = R12FormalBlockerAcceptance.assert_row_not_attached

    # ---------- r13 扩展 ----------

    def backfill_submitted(self, task_id, route_id):
        """给已有任务行补一条 task.submitted（历史导入修复形态），哈希与正式入口同式。"""
        import time
        import uuid
        event_id = str(uuid.uuid4())
        payload_json = json.dumps({"task_id": task_id, "route_decision_id": route_id},
                                  ensure_ascii=False, sort_keys=True)
        stamp = time.time()
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            last = conn.execute(
                "SELECT event_hash FROM events ORDER BY sequence DESC LIMIT 1").fetchone()
            prev_hash = last[0] if last else "0" * 64
            material = "%s|%s|%s|%s|%s|%.6f" % (prev_hash, event_id, task_id, "task.submitted",
                                                payload_json, stamp)
            conn.execute(
                "INSERT INTO events(event_id,task_id,event_type,payload_json,created_at,"
                "prev_hash,event_hash) VALUES(?,?,?,?,?,?,?)",
                (event_id, task_id, "task.submitted", payload_json, stamp, prev_hash,
                 hashlib.sha256(material.encode("utf-8")).hexdigest()))
        return event_id

    def raw_disposition(self, hit, candidate, **changes):
        """与 disposition_for 同构，但允许覆盖 checked_by／reason 等正文，用于原样重放取证。"""
        value = {"version": 1, "hit_id": hit["hit"]["hit_id"],
                 "candidate_id": candidate["task_id"], "judgment": "pending",
                 "checked_by": "TEST-acceptance-executor",
                 "reason": "TEST 独立验收：执行者核对了本次命中"}
        value.update(changes)
        return value

    def disposition_events(self, candidate):
        with self.store.read_only() as conn:
            return [json.loads(row["payload_json"]) for row in conn.execute(
                "SELECT payload_json FROM events WHERE task_id=? AND event_type=? ORDER BY sequence",
                (candidate["task_id"], "memory.advice_disposition_recorded"))]

    def core_digest(self, payload):
        """按写入端 core 的字段集重算幂等摘要，验证 route_tasks_absent 不进摘要。"""
        keys = ("version", "hit_id", "candidate_id", "candidate_sha256", "hit_event_id",
                "hit_route_id", "hit_task_id", "task_id", "judgment", "checked_by", "reason",
                "missing_conditions", "verification_task_id", "application_id",
                "delivery_event_id")
        return digest({key: payload.get(key) for key in keys})

    def assert_blocked(self, candidate, name, value, before):
        code, payload = self.advise(name, value)
        after = self.snapshot([candidate])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assert_untouched(before, after)
        return payload

    # ---------- A1：跨路由旧回执，补录前后都不得恢复归属 ----------

    def test_backfill_never_restores_a_cross_route_legacy_receipt(self):
        """给异常导入行补 task.submitted 后，跨路由旧回执仍不得恢复归属、不得据此改判。"""
        cand = self.candidate("TEST r13 A1 补录不得恢复跨路由旧回执")
        task_b = self.task_with_delivery("r13-a1-b", route_id=self.OTHER_ROUTE)
        hit = self.register_hit(cand, route_id=self.IMPORT_ROUTE)
        event = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=self.IMPORT_ROUTE, hit_task_id=None, route_id=self.IMPORT_ROUTE,
            task_id=task_b["task_id"], delivery_event_id=task_b["receipt"]["event_id"])
        imported = self.import_task_without_submitted(task_b["task_id"], self.IMPORT_ROUTE)

        # 补录前：只有异常导入行，没有提交事件。
        self.assertEqual((1, 0), self._route_shape(self.IMPORT_ROUTE))
        row = self.hit_row(cand, route_id=self.IMPORT_ROUTE)
        self.assertIsNone(row["task_id"])
        self.assertEqual([], row["history"])
        self.assert_diagnosable(cand, event, "补录前旧回执必须留诊断")
        self.assert_not_attached(cand, event, "补录前旧回执不得挂进命中历史")

        # 补录后：路由形态变成「1 任务行, 1 提交事件」，但旧回执的归属仍然未被证明。
        self.backfill_submitted(imported, self.IMPORT_ROUTE)
        self.assertEqual((1, 1), self._route_shape(self.IMPORT_ROUTE))
        row = self.hit_row(cand, route_id=self.IMPORT_ROUTE)
        self.assertEqual([], row["history"], "补录不得让旧回执恢复归属")
        self.assert_diagnosable(cand, event, "补录后旧回执仍必须留诊断")
        self.assert_not_attached(cand, event, "补录后旧回执仍不得挂进命中历史")
        self.assertEqual(imported, row["task_id"],
                         "当前合法归属按当前派生给出，但那是派生而不是历史")
        self.assert_row_never_owned(cand, route_id=self.IMPORT_ROUTE,
                                    task_id=task_b["task_id"],
                                    message="补录不得把旧回执声明的他路由任务洗成归属")
        self.assert_never_owned(cand, task_b["task_id"], "补录不得让任务 B 取得归属")

        before = self.snapshot([cand])
        for label, value in (
                ("revise-by-legacy-with-b-evidence", self.disposition_for(
                    hit, cand, judgment="not_applicable", route_id=self.IMPORT_ROUTE,
                    delivery_event_id=task_b["receipt"]["event_id"],
                    revises=event["disposition_id"])),
                ("revise-by-legacy-with-current-derivation", self.disposition_for(
                    hit, cand, judgment="not_applicable", route_id=self.IMPORT_ROUTE,
                    revises=event["disposition_id"])),
                ("revise-by-legacy-with-imported-task-selector", self.disposition_for(
                    hit, cand, judgment="not_applicable", route_id=self.IMPORT_ROUTE,
                    task_id=imported, revises=event["disposition_id"])),
                ("fresh-write-with-b-evidence", self.disposition_for(
                    hit, cand, judgment="pending", route_id=self.IMPORT_ROUTE,
                    delivery_event_id=task_b["receipt"]["event_id"])),
                ("explicit-task-b", self.disposition_for(
                    hit, cand, judgment="pending", route_id=self.IMPORT_ROUTE,
                    task_id=task_b["task_id"],
                    delivery_event_id=task_b["receipt"]["event_id"]))):
            with self.subTest(blocked=label):
                self.assert_blocked(cand, "r13-a1-blocked-%s.json" % label, value, before)

        self.assertEqual(1, self.event_count("memory.advice_disposition_recorded"),
                         "拒写不得落下任何新结论事件")
        row = self.hit_row(cand, route_id=self.IMPORT_ROUTE)
        self.assertEqual([], row["history"], "拒写不得洗出带稳定锚点的新结论")
        self.assert_diagnosable(cand, event, "全部拒写后旧回执仍在诊断中")
        self.assert_not_attached(cand, event, "全部拒写后旧回执仍不挂历史")
        self.assert_never_owned(cand, task_b["task_id"], "全部拒写后任务 B 仍无归属")
        self.assertEqual(0, self.count("memory_reuse"), "拒写不得计正式复用")

    # ---------- A2：旧回执点名导入行本身 ----------

    def test_backfill_never_restores_a_legacy_receipt_naming_the_imported_row(self):
        """旧回执点名导入行本身：补录后仍不恢复归属；原样重放被拒；另起新判断才合法。"""
        cand = self.candidate("TEST r13 A2 旧回执点名导入行")
        task_b = self.task_with_delivery("r13-a2-b", route_id=self.OTHER_ROUTE)
        hit = self.register_hit(cand, route_id=self.IMPORT_ROUTE)
        imported = self.import_task_without_submitted(task_b["task_id"], self.IMPORT_ROUTE)
        event = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=self.IMPORT_ROUTE, hit_task_id=None, route_id=self.IMPORT_ROUTE,
            task_id=imported, delivery_event_id=None)

        self.assertEqual((1, 0), self._route_shape(self.IMPORT_ROUTE))
        self.assert_diagnosable(cand, event, "补录前旧回执必须留诊断")
        self.assert_not_attached(cand, event, "补录前旧回执不得挂进命中历史")

        self.backfill_submitted(imported, self.IMPORT_ROUTE)
        self.assertEqual((1, 1), self._route_shape(self.IMPORT_ROUTE))
        row = self.hit_row(cand, route_id=self.IMPORT_ROUTE)
        self.assertEqual([], row["history"], "补录不得让点名导入行的旧回执恢复归属")
        self.assert_diagnosable(cand, event, "补录后旧回执仍必须留诊断")
        self.assert_not_attached(cand, event, "补录后旧回执仍不得挂进命中历史")

        before = self.snapshot([cand])
        legacy_payload = json.loads(event["payload_json"])
        self.assert_blocked(cand, "r13-a2-replay-unproven.json", self.raw_disposition(
            hit, cand, judgment=legacy_payload["judgment"],
            checked_by=legacy_payload["checked_by"], reason=legacy_payload["reason"],
            route_id=self.IMPORT_ROUTE), before)
        self.assert_blocked(cand, "r13-a2-revise-unproven.json", self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.IMPORT_ROUTE,
            revises=event["disposition_id"]), before)

        # 合法入口：另起一份新判断，落在当前合法归属上。
        value = self.raw_disposition(
            hit, cand, judgment="pending", route_id=self.IMPORT_ROUTE,
            reason="TEST 独立验收：r13 另起的新判断")
        before = self.snapshot([cand])
        code, first = self.advise("r13-a2-fresh.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertEqual(imported, first["task_id"], first)
        self.assert_written(before, after)
        row = self.hit_row(cand, route_id=self.IMPORT_ROUTE)
        self.assertEqual([first["disposition_id"]], self.history_ids(row))
        self.assert_diagnosable(cand, event, "新判断不得让旧回执退出诊断")
        self.assert_not_attached(cand, event, "新判断不得让旧回执挂进历史")
        self.assert_never_owned(cand, task_b["task_id"], "新判断不得让任务 B 取得归属")
        events = self.disposition_events(cand)
        self.assertTrue(events[-1].get("hit_event_id"), "新结论必须带命中锚点")
        self.assertTrue(events[-1].get("disposition_id"), "新结论必须带稳定摘要")

        before = self.snapshot([cand])
        code, again = self.advise("r13-a2-fresh-replay.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        before = self.snapshot([cand])
        code, revised = self.advise("r13-a2-fresh-revise.json", self.raw_disposition(
            hit, cand, judgment="not_applicable", route_id=self.IMPORT_ROUTE,
            revises=first["disposition_id"], reason="TEST 独立验收：r13 改判"))
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assert_written(before, after)
        self.assertEqual([first["disposition_id"], revised["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.IMPORT_ROUTE)))
        self.assert_diagnosable(cand, event, "改判后旧回执仍在诊断中")
        self.assert_not_attached(cand, event, "改判后旧回执仍不挂历史")
        self.assert_never_owned(cand, task_b["task_id"], "改判后任务 B 仍无归属")

    # ---------- B：多个后到任务 ----------

    def test_multiple_late_backfills_never_restore_the_legacy_receipt(self):
        """逐个补录多个后到任务：旧回执始终不恢复归属；多解拒写，任务型命中是入口。"""
        cand = self.candidate("TEST r13 B 多个后到任务")
        task_b = self.task_with_delivery("r13-b-b", route_id=self.OTHER_ROUTE)
        hit = self.register_hit(cand, route_id=self.IMPORT_ROUTE)
        event = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=self.IMPORT_ROUTE, hit_task_id=None, route_id=self.IMPORT_ROUTE,
            task_id=task_b["task_id"], delivery_event_id=task_b["receipt"]["event_id"])
        imported_1 = self.import_task_without_submitted(task_b["task_id"], self.IMPORT_ROUTE)
        imported_2 = self.import_task_without_submitted(task_b["task_id"], self.IMPORT_ROUTE)

        self.assertEqual((2, 0), self._route_shape(self.IMPORT_ROUTE))
        self.assert_diagnosable(cand, event, "补录前旧回执必须留诊断")
        self.assert_not_attached(cand, event, "补录前旧回执不得挂进命中历史")

        self.backfill_submitted(imported_1, self.IMPORT_ROUTE)
        self.assertEqual((2, 1), self._route_shape(self.IMPORT_ROUTE))
        row = self.hit_row(cand, route_id=self.IMPORT_ROUTE)
        self.assertEqual([], row["history"], "补录第一条不得让旧回执恢复归属")
        self.assert_diagnosable(cand, event, "补录第一条后旧回执仍在诊断中")
        self.assert_not_attached(cand, event, "补录第一条后旧回执仍不挂历史")
        self.assert_never_owned(cand, task_b["task_id"], "补录第一条后任务 B 无归属")

        self.backfill_submitted(imported_2, self.IMPORT_ROUTE)
        self.assertEqual((2, 2), self._route_shape(self.IMPORT_ROUTE))
        row = self.hit_row(cand, route_id=self.IMPORT_ROUTE)
        self.assertEqual([], row["history"], "多解后旧回执仍不得恢复归属")
        self.assertIsNone(row["task_id"], "多解路由上的命中不得被任何任务取得")
        self.assert_diagnosable(cand, event, "多解后旧回执仍在诊断中")
        self.assert_not_attached(cand, event, "多解后旧回执仍不挂历史")
        self.assert_never_owned(cand, task_b["task_id"], "多解后任务 B 无归属")
        self.assert_never_owned(cand, imported_1, "多解后导入行 1 无归属")
        self.assert_never_owned(cand, imported_2, "多解后导入行 2 无归属")

        before = self.snapshot([cand])
        for label, value in (
                ("revise-by-legacy", self.disposition_for(
                    hit, cand, judgment="not_applicable", route_id=self.IMPORT_ROUTE,
                    delivery_event_id=task_b["receipt"]["event_id"],
                    revises=event["disposition_id"])),
                ("route-only-write", self.disposition_for(
                    hit, cand, judgment="pending", route_id=self.IMPORT_ROUTE,
                    delivery_event_id=task_b["receipt"]["event_id"])),
                ("explicit-imported-1", self.disposition_for(
                    hit, cand, judgment="pending", route_id=self.IMPORT_ROUTE,
                    task_id=imported_1))):
            with self.subTest(blocked=label):
                self.assert_blocked(cand, "r13-b-blocked-%s.json" % label, value, before)

        route_row_before = self.hit_row(cand, route_id=self.IMPORT_ROUTE)
        hit_task = self.register_hit(cand, route_id=None, task_id=imported_1)
        before = self.snapshot([cand])
        code, first = self.advise("r13-b-task-hit.json", self.disposition_for(
            hit_task, cand, judgment="pending", task_id=imported_1))
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertEqual(imported_1, first["task_id"], first)
        self.assert_written(before, after)
        route_row_after = self.hit_row(cand, route_id=self.IMPORT_ROUTE)
        self.assertEqual(route_row_before["history"], route_row_after["history"],
                         "任务型写入不得改写纯路由命中的历史")
        self.assertEqual(route_row_before["task_id"], route_row_after["task_id"],
                         "任务型写入不得改写纯路由命中的归属")
        self.assert_diagnosable(cand, event, "任务型写入后旧回执仍在诊断中")
        self.assert_not_attached(cand, event, "任务型写入后旧回执仍不挂历史")
        self.assert_never_owned(cand, task_b["task_id"], "任务型写入后任务 B 仍无归属")

    # ---------- C：带直答证据与旧缺证对照 ----------

    def test_direct_evidence_keeps_the_new_judgment_while_the_legacy_turns_diagnostic(self):
        """写事务自证的直答证据只证明本事件；缺证据的旧回执在出现任务行后转诊断。"""
        cand = self.candidate("TEST r13 C 直答证据与旧缺证对照")
        task_a = self.task_with_delivery("r13-c-a", route_id=self.OTHER_ROUTE)
        hit = self.register_hit(cand, route_id=self.DIRECT_ROUTE)
        self.assertEqual((0, 0), self._route_shape(self.DIRECT_ROUTE),
                         "直答路由必须没有任何本地任务行")

        # 调用方声明 route_tasks_absent：一律按未知字段拒收。
        forged = self.disposition_for(
            hit, cand, judgment="pending", route_id=self.DIRECT_ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"])
        forged["route_tasks_absent"] = True
        before = self.snapshot([cand])
        code, payload = self.advise("r13-c-forged.json", forged)
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload["status"], payload)
        self.assertIn("route_tasks_absent", str(payload.get("error", "")))
        self.assert_untouched(before, after)

        # 缺证据的旧回执，与带证据的新结论落在同一条命中上。
        event = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=self.DIRECT_ROUTE, hit_task_id=None, route_id=self.DIRECT_ROUTE,
            task_id=task_a["task_id"], delivery_event_id=task_a["receipt"]["event_id"])
        self.assert_not_diagnosable(cand, event,
                                    "路由无任务行时旧直答回执按兼容口径仍可归属")

        value = self.disposition_for(
            hit, cand, judgment="pending", route_id=self.DIRECT_ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"],
            revises=event["disposition_id"])
        before = self.snapshot([cand])
        code, first = self.advise("r13-c-direct.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assert_written(before, after)
        events = self.disposition_events(cand)
        stored = events[-1]
        self.assertIs(True, stored.get("route_tasks_absent"),
                      "写事务必须自己写入直答事实")
        self.assertEqual(stored["disposition_id"], self.core_digest(stored),
                         "该字段不得进入幂等摘要")

        before = self.snapshot([cand])
        code, again = self.advise("r13-c-direct-replay.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        # 异常导入行后到：带证据的新结论保留，缺证据的旧回执转诊断。
        imported = self.import_task_without_submitted(task_a["task_id"], self.DIRECT_ROUTE)
        self.assertEqual((1, 0), self._route_shape(self.DIRECT_ROUTE))
        self.assert_diagnosable(cand, event, "缺证据的旧回执在出现任务行后必须转诊断")
        self.assert_not_attached(cand, event, "缺证据的旧回执不得挂进命中历史")
        row = self.hit_row(cand, route_id=self.DIRECT_ROUTE)
        self.assertIn(first["disposition_id"], self.history_ids(row),
                      "带证据的新结论必须保留在历史中")
        self.assertEqual(task_a["task_id"], row["task_id"])
        self.assert_never_owned(cand, imported, "导入行不得取得归属")

        before = self.snapshot([cand])
        self.assert_blocked(cand, "r13-c-revise-unproven.json", self.disposition_for(
            hit, cand, judgment="not_applicable", route_id=self.DIRECT_ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"],
            revises=event["disposition_id"]), before)


class R14FormalBlockerAcceptance(Item1Base):
    """r14 独立验收：父回执缺证被隔离后，子改判与孙改判的隔离链不得被重放洗白。

    r13 池 Codex 的阻断（r13-C1）：一条既有改判若仅因其父回执缺证被连带隔离，r13 读侧把它
    放进 problems，却没有给它附上写侧用来拦截相同内容的 rejected_hit；补录后已有唯一合法派生
    任务时，可以省略 revises、用原核对内容再次提交，绕过两道闸入链，成为带稳定锚点的现行结论。

    本轮验收锁定「隔离链逐级生效、任何引用写法都不能洗白」：
    - E1 P 被隔离 → 子 R（revises=P）被隔离 → 孙 G（revises=R）被隔离；三级在内部都关联同一
      命中事件，公开 problems 不泄漏该关联；省略 revises、指向自身、指向父级隔离 ID、指向根
      父回执，四种写法一律原子拒写；同内容同 ID 不得再入链；真实事件数、真实链头、三套视图、
      历史与命中原始载荷、正式复用计数全不变。
    - E2 同名异命中不误伤：同一 hit_id 的另一条命中事件，相同核对内容必须照常可写、可幂等
      重放，且不得改动被隔离命中的历史。
    - E3 新合法不同内容写入与幂等：被隔离的命中上仍可另起新判断，可重放、可改判；有了现行
      结论之后隔离链仍不得借它生效。
    - E4 旧入口已写进链的同摘要副本（revises=None）仍须留诊断、不得挂进命中历史。

    全部业务写操作走真实 CLI 入口（task-result-register / memory-delivery-record
    --user-decision / memory-advice-record），命中登记走日常链路 record_hits；只有现行入口
    写不出的历史数据形态（旧回执、缺 task.submitted 的异常导入任务行、给该行补录的
    task.submitted、带命中锚点与 revises 的历史改判、以及旧入口可能已写入的同摘要副本）才按
    旧库原样补进临时事件链，哈希与正式入口同式，链保持可校验。
    """

    ROUTE = "TEST-route-r14"
    OTHER_ROUTE = "TEST-route-r14-2"
    IMPORT_ROUTE = "TEST-route-r14-import"
    DIRECT_ROUTE = "TEST-route-r14-direct"
    LEGACY_BY = "TEST-r14-legacy-executor"
    REVISION_BY = "TEST-r14-legacy-reviser"
    ROUTES = (ROUTE, OTHER_ROUTE, IMPORT_ROUTE, DIRECT_ROUTE)

    legacy_application = loop.ExperienceLoopTests.legacy_application

    # ---------- 夹具：沿用 r12 / r13 同一套临时库与真实 CLI ----------
    candidate = R13FormalBlockerAcceptance.candidate
    cli = R13FormalBlockerAcceptance.cli
    receipt = R13FormalBlockerAcceptance.receipt
    file_in = R13FormalBlockerAcceptance.file_in
    task_with_delivery = R13FormalBlockerAcceptance.task_with_delivery
    advise = R13FormalBlockerAcceptance.advise
    suggestion_entry = R13FormalBlockerAcceptance.suggestion_entry
    register_hit = R13FormalBlockerAcceptance.register_hit
    ledger_rows = R13FormalBlockerAcceptance.ledger_rows
    hit_row = R13FormalBlockerAcceptance.hit_row
    hit_events = R13FormalBlockerAcceptance.hit_events
    disposition_for = R13FormalBlockerAcceptance.disposition_for
    _append_legacy_event = R13FormalBlockerAcceptance._append_legacy_event
    legacy_record = R13FormalBlockerAcceptance.legacy_record
    legacy_hit_record = R13FormalBlockerAcceptance.legacy_hit_record
    import_task_without_submitted = R13FormalBlockerAcceptance.import_task_without_submitted
    injected_events = R13FormalBlockerAcceptance.injected_events
    task_ids = R13FormalBlockerAcceptance.task_ids
    view = R13FormalBlockerAcceptance.view
    problem_ids = R13FormalBlockerAcceptance.problem_ids
    assert_diagnosable = R13FormalBlockerAcceptance.assert_diagnosable
    assert_not_diagnosable = R13FormalBlockerAcceptance.assert_not_diagnosable
    assert_not_attached = R13FormalBlockerAcceptance.assert_not_attached
    assert_never_owned = R13FormalBlockerAcceptance.assert_never_owned
    history_ids = R13FormalBlockerAcceptance.history_ids
    _hit_payload = R13FormalBlockerAcceptance._hit_payload
    _route_shape = R13FormalBlockerAcceptance._route_shape
    snapshot = R13FormalBlockerAcceptance.snapshot
    assert_untouched = R13FormalBlockerAcceptance.assert_untouched
    assert_written = R13FormalBlockerAcceptance.assert_written
    assert_row_never_owned = R13FormalBlockerAcceptance.assert_row_never_owned
    assert_row_not_attached = R13FormalBlockerAcceptance.assert_row_not_attached
    backfill_submitted = R13FormalBlockerAcceptance.backfill_submitted
    raw_disposition = R13FormalBlockerAcceptance.raw_disposition
    disposition_events = R13FormalBlockerAcceptance.disposition_events
    core_digest = R13FormalBlockerAcceptance.core_digest
    assert_blocked = R13FormalBlockerAcceptance.assert_blocked

    # ---------- r14 扩展 ----------

    def hit_event_id(self, candidate, *, route_id=None, task_id=None):
        """命中事件自己的事件 ID：读侧与写侧的重放检查都按它隔离。"""
        with self.store.read_only() as conn:
            for row in conn.execute(
                    "SELECT event_id, payload_json FROM events WHERE task_id=? AND event_type=? "
                    "ORDER BY sequence",
                    (candidate["task_id"], "memory.advice_hit_recorded")):
                value = json.loads(row["payload_json"])
                if value.get("route_id") == route_id and value.get("task_id") == task_id:
                    return row["event_id"]
        raise AssertionError("命中事件不存在：%r/%r" % (route_id, task_id))

    def legacy_revision(self, candidate, hit, *, hit_event_id, revises, task_id, route_id,
                        judgment, reason, checked_by=None):
        """历史形态的改判：带命中锚点与 revises，core 字段集与现行写入端一致。"""
        core = {"version": 1, "hit_id": hit["hit"]["hit_id"],
                "candidate_id": candidate["task_id"],
                "candidate_sha256": hit.get("candidate_sha256") or candidate["evidence_sha256"],
                "hit_event_id": hit_event_id, "hit_route_id": route_id, "hit_task_id": None,
                "task_id": task_id, "judgment": judgment,
                "checked_by": checked_by or self.REVISION_BY,
                "reason": reason, "missing_conditions": [], "verification_task_id": None,
                "application_id": None, "delivery_event_id": None}
        value = dict(core, disposition_id=digest(core), route_id=route_id, revises=revises,
                     counts_as_formal_reuse=False, normal_retrieval=False)
        return self._append_legacy_event(
            candidate, "memory.advice_disposition_recorded", value)

    def legacy_copy(self, candidate, payload):
        """旧入口可能已经写进链的同摘要副本：revises 置空，其余原样。"""
        return self._append_legacy_event(
            candidate, "memory.advice_disposition_recorded", dict(payload, revises=None))

    def unattributed(self, hit_id, hit_event_id):
        """读侧内部关联：公开 problems 不投影它，验收直接只读调用取。"""
        from xiaoba_agentos.advice_ledger import _hit_history
        with self.store.read_only() as conn:
            _history, items, _weak = _hit_history(conn, hit_id, hit_event_id)
        return {item.get("event_id"): item for item in items}

    def assert_problems_do_not_leak_rejected_hit(self, candidate):
        for item in self.view(candidate)["problems"]:
            self.assertNotIn("rejected_hit", item,
                             "公开 problems 不得投影内部命中关联")

    def build_isolated_chain(self, cand, name):
        """构造 P（缺证父回执）→ R（子改判）→ G（孙改判）三级历史形态。

        返回 (task_b, imported, hit, hit_event_id, parent, revision, grandchild)。
        """
        task_b = self.task_with_delivery(name + "-b", route_id=self.OTHER_ROUTE)
        hit = self.register_hit(cand, route_id=self.IMPORT_ROUTE)
        imported = self.import_task_without_submitted(task_b["task_id"], self.IMPORT_ROUTE)
        hit_event_id = self.hit_event_id(cand, route_id=self.IMPORT_ROUTE)

        import time
        parent = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=self.IMPORT_ROUTE, hit_task_id=None, route_id=self.IMPORT_ROUTE,
            task_id=imported, delivery_event_id=None, created_at=time.time() + 10)
        self.assertEqual((1, 0), self._route_shape(self.IMPORT_ROUTE))
        self.backfill_submitted(imported, self.IMPORT_ROUTE)
        self.assertEqual((1, 1), self._route_shape(self.IMPORT_ROUTE))

        revision = self.legacy_revision(
            cand, hit, hit_event_id=hit_event_id, revises=parent["disposition_id"],
            task_id=imported, route_id=self.IMPORT_ROUTE, judgment="not_applicable",
            reason="TEST 独立验收：r14 子改判（revises 指向缺证父回执）")
        grandchild = self.legacy_revision(
            cand, hit, hit_event_id=hit_event_id, revises=revision["disposition_id"],
            task_id=imported, route_id=self.IMPORT_ROUTE, judgment="not_applicable",
            reason="TEST 独立验收：r14 孙改判（revises 指向被隔离的子改判）")
        return task_b, imported, hit, hit_event_id, parent, revision, grandchild

    # ---------- E1：三级隔离链，四种引用写法一律拒写 ----------

    def test_isolated_revision_chain_never_replays_with_or_without_revises(self):
        """子改判与孙改判逐级隔离；省略、指向自身、指向父级、指向根父回执一律原子拒写。"""
        cand = self.candidate("TEST r14 E1 隔离链不得被重放洗白")
        (task_b, imported, hit, hit_event_id,
         parent, revision, grandchild) = self.build_isolated_chain(cand, "r14-e1")

        for label, event in (("父回执 P", parent), ("子改判 R", revision),
                             ("孙改判 G", grandchild)):
            with self.subTest(level=label):
                self.assert_diagnosable(cand, event, "%s 必须留诊断" % label)
                self.assert_not_attached(cand, event, "%s 不得挂进命中历史" % label)
        row = self.hit_row(cand, route_id=self.IMPORT_ROUTE)
        self.assertEqual([], row["history"], "三级隔离链不得产生命中历史")
        self.assertEqual(imported, row["task_id"],
                         "当前合法归属按当前派生给出，但那是派生而不是历史")
        self.assert_never_owned(cand, task_b["task_id"], "任务 B 不得取得归属")
        self.assert_problems_do_not_leak_rejected_hit(cand)

        un = self.unattributed(hit["hit"]["hit_id"], hit_event_id)
        for label, event in (("父回执 P", parent), ("子改判 R", revision),
                             ("孙改判 G", grandchild)):
            self.assertIn(event["event_id"], un, "%s 必须在内部隔离集合中" % label)
            self.assertEqual(hit_event_id, un[event["event_id"]].get("rejected_hit"),
                             "%s 必须关联本命中事件，否则写侧重放闸失效" % label)
        self.assertEqual("revision refers to an unproven judgment",
                         un[revision["event_id"]].get("diagnostic"))
        self.assertEqual("revision refers to an unproven judgment",
                         un[grandchild["event_id"]].get("diagnostic"))

        ids_before = [item.get("disposition_id") for item in self.disposition_events(cand)]
        self.assertEqual(3, len(ids_before))
        before = self.snapshot([cand])
        for label, reason in (
                ("R", "TEST 独立验收：r14 子改判（revises 指向缺证父回执）"),
                ("G", "TEST 独立验收：r14 孙改判（revises 指向被隔离的子改判）")):
            for ref_label, ref in (
                    ("omitted", None),
                    ("self", revision["disposition_id"] if label == "R"
                     else grandchild["disposition_id"]),
                    ("parent", revision["revises"] if label == "R"
                     else grandchild["revises"]),
                    ("root", parent["disposition_id"])):
                with self.subTest(level=label, revises=ref_label):
                    value = self.raw_disposition(
                        hit, cand, judgment="not_applicable", checked_by=self.REVISION_BY,
                        reason=reason, route_id=self.IMPORT_ROUTE)
                    if ref:
                        value["revises"] = ref
                    self.assert_blocked(
                        cand, "r14-e1-%s-%s.json" % (label, ref_label), value, before)

        self.assertEqual(3, self.event_count("memory.advice_disposition_recorded"),
                         "拒写不得落下任何新结论事件")
        self.assertEqual(ids_before,
                         [item.get("disposition_id") for item in self.disposition_events(cand)],
                         "同内容同 ID 不得再入链")
        row = self.hit_row(cand, route_id=self.IMPORT_ROUTE)
        self.assertEqual([], row["history"], "拒写不得洗出带稳定锚点的新结论")
        for label, event in (("父回执 P", parent), ("子改判 R", revision),
                             ("孙改判 G", grandchild)):
            self.assert_diagnosable(cand, event, "全部拒写后 %s 仍在诊断中" % label)
            self.assert_not_attached(cand, event, "全部拒写后 %s 仍不挂历史" % label)
        self.assert_never_owned(cand, task_b["task_id"], "全部拒写后任务 B 仍无归属")
        self.assertEqual(0, self.count("memory_reuse"), "拒写不得计正式复用")

    # ---------- E2：同名异命中不误伤 ----------

    def test_same_content_on_another_hit_event_is_not_blocked(self):
        """同一 hit_id 的另一条命中事件上，相同核对内容必须照常可写、可幂等重放。"""
        cand = self.candidate("TEST r14 E2 同名异命中不误伤")
        (task_b, imported, hit, hit_event_id,
         parent, revision, grandchild) = self.build_isolated_chain(cand, "r14-e2")

        other = self.register_hit(cand, task_id=imported)
        other_event_id = self.hit_event_id(cand, route_id=None, task_id=imported)
        self.assertNotEqual(hit_event_id, other_event_id, "两条命中事件必须不同")
        self.assertEqual(hit["hit"]["hit_id"], other["hit"]["hit_id"], "两条命中共享 hit_id")

        value = self.raw_disposition(
            hit, cand, judgment="not_applicable", checked_by=self.REVISION_BY,
            reason="TEST 独立验收：r14 子改判（revises 指向缺证父回执）", task_id=imported)
        before = self.snapshot([cand])
        code, first = self.advise("r14-e2-other-hit.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assert_written(before, after)
        self.assertEqual(other_event_id, first["hit_event_id"], first)
        self.assertTrue(first.get("disposition_id"), first)
        self.assertEqual([first["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=None, task_id=imported)))
        self.assertEqual([], self.hit_row(cand, route_id=self.IMPORT_ROUTE)["history"],
                         "另一条命中的写入不得改动被隔离命中的历史")
        for event in (parent, revision, grandchild):
            self.assert_diagnosable(cand, event, "另一条命中写入后隔离链仍在诊断中")
            self.assert_not_attached(cand, event, "另一条命中写入后隔离链仍不挂历史")

        before = self.snapshot([cand])
        code, again = self.advise("r14-e2-other-hit-replay.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

    # ---------- E3：新合法不同内容写入、重放与改判 ----------

    def test_fresh_judgment_and_revision_still_work_on_the_isolated_hit(self):
        """被隔离的命中上仍可另起新判断，可重放、可改判；隔离链不得借现行结论生效。"""
        cand = self.candidate("TEST r14 E3 隔离命中上的合法新写")
        (task_b, imported, hit, hit_event_id,
         parent, revision, grandchild) = self.build_isolated_chain(cand, "r14-e3")

        value = self.raw_disposition(
            hit, cand, judgment="pending", route_id=self.IMPORT_ROUTE,
            reason="TEST 独立验收：r14 另起的新判断")
        before = self.snapshot([cand])
        code, first = self.advise("r14-e3-fresh.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertEqual(imported, first["task_id"], first)
        self.assert_written(before, after)
        self.assertEqual([first["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.IMPORT_ROUTE)))
        for event in (parent, revision, grandchild):
            self.assert_diagnosable(cand, event, "新判断不得让隔离链退出诊断")
            self.assert_not_attached(cand, event, "新判断不得让隔离链挂进历史")

        before = self.snapshot([cand])
        code, again = self.advise("r14-e3-fresh-replay.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        # 有了现行结论之后，隔离链仍不得借它生效。
        before = self.snapshot([cand])
        for label, reason in (
                ("R", "TEST 独立验收：r14 子改判（revises 指向缺证父回执）"),
                ("G", "TEST 独立验收：r14 孙改判（revises 指向被隔离的子改判）")):
            for ref_label, ref in (("omitted", None),
                                   ("current", first["disposition_id"])):
                with self.subTest(level=label, revises=ref_label):
                    blocked = self.raw_disposition(
                        hit, cand, judgment="not_applicable", checked_by=self.REVISION_BY,
                        reason=reason, route_id=self.IMPORT_ROUTE)
                    if ref:
                        blocked["revises"] = ref
                    self.assert_blocked(
                        cand, "r14-e3-%s-%s.json" % (label, ref_label), blocked, before)

        update = self.raw_disposition(
            hit, cand, judgment="not_applicable", route_id=self.IMPORT_ROUTE,
            revises=first["disposition_id"], reason="TEST 独立验收：r14 改判现行结论")
        before = self.snapshot([cand])
        code, revised = self.advise("r14-e3-revise-current.json", update)
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assert_written(before, after)
        self.assertEqual([first["disposition_id"], revised["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.IMPORT_ROUTE)))
        for event in (parent, revision, grandchild):
            self.assert_diagnosable(cand, event, "改判后隔离链仍在诊断中")
            self.assert_not_attached(cand, event, "改判后隔离链仍不挂历史")
        self.assert_never_owned(cand, task_b["task_id"], "改判后任务 B 仍无归属")

        before = self.snapshot([cand])
        code, replayed = self.advise("r14-e3-revise-current-replay.json", update)
        self.assertEqual(0, code, replayed)
        self.assertTrue(replayed.get("idempotent"), replayed)
        self.assert_untouched(before, self.snapshot([cand]))

    # ---------- E4：旧入口已写入的同摘要副本仍须留诊断 ----------

    def test_already_written_copies_stay_diagnostic(self):
        """旧入口若已把 revises=None 的同摘要副本写进链，读侧仍须留诊断、不得挂历史。"""
        cand = self.candidate("TEST r14 E4 已入链副本仍留诊断")
        (task_b, imported, hit, hit_event_id,
         parent, revision, grandchild) = self.build_isolated_chain(cand, "r14-e4")

        copy_r = self.legacy_copy(cand, json.loads(revision["payload_json"]))
        copy_g = self.legacy_copy(cand, json.loads(grandchild["payload_json"]))

        for label, event in (("父回执 P", parent), ("子改判 R", revision),
                             ("孙改判 G", grandchild), ("R 的副本", copy_r),
                             ("G 的副本", copy_g)):
            with self.subTest(level=label):
                self.assert_diagnosable(cand, event, "%s 必须留诊断" % label)
                self.assert_not_attached(cand, event, "%s 不得挂进命中历史" % label)
        row = self.hit_row(cand, route_id=self.IMPORT_ROUTE)
        self.assertEqual([], row["history"], "已入链的同摘要副本不得产生命中历史")
        self.assertEqual(imported, row["task_id"])
        self.assert_problems_do_not_leak_rejected_hit(cand)

        un = self.unattributed(hit["hit"]["hit_id"], hit_event_id)
        for label, event in (("R 的副本", copy_r), ("G 的副本", copy_g)):
            self.assertIn(event["event_id"], un, "%s 必须在内部隔离集合中" % label)
            self.assertEqual(hit_event_id, un[event["event_id"]].get("rejected_hit"),
                             "%s 必须关联本命中事件" % label)
            self.assertEqual("replay of an unproven judgment",
                             un[event["event_id"]].get("diagnostic"),
                             "%s 的诊断必须指出这是对未证实结论的重放" % label)

        ids_before = [item.get("disposition_id") for item in self.disposition_events(cand)]
        self.assertEqual(5, len(ids_before))
        before = self.snapshot([cand])
        for label, reason in (
                ("R", "TEST 独立验收：r14 子改判（revises 指向缺证父回执）"),
                ("G", "TEST 独立验收：r14 孙改判（revises 指向被隔离的子改判）")):
            with self.subTest(level=label):
                self.assert_blocked(cand, "r14-e4-%s-omitted.json" % label, self.raw_disposition(
                    hit, cand, judgment="not_applicable", checked_by=self.REVISION_BY,
                    reason=reason, route_id=self.IMPORT_ROUTE), before)
        self.assertEqual(ids_before,
                         [item.get("disposition_id") for item in self.disposition_events(cand)],
                         "同内容同 ID 不得再入链")
        self.assertEqual([], self.hit_row(cand, route_id=self.IMPORT_ROUTE)["history"])
        self.assert_never_owned(cand, task_b["task_id"], "任务 B 不得取得归属")


class R15FormalBlockerAcceptance(Item1Base):
    """r15 独立验收：独立直答命中的首次核对不得被其他命中事件的隔离记录误挡。

    r14-C1（主控已独立复现）：`_hit_history()` 把同一 hit_id 的**全部**归不了属条目交给
    写侧，写侧空归属重绑闸以「整个 hit_id 的 unattributed 非空」为由拒写，而重放闸才按
    命中事件（`rejected_hit == hit.event_id`）缩小范围。两条口径不一致：一条从未产生任务
    行的独立直答路由登记了同一 hit_id、event_id 不同的命中时，只用该 route_id 定位的首次
    合法核对被 `legacy judgment history cannot be attributed to this hit; refusing to rebind
    from an empty attribution` 误挡，且原样重试也无法幂等。

    本轮验收按契约（docs/EXPERIENCE_LOOP.md「独立直答的首次核对」「多级改判与重放」）锁定
    「该放行的放行、该守住的守住」：
    - G1 独立纯路由首次核对（无任务、无证据）必须可写、原样重试幂等；事件与链头前进、
      被隔离命中历史不变、三套视图与原始载荷核验。
    - G2 有证据两种写入：首次带合法交付证据可写且幂等；已有结论后改判带交付证据可写且幂等。
    - G3 合法改判：省略 revises 拒写、陈旧 revises 拒写、合法改判可写且幂等；隔离链不得借
      独立命中的现行结论生效。
    - G4 同名异命中相同内容不误伤：与被隔离子改判完全相同的核对内容落在另一条命中事件上
      必须可写。
    - G5 本命中的隔离记录仍防盲绑：无法唯一定位的旧记录关联本命中事件时，空归属核对仍须
      原子拒写，提交交付证据也不得绕过；只有异常导入行的路由同样拒写。
    - G6 不能唯一定位的旧记录仍防盲绑：`rejected_hit` 为 None 时空归属核对须拒写。
    - G7 弱归属仍防盲绑：其他命中仅靠弱证据推断的归属存在时空归属核对须拒写。
    - G8 混合多条诊断：隔离 + 无法定位 + 弱归属并存，全部诊断保留、不泄漏内部关联、拒写原子。
    - G9 跨命中引用隔离 ID 一律拒写：无论本命中有无现行结论。

    全部业务写操作走真实 CLI 入口（task-result-register / memory-delivery-record
    --user-decision / memory-advice-record），命中登记走日常链路 record_hits；只有现行入口
    写不出的历史数据形态（旧回执、旧改判、缺 task.submitted 的异常导入任务行、给该行补录的
    task.submitted）才按旧库原样补进临时事件链，哈希与正式入口同式，链保持可校验。
    """

    ROUTE = "TEST-route-r15"
    OTHER_ROUTE = "TEST-route-r15-2"
    IMPORT_ROUTE = "TEST-route-r15-import"
    DIRECT_ROUTE = "TEST-route-r15-direct"
    OWN_DIRECT_ROUTE = "TEST-route-r15-own-direct"
    LEGACY_BY = "TEST-r15-legacy-executor"
    REVISION_BY = "TEST-r15-legacy-reviser"
    ROUTES = (ROUTE, OTHER_ROUTE, IMPORT_ROUTE, DIRECT_ROUTE, OWN_DIRECT_ROUTE)

    legacy_application = loop.ExperienceLoopTests.legacy_application

    # ---------- 夹具：沿用 r11–r14 同一套临时库与真实 CLI ----------
    candidate = R13FormalBlockerAcceptance.candidate
    cli = R13FormalBlockerAcceptance.cli
    receipt = R13FormalBlockerAcceptance.receipt
    file_in = R13FormalBlockerAcceptance.file_in
    task_with_delivery = R13FormalBlockerAcceptance.task_with_delivery
    advise = R13FormalBlockerAcceptance.advise
    suggestion_entry = R13FormalBlockerAcceptance.suggestion_entry
    register_hit = R13FormalBlockerAcceptance.register_hit
    ledger_rows = R13FormalBlockerAcceptance.ledger_rows
    hit_row = R13FormalBlockerAcceptance.hit_row
    hit_events = R13FormalBlockerAcceptance.hit_events
    disposition_for = R13FormalBlockerAcceptance.disposition_for
    _append_legacy_event = R13FormalBlockerAcceptance._append_legacy_event
    legacy_record = R13FormalBlockerAcceptance.legacy_record
    legacy_hit_record = R13FormalBlockerAcceptance.legacy_hit_record
    import_task_without_submitted = R13FormalBlockerAcceptance.import_task_without_submitted
    injected_events = R13FormalBlockerAcceptance.injected_events
    task_ids = R13FormalBlockerAcceptance.task_ids
    view = R13FormalBlockerAcceptance.view
    problem_ids = R13FormalBlockerAcceptance.problem_ids
    assert_diagnosable = R13FormalBlockerAcceptance.assert_diagnosable
    assert_not_diagnosable = R13FormalBlockerAcceptance.assert_not_diagnosable
    assert_not_attached = R13FormalBlockerAcceptance.assert_not_attached
    assert_never_owned = R13FormalBlockerAcceptance.assert_never_owned
    history_ids = R13FormalBlockerAcceptance.history_ids
    _hit_payload = R13FormalBlockerAcceptance._hit_payload
    _route_shape = R13FormalBlockerAcceptance._route_shape
    snapshot = R13FormalBlockerAcceptance.snapshot
    assert_untouched = R13FormalBlockerAcceptance.assert_untouched
    assert_written = R13FormalBlockerAcceptance.assert_written
    assert_row_never_owned = R13FormalBlockerAcceptance.assert_row_never_owned
    assert_row_not_attached = R13FormalBlockerAcceptance.assert_row_not_attached
    backfill_submitted = R13FormalBlockerAcceptance.backfill_submitted
    raw_disposition = R13FormalBlockerAcceptance.raw_disposition
    disposition_events = R13FormalBlockerAcceptance.disposition_events
    core_digest = R13FormalBlockerAcceptance.core_digest
    assert_blocked = R13FormalBlockerAcceptance.assert_blocked
    hit_event_id = R14FormalBlockerAcceptance.hit_event_id
    legacy_revision = R14FormalBlockerAcceptance.legacy_revision
    assert_problems_do_not_leak_rejected_hit = (
        R14FormalBlockerAcceptance.assert_problems_do_not_leak_rejected_hit)
    _hit_created_at = R12FormalBlockerAcceptance._hit_created_at

    # ---------- r15 扩展 ----------

    def hit_history_parts(self, hit_id, hit_event_id):
        """只读取写侧同一入口的三元组：本命中历史、全组诊断、其他命中的弱归属记录。"""
        from xiaoba_agentos.advice_ledger import _hit_history
        with self.store.read_only() as conn:
            own, unattributed, weak = _hit_history(conn, hit_id, hit_event_id)
        return (own, {item.get("event_id"): item for item in unattributed}, weak)

    def semantic(self, views):
        """按任务视图只取语义内容：链头与账本摘要随合法写入前进，不属语义变化。"""
        return {key: {"items": value["items"], "problems": value["problems"]}
                for key, value in views.items()}

    def build_isolated_chain(self, cand, name, *, before=None):
        """构造 P（缺证父回执）→ R（子改判）→ G（孙改判）三级历史形态。

        `before(task_b)` 在补链之前执行，用于先布置弱归属等更早的历史形态。
        返回 (task_b, imported, hit, hit_event_id, parent, revision, grandchild)。
        """
        import time
        task_b = self.task_with_delivery(name + "-b", route_id=self.OTHER_ROUTE)
        if before is not None:
            before(task_b)
        hit = self.register_hit(cand, route_id=self.IMPORT_ROUTE)
        imported = self.import_task_without_submitted(task_b["task_id"], self.IMPORT_ROUTE)
        hit_event_id = self.hit_event_id(cand, route_id=self.IMPORT_ROUTE)

        parent = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=self.IMPORT_ROUTE, hit_task_id=None, route_id=self.IMPORT_ROUTE,
            task_id=imported, delivery_event_id=None, created_at=time.time() + 10)
        self.assertEqual((1, 0), self._route_shape(self.IMPORT_ROUTE))
        self.backfill_submitted(imported, self.IMPORT_ROUTE)
        self.assertEqual((1, 1), self._route_shape(self.IMPORT_ROUTE))

        revision = self.legacy_revision(
            cand, hit, hit_event_id=hit_event_id, revises=parent["disposition_id"],
            task_id=imported, route_id=self.IMPORT_ROUTE, judgment="not_applicable",
            reason="TEST 独立验收：r15 子改判（revises 指向缺证父回执）")
        grandchild = self.legacy_revision(
            cand, hit, hit_event_id=hit_event_id, revises=revision["disposition_id"],
            task_id=imported, route_id=self.IMPORT_ROUTE, judgment="not_applicable",
            reason="TEST 独立验收：r15 孙改判（revises 指向被隔离的子改判）")
        return task_b, imported, hit, hit_event_id, parent, revision, grandchild

    def register_direct_hit(self, cand, hit):
        """在从未产生任务行的独立直答路由上登记同一 hit_id 的另一条命中事件。"""
        self.assertEqual((0, 0), self._route_shape(self.DIRECT_ROUTE),
                         "独立直答路由必须没有任何本地任务行")
        other = self.register_hit(cand, route_id=self.DIRECT_ROUTE)
        other_event_id = self.hit_event_id(cand, route_id=self.DIRECT_ROUTE)
        self.assertEqual(hit["hit"]["hit_id"], other["hit"]["hit_id"], "两条命中共享 hit_id")
        self.assertNotEqual(self.hit_event_id(cand, route_id=self.IMPORT_ROUTE), other_event_id,
                            "两条命中事件必须不同")
        return other, other_event_id

    def assert_isolated_chain_intact(self, cand, chain, message):
        """被隔离命中的历史必须始终为空，三级隔离链必须始终留在诊断中。

        任务 B 的检查按行进行：独立命中带交付证据写入时本身可以合法归属到 B，
        被隔离的那一行不得取得该归属。
        """
        task_b, _imported, _hit, _hit_event_id, parent, revision, grandchild = chain
        self.assertEqual([], self.hit_row(cand, route_id=self.IMPORT_ROUTE)["history"], message)
        for label, event in (("父回执 P", parent), ("子改判 R", revision),
                             ("孙改判 G", grandchild)):
            self.assert_diagnosable(cand, event, "%s：%s 必须留在诊断中" % (message, label))
            self.assert_not_attached(cand, event, "%s：%s 不得挂进命中历史" % (message, label))
        self.assert_row_never_owned(cand, route_id=self.IMPORT_ROUTE,
                                    task_id=task_b["task_id"],
                                    message="%s：被隔离命中不得取得任务 B 的归属" % message)

    # ---------- G1：独立纯路由首次核对（无任务、无证据） ----------

    def test_independent_direct_first_judgment_without_task_or_evidence(self):
        """独立纯路由命中的首次核对必须可写、原样重试幂等；被隔离命中历史不变。"""
        cand = self.candidate("TEST r15 G1 独立直答首次核对")
        chain = self.build_isolated_chain(cand, "r15-g1")
        task_b, _imported, hit, hit_event_id = chain[0], chain[1], chain[2], chain[3]
        _other, other_event_id = self.register_direct_hit(cand, hit)

        before = self.snapshot([cand])
        _own, unattributed, weak = self.hit_history_parts(hit["hit"]["hit_id"], other_event_id)
        self.assertEqual(3, len(unattributed), "三级隔离链必须都在诊断集合中")
        self.assertEqual({hit_event_id},
                         {item.get("rejected_hit") for item in unattributed.values()},
                         "隔离条目内部关联的必须是被隔离命中事件")
        self.assertEqual([], weak, "本场景不得出现其他命中的弱归属记录")
        self.assert_problems_do_not_leak_rejected_hit(cand)

        value = self.raw_disposition(
            hit, cand, judgment="pending", route_id=self.DIRECT_ROUTE,
            reason="TEST 独立验收：r15 独立纯路由命中首次核对（无任务、无证据）")
        code, first = self.advise("r15-g1-first.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertNotIn("refusing to rebind", str(first.get("error", "")),
                         "其他命中事件的隔离记录不得误挡本次核对")
        self.assert_written(before, after)
        self.assertTrue(first.get("disposition_id"), first)
        self.assertEqual(other_event_id, first.get("hit_event_id"), first)
        self.assertEqual([first["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.DIRECT_ROUTE)),
                         "结论必须挂进独立直答命中的历史")
        self.assert_isolated_chain_intact(cand, chain, "独立命中写入后")
        self.assertEqual(self.semantic(before["by_task"][cand["task_id"]]),
                         self.semantic(after["by_task"][cand["task_id"]]),
                         "本次写入不涉及任何任务，按任务视图的语义不得变化")

        before = self.snapshot([cand])
        code, again = self.advise("r15-g1-first-replay.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))
        self.assert_isolated_chain_intact(cand, chain, "原样重试后")

    # ---------- G2：有证据两种写入 ----------

    def test_evidence_first_write_and_evidence_revision_on_independent_direct_hit(self):
        """首次带合法交付证据可写且幂等；已有结论后改判带交付证据同样可写且幂等。"""
        cand = self.candidate("TEST r15 G2 有证据两种写入")
        chain = self.build_isolated_chain(cand, "r15-g2")
        task_b, _imported, hit = chain[0], chain[1], chain[2]
        _other, other_event_id = self.register_direct_hit(cand, hit)
        delivery = task_b["receipt"]["event_id"]

        first_value = self.raw_disposition(
            hit, cand, judgment="pending", route_id=self.DIRECT_ROUTE,
            delivery_event_id=delivery,
            reason="TEST 独立验收：r15 首次核对并提交合法交付证据")
        before = self.snapshot([cand])
        code, first = self.advise("r15-g2-first-with-delivery.json", first_value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertNotIn("refusing to rebind", str(first.get("error", "")),
                         "带交付证据的首次核对不得被空归属重绑闸误挡")
        self.assert_written(before, after)
        self.assertEqual(task_b["task_id"], first["task_id"], first)
        self.assertEqual(other_event_id, first.get("hit_event_id"), first)
        stored = self.disposition_events(cand)[-1]
        self.assertIs(True, stored.get("route_tasks_absent"),
                      "写事务必须自己写入直答事实")
        self.assertEqual(stored["disposition_id"], self.core_digest(stored),
                         "该字段不得进入幂等摘要")
        self.assertEqual([first["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.DIRECT_ROUTE)))
        self.assert_isolated_chain_intact(cand, chain, "带证据首次写入后")

        before = self.snapshot([cand])
        code, again = self.advise("r15-g2-first-with-delivery-replay.json", first_value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

        revise_value = self.raw_disposition(
            hit, cand, judgment="not_applicable", route_id=self.DIRECT_ROUTE,
            delivery_event_id=delivery, revises=first["disposition_id"],
            reason="TEST 独立验收：r15 改判并提交合法交付证据")
        before = self.snapshot([cand])
        code, revised = self.advise("r15-g2-revision-with-delivery.json", revise_value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, revised)
        self.assertNotIn("refusing to rebind", str(revised.get("error", "")),
                         "带交付证据的改判不得被空归属重绑闸误挡")
        self.assert_written(before, after)
        self.assertEqual(task_b["task_id"], revised["task_id"], revised)
        self.assertEqual([first["disposition_id"], revised["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.DIRECT_ROUTE)))
        self.assert_isolated_chain_intact(cand, chain, "带证据改判后")

        before = self.snapshot([cand])
        code, replayed = self.advise("r15-g2-revision-with-delivery-replay.json", revise_value)
        self.assertEqual(0, code, replayed)
        self.assertTrue(replayed.get("idempotent"), replayed)
        self.assert_untouched(before, self.snapshot([cand]))

    # ---------- G3：合法改判 ----------

    def test_legal_revision_on_independent_direct_hit(self):
        """省略 revises 拒写、陈旧 revises 拒写、合法改判可写且幂等；隔离链不得借它生效。"""
        cand = self.candidate("TEST r15 G3 独立命中上的合法改判")
        chain = self.build_isolated_chain(cand, "r15-g3")
        hit = chain[2]
        self.register_direct_hit(cand, hit)

        first_value = self.raw_disposition(
            hit, cand, judgment="pending", route_id=self.DIRECT_ROUTE,
            reason="TEST 独立验收：r15 独立命中首次核对")
        before = self.snapshot([cand])
        code, first = self.advise("r15-g3-first.json", first_value)
        self.assertEqual(0, code, first)
        self.assert_written(before, self.snapshot([cand]))

        before = self.snapshot([cand])
        self.assert_blocked(cand, "r15-g3-without-revises.json", self.raw_disposition(
            hit, cand, judgment="not_applicable", route_id=self.DIRECT_ROUTE,
            reason="TEST 独立验收：r15 省略 revises 的新判断"), before)

        revise_value = self.raw_disposition(
            hit, cand, judgment="not_applicable", route_id=self.DIRECT_ROUTE,
            revises=first["disposition_id"],
            reason="TEST 独立验收：r15 改判现行结论")
        before = self.snapshot([cand])
        code, revised = self.advise("r15-g3-revise-current.json", revise_value)
        self.assertEqual(0, code, revised)
        self.assert_written(before, self.snapshot([cand]))
        self.assertEqual([first["disposition_id"], revised["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.DIRECT_ROUTE)))
        self.assert_isolated_chain_intact(cand, chain, "合法改判后")

        before = self.snapshot([cand])
        code, replayed = self.advise("r15-g3-revise-current-replay.json", revise_value)
        self.assertEqual(0, code, replayed)
        self.assertTrue(replayed.get("idempotent"), replayed)
        self.assert_untouched(before, self.snapshot([cand]))

        before = self.snapshot([cand])
        self.assert_blocked(cand, "r15-g3-stale-revises.json", self.raw_disposition(
            hit, cand, judgment="applicable", route_id=self.DIRECT_ROUTE,
            revises=first["disposition_id"],
            delivery_event_id=chain[0]["receipt"]["event_id"],
            reason="TEST 独立验收：r15 凭陈旧 revises 再改判"), before)

        # 隔离链不得借独立命中的现行结论生效。
        before = self.snapshot([cand])
        for label, event in (("R", chain[5]), ("G", chain[6])):
            for ref_label, ref in (("omitted", None), ("first", first["disposition_id"])):
                with self.subTest(level=label, revises=ref_label):
                    payload = json.loads(event["payload_json"])
                    blocked = self.raw_disposition(
                        hit, cand, judgment=payload["judgment"],
                        checked_by=payload["checked_by"], reason=payload["reason"],
                        route_id=self.DIRECT_ROUTE)
                    if ref:
                        blocked["revises"] = ref
                    self.assert_blocked(
                        cand, "r15-g3-isolated-%s-%s.json" % (label, ref_label),
                        blocked, before)
        self.assertEqual([first["disposition_id"], revised["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.DIRECT_ROUTE)))
        self.assert_isolated_chain_intact(cand, chain, "全部拒写后")

    # ---------- G4：同名异命中相同内容不误伤 ----------

    def test_same_content_as_isolated_revision_on_another_hit_event_is_writable(self):
        """与被隔离子改判完全相同的核对内容落在另一条命中事件上必须可写。"""
        cand = self.candidate("TEST r15 G4 同名异命中相同内容不误伤")
        chain = self.build_isolated_chain(cand, "r15-g4")
        hit = chain[2]
        _other, other_event_id = self.register_direct_hit(cand, hit)
        payload = json.loads(chain[5]["payload_json"])

        value = self.raw_disposition(
            hit, cand, judgment=payload["judgment"], checked_by=payload["checked_by"],
            reason=payload["reason"], route_id=self.DIRECT_ROUTE)
        before = self.snapshot([cand])
        code, first = self.advise("r15-g4-same-content.json", value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, first)
        self.assertNotIn("refusing to rebind", str(first.get("error", "")),
                         "相同内容落在另一条命中事件上不得被误挡")
        self.assert_written(before, after)
        self.assertEqual(other_event_id, first.get("hit_event_id"), first)
        self.assertEqual([first["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.DIRECT_ROUTE)))
        self.assert_isolated_chain_intact(cand, chain, "相同内容写入后")

        before = self.snapshot([cand])
        code, again = self.advise("r15-g4-same-content-replay.json", value)
        self.assertEqual(0, code, again)
        self.assertTrue(again.get("idempotent"), again)
        self.assert_untouched(before, self.snapshot([cand]))

    # ---------- G5：本命中的隔离记录仍防盲绑 ----------

    def test_own_hit_isolated_record_still_blocks_empty_binding(self):
        """关联本命中事件的隔离记录存在时，空归属核对仍须原子拒写，交付证据不得绕过。"""
        cand = self.candidate("TEST r15 G5 本命中隔离记录仍防盲绑")
        task_b = self.task_with_delivery("r15-g5-b", route_id=self.OTHER_ROUTE)
        hit = self.register_hit(cand, route_id=self.OWN_DIRECT_ROUTE)
        hit_event_id = self.hit_event_id(cand, route_id=self.OWN_DIRECT_ROUTE)
        self.assertEqual((0, 0), self._route_shape(self.OWN_DIRECT_ROUTE),
                         "本场景的路由必须没有任何本地任务行")

        stamp = self._hit_created_at(cand, route_id=self.OWN_DIRECT_ROUTE)
        isolated = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=self.OWN_DIRECT_ROUTE, hit_task_id=None,
            route_id=self.OWN_DIRECT_ROUTE, task_id=None, delivery_event_id=None,
            created_at=stamp - 100.0)
        self.assert_diagnosable(cand, isolated, "时序不明的旧记录必须留诊断")
        self.assert_not_attached(cand, isolated, "时序不明的旧记录不得挂进命中历史")
        _own, unattributed, _weak = self.hit_history_parts(hit["hit"]["hit_id"], hit_event_id)
        self.assertEqual(hit_event_id, unattributed[isolated["event_id"]].get("rejected_hit"),
                         "该隔离记录必须关联本命中事件")
        self.assert_problems_do_not_leak_rejected_hit(cand)

        before = self.snapshot([cand])
        for label, extra in (("empty", {}),
                             ("with-delivery",
                              {"delivery_event_id": task_b["receipt"]["event_id"]})):
            with self.subTest(evidence=label):
                self.assert_blocked(cand, "r15-g5-%s.json" % label, self.raw_disposition(
                    hit, cand, judgment="pending", route_id=self.OWN_DIRECT_ROUTE,
                    reason="TEST 独立验收：r15 本命中已有隔离记录时的空归属核对", **extra), before)
        self.assertEqual([], self.hit_row(cand, route_id=self.OWN_DIRECT_ROUTE)["history"])

        # 对照：只有异常导入行、没有任何 task.submitted 的路由同样不得写入。
        self.import_task_without_submitted(task_b["task_id"], self.OWN_DIRECT_ROUTE)
        self.assertEqual((1, 0), self._route_shape(self.OWN_DIRECT_ROUTE))
        before = self.snapshot([cand])
        self.assert_blocked(cand, "r15-g5-unsubmitted-only.json", self.raw_disposition(
            hit, cand, judgment="pending", route_id=self.OWN_DIRECT_ROUTE,
            reason="TEST 独立验收：r15 只有异常导入行时的核对"), before)
        self.assertEqual([], self.hit_row(cand, route_id=self.OWN_DIRECT_ROUTE)["history"])

    # ---------- G6：不能唯一定位的旧记录仍防盲绑 ----------

    def test_unlocatable_legacy_record_still_blocks_empty_binding(self):
        """rejected_hit 为 None 的旧记录存在时，独立直答命中的空归属核对仍须拒写。"""
        cand = self.candidate("TEST r15 G6 无法定位旧记录仍防盲绑")
        chain = self.build_isolated_chain(cand, "r15-g6")
        task_b, _imported, hit = chain[0], chain[1], chain[2]
        _other, other_event_id = self.register_direct_hit(cand, hit)

        unlocatable = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=None, hit_task_id=None, route_id=None, task_id=None,
            delivery_event_id=None)
        self.assert_diagnosable(cand, unlocatable, "无法定位的旧记录必须留诊断")
        self.assert_not_attached(cand, unlocatable, "无法定位的旧记录不得挂进命中历史")
        self.assertEqual("unproven",
                         next(item.get("attribution") for item in self.view(cand)["problems"]
                              if item.get("event_id") == unlocatable["event_id"]))
        _own, unattributed, _weak = self.hit_history_parts(hit["hit"]["hit_id"], other_event_id)
        self.assertIsNone(unattributed[unlocatable["event_id"]].get("rejected_hit"),
                          "无法定位的旧记录不得关联任何命中事件")
        self.assertEqual(4, len(self.view(cand)["problems"]), "全部诊断必须保留")

        before = self.snapshot([cand])
        for label, extra in (("empty", {}),
                             ("with-delivery",
                              {"delivery_event_id": task_b["receipt"]["event_id"]})):
            with self.subTest(evidence=label):
                self.assert_blocked(cand, "r15-g6-%s.json" % label, self.raw_disposition(
                    hit, cand, judgment="pending", route_id=self.DIRECT_ROUTE,
                    reason="TEST 独立验收：r15 存在无法定位旧记录时的首次核对", **extra), before)
        self.assertEqual([], self.hit_row(cand, route_id=self.DIRECT_ROUTE)["history"])
        self.assertEqual(4, len(self.view(cand)["problems"]), "拒写后全部诊断仍在")

    # ---------- G7：弱归属仍防盲绑 ----------

    def test_weak_inferred_attribution_elsewhere_still_blocks_empty_binding(self):
        """其他命中仅靠弱证据推断的归属存在时，独立直答命中的空归属核对仍须拒写。"""
        cand = self.candidate("TEST r15 G7 弱归属仍防盲绑")
        holder = {}

        def before(task_b):
            task_hit = self.register_hit(cand, task_id=task_b["task_id"])
            holder["task_hit"] = task_hit
            holder["weak"] = self.legacy_record(
                cand, hit_id=task_hit["hit"]["hit_id"],
                candidate_sha256=task_hit["candidate_sha256"],
                hit_route_id=None, hit_task_id=None, route_id=None, task_id=None,
                delivery_event_id=None)

        chain = self.build_isolated_chain(cand, "r15-g7", before=before)
        task_b, _imported, hit = chain[0], chain[1], chain[2]
        _other, other_event_id = self.register_direct_hit(cand, hit)

        weak_row = self.hit_row(cand, route_id=None, task_id=task_b["task_id"])
        self.assertEqual([holder["weak"]["disposition_id"]], self.history_ids(weak_row),
                         "弱证据旧记录按当时唯一命中兜底挂进任务型命中历史")
        self.assert_not_diagnosable(cand, holder["weak"], "弱归属记录本身不是诊断项")
        _own, _unattributed, weak = self.hit_history_parts(hit["hit"]["hit_id"], other_event_id)
        self.assertEqual([holder["weak"]["disposition_id"]],
                         [item.get("disposition_id") for item in weak],
                         "独立命中必须看到其他命中的弱归属记录")
        self.assertEqual({"inferred"},
                         {item.get("attribution_quality") for item in weak})
        self.assertEqual([], self.hit_row(cand, route_id=self.DIRECT_ROUTE)["history"])

        before = self.snapshot([cand])
        for label, extra in (("empty", {}),
                             ("with-delivery",
                              {"delivery_event_id": task_b["receipt"]["event_id"]})):
            with self.subTest(evidence=label):
                self.assert_blocked(cand, "r15-g7-%s.json" % label, self.raw_disposition(
                    hit, cand, judgment="pending", route_id=self.DIRECT_ROUTE,
                    reason="TEST 独立验收：r15 存在弱归属记录时的首次核对", **extra), before)
        self.assertEqual([], self.hit_row(cand, route_id=self.DIRECT_ROUTE)["history"])
        self.assertEqual([holder["weak"]["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=None,
                                                       task_id=task_b["task_id"])),
                         "拒写不得改动弱归属记录所在的命中历史")

    # ---------- G8：混合多条诊断 ----------

    def test_mixed_diagnostics_all_retained_and_atomic(self):
        """隔离 + 无法定位 + 弱归属并存：全部诊断保留、不泄漏内部关联、拒写原子。"""
        cand = self.candidate("TEST r15 G8 混合多条诊断")
        holder = {}

        def before(task_b):
            task_hit = self.register_hit(cand, task_id=task_b["task_id"])
            holder["weak"] = self.legacy_record(
                cand, hit_id=task_hit["hit"]["hit_id"],
                candidate_sha256=task_hit["candidate_sha256"],
                hit_route_id=None, hit_task_id=None, route_id=None, task_id=None,
                delivery_event_id=None)

        chain = self.build_isolated_chain(cand, "r15-g8", before=before)
        task_b, _imported, hit, hit_event_id = chain[0], chain[1], chain[2], chain[3]
        _other, other_event_id = self.register_direct_hit(cand, hit)
        unlocatable = self.legacy_record(
            cand, hit_id=hit["hit"]["hit_id"], candidate_sha256=hit["candidate_sha256"],
            hit_route_id=None, hit_task_id=None, route_id=None, task_id=None,
            delivery_event_id=None)

        for label, event in (("父回执 P", chain[4]), ("子改判 R", chain[5]),
                             ("孙改判 G", chain[6]), ("无法定位的旧记录", unlocatable)):
            with self.subTest(level=label):
                self.assert_diagnosable(cand, event, "%s 必须留诊断" % label)
        self.assertEqual(4, len(self.view(cand)["problems"]), "混合诊断条数必须为 4")
        self.assert_not_diagnosable(cand, holder["weak"], "弱归属记录本身不是诊断项")
        self.assert_problems_do_not_leak_rejected_hit(cand)
        _own, unattributed, weak = self.hit_history_parts(hit["hit"]["hit_id"], other_event_id)
        self.assertEqual([hit_event_id] * 3,
                         [unattributed[event["event_id"]].get("rejected_hit")
                          for event in (chain[4], chain[5], chain[6])],
                         "三级隔离条目必须关联被隔离命中事件")
        self.assertIsNone(unattributed[unlocatable["event_id"]].get("rejected_hit"),
                          "无法定位的旧记录不得关联任何命中事件")
        self.assertEqual(1, len(weak), "独立命中必须看到弱归属记录")
        self.assertEqual([], self.hit_row(cand, route_id=self.DIRECT_ROUTE)["history"])
        self.assertEqual([], self.hit_row(cand, route_id=self.IMPORT_ROUTE)["history"])

        before = self.snapshot([cand])
        for label, extra in (("empty", {}),
                             ("with-delivery",
                              {"delivery_event_id": task_b["receipt"]["event_id"]})):
            with self.subTest(evidence=label):
                self.assert_blocked(cand, "r15-g8-%s.json" % label, self.raw_disposition(
                    hit, cand, judgment="pending", route_id=self.DIRECT_ROUTE,
                    reason="TEST 独立验收：r15 混合诊断下的首次核对", **extra), before)
        self.assertEqual(4, len(self.view(cand)["problems"]), "拒写后全部诊断仍在")
        self.assertEqual([], self.hit_row(cand, route_id=self.DIRECT_ROUTE)["history"])

    # ---------- G9：跨命中引用隔离 ID 一律拒写 ----------

    def test_cross_hit_reference_to_isolated_id_is_always_refused(self):
        """无论本命中有无现行结论，引用其他命中事件的隔离结论 ID 一律原子拒写。"""
        cand = self.candidate("TEST r15 G9 跨命中引用隔离 ID")
        chain = self.build_isolated_chain(cand, "r15-g9")
        hit = chain[2]
        self.register_direct_hit(cand, hit)
        isolated_ids = (("父回执 P", chain[4]["disposition_id"]),
                        ("子改判 R", chain[5]["disposition_id"]),
                        ("孙改判 G", chain[6]["disposition_id"]))

        before = self.snapshot([cand])
        for label, ref in isolated_ids:
            with self.subTest(stage="无现行结论", revises=label):
                self.assert_blocked(cand, "r15-g9-no-current-%s.json" % ref[:8],
                                    self.raw_disposition(
                                        hit, cand, judgment="pending",
                                        route_id=self.DIRECT_ROUTE, revises=ref,
                                        reason="TEST 独立验收：r15 跨命中引用隔离 ID"), before)

        first_value = self.raw_disposition(
            hit, cand, judgment="pending", route_id=self.DIRECT_ROUTE,
            reason="TEST 独立验收：r15 独立命中首次核对")
        code, first = self.advise("r15-g9-first.json", first_value)
        self.assertEqual(0, code, first)

        before = self.snapshot([cand])
        for label, ref in isolated_ids:
            with self.subTest(stage="有现行结论", revises=label):
                self.assert_blocked(cand, "r15-g9-with-current-%s.json" % ref[:8],
                                    self.raw_disposition(
                                        hit, cand, judgment="not_applicable",
                                        route_id=self.DIRECT_ROUTE, revises=ref,
                                        reason="TEST 独立验收：r15 跨命中引用隔离 ID"), before)
        self.assertEqual([first["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.DIRECT_ROUTE)),
                         "拒写不得改动独立命中的现行结论")
        self.assert_isolated_chain_intact(cand, chain, "全部拒写后")


class R16FormalBlockerAcceptance(Item1Base):
    """r16 独立验收：同正文但父引用错误的请求必须拒写，且调用方不得收到幂等成功。

    r15-C1（主控已独立复现）：`record_disposition()` 的 `core` 不含 `revises`，
    `disposition_id = digest(core)` 与父引用无关；代码算出同时比较正文与父引用的
    `exact_retry`，却只用它控制「引用已隔离回执」那道闸，随后
    `if same_content: return dict(latest, ..., idempotent=True)` 无条件早返回，
    跳过后面的改判引用检查。于是保持现行结论的全部核对字段不变、只把 `revises` 换掉，
    请求被确认成幂等成功，回执把错误引用当成已生效结论。

    本轮验收按契约（docs/EXPERIENCE_LOOP.md「重复登记」「稳定命中身份」）锁定
    「该拒的拒、该放的放」，并核验调用方实际收到的响应：
    - K1 首次提交可写；原样重放必须幂等且不落新事件。
    - K2 J1→J2→J3 合法链可写；已非最新的 J2 原样重放必须拒写。
    - K3 同正文错引五种（陈旧／跨命中／未知／省略／自指）一律拒写，响应只能是 blocked。
    - K4 不同正文：指向当前结论的合法改判可写；非法引用一律拒写且原子。
    - K5 单条历史边界：省略 revises 的原样重放幂等；自指与未知引用必须拒写。
    - K6 隔离引用：引用已隔离回执 ID（P／R／G）无论同正文还是不同正文一律拒写。
    - K7 拒写原子性：事件数、链头、原始载荷、按候选／按任务／按路由三视图逐项不变。

    全部业务写操作走真实 CLI 入口（task-result-register / memory-delivery-record
    --user-decision / memory-advice-record），命中登记走日常链路 record_hits；只有现行
    入口写不出的历史数据形态才按旧库原样补进临时事件链，哈希与正式入口同式。
    """

    ROUTE = "TEST-route-r16"
    OTHER_ROUTE = "TEST-route-r16-2"
    IMPORT_ROUTE = "TEST-route-r16-import"
    DIRECT_ROUTE = "TEST-route-r16-direct"
    LEGACY_BY = "TEST-r16-legacy-executor"
    REVISION_BY = "TEST-r16-legacy-reviser"
    ROUTES = (ROUTE, OTHER_ROUTE, IMPORT_ROUTE, DIRECT_ROUTE)
    UNKNOWN = "0" * 64

    legacy_application = loop.ExperienceLoopTests.legacy_application

    # ---------- 夹具：沿用 r11–r15 同一套临时库与真实 CLI ----------
    candidate = R13FormalBlockerAcceptance.candidate
    cli = R13FormalBlockerAcceptance.cli
    receipt = R13FormalBlockerAcceptance.receipt
    file_in = R13FormalBlockerAcceptance.file_in
    task_with_delivery = R13FormalBlockerAcceptance.task_with_delivery
    advise = R13FormalBlockerAcceptance.advise
    suggestion_entry = R13FormalBlockerAcceptance.suggestion_entry
    register_hit = R13FormalBlockerAcceptance.register_hit
    ledger_rows = R13FormalBlockerAcceptance.ledger_rows
    hit_row = R13FormalBlockerAcceptance.hit_row
    hit_events = R13FormalBlockerAcceptance.hit_events
    disposition_for = R13FormalBlockerAcceptance.disposition_for
    _append_legacy_event = R13FormalBlockerAcceptance._append_legacy_event
    legacy_record = R13FormalBlockerAcceptance.legacy_record
    legacy_hit_record = R13FormalBlockerAcceptance.legacy_hit_record
    import_task_without_submitted = R13FormalBlockerAcceptance.import_task_without_submitted
    injected_events = R13FormalBlockerAcceptance.injected_events
    task_ids = R13FormalBlockerAcceptance.task_ids
    view = R13FormalBlockerAcceptance.view
    problem_ids = R13FormalBlockerAcceptance.problem_ids
    assert_diagnosable = R13FormalBlockerAcceptance.assert_diagnosable
    assert_not_diagnosable = R13FormalBlockerAcceptance.assert_not_diagnosable
    assert_not_attached = R13FormalBlockerAcceptance.assert_not_attached
    assert_never_owned = R13FormalBlockerAcceptance.assert_never_owned
    history_ids = R13FormalBlockerAcceptance.history_ids
    _hit_payload = R13FormalBlockerAcceptance._hit_payload
    _route_shape = R13FormalBlockerAcceptance._route_shape
    snapshot = R13FormalBlockerAcceptance.snapshot
    assert_untouched = R13FormalBlockerAcceptance.assert_untouched
    assert_written = R13FormalBlockerAcceptance.assert_written
    assert_row_never_owned = R13FormalBlockerAcceptance.assert_row_never_owned
    assert_row_not_attached = R13FormalBlockerAcceptance.assert_row_not_attached
    backfill_submitted = R13FormalBlockerAcceptance.backfill_submitted
    raw_disposition = R13FormalBlockerAcceptance.raw_disposition
    disposition_events = R13FormalBlockerAcceptance.disposition_events
    core_digest = R13FormalBlockerAcceptance.core_digest
    hit_event_id = R14FormalBlockerAcceptance.hit_event_id
    legacy_revision = R14FormalBlockerAcceptance.legacy_revision
    build_isolated_chain = R15FormalBlockerAcceptance.build_isolated_chain
    register_direct_hit = R15FormalBlockerAcceptance.register_direct_hit
    assert_isolated_chain_intact = R15FormalBlockerAcceptance.assert_isolated_chain_intact
    hit_history_parts = R15FormalBlockerAcceptance.hit_history_parts
    assert_problems_do_not_leak_rejected_hit = (
        R14FormalBlockerAcceptance.assert_problems_do_not_leak_rejected_hit)
    _hit_created_at = R12FormalBlockerAcceptance._hit_created_at

    # ---------- r16 扩展：调用方响应核验 ----------

    def last_event_on(self, cand, route_id):
        """指定命中路由上的最后一条结论事件；另一条命中的写入不得混进来。"""
        events = [e for e in self.disposition_events(cand) if e.get("route_id") == route_id]
        return events[-1] if events else {}

    def assert_refused(self, cand, name, value, before, message):
        """拒写必须原子，且调用方只能收到 blocked + error，不得确认任何引用。"""
        code, payload = self.advise(name, value)
        after = self.snapshot([cand])
        self.assertEqual(1, code, payload)
        self.assertEqual("blocked", payload.get("status"), payload)
        self.assertTrue(payload.get("error"), payload)
        self.assertNotIn("idempotent", payload, "拒写响应不得标幂等成功")
        self.assertNotIn("disposition_id", payload, "拒写响应不得返回 disposition_id")
        self.assertNotIn("event_id", payload, "拒写响应不得返回 event_id")
        self.assertNotIn("revises", payload, "拒写响应不得回带 revises")
        self.assert_untouched(before, after)
        self.assertEqual(before, after, message)
        return payload

    def assert_idempotent(self, cand, name, value, before, *, disposition_id, revises):
        """原样重放必须幂等：不落新事件，响应回带同一事件与请求的父引用。"""
        code, payload = self.advise(name, value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, payload)
        self.assertIs(True, payload.get("idempotent"), payload)
        self.assertEqual(disposition_id, payload.get("disposition_id"), payload)
        self.assertEqual(revises, payload.get("revises"), payload)
        self.assert_untouched(before, after)
        return payload

    def assert_submitted(self, cand, name, value, before, *, revises=None):
        """合法写入必须真的落一条事件并让链头前进；响应回带请求的父引用。"""
        code, payload = self.advise(name, value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, payload)
        self.assertIs(False, payload.get("idempotent"), payload)
        self.assertEqual(revises, payload.get("revises"), payload)
        self.assertTrue(payload.get("disposition_id"), payload)
        self.assert_written(before, after)
        return payload

    def legal_chain(self, cand, name):
        """构造一条完全合法的命中：任务 A 正常提交并交付，命中登记在本路由上。"""
        task_a = self.task_with_delivery(name + "-a", route_id=self.ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)
        return task_a, hit

    def j1(self, hit, cand, task_a):
        return self.raw_disposition(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"],
            reason="TEST 独立验收：r16 J1 首次核对")

    def j2(self, hit, cand, task_a, revises):
        return self.raw_disposition(
            hit, cand, judgment="not_applicable", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=revises,
            reason="TEST 独立验收：r16 J2 改判 J1")

    def j3(self, hit, cand, task_a, revises):
        return self.raw_disposition(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"], revises=revises,
            reason="TEST 独立验收：r16 J3 改判 J2")

    def same_as_j3(self, hit, cand, task_a, revises):
        """与现行结论 J3 正文完全相同的请求，只改 revises（revises=None 即省略）。"""
        value = self.j3(hit, cand, task_a, revises)
        if revises is None:
            value.pop("revises", None)
        return value

    # ---------- K1：首次提交与原样重放 ----------

    def test_first_submission_and_exact_replay(self):
        """无历史时首次核对可写；原样重放必须幂等且不落新事件。"""
        cand = self.candidate("TEST r16 K1 首次提交与原样重放")
        task_a, hit = self.legal_chain(cand, "r16-k1")
        self.assertEqual([], self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))

        before = self.snapshot([cand])
        first = self.assert_submitted(cand, "r16-k1-j1.json", self.j1(hit, cand, task_a),
                                      before)
        j1_id = first["disposition_id"]
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([j1_id], self.history_ids(row))
        self.assertEqual(task_a["task_id"], row["task_id"])

        before = self.snapshot([cand])
        replay = self.assert_idempotent(cand, "r16-k1-j1-replay.json",
                                        self.j1(hit, cand, task_a), before,
                                        disposition_id=j1_id, revises=None)
        self.assertEqual(first["event_id"], replay["event_id"])
        self.assertEqual([j1_id],
                         self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))
        self.assertIsNone(self.last_event_on(cand, self.ROUTE).get("revises"))

    # ---------- K2：J1→J2→J3 合法链与旧结论重放 ----------

    def test_legal_chain_and_replay_of_a_superseded_judgment(self):
        """合法改判可写；已非最新的 J2 原样重放必须拒写。"""
        cand = self.candidate("TEST r16 K2 合法链与旧结论重放")
        task_a, hit = self.legal_chain(cand, "r16-k2")

        before = self.snapshot([cand])
        j1 = self.assert_submitted(cand, "r16-k2-j1.json", self.j1(hit, cand, task_a), before)
        before = self.snapshot([cand])
        j2 = self.assert_submitted(cand, "r16-k2-j2.json",
                                   self.j2(hit, cand, task_a, j1["disposition_id"]), before,
                                   revises=j1["disposition_id"])
        before = self.snapshot([cand])
        j3 = self.assert_submitted(cand, "r16-k2-j3.json",
                                   self.j3(hit, cand, task_a, j2["disposition_id"]), before,
                                   revises=j2["disposition_id"])
        ids = [j1["disposition_id"], j2["disposition_id"], j3["disposition_id"]]
        self.assertEqual(3, len(set(ids)))
        self.assertEqual(ids, self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))

        # 现行结论 J3 原样重放必须幂等（修复不得破坏合法幂等）。
        before = self.snapshot([cand])
        self.assert_idempotent(cand, "r16-k2-j3-replay.json",
                               self.j3(hit, cand, task_a, j2["disposition_id"]), before,
                               disposition_id=j3["disposition_id"],
                               revises=j2["disposition_id"])

        # J2 已非最新结论：原样重放它必须拒写。
        before = self.snapshot([cand])
        self.assert_refused(cand, "r16-k2-stale-j2.json",
                            self.j2(hit, cand, task_a, j1["disposition_id"]), before,
                            "已非最新的结论不得被原样重放确认成功")
        self.assertEqual(ids, self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))
        self.assertEqual(j3["disposition_id"],
                         self.last_event_on(cand, self.ROUTE).get("disposition_id"))
        self.assertEqual(j2["disposition_id"],
                         self.last_event_on(cand, self.ROUTE).get("revises"))

    # ---------- K3：同正文错引五种 ----------

    def test_same_content_with_a_wrong_parent_is_always_refused(self):
        """陈旧／跨命中／未知／省略／自指五种父引用一律拒写，响应只能是 blocked。"""
        cand = self.candidate("TEST r16 K3 同正文错引五种")
        task_a, hit = self.legal_chain(cand, "r16-k3")

        before = self.snapshot([cand])
        j1 = self.assert_submitted(cand, "r16-k3-j1.json", self.j1(hit, cand, task_a), before)
        before = self.snapshot([cand])
        j2 = self.assert_submitted(cand, "r16-k3-j2.json",
                                   self.j2(hit, cand, task_a, j1["disposition_id"]), before,
                                   revises=j1["disposition_id"])
        before = self.snapshot([cand])
        j3 = self.assert_submitted(cand, "r16-k3-j3.json",
                                   self.j3(hit, cand, task_a, j2["disposition_id"]), before,
                                   revises=j2["disposition_id"])

        # 另一条命中上的现行结论（用于「跨命中引用」）。
        task_b = self.task_with_delivery("r16-k3-b", route_id=self.OTHER_ROUTE)
        other = self.register_hit(cand, route_id=self.OTHER_ROUTE)
        self.assertEqual(hit["hit"]["hit_id"], other["hit"]["hit_id"], "两条命中共享 hit_id")
        before = self.snapshot([cand])
        other_written = self.assert_submitted(
            cand, "r16-k3-other.json",
            self.raw_disposition(
                other, cand, judgment="pending", route_id=self.OTHER_ROUTE,
                delivery_event_id=task_b["receipt"]["event_id"],
                reason="TEST 独立验收：r16 另一条命中上的现行结论"), before)
        other_id = other_written["disposition_id"]

        variants = [("陈旧 J1", j1["disposition_id"]),
                    ("跨命中现行结论", other_id),
                    ("未知 ID", self.UNKNOWN),
                    ("省略 revises", None),
                    ("自指 J3", j3["disposition_id"])]
        for label, ref in variants:
            with self.subTest(revises=label):
                before = self.snapshot([cand])
                self.assert_refused(
                    cand, "r16-k3-%s.json" % (ref or "omitted")[:8],
                    self.same_as_j3(hit, cand, task_a, ref), before,
                    "同正文 + %s 引用必须拒写" % label)

        ids = [j1["disposition_id"], j2["disposition_id"], j3["disposition_id"]]
        self.assertEqual(ids, self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))
        self.assertEqual([other_id],
                         self.history_ids(self.hit_row(cand, route_id=self.OTHER_ROUTE)))
        self.assertEqual(j3["disposition_id"],
                         self.last_event_on(cand, self.ROUTE).get("disposition_id"))
        self.assertEqual(j2["disposition_id"],
                         self.last_event_on(cand, self.ROUTE).get("revises"))
        self.assertEqual(other_id,
                         self.last_event_on(cand, self.OTHER_ROUTE).get("disposition_id"))

    # ---------- K4：不同正文合法与非法改判 ----------

    def test_different_content_legal_and_illegal_revisions(self):
        """指向当前结论的合法改判可写；其余引用一律拒写且原子。"""
        cand = self.candidate("TEST r16 K4 不同正文合法与非法改判")
        task_a, hit = self.legal_chain(cand, "r16-k4")

        before = self.snapshot([cand])
        j1 = self.assert_submitted(cand, "r16-k4-j1.json", self.j1(hit, cand, task_a), before)
        before = self.snapshot([cand])
        j2 = self.assert_submitted(cand, "r16-k4-j2.json",
                                   self.j2(hit, cand, task_a, j1["disposition_id"]), before,
                                   revises=j1["disposition_id"])

        task_b = self.task_with_delivery("r16-k4-b", route_id=self.OTHER_ROUTE)
        other = self.register_hit(cand, route_id=self.OTHER_ROUTE)
        before = self.snapshot([cand])
        other_written = self.assert_submitted(
            cand, "r16-k4-other.json",
            self.raw_disposition(
                other, cand, judgment="pending", route_id=self.OTHER_ROUTE,
                delivery_event_id=task_b["receipt"]["event_id"],
                reason="TEST 独立验收：r16 另一条命中上的现行结论"), before)

        # 正文不同的非法改判：引用不是当前结论。
        # 不同正文 + 引用当前结论自身正是合法改判，由下面的「合法改判」覆盖。
        illegal = [("陈旧 J1", j1["disposition_id"]),
                   ("跨命中现行结论", other_written["disposition_id"]),
                   ("未知 ID", self.UNKNOWN),
                   ("省略 revises", None)]
        for label, ref in illegal:
            with self.subTest(revises=label):
                value = self.raw_disposition(
                    hit, cand, judgment="pending", route_id=self.ROUTE,
                    delivery_event_id=task_a["receipt"]["event_id"], revises=ref,
                    reason="TEST 独立验收：r16 正文不同的 %s 改判" % label)
                if ref is None:
                    value.pop("revises", None)
                before = self.snapshot([cand])
                self.assert_refused(cand, "r16-k4-illegal-%s.json" % (ref or "omitted")[:8],
                                    value, before,
                                    "不同正文 + %s 引用必须拒写" % label)

        # 合法改判：指向当前结论 J2。
        legal = self.raw_disposition(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"],
            revises=j2["disposition_id"],
            reason="TEST 独立验收：r16 指向当前结论的合法改判")
        before = self.snapshot([cand])
        j3 = self.assert_submitted(cand, "r16-k4-legal.json", legal, before,
                                   revises=j2["disposition_id"])
        ids = [j1["disposition_id"], j2["disposition_id"], j3["disposition_id"]]
        self.assertEqual(ids, self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))

        before = self.snapshot([cand])
        self.assert_idempotent(cand, "r16-k4-legal-replay.json", legal, before,
                               disposition_id=j3["disposition_id"],
                               revises=j2["disposition_id"])

        # 合法改判之后：同正文 + 父引用 J2 是原样重放（幂等）；同正文 + J1 才是错引。
        before = self.snapshot([cand])
        stale = self.raw_disposition(
            hit, cand, judgment="pending", route_id=self.ROUTE,
            delivery_event_id=task_a["receipt"]["event_id"],
            revises=j1["disposition_id"],
            reason="TEST 独立验收：r16 指向当前结论的合法改判")
        self.assert_refused(cand, "r16-k4-stale-after-legal.json", stale, before,
                            "合法改判后同正文 + 陈旧 J1 必须拒写")
        self.assertEqual(j3["disposition_id"],
                         self.last_event_on(cand, self.ROUTE).get("disposition_id"))
        self.assertEqual(j2["disposition_id"],
                         self.last_event_on(cand, self.ROUTE).get("revises"))

    # ---------- K5：单条历史边界 ----------

    def test_single_judgment_boundary(self):
        """只有 J1 时，省略 revises 的原样重放幂等；自指与未知引用必须拒写。"""
        cand = self.candidate("TEST r16 K5 单条历史边界")
        task_a, hit = self.legal_chain(cand, "r16-k5")

        before = self.snapshot([cand])
        j1 = self.assert_submitted(cand, "r16-k5-j1.json", self.j1(hit, cand, task_a), before)
        j1_id = j1["disposition_id"]

        before = self.snapshot([cand])
        self.assert_idempotent(cand, "r16-k5-replay.json", self.j1(hit, cand, task_a), before,
                               disposition_id=j1_id, revises=None)

        for label, ref in (("自指 J1", j1_id), ("未知 ID", self.UNKNOWN)):
            with self.subTest(revises=label):
                before = self.snapshot([cand])
                self.assert_refused(cand, "r16-k5-%s.json" % ref[:8],
                                    self.j1(hit, cand, task_a) | {"revises": ref}, before,
                                    "同正文 + %s 引用必须拒写" % label)

        self.assertEqual([j1_id],
                         self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))
        self.assertIsNone(self.last_event_on(cand, self.ROUTE).get("revises"))

    # ---------- K6：隔离引用一律拒写 ----------

    def test_reference_to_an_isolated_id_is_always_refused(self):
        """引用已隔离回执 ID（P／R／G）无论同正文还是不同正文一律拒写；现行结论重放仍幂等。"""
        cand = self.candidate("TEST r16 K6 隔离引用一律拒写")
        chain = self.build_isolated_chain(cand, "r16-k6")
        _task_b, _imported, hit, _hit_event_id, parent, revision, grandchild = chain
        _other, _other_event_id = self.register_direct_hit(cand, hit)
        isolated = [("父回执 P", parent["disposition_id"]),
                    ("子改判 R", revision["disposition_id"]),
                    ("孙改判 G", grandchild["disposition_id"])]

        for label, ref in isolated:
            with self.subTest(stage="无现行结论", revises=label):
                before = self.snapshot([cand])
                self.assert_refused(
                    cand, "r16-k6-no-current-%s.json" % ref[:8],
                    self.raw_disposition(
                        hit, cand, judgment="pending", route_id=self.DIRECT_ROUTE,
                        revises=ref,
                        reason="TEST 独立验收：r16 无现行结论时引用隔离 ID"), before,
                    "无现行结论时引用%s必须拒写" % label)

        first_value = self.raw_disposition(
            hit, cand, judgment="pending", route_id=self.DIRECT_ROUTE,
            reason="TEST 独立验收：r16 独立命中首次核对")
        before = self.snapshot([cand])
        first = self.assert_submitted(cand, "r16-k6-first.json", first_value, before)

        for label, ref in isolated:
            for content in ("不同正文", "同正文"):
                with self.subTest(stage="有现行结论", revises=label, content=content):
                    value = (self.raw_disposition(
                        hit, cand, judgment="not_applicable", route_id=self.DIRECT_ROUTE,
                        revises=ref,
                        reason="TEST 独立验收：r16 不同正文引用隔离 ID")
                        if content == "不同正文" else
                        self.raw_disposition(
                            hit, cand, judgment="pending", route_id=self.DIRECT_ROUTE,
                            revises=ref,
                            reason="TEST 独立验收：r16 独立命中首次核对"))
                    before = self.snapshot([cand])
                    self.assert_refused(
                        cand, "r16-k6-%s-%s.json" % (content, ref[:8]), value, before,
                        "有现行结论时%s引用%s必须拒写" % (content, label))

        before = self.snapshot([cand])
        self.assert_idempotent(cand, "r16-k6-replay.json", first_value, before,
                               disposition_id=first["disposition_id"], revises=None)
        self.assertEqual([first["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.DIRECT_ROUTE)))
        self.assert_isolated_chain_intact(cand, chain, "全部拒写后")

    # ---------- K7：拒写原子性 ----------

    def test_refusals_leave_events_head_payloads_and_three_views_untouched(self):
        """全部错引拒写后，事件数、链头、原始载荷与三套视图逐项不变。"""
        cand = self.candidate("TEST r16 K7 拒写原子性")
        task_a, hit = self.legal_chain(cand, "r16-k7")

        before = self.snapshot([cand])
        j1 = self.assert_submitted(cand, "r16-k7-j1.json", self.j1(hit, cand, task_a), before)
        before = self.snapshot([cand])
        j2 = self.assert_submitted(cand, "r16-k7-j2.json",
                                   self.j2(hit, cand, task_a, j1["disposition_id"]), before,
                                   revises=j1["disposition_id"])
        before = self.snapshot([cand])
        j3 = self.assert_submitted(cand, "r16-k7-j3.json",
                                   self.j3(hit, cand, task_a, j2["disposition_id"]), before,
                                   revises=j2["disposition_id"])

        baseline = self.snapshot([cand])
        raw_before = self.disposition_events(cand)

        for label, ref in (("陈旧 J1", j1["disposition_id"]),
                           ("未知 ID", self.UNKNOWN),
                           ("省略 revises", None),
                           ("自指 J3", j3["disposition_id"])):
            with self.subTest(revises=label):
                self.assert_refused(cand, "r16-k7-%s.json" % (ref or "omitted")[:8],
                                    self.same_as_j3(hit, cand, task_a, ref), baseline,
                                    "同正文 + %s 引用必须拒写" % label)

        after = self.snapshot([cand])
        self.assertEqual(baseline, after, "拒写后快照必须逐项不变")
        self.assertTrue(after["chain"]["ok"], after["chain"])
        self.assertEqual(raw_before, self.disposition_events(cand),
                         "历史结论原始载荷不得被改写")
        self.assertEqual(baseline["hit_payloads"], after["hit_payloads"])
        self.assertEqual(0, after["reuse"], "不得计正式复用")
        ids = [j1["disposition_id"], j2["disposition_id"], j3["disposition_id"]]
        self.assertEqual(ids, self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))


class R17FormalBlockerAcceptance(Item1Base):
    """r17 独立验收：旧格式现行结论上的重试、改判、证据缺省与同摘要边界。

    r16-C1（主控已独立复现）：旧格式（r4 之前、缺 hit_event_id、摘要按含 revises 与两个
    标记字段的旧载荷计算）现行结论上，「同正文 + 自指」被当成合法改判追加事件，「省略 revises
    的原样重试」无法幂等。本轮按契约（docs/EXPERIENCE_LOOP.md「新旧格式共用重试规则」
    「旧摘要兼容」「相同摘要的边界」）逐条实测，并守住修复不得放宽的保护：

    - L1 旧首条：原样重试省略 revises 必须幂等并返回原事件与旧 ID；自指／未知必须拒写。
    - L2 旧改判已带原父：原样重试必须保留原父引用；省略／自指／未知一律拒写。
    - L3 原样重试返回原事件和旧 ID：三级旧链上不得产生替代 ID、不得落新事件、不得改写载荷。
    - L4 同正文自指与错引：自指／陈旧／跨命中／未知／省略五种一律拒写且原子。
    - L5 改判换正文：指向当前结论的合法改判可写；非法引用一律拒写且原子。
    - L6 证据及缺省字段：交付证据一致才幂等；缺省 missing_conditions 等同空列表；无 task_id
      的旧回执按当时派生补齐；后到任务不得倒填；跨任务／未知证据一律拒写。
    - L7 适用回执只写交付：重试沿用写侧对同一已核验交付的唯一应用反查。
    - L8 旧新混合历史：现行结论原样重试幂等；已非现行的中间结论与旧正文原样重试必须拒写；
      换正文指向现行结论可写且产生新格式 ID（不得复用旧 ID）。
    - L9 跨命中隔离：跨命中引用一律拒写；一条命中的写入不得改动另一条命中的链与载荷。
    - L10 同摘要异正文：新旧两种现行结论上都必须拒写；同摘要同正文仍必须幂等。

    全部业务写操作走真实 CLI 入口（task-result-register / memory-application-record /
    memory-delivery-record --user-decision / memory-advice-record），命中登记走日常链路
    record_hits；只有现行入口写不出的历史形态（旧格式首条与旧格式改判）才按旧库原样补链，
    哈希与正式入口同式，链保持可校验。
    """

    ROUTE = "TEST-route-r17"
    OTHER_ROUTE = "TEST-route-r17-2"
    THIRD_ROUTE = "TEST-route-r17-3"
    FOURTH_ROUTE = "TEST-route-r17-4"
    DIRECT_ROUTE = "TEST-route-r17-direct"
    LEGACY_BY = "TEST-r17-legacy-executor"
    REVISION_BY = "TEST-r17-legacy-reviser"
    ROUTES = (ROUTE, OTHER_ROUTE, THIRD_ROUTE, FOURTH_ROUTE, DIRECT_ROUTE)
    UNKNOWN = "0" * 64

    legacy_application = loop.ExperienceLoopTests.legacy_application

    # ---------- 夹具：沿用 r13–r16 同一套临时库与真实 CLI ----------
    candidate = R13FormalBlockerAcceptance.candidate
    cli = R13FormalBlockerAcceptance.cli
    receipt = R13FormalBlockerAcceptance.receipt
    file_in = R13FormalBlockerAcceptance.file_in
    task_with_delivery = R13FormalBlockerAcceptance.task_with_delivery
    advise = R13FormalBlockerAcceptance.advise
    suggestion_entry = R13FormalBlockerAcceptance.suggestion_entry
    register_hit = R13FormalBlockerAcceptance.register_hit
    ledger_rows = R13FormalBlockerAcceptance.ledger_rows
    hit_row = R13FormalBlockerAcceptance.hit_row
    hit_events = R13FormalBlockerAcceptance.hit_events
    disposition_for = R13FormalBlockerAcceptance.disposition_for
    _append_legacy_event = R13FormalBlockerAcceptance._append_legacy_event
    legacy_record = R13FormalBlockerAcceptance.legacy_record
    legacy_hit_record = R13FormalBlockerAcceptance.legacy_hit_record
    import_task_without_submitted = R13FormalBlockerAcceptance.import_task_without_submitted
    injected_events = R13FormalBlockerAcceptance.injected_events
    task_ids = R13FormalBlockerAcceptance.task_ids
    view = R13FormalBlockerAcceptance.view
    problem_ids = R13FormalBlockerAcceptance.problem_ids
    assert_diagnosable = R13FormalBlockerAcceptance.assert_diagnosable
    assert_not_diagnosable = R13FormalBlockerAcceptance.assert_not_diagnosable
    assert_not_attached = R13FormalBlockerAcceptance.assert_not_attached
    assert_never_owned = R13FormalBlockerAcceptance.assert_never_owned
    history_ids = R13FormalBlockerAcceptance.history_ids
    _hit_payload = R13FormalBlockerAcceptance._hit_payload
    _route_shape = R13FormalBlockerAcceptance._route_shape
    snapshot = R13FormalBlockerAcceptance.snapshot
    assert_untouched = R13FormalBlockerAcceptance.assert_untouched
    assert_written = R13FormalBlockerAcceptance.assert_written
    assert_row_never_owned = R13FormalBlockerAcceptance.assert_row_never_owned
    assert_row_not_attached = R13FormalBlockerAcceptance.assert_row_not_attached
    backfill_submitted = R13FormalBlockerAcceptance.backfill_submitted
    raw_disposition = R13FormalBlockerAcceptance.raw_disposition
    disposition_events = R13FormalBlockerAcceptance.disposition_events
    core_digest = R13FormalBlockerAcceptance.core_digest
    hit_event_id = R14FormalBlockerAcceptance.hit_event_id
    last_event_on = R16FormalBlockerAcceptance.last_event_on
    assert_refused = R16FormalBlockerAcceptance.assert_refused
    assert_submitted = R16FormalBlockerAcceptance.assert_submitted

    # ---------- r17 扩展：旧格式补链、跨格式 ID 核验 ----------

    def legal_chain(self, cand, name, *, route_id=None):
        """一条完全合法的命中：任务正常提交并交付，命中登记在指定路由上。"""
        route_id = route_id or self.ROUTE
        task_a = self.task_with_delivery(name + "-a", route_id=route_id)
        hit = self.register_hit(cand, route_id=route_id)
        return task_a, hit

    def legacy_judgment(self, cand, hit, *, route_id, task_id=None, judgment="pending",
                        checked_by=None, reason=None, revises=None, delivery_event_id=None,
                        application_id=None, missing_conditions=None, omit_missing=False,
                        created_at=None):
        """旧格式（r4 之前）结论事件：摘要按含 revises 与两个标记字段的旧载荷计算，无 hit_event_id。"""
        core = {"version": 1, "hit_id": hit["hit"]["hit_id"],
                "candidate_id": cand["task_id"],
                "candidate_sha256": hit["candidate_sha256"],
                "task_id": task_id, "judgment": judgment,
                "checked_by": checked_by or self.LEGACY_BY,
                "reason": reason or "TEST 独立验收：r17 旧格式结论",
                "verification_task_id": None, "application_id": application_id,
                "delivery_event_id": delivery_event_id, "revises": revises,
                "counts_as_formal_reuse": False, "normal_retrieval": False}
        if not omit_missing:
            core["missing_conditions"] = list(missing_conditions or [])
        value = dict(core, disposition_id=digest(core), route_id=route_id,
                     hit_route_id=route_id, hit_task_id=None)
        return self._append_legacy_event(cand, "memory.advice_disposition_recorded", value,
                                         created_at=created_at)

    def same_as(self, hit, cand, entry, *, route_id, revises=None, **changes):
        """按旧结论的实际载荷构造同正文请求，只改 revises（revises=None 即省略）。"""
        extra = {"judgment": entry["judgment"], "checked_by": entry["checked_by"],
                 "reason": entry["reason"], "route_id": route_id}
        if "missing_conditions" not in changes:
            extra["missing_conditions"] = list(entry.get("missing_conditions") or [])
        if entry.get("delivery_event_id") and "delivery_event_id" not in changes:
            extra["delivery_event_id"] = entry["delivery_event_id"]
        extra.update(changes)
        value = self.raw_disposition(hit, cand, **extra)
        if revises:
            value["revises"] = revises
        else:
            value.pop("revises", None)
        return value

    def expected_new_id(self, hit, cand, *, route_id, task_id, judgment, checked_by, reason,
                        missing_conditions=None, delivery_event_id=None, application_id=None):
        """按写侧 core 的字段集重算新格式摘要，用于核对「不同格式重试不得产生替代 ID」。"""
        core = {"version": 1, "hit_id": hit["hit"]["hit_id"],
                "candidate_id": cand["task_id"],
                "candidate_sha256": hit["candidate_sha256"],
                "hit_event_id": self.hit_event_id(cand, route_id=route_id),
                "hit_route_id": route_id, "hit_task_id": None, "task_id": task_id,
                "judgment": judgment, "checked_by": checked_by, "reason": reason,
                "missing_conditions": list(missing_conditions or []),
                "verification_task_id": None, "application_id": application_id,
                "delivery_event_id": delivery_event_id}
        return digest(core)

    def raw_disp(self, cand):
        """本候选全部结论事件的原始载荷文本（逐字节比对用）。"""
        with self.store.read_only() as conn:
            return [row["payload_json"] for row in conn.execute(
                "SELECT payload_json FROM events WHERE task_id=? AND event_type=? "
                "ORDER BY sequence",
                (cand["task_id"], "memory.advice_disposition_recorded"))]

    def chain_on(self, cand, route_id):
        """指定命中路由上的结论链：[(event_id, disposition_id), ...]，按链序。"""
        with self.store.read_only() as conn:
            rows = conn.execute(
                "SELECT event_id, payload_json FROM events WHERE task_id=? AND event_type=? "
                "ORDER BY sequence",
                (cand["task_id"], "memory.advice_disposition_recorded")).fetchall()
        out = []
        for row in rows:
            value = json.loads(row["payload_json"])
            if value.get("route_id") == route_id:
                out.append((row["event_id"], value.get("disposition_id")))
        return out

    def assert_legacy_retry(self, cand, name, value, before, *, entry, route_id, new_digest,
                            revises):
        """原样重试必须幂等：回原事件与旧 ID，不产生替代 ID，不落事件、不改写载荷与链。"""
        raw_before = self.raw_disp(cand)
        chain_before = self.chain_on(cand, route_id)
        code, payload = self.advise(name, value)
        after = self.snapshot([cand])
        self.assertEqual(0, code, payload)
        self.assertIs(True, payload.get("idempotent"), payload)
        self.assertEqual(entry["disposition_id"], payload.get("disposition_id"), payload)
        self.assertEqual(entry["event_id"], payload.get("event_id"), payload)
        self.assertEqual(revises, payload.get("revises"), payload)
        self.assertNotEqual(new_digest, payload.get("disposition_id"),
                            "不同格式的重试不得产生替代 ID")
        self.assert_untouched(before, after)
        self.assertEqual(raw_before, self.raw_disp(cand), "原始载荷不得被改写")
        self.assertEqual(chain_before, self.chain_on(cand, route_id), "命中链不得被改写")
        self.assertNotIn(new_digest, [item[1] for item in self.chain_on(cand, route_id)],
                         "链上不得出现新格式摘要")
        return payload

    def task_with_application(self, cand, name, *, route_id=None):
        """合法普通任务 + 该候选的实际应用记录 + 已验收交付（交付列出该应用）。"""
        task = self.store.submit(
            "TEST 独立验收应用任务 " + name, 1,
            snapshot={"task_purpose": "user_task",
                      "experience_policy": {"version": 1, "kind": "method",
                                            "problem_key": "parse-fixture"}},
            route_decision_id=route_id)
        result = "TEST 独立验收应用任务已完成 " + name
        self.store.complete_manually(task, result)
        workspace = self.root / ("r17-app-" + name)
        workspace.mkdir()
        artifact = dict(self.file_in(workspace, "product-%s.txt" % name,
                                     "TEST delivered product " + name), version="v1")
        real = {"id": task, "workspace": str(workspace), "problem_key": "parse-fixture",
                "task_type": "TEST ordinary", "description": "TEST r17 task " + name,
                "authorization_ref": "TEST user request " + name}
        code, out = self.cli("task-result-register", "--receipt", self.receipt(
            "r17-register-%s.json" % name,
            {"version": 1, "real_task": real, "artifact": artifact,
             "result": self.file_in(workspace, "result-%s.txt" % name, result)}))
        self.assertEqual(0, code, out)
        with self.store.read_only() as conn:
            review = conn.execute(
                "SELECT id FROM memory_reviews WHERE task_id=? ORDER BY rowid DESC LIMIT 1",
                (cand["task_id"],)).fetchone()[0]
        code, application = self.cli("memory-application-record", "--receipt", self.receipt(
            "r17-application-%s.json" % name,
            {"candidate_id": cand["task_id"], "candidate_sha256": cand["evidence_sha256"],
             "delivery_review_id": review, "real_task": real,
             "conditions_checked": {"applicability": "TEST 同一输入格式",
                                    "exclusions": "TEST 无排除条件",
                                    "environment": "TEST 本地夹具环境"},
             "artifact": artifact, "application_location": "TEST 解析步骤 2",
             "steps_applied": "TEST 已按候选归一化步骤执行", "deviations": "TEST 无偏差",
             "execution_evidence": [self.file_in(workspace, "evidence-%s.txt" % name,
                                                 "TEST 执行证据 " + name)]}))
        self.assertEqual(0, code, application)
        code, payload = self.cli(
            "memory-delivery-record", "--receipt",
            self.receipt("r17-delivery-%s.json" % name,
                         {"real_task_id": task, "artifact": artifact,
                          "message_id": "TEST-r17-message-" + name,
                          "source_ref": "TEST explicit human event",
                          "user_message": "交付",
                          "delivery_record": self.file_in(workspace, "delivery-%s.md" % name,
                                                         "TEST user acceptance " + name)}),
            "--user-decision")
        self.assertEqual(0, code, payload)
        self.assertTrue(payload.get("ok"), payload)
        self.assertEqual([application["application_id"]],
                         payload["receipt"]["application_ids"], payload)
        return {"task_id": task, "workspace": workspace, "artifact": artifact,
                "receipt": payload["receipt"], "application": application}

    # ---------- L1：旧首条 ----------

    def test_legacy_first_judgment_exact_retry_returns_the_original_event_and_id(self):
        """旧首条原父引用为空：省略 revises 的原样重试必须幂等并回原事件与旧 ID；自指与未知拒写。"""
        cand = self.candidate("TEST r17 L1 旧首条原样重试")
        task_a, hit = self.legal_chain(cand, "r17-l1")
        reason = "TEST 独立验收：r17 L1 旧格式首条核对"
        entry = self.legacy_judgment(cand, hit, route_id=self.ROUTE,
                                     task_id=task_a["task_id"], reason=reason)
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([entry["disposition_id"]], self.history_ids(row))
        self.assertNotIn(entry["event_id"], self.problem_ids(cand))
        self.assertIsNone(entry.get("hit_event_id"), "旧格式结论不得带命中事件锚点")
        self.assertIsNone(entry.get("revises"), "旧首条的原父引用必须为空")

        new_digest = self.expected_new_id(hit, cand, route_id=self.ROUTE,
                                          task_id=task_a["task_id"], judgment="pending",
                                          checked_by=self.LEGACY_BY, reason=reason)
        self.assertNotEqual(new_digest, entry["disposition_id"], "新旧格式摘要必然不同")

        before = self.snapshot([cand])
        self.assert_legacy_retry(cand, "r17-l1-retry.json",
                                 self.same_as(hit, cand, entry, route_id=self.ROUTE),
                                 before, entry=entry, route_id=self.ROUTE,
                                 new_digest=new_digest, revises=None)
        for label, ref in (("自指", entry["disposition_id"]), ("未知 ID", self.UNKNOWN)):
            with self.subTest(revises=label):
                self.assert_refused(cand, "r17-l1-%s.json" % ref[:8],
                                    self.same_as(hit, cand, entry, route_id=self.ROUTE,
                                                 revises=ref), before,
                                    "同正文 + %s 引用必须拒写" % label)
        self.assertEqual([entry["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))
        self.assertEqual([(entry["event_id"], entry["disposition_id"])],
                         self.chain_on(cand, self.ROUTE))

    # ---------- L2：旧改判已带原父 ----------

    def test_legacy_revision_with_original_parent_requires_that_parent_on_retry(self):
        """现行旧结论已带原父引用：原样重试必须保留原父；省略／自指／未知一律拒写。"""
        cand = self.candidate("TEST r17 L2 旧改判已带原父")
        task_a, hit = self.legal_chain(cand, "r17-l2")
        parent = self.legacy_judgment(cand, hit, route_id=self.ROUTE,
                                      task_id=task_a["task_id"],
                                      reason="TEST 独立验收：r17 L2 旧首条")
        current = self.legacy_judgment(
            cand, hit, route_id=self.ROUTE, task_id=task_a["task_id"],
            judgment="not_applicable", checked_by=self.REVISION_BY,
            reason="TEST 独立验收：r17 L2 旧改判", revises=parent["disposition_id"])
        row = self.hit_row(cand, route_id=self.ROUTE)
        self.assertEqual([parent["disposition_id"], current["disposition_id"]],
                         self.history_ids(row))
        self.assertEqual(parent["disposition_id"], current.get("revises"))

        new_digest = self.expected_new_id(hit, cand, route_id=self.ROUTE,
                                          task_id=task_a["task_id"],
                                          judgment="not_applicable",
                                          checked_by=self.REVISION_BY,
                                          reason="TEST 独立验收：r17 L2 旧改判")
        before = self.snapshot([cand])
        self.assert_legacy_retry(cand, "r17-l2-retry.json",
                                 self.same_as(hit, cand, current, route_id=self.ROUTE,
                                              revises=parent["disposition_id"]),
                                 before, entry=current, route_id=self.ROUTE,
                                 new_digest=new_digest, revises=parent["disposition_id"])
        for label, ref in (("省略父引用", None), ("自指", current["disposition_id"]),
                           ("未知 ID", self.UNKNOWN)):
            with self.subTest(revises=label):
                self.assert_refused(cand, "r17-l2-%s.json" % (ref or "omitted")[:8],
                                    self.same_as(hit, cand, current, route_id=self.ROUTE,
                                                 revises=ref), before,
                                    "同正文 + %s 必须拒写" % label)
        self.assertEqual([parent["disposition_id"], current["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))
        self.assertEqual(current["disposition_id"],
                         self.last_event_on(cand, self.ROUTE).get("disposition_id"))
        self.assertEqual(parent["disposition_id"],
                         self.last_event_on(cand, self.ROUTE).get("revises"))

    # ---------- L3：原样重试返回原事件和旧 ID ----------

    def test_exact_retry_on_a_legacy_chain_never_produces_a_substitute_id(self):
        """三级旧链上重试必须回末条事件的 event_id 与旧 ID，不得产生替代 ID、不得落新事件。"""
        cand = self.candidate("TEST r17 L3 重试不得产生替代 ID")
        task_a, hit = self.legal_chain(cand, "r17-l3")
        first = self.legacy_judgment(cand, hit, route_id=self.ROUTE,
                                     task_id=task_a["task_id"],
                                     reason="TEST 独立验收：r17 L3 旧首条")
        second = self.legacy_judgment(
            cand, hit, route_id=self.ROUTE, task_id=task_a["task_id"],
            judgment="not_applicable", checked_by=self.REVISION_BY,
            reason="TEST 独立验收：r17 L3 旧改判", revises=first["disposition_id"])
        third = self.legacy_judgment(
            cand, hit, route_id=self.ROUTE, task_id=task_a["task_id"], judgment="pending",
            checked_by=self.REVISION_BY, reason="TEST 独立验收：r17 L3 旧孙改判",
            revises=second["disposition_id"])
        ids = [first["disposition_id"], second["disposition_id"], third["disposition_id"]]
        events = [first["event_id"], second["event_id"], third["event_id"]]
        self.assertEqual(3, len(set(ids)))
        self.assertEqual(3, len(set(events)))
        self.assertEqual(ids, self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))

        new_digest = self.expected_new_id(hit, cand, route_id=self.ROUTE,
                                          task_id=task_a["task_id"], judgment="pending",
                                          checked_by=self.REVISION_BY,
                                          reason="TEST 独立验收：r17 L3 旧孙改判")
        before = self.snapshot([cand])
        payload = self.assert_legacy_retry(
            cand, "r17-l3-retry.json",
            self.same_as(hit, cand, third, route_id=self.ROUTE,
                         revises=second["disposition_id"]),
            before, entry=third, route_id=self.ROUTE, new_digest=new_digest,
            revises=second["disposition_id"])
        self.assertNotIn(payload["event_id"], events[:2], "不得回更早事件的 ID")
        self.assertNotIn(payload["disposition_id"], ids[:2], "不得回更早结论的 ID")
        self.assertEqual(list(zip(events, ids)), self.chain_on(cand, self.ROUTE))
        self.assertIsNone(self.last_event_on(cand, self.ROUTE).get("hit_event_id"),
                          "重试不得把新锚点写进旧事件")
        self.assertEqual(third["disposition_id"],
                         self.last_event_on(cand, self.ROUTE).get("disposition_id"))

    # ---------- L4：同正文自指与错引 ----------

    def test_same_content_with_a_wrong_parent_on_a_legacy_chain_is_refused(self):
        """三级旧链上自指／陈旧／跨命中／未知／省略五种错引一律拒写且原子。"""
        cand = self.candidate("TEST r17 L4 旧链同正文错引")
        task_a, hit = self.legal_chain(cand, "r17-l4")
        first = self.legacy_judgment(cand, hit, route_id=self.ROUTE,
                                     task_id=task_a["task_id"],
                                     reason="TEST 独立验收：r17 L4 旧首条")
        second = self.legacy_judgment(
            cand, hit, route_id=self.ROUTE, task_id=task_a["task_id"],
            judgment="not_applicable", checked_by=self.REVISION_BY,
            reason="TEST 独立验收：r17 L4 旧改判", revises=first["disposition_id"])
        third = self.legacy_judgment(
            cand, hit, route_id=self.ROUTE, task_id=task_a["task_id"], judgment="pending",
            checked_by=self.REVISION_BY, reason="TEST 独立验收：r17 L4 旧孙改判",
            revises=second["disposition_id"])
        ids = [first["disposition_id"], second["disposition_id"], third["disposition_id"]]

        task_b = self.task_with_delivery("r17-l4-b", route_id=self.OTHER_ROUTE)
        other = self.register_hit(cand, route_id=self.OTHER_ROUTE)
        self.assertEqual(hit["hit"]["hit_id"], other["hit"]["hit_id"], "两条命中共享 hit_id")
        before = self.snapshot([cand])
        other_written = self.assert_submitted(
            cand, "r17-l4-other.json",
            self.raw_disposition(other, cand, judgment="pending", route_id=self.OTHER_ROUTE,
                                 delivery_event_id=task_b["receipt"]["event_id"],
                                 reason="TEST 独立验收：r17 L4 另一条命中上的现行结论"),
            before)
        other_id = other_written["disposition_id"]

        baseline = self.snapshot([cand])
        raw_before = self.raw_disp(cand)
        chain_before = self.chain_on(cand, self.ROUTE)
        for label, ref in (("陈旧", first["disposition_id"]), ("跨命中", other_id),
                           ("未知 ID", self.UNKNOWN), ("省略父引用", None),
                           ("自指", third["disposition_id"])):
            with self.subTest(revises=label):
                self.assert_refused(cand, "r17-l4-%s.json" % (ref or "omitted")[:8],
                                    self.same_as(hit, cand, third, route_id=self.ROUTE,
                                                 revises=ref), baseline,
                                    "同正文 + %s 引用必须拒写" % label)
        after = self.snapshot([cand])
        self.assertEqual(baseline, after, "拒写后快照必须逐项不变")
        self.assertEqual(raw_before, self.raw_disp(cand), "历史结论原始载荷不得被改写")
        self.assertEqual(chain_before, self.chain_on(cand, self.ROUTE), "命中链不得被改写")
        self.assertEqual(ids, self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))
        self.assertEqual([other_id],
                         self.history_ids(self.hit_row(cand, route_id=self.OTHER_ROUTE)))
        self.assertEqual(third["disposition_id"],
                         self.last_event_on(cand, self.ROUTE).get("disposition_id"))
        self.assertEqual(second["disposition_id"],
                         self.last_event_on(cand, self.ROUTE).get("revises"))
        self.assertEqual(0, after["reuse"], "不得计正式复用")

    # ---------- L5：改判换正文合法与非法 ----------

    def test_revision_with_different_content_is_legal_only_when_it_names_the_current_judgment(self):
        """指向当前结论的合法改判可写并产生新格式 ID；省略／陈旧／跨命中／未知一律拒写。"""
        cand = self.candidate("TEST r17 L5 改判换正文")
        task_a, hit = self.legal_chain(cand, "r17-l5")
        first = self.legacy_judgment(cand, hit, route_id=self.ROUTE,
                                     task_id=task_a["task_id"],
                                     reason="TEST 独立验收：r17 L5 旧首条")
        current = self.legacy_judgment(
            cand, hit, route_id=self.ROUTE, task_id=task_a["task_id"],
            judgment="not_applicable", checked_by=self.REVISION_BY,
            reason="TEST 独立验收：r17 L5 旧改判", revises=first["disposition_id"])
        task_b = self.task_with_delivery("r17-l5-b", route_id=self.OTHER_ROUTE)
        other = self.register_hit(cand, route_id=self.OTHER_ROUTE)
        before = self.snapshot([cand])
        other_written = self.assert_submitted(
            cand, "r17-l5-other.json",
            self.raw_disposition(other, cand, judgment="pending", route_id=self.OTHER_ROUTE,
                                 delivery_event_id=task_b["receipt"]["event_id"],
                                 reason="TEST 独立验收：r17 L5 另一条命中上的现行结论"),
            before)
        other_id = other_written["disposition_id"]

        baseline = self.snapshot([cand])
        raw_before = self.raw_disp(cand)
        for label, ref in (("陈旧", first["disposition_id"]), ("跨命中", other_id),
                           ("未知 ID", self.UNKNOWN), ("省略父引用", None)):
            with self.subTest(revises=label):
                self.assert_refused(
                    cand, "r17-l5-%s.json" % (ref or "omitted")[:8],
                    self.raw_disposition(
                        hit, cand, judgment="pending", route_id=self.ROUTE,
                        delivery_event_id=task_a["receipt"]["event_id"], revises=ref,
                        reason="TEST 独立验收：r17 L5 正文不同的 %s 改判" % label),
                    baseline, "不同正文 + %s 引用必须拒写" % label)
        self.assertEqual(raw_before, self.raw_disp(cand), "非法改判不得改写原始载荷")

        legal_reason = "TEST 独立验收：r17 L5 指向当前结论的合法改判"
        before = self.snapshot([cand])
        legal = self.assert_submitted(
            cand, "r17-l5-legal.json",
            self.raw_disposition(hit, cand, judgment="pending", route_id=self.ROUTE,
                                 delivery_event_id=task_a["receipt"]["event_id"],
                                 revises=current["disposition_id"], reason=legal_reason),
            before, revises=current["disposition_id"])
        expected = self.expected_new_id(hit, cand, route_id=self.ROUTE,
                                        task_id=task_a["task_id"], judgment="pending",
                                        checked_by="TEST-acceptance-executor",
                                        reason=legal_reason,
                                        delivery_event_id=task_a["receipt"]["event_id"])
        self.assertEqual(expected, legal["disposition_id"], "合法改判按新格式 core 计摘要")
        self.assertNotIn(legal["disposition_id"],
                         (first["disposition_id"], current["disposition_id"]),
                         "新格式改判不得复用旧格式 ID")
        self.assertEqual(self.hit_event_id(cand, route_id=self.ROUTE),
                         json.loads(self.raw_disp(cand)[-1]).get("hit_event_id"),
                         "合法改判必须写成新格式事件")
        self.assertEqual([first["disposition_id"], current["disposition_id"],
                          legal["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))
        self.assertEqual(raw_before[0], self.raw_disp(cand)[0], "旧首条原始载荷不得被改写")
        self.assertEqual(raw_before[1], self.raw_disp(cand)[1], "旧改判原始载荷不得被改写")
        self.assertEqual([other_id],
                         self.history_ids(self.hit_row(cand, route_id=self.OTHER_ROUTE)))

    # ---------- L6：证据及缺省字段 ----------

    def test_evidence_and_default_fields_decide_whether_a_retry_is_the_same_body(self):
        """交付证据一致才幂等；缺省条件列表等同空列表；无 task_id 按当时派生；后到任务不得倒填。"""
        cand = self.candidate("TEST r17 L6 证据与缺省字段")

        # (a) 带交付证据：证据一致才幂等，省略证据即换正文。
        task_a, hit_a = self.legal_chain(cand, "r17-l6a")
        delivery = task_a["receipt"]["event_id"]
        reason_a = "TEST 独立验收：r17 L6 带交付证据的旧结论"
        entry_a = self.legacy_judgment(cand, hit_a, route_id=self.ROUTE,
                                       task_id=task_a["task_id"], reason=reason_a,
                                       delivery_event_id=delivery)
        new_a = self.expected_new_id(hit_a, cand, route_id=self.ROUTE,
                                     task_id=task_a["task_id"], judgment="pending",
                                     checked_by=self.LEGACY_BY, reason=reason_a,
                                     delivery_event_id=delivery)
        before = self.snapshot([cand])
        self.assert_legacy_retry(cand, "r17-l6a-retry.json",
                                 self.same_as(hit_a, cand, entry_a, route_id=self.ROUTE),
                                 before, entry=entry_a, route_id=self.ROUTE,
                                 new_digest=new_a, revises=None)
        self.assert_refused(cand, "r17-l6a-no-evidence.json",
                            self.same_as(hit_a, cand, entry_a, route_id=self.ROUTE,
                                         delivery_event_id=None), before,
                            "省略交付证据不得被当成原样重试")
        self.assert_refused(cand, "r17-l6a-unknown-evidence.json",
                            self.same_as(hit_a, cand, entry_a, route_id=self.ROUTE,
                                         delivery_event_id=self.UNKNOWN), before,
                            "未知交付事件不得被当成原样重试")
        task_b = self.task_with_delivery("r17-l6a-b", route_id=self.OTHER_ROUTE)
        self.register_hit(cand, route_id=self.OTHER_ROUTE)
        before = self.snapshot([cand])
        self.assert_refused(cand, "r17-l6a-cross-task-evidence.json",
                            self.same_as(hit_a, cand, entry_a, route_id=self.ROUTE,
                                         delivery_event_id=task_b["receipt"]["event_id"]),
                            before, "跨任务交付证据必须拒写")
        self.assertEqual([entry_a["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))
        self.assertEqual([], self.history_ids(self.hit_row(cand, route_id=self.OTHER_ROUTE)),
                         "另一条命中不得被写入")

        # (b) 旧回执缺省 missing_conditions：请求给空列表仍算同正文。
        task_c, hit_c = self.legal_chain(cand, "r17-l6b", route_id=self.THIRD_ROUTE)
        reason_b = "TEST 独立验收：r17 L6 缺省条件列表的旧结论"
        entry_b = self.legacy_judgment(cand, hit_c, route_id=self.THIRD_ROUTE,
                                       task_id=task_c["task_id"], reason=reason_b,
                                       omit_missing=True)
        self.assertNotIn("missing_conditions",
                         json.loads(entry_b["payload_json"]), "旧回执不得带条件列表字段")
        new_b = self.expected_new_id(hit_c, cand, route_id=self.THIRD_ROUTE,
                                     task_id=task_c["task_id"], judgment="pending",
                                     checked_by=self.LEGACY_BY, reason=reason_b)
        before = self.snapshot([cand])
        self.assert_legacy_retry(cand, "r17-l6b-retry.json",
                                 self.same_as(hit_c, cand, entry_b, route_id=self.THIRD_ROUTE,
                                              missing_conditions=[]),
                                 before, entry=entry_b, route_id=self.THIRD_ROUTE,
                                 new_digest=new_b, revises=None)

        # (c) 带条件列表：列表一致才幂等，换成空列表即换正文。
        task_d, hit_d = self.legal_chain(cand, "r17-l6c", route_id=self.FOURTH_ROUTE)
        reason_c = "TEST 独立验收：r17 L6 带条件列表的旧结论"
        conditions = ["TEST 独立验收：r17 缺条件一"]
        entry_c = self.legacy_judgment(cand, hit_d, route_id=self.FOURTH_ROUTE,
                                       task_id=task_d["task_id"], reason=reason_c,
                                       missing_conditions=conditions)
        new_c = self.expected_new_id(hit_d, cand, route_id=self.FOURTH_ROUTE,
                                     task_id=task_d["task_id"], judgment="pending",
                                     checked_by=self.LEGACY_BY, reason=reason_c,
                                     missing_conditions=conditions)
        before = self.snapshot([cand])
        self.assert_legacy_retry(cand, "r17-l6c-retry.json",
                                 self.same_as(hit_d, cand, entry_c, route_id=self.FOURTH_ROUTE,
                                              missing_conditions=conditions),
                                 before, entry=entry_c, route_id=self.FOURTH_ROUTE,
                                 new_digest=new_c, revises=None)
        self.assert_refused(cand, "r17-l6c-empty-conditions.json",
                            self.same_as(hit_d, cand, entry_c, route_id=self.FOURTH_ROUTE,
                                         missing_conditions=[]), before,
                            "条件列表不同即换正文，不得当成原样重试")

        # (d) 无 task_id 的旧回执：按当时派生在内存补齐，重试仍幂等，且不得倒填进旧事件。
        hit_e = self.register_hit(cand, route_id=self.DIRECT_ROUTE)
        task_e = self.task_with_delivery("r17-l6d-a", route_id=self.DIRECT_ROUTE)
        reason_d = "TEST 独立验收：r17 L6 无 task_id 的旧结论"
        entry_e = self.legacy_judgment(cand, hit_e, route_id=self.DIRECT_ROUTE, task_id=None,
                                       reason=reason_d)
        self.assertIsNone(json.loads(entry_e["payload_json"]).get("task_id"))
        self.assertEqual([entry_e["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.DIRECT_ROUTE)))
        new_e = self.expected_new_id(hit_e, cand, route_id=self.DIRECT_ROUTE,
                                     task_id=task_e["task_id"], judgment="pending",
                                     checked_by=self.LEGACY_BY, reason=reason_d)
        before = self.snapshot([cand])
        self.assert_legacy_retry(cand, "r17-l6d-retry.json",
                                 self.same_as(hit_e, cand, entry_e, route_id=self.DIRECT_ROUTE),
                                 before, entry=entry_e, route_id=self.DIRECT_ROUTE,
                                 new_digest=new_e, revises=None)
        self.assertIsNone(json.loads(self.raw_disp(cand)[-1]).get("task_id"),
                          "重试不得把派生任务倒填进旧事件")

    def test_a_legacy_receipt_that_predates_the_task_is_never_backfilled_by_a_retry(self):
        """先于任务提交的旧回执：后来派生的任务不得被倒填成原样重试。"""
        cand = self.candidate("TEST r17 L6 后到任务不得倒填")
        hit = self.register_hit(cand, route_id=self.DIRECT_ROUTE)
        entry = self.legacy_judgment(cand, hit, route_id=self.DIRECT_ROUTE, task_id=None,
                                     reason="TEST 独立验收：r17 L6 先于任务提交的旧结论")
        task = self.task_with_delivery("r17-l6e-a", route_id=self.DIRECT_ROUTE)
        self.assertEqual([entry["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.DIRECT_ROUTE)))
        before = self.snapshot([cand])
        self.assert_refused(cand, "r17-l6e-retry.json",
                            self.same_as(hit, cand, entry, route_id=self.DIRECT_ROUTE), before,
                            "后到任务不得被倒填成原样重试")
        self.assertEqual([(entry["event_id"], entry["disposition_id"])],
                         self.chain_on(cand, self.DIRECT_ROUTE))
        self.assertIsNone(json.loads(self.raw_disp(cand)[0]).get("task_id"),
                          "旧事件不得被倒填任务")

    # ---------- L7：适用回执只写交付 ----------

    def test_applicable_legacy_receipt_with_delivery_only_reuses_the_verified_application(self):
        """旧适用回执只写交付证据：重试沿用写侧对同一已核验交付的唯一应用反查。"""
        cand = self.candidate("TEST r17 L7 适用回执只写交付")
        task = self.task_with_application(cand, "r17-l7", route_id=self.ROUTE)
        hit = self.register_hit(cand, route_id=self.ROUTE)
        delivery = task["receipt"]["event_id"]
        application_id = task["application"]["application_id"]
        reason = "TEST 独立验收：r17 L7 适用回执只写交付"
        entry = self.legacy_judgment(cand, hit, route_id=self.ROUTE, task_id=task["task_id"],
                                     judgment="applicable", reason=reason,
                                     delivery_event_id=delivery, application_id=None)
        self.assertEqual([entry["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))
        self.assertIsNone(entry.get("application_id"), "旧回执只写交付、未写应用")

        new_digest = self.expected_new_id(hit, cand, route_id=self.ROUTE,
                                          task_id=task["task_id"], judgment="applicable",
                                          checked_by=self.LEGACY_BY, reason=reason,
                                          delivery_event_id=delivery,
                                          application_id=application_id)
        self.assertNotEqual(new_digest, entry["disposition_id"])
        before = self.snapshot([cand])
        self.assert_legacy_retry(cand, "r17-l7-retry.json",
                                 self.same_as(hit, cand, entry, route_id=self.ROUTE),
                                 before, entry=entry, route_id=self.ROUTE,
                                 new_digest=new_digest, revises=None)
        self.assertIsNone(json.loads(self.raw_disp(cand)[0]).get("application_id"),
                          "重试不得把应用记录倒填进旧事件")
        self.assert_refused(cand, "r17-l7-self.json",
                            self.same_as(hit, cand, entry, route_id=self.ROUTE,
                                         revises=entry["disposition_id"]), before,
                            "同正文 + 自指必须拒写")

    # ---------- L8：旧新混合历史 ----------

    def test_mixed_legacy_and_new_format_history_keeps_both_ids_and_refuses_stale_replays(self):
        """旧首条 + 新格式改判：现行重试幂等；已非现行的中间结论与旧正文重试拒写；换正文可写。"""
        cand = self.candidate("TEST r17 L8 旧新混合历史")
        task_a, hit = self.legal_chain(cand, "r17-l8")
        delivery = task_a["receipt"]["event_id"]
        legacy = self.legacy_judgment(cand, hit, route_id=self.ROUTE,
                                      task_id=task_a["task_id"],
                                      reason="TEST 独立验收：r17 L8 旧首条")
        before = self.snapshot([cand])
        n1 = self.assert_submitted(
            cand, "r17-l8-n1.json",
            self.raw_disposition(hit, cand, judgment="not_applicable", route_id=self.ROUTE,
                                 delivery_event_id=delivery,
                                 revises=legacy["disposition_id"],
                                 reason="TEST 独立验收：r17 L8 新格式改判一"),
            before, revises=legacy["disposition_id"])
        before = self.snapshot([cand])
        n2 = self.assert_submitted(
            cand, "r17-l8-n2.json",
            self.raw_disposition(hit, cand, judgment="pending", route_id=self.ROUTE,
                                 delivery_event_id=delivery, revises=n1["disposition_id"],
                                 reason="TEST 独立验收：r17 L8 新格式改判二"),
            before, revises=n1["disposition_id"])
        ids = [legacy["disposition_id"], n1["disposition_id"], n2["disposition_id"]]
        self.assertEqual(ids, self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))
        self.assertEqual([], self.problem_ids(cand), "混合历史不得留诊断")
        raw_legacy = self.raw_disp(cand)[0]

        before = self.snapshot([cand])
        code, replay = self.advise("r17-l8-n2-replay.json",
                                   self.raw_disposition(
                                       hit, cand, judgment="pending", route_id=self.ROUTE,
                                       delivery_event_id=delivery,
                                       revises=n1["disposition_id"],
                                       reason="TEST 独立验收：r17 L8 新格式改判二"))
        after = self.snapshot([cand])
        self.assertEqual(0, code, replay)
        self.assertIs(True, replay.get("idempotent"), replay)
        self.assertEqual(n2["disposition_id"], replay.get("disposition_id"), replay)
        self.assertEqual(n2["event_id"], replay.get("event_id"), replay)
        self.assert_untouched(before, after)

        # N1 已非现行结论：原样重放它属于陈旧引用，必须拒写。
        self.assert_refused(
            cand, "r17-l8-stale-n1.json",
            self.raw_disposition(hit, cand, judgment="not_applicable", route_id=self.ROUTE,
                                 delivery_event_id=delivery,
                                 revises=legacy["disposition_id"],
                                 reason="TEST 独立验收：r17 L8 新格式改判一"),
            before, "已非现行的中间结论不得被原样重放确认成功")
        # 旧正文已非现行结论：原样重试同样必须拒写。
        self.assert_refused(cand, "r17-l8-stale-legacy.json",
                            self.same_as(hit, cand, legacy, route_id=self.ROUTE), before,
                            "已非现行的旧正文不得被原样重试确认成功")
        self.assertEqual(raw_legacy, self.raw_disp(cand)[0], "旧首条原始载荷不得被改写")
        self.assertEqual(ids, self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))

        # 换正文指向现行结论：可写，且必须产生新格式 ID（不得复用旧格式 ID）。
        # 新写入沿用旧正文的 checked_by，会被 injected_events() 计入「历史注入事件」，
        # 因此这里不用 assert_submitted，改为逐项手工核验。
        before = self.snapshot([cand])
        code, n3 = self.advise("r17-l8-n3.json",
                               self.same_as(hit, cand, legacy, route_id=self.ROUTE,
                                            revises=n2["disposition_id"]))
        after = self.snapshot([cand])
        self.assertEqual(0, code, n3)
        self.assertIs(False, n3.get("idempotent"), n3)
        self.assertEqual(n2["disposition_id"], n3.get("revises"), n3)
        self.assertTrue(after["chain"]["ok"], after["chain"])
        self.assertEqual(before["chain"]["events"] + 1, after["chain"]["events"],
                         "合法改判必须正好落下一条事件")
        self.assertEqual(before["dispositions"] + 1, after["dispositions"])
        self.assertNotEqual(before["chain"]["head"], after["chain"]["head"], "链头必须前进")
        self.assertEqual(before["hit_payloads"], after["hit_payloads"],
                         "命中原始载荷不得被改写")
        expected = self.expected_new_id(hit, cand, route_id=self.ROUTE,
                                        task_id=task_a["task_id"], judgment="pending",
                                        checked_by=self.LEGACY_BY,
                                        reason=legacy["reason"])
        self.assertEqual(expected, n3["disposition_id"], "新格式改判按新 core 计摘要")
        self.assertNotEqual(legacy["disposition_id"], n3["disposition_id"],
                            "新格式改判不得复用旧格式 ID")
        self.assertEqual(ids + [n3["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))
        self.assertEqual(raw_legacy, self.raw_disp(cand)[0], "旧首条原始载荷不得被改写")
        self.assertEqual(legacy["disposition_id"],
                         json.loads(self.raw_disp(cand)[0]).get("disposition_id"),
                         "旧首条存储 ID 不得被改写")

    # ---------- L9：跨命中隔离 ----------

    def test_cross_hit_isolation_keeps_each_hit_on_its_own_chain(self):
        """跨命中引用一律拒写；一条命中的写入不得改动另一条命中的链、载荷与历史。"""
        cand = self.candidate("TEST r17 L9 跨命中隔离")
        task_a = self.task_with_delivery("r17-l9-a", route_id=self.ROUTE)
        hit_a = self.register_hit(cand, route_id=self.ROUTE)
        task_b = self.task_with_delivery("r17-l9-b", route_id=self.OTHER_ROUTE)
        hit_b = self.register_hit(cand, route_id=self.OTHER_ROUTE)
        self.assertEqual(hit_a["hit"]["hit_id"], hit_b["hit"]["hit_id"], "两条命中共享 hit_id")
        self.assertNotEqual(self.hit_event_id(cand, route_id=self.ROUTE),
                            self.hit_event_id(cand, route_id=self.OTHER_ROUTE))

        legacy = self.legacy_judgment(cand, hit_a, route_id=self.ROUTE,
                                      task_id=task_a["task_id"],
                                      reason="TEST 独立验收：r17 L9 命中一上的旧结论")
        before = self.snapshot([cand])
        other = self.assert_submitted(
            cand, "r17-l9-hit2.json",
            self.raw_disposition(hit_b, cand, judgment="pending", route_id=self.OTHER_ROUTE,
                                 delivery_event_id=task_b["receipt"]["event_id"],
                                 reason="TEST 独立验收：r17 L9 命中二上的新格式结论"),
            before)
        self.assertEqual([legacy["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))
        self.assertEqual([other["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.OTHER_ROUTE)))

        baseline = self.snapshot([cand])
        raw_before = self.raw_disp(cand)
        chain_a_before = self.chain_on(cand, self.ROUTE)
        self.assert_refused(cand, "r17-l9-cross-hit.json",
                            self.same_as(hit_a, cand, legacy, route_id=self.ROUTE,
                                         revises=other["disposition_id"]), baseline,
                            "跨命中引用必须拒写")
        self.assert_refused(
            cand, "r17-l9-cross-hit-reverse.json",
            self.raw_disposition(hit_b, cand, judgment="pending", route_id=self.OTHER_ROUTE,
                                 delivery_event_id=task_b["receipt"]["event_id"],
                                 revises=legacy["disposition_id"],
                                 reason="TEST 独立验收：r17 L9 命中二上的新格式结论"),
            baseline, "跨命中引用必须拒写")
        self.assertEqual(raw_before, self.raw_disp(cand), "跨命中拒写不得改写原始载荷")
        self.assertEqual(chain_a_before, self.chain_on(cand, self.ROUTE))

        new_digest = self.expected_new_id(hit_a, cand, route_id=self.ROUTE,
                                          task_id=task_a["task_id"], judgment="pending",
                                          checked_by=self.LEGACY_BY, reason=legacy["reason"])
        before = self.snapshot([cand])
        payload = self.assert_legacy_retry(
            cand, "r17-l9-retry.json",
            self.same_as(hit_a, cand, legacy, route_id=self.ROUTE), before, entry=legacy,
            route_id=self.ROUTE, new_digest=new_digest, revises=None)
        self.assertNotEqual(other["disposition_id"], payload["disposition_id"],
                            "重试只能回本命中的结论")
        self.assertNotEqual(other["event_id"], payload["event_id"],
                            "重试只能回本命中事件")

        before = self.snapshot([cand])
        revision = self.assert_submitted(
            cand, "r17-l9-hit2-revision.json",
            self.raw_disposition(hit_b, cand, judgment="not_applicable",
                                 route_id=self.OTHER_ROUTE,
                                 delivery_event_id=task_b["receipt"]["event_id"],
                                 revises=other["disposition_id"],
                                 reason="TEST 独立验收：r17 L9 命中二上的合法改判"),
            before, revises=other["disposition_id"])
        self.assertEqual(chain_a_before, self.chain_on(cand, self.ROUTE),
                         "命中二的写入不得改动命中一的链")
        self.assertEqual(raw_before[0], self.raw_disp(cand)[0],
                         "命中二的写入不得改写命中一的原始载荷")
        self.assertEqual([legacy["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.ROUTE)))
        self.assertEqual([other["disposition_id"], revision["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.OTHER_ROUTE)))
        self.assertEqual(baseline["by_route"][self.ROUTE]["items"],
                         self.snapshot([cand])["by_route"][self.ROUTE]["items"],
                         "命中一的按路由视图语义不得变化")

    # ---------- L10：同摘要异正文 ----------

    def test_same_digest_with_different_content_is_refused(self):
        """摘要与现行结论相同但正文不同的请求必须拒写；同摘要同正文仍必须幂等。"""
        import unittest.mock as mock
        import xiaoba_agentos.experience_workflow as workflow

        cand = self.candidate("TEST r17 L10 同摘要异正文")
        task_a = self.task_with_delivery("r17-l10-a", route_id=self.ROUTE)
        hit_a = self.register_hit(cand, route_id=self.ROUTE)
        task_b = self.task_with_delivery("r17-l10-b", route_id=self.OTHER_ROUTE)
        hit_b = self.register_hit(cand, route_id=self.OTHER_ROUTE)
        before = self.snapshot([cand])
        written = self.assert_submitted(
            cand, "r17-l10-hit1.json",
            self.raw_disposition(hit_a, cand, judgment="pending", route_id=self.ROUTE,
                                 delivery_event_id=task_a["receipt"]["event_id"],
                                 reason="TEST 独立验收：r17 L10 命中一新格式现行结论"),
            before)
        legacy = self.legacy_judgment(cand, hit_b, route_id=self.OTHER_ROUTE,
                                      task_id=task_b["task_id"],
                                      reason="TEST 独立验收：r17 L10 命中二旧格式现行结论")
        self.assertEqual([legacy["disposition_id"]],
                         self.history_ids(self.hit_row(cand, route_id=self.OTHER_ROUTE)))

        forced_new = "TEST 独立验收：r17 L10 强制与命中一同摘要的异正文"
        forced_legacy = "TEST 独立验收：r17 L10 强制与命中二同摘要的异正文"
        mapping = {forced_new: written["disposition_id"],
                   forced_legacy: legacy["disposition_id"]}
        real_digest = workflow.digest

        def patched(value):
            if isinstance(value, dict) and value.get("reason") in mapping:
                return mapping[value["reason"]]
            return real_digest(value)

        raw_before = self.raw_disp(cand)
        with mock.patch.object(workflow, "digest", patched):
            baseline = self.snapshot([cand])
            self.assert_refused(
                cand, "r17-l10-forced-new.json",
                self.raw_disposition(hit_a, cand, judgment="pending", route_id=self.ROUTE,
                                     delivery_event_id=task_a["receipt"]["event_id"],
                                     revises=written["disposition_id"], reason=forced_new),
                baseline, "同摘要异正文必须拒写（新格式现行结论）")
            self.assert_refused(
                cand, "r17-l10-forced-legacy.json",
                self.raw_disposition(hit_b, cand, judgment="pending", route_id=self.OTHER_ROUTE,
                                     revises=legacy["disposition_id"], reason=forced_legacy,
                                     checked_by=self.LEGACY_BY),
                baseline, "同摘要异正文必须拒写（旧格式现行结论）")
            # 对照：同摘要同正文仍必须幂等。
            before = self.snapshot([cand])
            code, replay = self.advise(
                "r17-l10-control-new.json",
                self.raw_disposition(hit_a, cand, judgment="pending", route_id=self.ROUTE,
                                     delivery_event_id=task_a["receipt"]["event_id"],
                                     reason="TEST 独立验收：r17 L10 命中一新格式现行结论"))
            after = self.snapshot([cand])
            self.assertEqual(0, code, replay)
            self.assertIs(True, replay.get("idempotent"), replay)
            self.assertEqual(written["disposition_id"], replay.get("disposition_id"), replay)
            self.assert_untouched(before, after)
            before = self.snapshot([cand])
            code, legacy_replay = self.advise(
                "r17-l10-control-legacy.json",
                self.same_as(hit_b, cand, legacy, route_id=self.OTHER_ROUTE))
            after = self.snapshot([cand])
            self.assertEqual(0, code, legacy_replay)
            self.assertIs(True, legacy_replay.get("idempotent"), legacy_replay)
            self.assertEqual(legacy["disposition_id"],
                             legacy_replay.get("disposition_id"), legacy_replay)
            self.assert_untouched(before, after)

        self.assertEqual(raw_before, self.raw_disp(cand), "原始载荷不得被改写")
        self.assertEqual([(written["event_id"], written["disposition_id"])],
                         self.chain_on(cand, self.ROUTE))
        self.assertEqual([(legacy["event_id"], legacy["disposition_id"])],
                         self.chain_on(cand, self.OTHER_ROUTE))
        self.assertEqual([], self.problem_ids(cand), "同摘要拒写不得留下诊断")


if __name__ == "__main__":
    unittest.main()
