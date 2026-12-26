"""Sentences the v1.6.5 docs must keep, because no other test reads them.

The round-20 review found three operator-facing errors in OPERATIONS.md that
the full test suite could not notice (a wrong version, a missing fallback, an
ambiguous standby rule). These lines pin the corrected wording of each rule.
"""
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]


def read(relative):
    return (PROJECT / relative).read_text(encoding="utf-8")


class ReleaseDocsContractTest(unittest.TestCase):
    def test_operations_keeps_the_corrected_rules(self):
        text = read("docs/OPERATIONS.md")
        self.assertIn("策略进化已于 2026-10-11 退役（v1.6.4 起代码移除）", text)
        self.assertNotIn("v1.6.5 起代码移除", text)
        self.assertIn("移不进废纸篓时", text)
        self.assertIn("绝不会悄悄删掉", text)
        self.assertIn("缺省 300 秒，是连续无进展窗口", text)
        self.assertIn("没有默认审查节点", text)
        self.assertNotIn("连续300秒无实际进展或明确外部故障才允许按条件备用接替", text)

    def test_probe_failure_rule_is_the_same_everywhere(self):
        # 2026-11-02: current docs no longer describe a fixed standby cover.
        # The historical release note still records the old probe rule.
        self.assertIn("不论原因", read("docs/RELEASE_V1.6.5.md"))
        for relative in ("docs/STANDBY_POLICY.md", "docs/OPERATIONS.md",
                         ".agents/skills/xiaoba-agentos/SKILL.md"):
            with self.subTest(document=relative):
                self.assertIn("没有默认审查节点", read(relative))
                self.assertNotIn("qoder_review", read(relative))

    def test_entry_skill_does_not_require_both_primaries_to_open_intake(self):
        skill = read(".agents/skills/xiaoba-agentos/SKILL.md")
        self.assertNotIn("两个后台真实探针均通过，才报告可接单", skill)
        self.assertIn("不发真实探针", skill)

    def test_recovery_note_and_generator_use_manual_pool_testing(self):
        expected = "上班不发真实探针，节点要由用户在 Agent 池手动测试"
        for relative in ("docs/second_brain/v152_extra_nodes.json", "scripts/build_second_brain.py"):
            with self.subTest(document=relative):
                text = read(relative)
                self.assertIn(expected, text)
                self.assertNotIn("真实健康标记" + "探针", text)

    def test_release_note_uses_history_release_date_and_scope(self):
        text = read("docs/RELEASE_V1.6.7.md")
        self.assertIn("基线为已上线 v1.6.6（2026-11-02）", text)
        self.assertIn("只修 v1.6.6 发现的问题，并补上冻结任务放弃和排队取消的收口操作", text)

    def test_entry_skill_links_shared_collaboration_skill_and_pool_b20_scope(self):
        candidates = [PROJECT / ".agents/skills/xiaoba-agentos/SKILL.md"]
        interface_copy = PROJECT.parent / "interface/SKILL.md"
        if interface_copy.is_file():
            candidates.append(interface_copy)
        for path in candidates:
            with self.subTest(path=str(path)):
                skill = path.read_text(encoding="utf-8")
                self.assertNotIn("agentos/skills/collaboration-core/SKILL.md", skill)
                self.assertIn("/Users/suzhizhou/Documents/私人助理/skills/collaboration-core/SKILL.md", skill)
                self.assertIn("链坏停派仅针对双 Agent 任务，不阻断日常直办", skill)
                self.assertNotIn("为 AGY/DSH 分别分工", skill)
                self.assertIn("按 Agent 池开启并就绪的协作节点分别分工", skill)
                self.assertIn("唯一十条", skill)
                self.assertIn("九项复盘补遗", skill)


if __name__ == "__main__":
    unittest.main()
