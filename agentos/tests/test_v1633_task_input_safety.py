"""M08 phase one: synthetic-only tests of the new-task input boundary."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from xiaoba_agentos.store import EventStore
from xiaoba_agentos.task_context import (
    SensitiveTaskInputError,
    freeze_context,
    render_context,
    validate_task_input,
)


class TaskInputSafetyTest(unittest.TestCase):
    def test_normal_audit_language_and_documentation_placeholders_are_allowed(self):
        examples = (
            "请核对授权、密钥箱和账号配置。不要读取任何凭据。",
            "Authorization: Bearer <token>",
            "样式说明：Authorization: Bearer YOUR_ACCESS_TOKEN",
            "请解释 password: (由用户填写) 这个配置项。",
            "手册中可显示 -----BEGIN PRIVATE KEY----- 标记名称，但不显示内容。",
        )
        for sample in examples:
            validate_task_input(sample, context=sample)
            context = freeze_context(sample)
            self.assertEqual(context["text"], sample)
            self.assertEqual(context["sha256"], hashlib.sha256(sample.encode("utf-8")).hexdigest())

    def test_rejection_details_do_not_include_source_text(self):
        sample = "Synthetic classifier input; contains no authentic material."
        with patch("xiaoba_agentos.task_context._looks_like_task_credential", side_effect=lambda s: s == sample):
            for field, prompt, context in (("prompt", sample, ""), ("context", "普通说明", sample)):
                with self.subTest(field=field), self.assertRaises(SensitiveTaskInputError) as caught:
                    validate_task_input(prompt, context=context)
                self.assertEqual(caught.exception.code, "sensitive_task_input")
                self.assertEqual(caught.exception.field, field)
                self.assertNotIn(sample, str(caught.exception))
                self.assertNotIn(sample, repr(caught.exception))

    def test_low_level_submit_rejects_each_raw_input_surface_before_opening_sqlite(self):
        sample = "Harmless classifier sentinel."
        cases = (
            ("prompt", sample, None),
            ("prompt", "普通正文", {"prompt": sample}),
            ("context", "普通正文", {"task_context": sample}),
            ("context", "普通正文", {"task_context": {"version": 1, "text": sample}}),
        )
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "runtime" / "test.sqlite3"
            store = EventStore(db)
            with patch.object(store, "connect", side_effect=AssertionError("must reject before opening SQLite")) as connect, \
                    patch("xiaoba_agentos.task_context._looks_like_task_credential", side_effect=lambda s: s == sample):
                for field, prompt, snapshot in cases:
                    with self.subTest(field=field), self.assertRaises(SensitiveTaskInputError) as caught:
                        store.submit(prompt, 1, snapshot=snapshot)
                    self.assertEqual(caught.exception.field, field)
                    self.assertNotIn(sample, str(caught.exception))
                connect.assert_not_called()
            self.assertFalse(db.parent.exists())

    def test_audit_snapshot_and_idempotent_replay_keep_exact_input_and_hash(self):
        prompt = "技术审计：核对配置授权和权限边界。"
        text = "普通上下文：只读检查、在临时目录运行测试。"
        snap = {"prompt": prompt, "task_context": freeze_context(text),
                "task_purpose": "technical_audit", "needs_review": True}
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(Path(directory) / "test.sqlite3")
            store.initialize()
            first = store.submit(prompt, 1, snapshot=snap, idempotency_key="synthetic-audit")
            repeat = {**snap, "task_context": freeze_context(text)}
            self.assertEqual(store.submit(prompt, 1, snapshot=repeat, idempotency_key="synthetic-audit"), first)
            row = store.get_task(first)
            actual = row["execution_snapshot_json"]
            self.assertEqual(json.loads(actual), snap)
            self.assertEqual(row["execution_snapshot_hash"], hashlib.sha256(actual.encode("utf-8")).hexdigest())
            self.assertIn(text, render_context(snap["task_context"]))

    def test_task_readback_does_not_reclassify_existing_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(Path(directory) / "test.sqlite3")
            store.initialize()
            task_id = store.submit("普通旧任务", 1)
            with patch("xiaoba_agentos.task_context._looks_like_task_credential",
                       side_effect=AssertionError("history read must not classify or migrate data")):
                self.assertEqual(store.get_task(task_id)["prompt"], "普通旧任务")
