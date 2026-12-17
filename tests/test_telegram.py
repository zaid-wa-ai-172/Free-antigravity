import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from antigravity_free import telegram_bridge as bridge
from antigravity_free import telegram_policy as policy
from antigravity_free import telegram_task as task


def update(update_id, owner=42, chat=42, kind="private", text="task", date=None):
    return {"update_id": update_id,
            "message": {"text": text, "date": int(time.time()) if date is None else date,
                        "from": {"id": owner, "is_bot": False}, "chat": {"type": kind, "id": chat}}}


class TelegramTests(unittest.TestCase):
    def test_poll_ignores_non_owner_groups_stale_and_duplicate_updates(self):
        token = "123:local_stub_only_1234567890"
        answer = Mock(return_value="reply " + token)
        responses = [[update(1, owner=111)], [update(2, kind="group")], [update(3, chat=99)],
                     [update(4, date=1)], [update(5, text=token)], None,
                     [update(6)], None, [update(6)], KeyboardInterrupt()]
        bot = Mock()
        bot.request.side_effect = responses
        with patch.object(bridge, "Bot", return_value=bot), patch.dict(os.environ, {
            bridge.TOKEN_ENV: token, bridge.OWNER_ENV: "42",
        }, clear=True):
            self.assertEqual(bridge.serve(answer), 0)
        answer.assert_called_once_with("task")
        sent = [c.kwargs for c in bot.request.call_args_list if c.args == ("sendMessage",)]
        self.assertEqual(len(sent), 2)
        self.assertTrue(all(value["chat_id"] == 42 for value in sent))
        self.assertEqual(sent[1]["text"], "reply [redacted]")
        self.assertNotIn(token, str(bot.request.call_args_list))
        self.assertEqual(bot.request.call_args_list[-1].kwargs["offset"], 7)

    def test_required_owner_stops_before_connecting(self):
        with patch.object(bridge, "Bot") as bot, patch.dict(os.environ, {
            bridge.TOKEN_ENV: "123:local_stub_only_1234567890",
        }, clear=True):
            self.assertEqual(bridge.serve(Mock()), 2)
            bot.assert_not_called()

    def test_workspace_rejects_home_and_link(self):
        with self.assertRaises(ValueError):
            task.workspace_root(str(Path.home()))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            if os.name != "nt":
                (root / "link").symlink_to(Path.home(), target_is_directory=True)
                with self.assertRaises(ValueError):
                    task.verify_workspace(root)

    def test_tool_policy_filters_and_checks_full_stream_before_releasing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            guard = policy.ToolPolicy(root, root, "codex")
            payload = {"tools": [{"function": {"name": "apply_patch"}}, {"function": {"name": "web"}}]}
            guard.select(payload)
            self.assertEqual(payload["tools"], [{"function": {"name": "apply_patch"}}])
            patch_text = "*** Begin Patch\n*** Add File: a.txt\n+ok\n*** End Patch"
            guard.allow("apply_patch", json.dumps({"input": patch_text}))
            with self.assertRaises(policy.DeniedTool):
                guard.allow("apply_patch", json.dumps({"input": patch_text.replace("a.txt", "../outside.txt")}))
            chunks = [{"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"name": "exec_command", "arguments": '{"cmd":"ls'}},
            ]}}]}, {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"arguments": ';touch should-not-run"}'}},
            ]}}]}]
            with self.assertRaises(policy.DeniedTool):
                next(guard.stream(iter(chunks)))
            agy = policy.ToolPolicy(root, root, "antigravity")
            agy.allow("write_file", json.dumps({"Path": str(root / "a.txt"), "Content": "ok"}))
            with self.assertRaises(policy.DeniedTool):
                agy.allow("read_file", json.dumps({"Path": str(root.parent / "outside.txt")}))
