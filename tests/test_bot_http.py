"""Bot API transport test: real HTTP against a local stub server."""

from __future__ import annotations

import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from antigravity_free import telegram_bridge as bridge  # noqa: E402

TOKEN = "123:local_stub_only_1234567890"


class _Handler(BaseHTTPRequestHandler):
    calls = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        type(self).calls.append((self.path, body))
        if self.path.endswith("/getMe"):
            result = {"username": "testbot", "id": 7, "is_bot": True}
        elif self.path.endswith("/sendMessage"):
            result = {"message_id": 11}
        elif self.path.endswith("/getFile"):
            result = {"file_path": "files/1.ogg"}
        else:
            result = True
        payload = json.dumps({"ok": True, "result": result}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        type(self).calls.append((self.path, None))
        payload = b"audio-bytes"
        self.send_response(200)
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class BotHttpTests(unittest.TestCase):
    def setUp(self):
        _Handler.calls = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.bot = bridge.Bot(TOKEN)
        self.bot._url = "http://127.0.0.1:%d/bot%s/" % (self.server.server_port, TOKEN)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_requests_and_file_download_use_the_bot_api_shapes(self):
        self.assertEqual(self.bot.request("getMe")["username"], "testbot")
        self.assertEqual(self.bot.request("sendMessage", chat_id=42, text="hi")["message_id"], 11)
        self.assertEqual(self.bot.download("file-id"), b"audio-bytes")
        paths = [path for path, _ in _Handler.calls]
        self.assertEqual(paths[0], "/bot%s/getMe" % TOKEN)
        self.assertEqual(paths[1], "/bot%s/sendMessage" % TOKEN)
        self.assertEqual(paths[2], "/bot%s/getFile" % TOKEN)
        self.assertEqual(paths[3], "/file/bot%s/files/1.ogg" % TOKEN)
        self.assertEqual(_Handler.calls[1][1], {"chat_id": 42, "text": "hi"})
