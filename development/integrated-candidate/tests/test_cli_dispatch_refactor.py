"""CLI delivery gates and task command routing, with synthetic inputs only."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from xiaoba_agentos import cli, delivery
from xiaoba_agentos.cli_groups.daily_ops import dispatch_daily_and_tasks
from xiaoba_agentos.cli_groups.memory_ops import dispatch_memory_and_review


class DispatchTests(unittest.TestCase):
    def test_all_delivery_paths_check_size_and_explicit_choice_before_submit(self):
        store = Mock()
        store.schema_status.return_value = {"ok": True}
        for command in ("intake", "memory-delivery-record", "task-delivery"):
            args = SimpleNamespace(command=command, delivery_receipt="input", receipt="input",
                                   prompt="test", message_id="test", submit=False,
                                   force_route=None, user_decision=False)
            intake = command == "intake"
            dispatch = dispatch_daily_and_tasks if intake else dispatch_memory_and_review
            with self.subTest(command=command), patch.object(cli, "Path") as path, \
                    patch.object(cli, "_print") as output, patch.object(delivery, "submit") as submit, \
                    patch.object(delivery, "legacy_request") as legacy:
                path.return_value.stat.return_value.st_size = 65537
                self.assertEqual(dispatch(cli, None, store, args), 1)
                path.return_value.read_text.assert_not_called()
                label = "delivery receipt" if intake else "receipt"
                self.assertEqual(output.call_args.args[0]["error"], f"{label} exceeds 64 KiB")
                path.return_value.stat.return_value.st_size = 65536
                path.return_value.read_text.return_value = "{}"
                self.assertEqual(dispatch(cli, None, store, args), 1)
                self.assertIn("--user-decision", output.call_args.args[0]["error"])
                legacy.assert_not_called()
                submit.assert_not_called()

    def test_cancel_does_not_require_a_freeze_hash(self):
        store = Mock()
        args = SimpleNamespace(command="task-cancel", task_id="test")
        with patch.object(cli, "_print") as output:
            self.assertEqual(dispatch_daily_and_tasks(cli, None, store, args), 0)
            store.cancel_task.assert_called_once_with("test")
            output.assert_called_once_with(store.cancel_task.return_value, True)
