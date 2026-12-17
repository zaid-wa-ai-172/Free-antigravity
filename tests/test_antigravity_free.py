"""Unit tests for the translation layer. Run with `python -m unittest`."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from antigravity_free import gemini, providers  # noqa: E402


def gemini_request(**overrides):
    body = {
        "systemInstruction": {"parts": [{"text": "be brief"}]},
        "contents": [
            {"role": "user", "parts": [{"text": "run the command"}]},
            {"role": "model", "parts": [{"functionCall": {
                "name": "run_command", "args": {"CommandLine": "echo hi"}}}]},
            {"role": "user", "parts": [{"functionResponse": {
                "name": "run_command", "response": {"output": "hi"}}}]},
        ],
        "tools": [{"functionDeclarations": [{
            "name": "run_command",
            "description": "run a command",
            "parametersJsonSchema": {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "type": "object",
                "properties": {"CommandLine": {"type": "string"}},
                "required": ["CommandLine"],
            },
        }]}],
        "generationConfig": {"maxOutputTokens": 4096,
                             "thinkingConfig": {"thinkingBudget": 0}},
    }
    body.update(overrides)
    return body


class GeminiTests(unittest.TestCase):
    def test_parse_path(self):
        self.assertEqual(
            gemini.parse_path("/v1beta/models/models/mystub:streamGenerateContent?alt=sse"),
            ("mystub", "streamGenerateContent", True))
        self.assertEqual(
            gemini.parse_path("/v1beta/models/groq/llama-3.3-70b:generateContent"),
            ("groq/llama-3.3-70b", "generateContent", False))

    def test_messages_and_system(self):
        chat, _ = gemini.build_chat_request(gemini_request(), model="m")
        messages = chat["messages"]
        self.assertEqual(messages[0], {"role": "system", "content": "be brief"})
        self.assertEqual(messages[1], {"role": "user", "content": "run the command"})
        self.assertEqual(messages[2]["role"], "assistant")
        self.assertEqual(messages[2]["tool_calls"][0]["function"]["name"], "run_command")
        self.assertEqual(messages[3]["role"], "tool")
        self.assertEqual(messages[3]["content"], '{"output": "hi"}')

    def test_call_ids_pair_up(self):
        chat, _ = gemini.build_chat_request(gemini_request(), model="m")
        call_id = chat["messages"][2]["tool_calls"][0]["id"]
        self.assertEqual(chat["messages"][3]["tool_call_id"], call_id)

    def test_tools_strip_schema_key(self):
        chat, _ = gemini.build_chat_request(gemini_request(), model="m")
        params = chat["tools"][0]["function"]["parameters"]
        self.assertNotIn("$schema", params)
        self.assertEqual(params["required"], ["CommandLine"])

    def test_generation_config(self):
        chat, _ = gemini.build_chat_request(gemini_request(), model="m")
        self.assertEqual(chat["max_tokens"], 4096)
        self.assertTrue(chat["stream"])
        self.assertEqual(chat["tool_choice"], "auto")

    def test_inline_image(self):
        body = gemini_request(contents=[{"role": "user", "parts": [
            {"text": "look"}, {"inlineData": {"mimeType": "image/png", "data": "AAA"}}]}])
        chat, _ = gemini.build_chat_request(body, model="m")
        content = chat["messages"][-1]["content"]
        self.assertEqual(content[1]["image_url"]["url"], "data:image/png;base64,AAA")

    def test_reply_streams_text_then_finishes(self):
        reply = gemini.GeminiReply("m")
        pieces = reply.feed({"choices": [{"delta": {"content": "hello"}}]})
        self.assertEqual(pieces[0]["candidates"][0]["content"]["parts"][0]["text"],
                         "hello")
        final = reply.stream_final()
        self.assertEqual(final["candidates"][0]["finishReason"], "STOP")
        self.assertNotIn("text", json.dumps(final["candidates"][0]["content"]))

    def test_reply_rebuilds_function_calls(self):
        reply = gemini.GeminiReply("m")
        list(reply.feed({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"name": "run_command", "arguments": '{"a"'}}]}}]}))
        list(reply.feed({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": ': 1}'}}]}}]}))
        final = reply.stream_final()
        part = final["candidates"][0]["content"]["parts"][0]
        self.assertEqual(part["functionCall"], {"name": "run_command", "args": {"a": 1}})

    def test_full_response_carries_text_and_usage(self):
        reply = gemini.GeminiReply("m")
        list(reply.feed({"choices": [{"delta": {"content": "done"},
                                      "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": 9, "completion_tokens": 2,
                                   "total_tokens": 11}}))
        body = reply.full_response()
        self.assertEqual(body["candidates"][0]["content"]["parts"][0]["text"], "done")
        self.assertEqual(body["usageMetadata"]["totalTokenCount"], 11)


class ProviderTests(unittest.TestCase):
    def test_slug_routing(self):
        self.assertEqual(providers.split_model_slug("groq/llama-3.3-70b-versatile"),
                         ("groq", "llama-3.3-70b-versatile"))
        self.assertEqual(providers.split_model_slug("generic-model"), (None, "generic-model"))
        self.assertEqual(providers.split_model_slug("unknown/model"), (None, "unknown/model"))

    def test_every_provider_has_a_base_url(self):
        for provider in providers.PROVIDERS.values():
            self.assertTrue(provider.base_url.startswith("http"))


if __name__ == "__main__":
    unittest.main()
