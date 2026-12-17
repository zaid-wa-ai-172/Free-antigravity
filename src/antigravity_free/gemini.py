"""Translate the Gemini API into Chat Completions, for Antigravity CLI.

Antigravity CLI (`agy`) talks to a Gemini-compatible endpoint when
`modelProvider` is `gemini`, sending `POST /v1beta/models/<id>:generateContent`
and `:streamGenerateContent`. This module converts those calls to the Chat
Completions requests every free-tier or local backend understands, and converts
the replies back into Gemini responses.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote

FINISH_REASONS = {
    "stop": "STOP",
    "length": "MAX_TOKENS",
    "tool_calls": "STOP",
    "function_call": "STOP",
    "content_filter": "SAFETY",
}

_TOOL_NAME = re.compile(r"[^A-Za-z0-9_.-]+")


def parse_path(path: str) -> Tuple[Optional[str], Optional[str], bool]:
    """Return (model_id, method, stream) for a Gemini API path."""
    route = path.split("?")[0]
    if not route.startswith(("/v1beta/models/", "/v1/models/")):
        return None, None, False
    tail = unquote(route.split("/models/", 1)[1])
    if ":" not in tail:
        return tail or None, None, False
    model_id, _, method = tail.rpartition(":")
    if model_id.startswith("models/"):
        model_id = model_id[len("models/"):]
    return model_id or None, method, method == "streamGenerateContent"


def _tool_name(name: str) -> str:
    return _TOOL_NAME.sub("_", name or "")[:64] or "tool"


@dataclass
class CallIds:
    """Gemini has no call ids, so they are rebuilt deterministically per turn."""

    pending: Dict[str, List[str]] = field(default_factory=dict)
    counter: int = 0

    def issue(self, name: str) -> str:
        self.counter += 1
        call_id = "call_%d" % self.counter
        self.pending.setdefault(name, []).append(call_id)
        return call_id

    def take(self, name: str) -> str:
        queue = self.pending.get(name) or []
        if queue:
            return queue.pop(0)
        return self.issue(name)


def _parts_text(parts: Any) -> str:
    out = []
    for part in parts or []:
        if isinstance(part, dict) and isinstance(part.get("text"), str):
            out.append(part["text"])
    return "".join(out)


def _convert_contents(contents: Any) -> Tuple[List[Dict[str, Any]], CallIds]:
    messages: List[Dict[str, Any]] = []
    ids = CallIds()
    for item in contents or []:
        if not isinstance(item, dict):
            continue
        role = item.get("role") or "user"
        parts = item.get("parts") or []
        texts: List[str] = []
        images: List[Dict[str, Any]] = []
        calls: List[Dict[str, Any]] = []
        results: List[Dict[str, Any]] = []
        for part in parts:
            if not isinstance(part, dict):
                continue
            if isinstance(part.get("text"), str):
                texts.append(part["text"])
            elif isinstance(part.get("functionCall"), dict):
                call = part["functionCall"]
                name = _tool_name(call.get("name") or "")
                calls.append(
                    {
                        "id": ids.issue(name),
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": json.dumps(call.get("args") or {}),
                        },
                    }
                )
            elif isinstance(part.get("functionResponse"), dict):
                response = part["functionResponse"]
                name = _tool_name(response.get("name") or "")
                payload = response.get("response")
                text = payload if isinstance(payload, str) else json.dumps(payload)
                results.append(
                    {"role": "tool", "tool_call_id": ids.take(name), "content": text}
                )
            elif isinstance(part.get("inlineData"), dict):
                inline = part["inlineData"]
                mime = inline.get("mimeType") or "image/png"
                data = inline.get("data") or ""
                images.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:%s;base64,%s" % (mime, data)},
                    }
                )

        if calls:
            messages.append(
                {"role": "assistant", "content": _parts_text(parts) or None,
                 "tool_calls": calls}
            )
        if results:
            messages.extend(results)
        if texts or images:
            if images:
                content: Any = [{"type": "text", "text": "".join(texts)}] + images
            else:
                content = "".join(texts)
            messages.append(
                {"role": "assistant" if role == "model" else "user", "content": content}
            )
    return messages, ids


def build_chat_request(
    body: Dict[str, Any],
    *,
    model: str,
    reasoning_effort: Optional[str] = None,
    stream_usage: bool = True,
) -> Tuple[Dict[str, Any], CallIds]:
    messages, ids = _convert_contents(body.get("contents"))
    system = body.get("systemInstruction")
    system_text = _parts_text(system.get("parts")) if isinstance(system, dict) else ""
    if system_text:
        messages.insert(0, {"role": "system", "content": system_text})
    if not messages:
        raise ValueError("Gemini request has no contents")

    chat: Dict[str, Any] = {"model": model, "messages": messages, "stream": True}
    if stream_usage:
        chat["stream_options"] = {"include_usage": True}

    tools: List[Dict[str, Any]] = []
    for group in body.get("tools") or []:
        for declaration in (group or {}).get("functionDeclarations") or []:
            if not isinstance(declaration, dict):
                continue
            schema = declaration.get("parametersJsonSchema")
            if not isinstance(schema, dict):
                schema = declaration.get("parameters") or {
                    "type": "object", "properties": {}}
            schema = {key: value for key, value in schema.items() if key != "$schema"}
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": _tool_name(declaration.get("name") or ""),
                        "description": declaration.get("description") or "",
                        "parameters": schema,
                    },
                }
            )
    if tools:
        chat["tools"] = tools
        chat["tool_choice"] = "auto"

    config = body.get("generationConfig") or {}
    if config.get("maxOutputTokens"):
        chat["max_tokens"] = config["maxOutputTokens"]
    for source, target in (("temperature", "temperature"), ("topP", "top_p")):
        if config.get(source) is not None:
            chat[target] = config[source]
    if config.get("stopSequences"):
        chat["stop"] = config["stopSequences"]
    if reasoning_effort:
        chat["reasoning_effort"] = reasoning_effort
    return chat, ids


class GeminiReply:
    """Assemble a chat completion stream into Gemini response chunks."""

    def __init__(self, model: str) -> None:
        self.model = model
        self.text: List[str] = []
        self.calls: Dict[int, Dict[str, Any]] = {}
        self.finish_reason: Optional[str] = None
        self.usage: Dict[str, Any] = {}
        self.emitted = False

    def feed(self, chunk: Dict[str, Any]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        if chunk.get("usage"):
            usage = chunk["usage"]
            self.usage = {
                "promptTokenCount": usage.get("prompt_tokens") or 0,
                "candidatesTokenCount": usage.get("completion_tokens") or 0,
                "totalTokenCount": usage.get("total_tokens") or 0,
            }
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            text = delta.get("content")
            if isinstance(text, list):
                text = "".join(
                    part.get("text", "") for part in text if isinstance(part, dict))
            if text:
                self.text.append(text)
                out.append(self._chunk({"parts": [{"text": text}]}))
            for call in delta.get("tool_calls") or []:
                index = call.get("index", 0)
                record = self.calls.setdefault(
                    index, {"name": "", "arguments": []})
                name = (call.get("function") or {}).get("name")
                if name:
                    record["name"] = name
                fragment = (call.get("function") or {}).get("arguments")
                if fragment:
                    record["arguments"].append(fragment)
            if choice.get("finish_reason"):
                self.finish_reason = choice["finish_reason"]
        return out

    def _chunk(self, content: Dict[str, Any], *, finish: bool = False) -> Dict[str, Any]:
        candidate: Dict[str, Any] = {
            "content": dict(content, role="model"),
            "index": 0,
        }
        if finish:
            candidate["finishReason"] = FINISH_REASONS.get(
                self.finish_reason or "stop", "STOP")
        chunk: Dict[str, Any] = {"candidates": [candidate], "modelVersion": self.model}
        if finish and self.usage:
            chunk["usageMetadata"] = self.usage
        return chunk

    def tool_parts(self) -> List[Dict[str, Any]]:
        parts = []
        for index in sorted(self.calls):
            record = self.calls[index]
            try:
                args = json.loads("".join(record["arguments"]) or "{}")
            except json.JSONDecodeError:
                args = {}
            parts.append({"functionCall": {"name": record["name"], "args": args}})
        return parts

    def full_response(self) -> Dict[str, Any]:
        """The whole reply in one Gemini response, for non-streaming callers."""
        parts: List[Dict[str, Any]] = []
        if self.text:
            parts.append({"text": "".join(self.text)})
        parts.extend(self.tool_parts())
        if not parts:
            parts = [{"text": ""}]
        return self._chunk({"parts": parts}, finish=True)

    def stream_final(self) -> Dict[str, Any]:
        """The closing chunk: tool calls if any, plus finish reason and usage."""
        return self._chunk({"parts": self.tool_parts()}, finish=True)
