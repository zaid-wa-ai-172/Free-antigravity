"""Local two-turn Chat Completions stub for the end-to-end test."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

AGY_TOOL = "run_command"
AGY_CMD = "echo hello-from-antigravity"


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    requests = []

    def log_message(self, *args):
        pass

    def _json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._json(200, {"object": "list", "data": [{"id": "stub-model"}]})

    def _script(self, body):
        messages = body.get("messages") or []
        tool_output = [
            m.get("content") for m in messages if m.get("role") == "tool"
        ]
        if tool_output:
            return {"kind": "text", "text": "tool said: %s" % tool_output[-1].strip()}
        args = {"CommandLine": AGY_CMD, "toolSummary": "echo a test line",
                "WaitMsBeforeAsync": 10000, "IsDaemon": False}
        return {"kind": "call", "name": AGY_TOOL, "arguments": args}

    def _chunks(self, script, body):
        model = body.get("model")
        base = {"id": "chatcmpl-stub", "object": "chat.completion.chunk", "model": model}
        if script["kind"] == "text":
            return [
                dict(base, choices=[{"delta": {"content": "tool said: "}}]),
                dict(base, choices=[{"delta": {"content": script["text"][11:]}}]),
                dict(base, choices=[{"delta": {}, "finish_reason": "stop"}]),
                dict(base, choices=[], usage={"prompt_tokens": 100,
                                              "completion_tokens": 12,
                                              "total_tokens": 112}),
            ]
        arguments = json.dumps(script["arguments"])
        half = len(arguments) // 2
        return [
            dict(base, choices=[{"delta": {"tool_calls": [{
                "index": 0, "id": "call_stub_1", "type": "function",
                "function": {"name": script["name"], "arguments": ""}}]}}]),
            dict(base, choices=[{"delta": {"tool_calls": [{
                "index": 0, "function": {"arguments": arguments[:half]}}]}}]),
            dict(base, choices=[{"delta": {"tool_calls": [{
                "index": 0, "function": {"arguments": arguments[half:]}}]}}]),
            dict(base, choices=[{"delta": {}, "finish_reason": "tool_calls"}]),
            dict(base, choices=[], usage={"prompt_tokens": 200,
                                          "completion_tokens": 20,
                                          "total_tokens": 220}),
        ]

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        _Handler.requests.append(body)
        script = self._script(body)
        chunks = self._chunks(script, body)

        if not body.get("stream"):
            if script["kind"] == "text":
                message = {"role": "assistant", "content": script["text"]}
                finish = "stop"
            else:
                message = {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "call_stub_1", "type": "function",
                    "function": {"name": script["name"],
                                 "arguments": json.dumps(script["arguments"])}}]}
                finish = "tool_calls"
            self._json(200, {"id": "chatcmpl-stub", "object": "chat.completion",
                             "model": body.get("model"),
                             "choices": [{"index": 0, "message": message,
                                          "finish_reason": finish}],
                             "usage": {"prompt_tokens": 10, "completion_tokens": 5,
                                       "total_tokens": 15}})
            return

        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()
        for chunk in chunks:
            data = ("data: %s\n\n" % json.dumps(chunk)).encode()
            self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
            self.wfile.flush()
        done = b"data: [DONE]\n\n"
        self.wfile.write(b"%x\r\n%s\r\n" % (len(done), done))
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()


def start(port=8799):
    server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


if __name__ == "__main__":
    import sys
    import time

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8799
    print("stub chat backend on 127.0.0.1:%d" % port, flush=True)
    server = start(port)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        server.shutdown()
