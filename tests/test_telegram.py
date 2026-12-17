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
from antigravity_free import telegram_voice

TOKEN = "123:local_stub_only_1234567890"


def update(update_id, owner=42, chat=42, kind="private", text="task", date=None,
           reply_to=None, extra=None, thread=None):
    message = {"text": text, "date": int(time.time()) + 1 if date is None else date,
               "from": {"id": owner, "is_bot": False}, "chat": {"type": kind, "id": chat},
               "message_id": update_id}
    if reply_to is not None:
        message["reply_to_message"] = {"message_id": reply_to, "from": {"id": 7, "is_bot": True}}
    if thread is not None:
        message["message_thread_id"] = thread
    if extra:
        message.update(extra)
    return {"update_id": update_id, "message": message}


class FakeBot:
    def __init__(self, batches, username="testbot"):
        self.batches = list(batches)
        self.username = username
        self.calls = []
        self.next_id = 500

    def request(self, method, **body):
        self.calls.append((method, body))
        if method == "getMe":
            return {"username": self.username, "id": 7, "is_bot": True}
        if method == "getUpdates":
            if not self.batches:
                raise KeyboardInterrupt()
            batch = self.batches.pop(0)
            if isinstance(batch, Exception):
                raise batch
            return batch
        if method == "sendMessage":
            self.next_id += 1
            return {"message_id": self.next_id}
        if method in ("editMessageText", "deleteMessage"):
            return True
        if method == "getFile":
            return {"file_path": "files/1.ogg"}
        raise AssertionError(method)

    def download(self, file_id):
        return b"voice-bytes"

    def sent(self):
        return [body["text"] for name, body in self.calls if name == "sendMessage"]

    def edited(self):
        return [body["text"] for name, body in self.calls if name == "editMessageText"]


def make_bridge(batches, answer=None, chats=None, workspace=None, inline=True):
    config = bridge.Config(token=TOKEN, owner=42, label="antigravity-free",
                           workspace=workspace, allowed_chats=set(chats or ()), inline=inline)
    config.state_dir = Path(tempfile.mkdtemp())
    bot = FakeBot(batches)
    fake = bridge.Bridge(answer or (lambda prompt, cancel: "done"), config)
    fake.bot = bot
    fake.started_at = int(time.time()) - 5
    return fake, bot


class TelegramTests(unittest.TestCase):
    def test_owner_only_and_group_allowlist(self):
        seen = []
        fake, bot = make_bridge(
            [[update(1, owner=111)], [update(2, kind="group", chat=99)],
             [update(3, chat=99)], [update(4, date=1)],
             [update(5, kind="group", chat=77, text="@testbot hi")],
             [update(6)]],
            answer=lambda prompt, cancel: seen.append(prompt) or "ok", chats=[77])
        self.assertEqual(fake.serve(), 0)
        self.assertEqual(seen, ["hi", "task"])
        self.assertEqual([body["chat_id"] for name, body in bot.calls if name == "sendMessage"],
                         [77, 42])

    def test_forwards_and_other_chat_types_are_ignored(self):
        seen = []
        fake, _ = make_bridge(
            [[update(1, extra={"forward_origin": {"type": "user"}})],
             [update(2, kind="channel", chat=5)],
             [update(3)]],
            answer=lambda prompt, cancel: seen.append(prompt) or "ok")
        fake.serve()
        self.assertEqual(seen, ["task"])

    def test_group_reply_to_bot_counts_as_addressed(self):
        seen = []
        fake, _ = make_bridge([[update(1, kind="group", chat=77, text="continue", reply_to=3)]],
                              answer=lambda prompt, cancel: seen.append(prompt) or "ok", chats=[77])
        fake.serve()
        self.assertEqual(seen, ["continue"])

    def test_token_in_message_is_refused(self):
        seen = []
        fake, bot = make_bridge([[update(1, text="my token " + TOKEN)]],
                                answer=lambda prompt, cancel: seen.append(prompt) or "ok")
        fake.serve()
        self.assertEqual(seen, [])
        self.assertTrue(any("Do not send the bot token" in text for text in bot.sent()))

    def test_history_is_sent_with_the_next_task(self):
        prompts = []

        def answer(prompt, cancel):
            prompts.append(prompt)
            return "first answer"

        fake, _ = make_bridge([[update(1, text="add a test")], [update(2, text="now run it")]],
                              answer=answer)
        fake.serve()
        self.assertEqual(prompts[0], "add a test")
        self.assertIn("User: add a test", prompts[1])
        self.assertIn("Assistant: first answer", prompts[1])
        self.assertIn("New request:\nnow run it", prompts[1])

    def test_reply_to_older_answer_keeps_its_own_conversation(self):
        prompts = []

        def answer(prompt, cancel):
            prompts.append(prompt)
            return "answer %d" % len(prompts)

        fake, _ = make_bridge([[update(1, text="one")], [update(2, text="/new")],
                               [update(3, text="two")],
                               [update(4, text="back to one", reply_to=501)]], answer=answer)
        fake.serve()
        self.assertNotIn("User: two", prompts[2])
        self.assertIn("User: one", prompts[2])

    def test_stats_new_and_clear(self):
        fake, bot = make_bridge([[update(1, text="work")], [update(2, text="/stats")],
                                 [update(3, text="/new")], [update(4, text="/clear")]])
        fake.serve()
        texts = bot.sent()
        self.assertTrue(any("Stats" in text and "Conversations: 1" in text for text in texts))
        self.assertTrue(any("Started a new conversation" in text for text in texts))
        self.assertTrue(any("Cleared. Started a new conversation." in text for text in texts))
        self.assertEqual(fake.store.stats("42")["conversations"], 0)
        deleted = [body["message_id"] for name, body in bot.calls if name == "deleteMessage"]
        self.assertIn(4, deleted)

    def test_stop_cancels_the_running_task(self):
        state = {}

        def answer(prompt, cancel):
            state["cancel"] = cancel
            fake.stop(42, "99", None, None)
            return "finished anyway"

        fake, bot = make_bridge([[update(1, text="long job")]], answer=answer)
        fake.serve()
        self.assertTrue(state["cancel"].is_set())
        self.assertTrue(any("Stopped." in text for text in bot.edited()))

    def test_reply_to_the_status_message_stops_that_job(self):
        fake, _ = make_bridge([])
        job = bridge.Job(message_id="10", chat_id=42)
        job.status_message_id = "11"
        fake.jobs["10"] = job
        fake.jobs["11"] = job
        fake.stop(42, "99", None, "11")
        self.assertTrue(job.cancel.is_set())

    def test_voice_note_is_transcribed_then_run(self):
        seen = []
        voice = {"voice": {"file_id": "abc", "mime_type": "audio/ogg", "file_size": 10}}
        fake, bot = make_bridge([[update(1, text="", extra=voice)]],
                                answer=lambda prompt, cancel: seen.append(prompt) or "ok")
        with patch.object(telegram_voice, "transcribe", return_value="fix the failing test"):
            fake.serve()
        self.assertEqual(seen, ["fix the failing test"])
        self.assertTrue(any("Transcribing voice note" in text for text in bot.edited()))

    def test_voice_disabled_says_so(self):
        voice = {"voice": {"file_id": "abc", "mime_type": "audio/ogg", "file_size": 10}}
        fake, bot = make_bridge([[update(1, text="", extra=voice)], [update(2, text="/help")]])
        fake.serve()
        self.assertTrue(any("Voice notes are disabled" in text for text in bot.edited()))

    def test_attachment_is_saved_in_the_workspace(self):
        workspace = Path(tempfile.mkdtemp()).resolve()
        seen = []
        doc = {"document": {"file_id": "doc1", "file_name": "notes.md", "file_size": 12}}
        fake, bot = make_bridge([[update(1, text="summarise this", extra=doc)]],
                                answer=lambda prompt, cancel: seen.append(prompt) or "ok",
                                workspace=workspace)
        fake.serve()
        saved = list((workspace / "telegram-inbox").glob("*-notes.md"))
        self.assertEqual(len(saved), 1)
        self.assertIn("telegram-inbox/", seen[0])
        self.assertIn("summarise this", seen[0])

    def test_rejected_attachment_type_is_reported(self):
        workspace = Path(tempfile.mkdtemp()).resolve()
        seen = []
        doc = {"document": {"file_id": "doc2", "file_name": "setup.exe", "file_size": 12}}
        fake, bot = make_bridge([[update(1, text="", extra=doc)]],
                                answer=lambda prompt, cancel: seen.append(prompt) or "ok",
                                workspace=workspace)
        fake.serve()
        self.assertEqual(seen, [])
        self.assertTrue(any("not accepted" in text for text in bot.edited()))

    def test_required_owner_stops_before_connecting(self):
        with patch.object(bridge, "Bot") as bot, patch.dict(os.environ, {
            bridge.TOKEN_ENV: TOKEN,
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

    def test_task_cancellation_kills_the_process(self):
        import subprocess
        import sys
        import threading
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(task.TaskCancelled):
            task._run_process([sys.executable, "-c", "import time; time.sleep(30)"], "", {},
                              cancel=cancel)


class RunTaskTests(unittest.TestCase):
    def test_run_task_runs_the_configured_process(self):
        if os.name == "nt":
            self.skipTest("needs a POSIX shell")
        root = Path(tempfile.mkdtemp()).resolve()
        (root / "a.txt").write_text("x")
        binary = Path(tempfile.mkdtemp()) / "fakecli"
        binary.write_text("#!/bin/sh\ncat >/dev/null\necho '{\"ok\":true}'\n")
        binary.chmod(0o755)
        runner = task.NativeGuardrails(root, binary)

        class Handle:
            server_port = 1

            def shutdown(self):
                pass

            def server_close(self):
                pass

        def configure(runtime, port, isolated, prompt):
            return ["--flag"], {}, prompt, lambda out: out.strip()

        out = task.run_task(runner, lambda: Handle(), configure, "hello")
        self.assertEqual(out, '{"ok":true}')
