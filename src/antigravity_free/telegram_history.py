"""Per-chat conversation history for the Telegram bridge.

One small JSON file per state directory. Every write is atomic, every read is
bounded, and nothing outside the chat ids the bot already accepts is stored.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

MAX_CONVERSATIONS = 20
MAX_TURNS = 40
MAX_TURN_CHARS = 4000
MAX_CONTEXT_CHARS = 6000


class HistoryStore:
    """Conversations, their turns, and which message belongs to which conversation."""

    def __init__(self, path: Path, max_turns: int = MAX_TURNS, max_context_chars: int = MAX_CONTEXT_CHARS):
        self.path = Path(path)
        self.max_turns = max(2, int(max_turns))
        self.max_context_chars = max(200, int(max_context_chars))
        self._lock = threading.Lock()
        self._data = self._load()

    # -- storage ---------------------------------------------------------
    def _load(self) -> Dict[str, object]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return {"version": 1, "chats": {}}
        try:
            data = json.loads(raw)
        except ValueError:
            return {"version": 1, "chats": {}}
        if not isinstance(data, dict) or not isinstance(data.get("chats"), dict):
            return {"version": 1, "chats": {}}
        return data

    def _save(self) -> None:
        payload = json.dumps(self._data, ensure_ascii=False, separators=(",", ":"))
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=str(self.path.parent), delete=False
            ) as handle:
                handle.write(payload)
                temp = handle.name
            os.replace(temp, self.path)
        except OSError:
            pass

    # -- chat records ----------------------------------------------------
    def _chat(self, chat_id: str) -> Dict[str, object]:
        chats = self._data.setdefault("chats", {})
        chat = chats.get(chat_id)
        if not isinstance(chat, dict):
            chat = {"active": None, "conversations": {}, "messages": {}}
            chats[chat_id] = chat
        chat.setdefault("active", None)
        chat.setdefault("conversations", {})
        chat.setdefault("messages", {})
        return chat

    def active(self, chat_id: str) -> str:
        """Return the active conversation id for a chat, creating one if needed."""
        with self._lock:
            chat = self._chat(chat_id)
            active = chat.get("active")
            if isinstance(active, str) and active in chat["conversations"]:
                return active
            return self._create(chat)

    def _create(self, chat: Dict[str, object]) -> str:
        conversations = chat["conversations"]
        conversation_id = "c%d-%d" % (int(time.time() * 1000), len(conversations) + 1)
        conversations[conversation_id] = {"created": int(time.time()), "turns": []}
        chat["active"] = conversation_id
        while len(conversations) > MAX_CONVERSATIONS:
            oldest = sorted(conversations, key=lambda key: conversations[key].get("created", 0))[0]
            conversations.pop(oldest, None)
            for message_id in [m for m, c in chat["messages"].items() if c == oldest]:
                chat["messages"].pop(message_id, None)
        self._save()
        return conversation_id

    def new(self, chat_id: str) -> str:
        """Start a fresh conversation for a chat and make it active."""
        with self._lock:
            return self._create(self._chat(chat_id))

    def route(self, chat_id: str, reply_to_message_id: Optional[str]) -> Optional[str]:
        """Conversation a replied-to message belongs to, if this bot sent or saw it."""
        if not reply_to_message_id:
            return None
        with self._lock:
            chat = self._chat(chat_id)
            conversation_id = chat["messages"].get(str(reply_to_message_id))
            if isinstance(conversation_id, str) and conversation_id in chat["conversations"]:
                return conversation_id
            return None

    # -- turns -----------------------------------------------------------
    def add(self, chat_id: str, conversation_id: str, role: str, text: str,
            message_ids: Optional[List[str]] = None) -> None:
        if not isinstance(text, str) or not text:
            return
        with self._lock:
            chat = self._chat(chat_id)
            conversation = chat["conversations"].get(conversation_id)
            if not isinstance(conversation, dict):
                conversation_id = self._create(chat)
                conversation = chat["conversations"][conversation_id]
            turns = conversation.setdefault("turns", [])
            turns.append({
                "role": "user" if role == "user" else "assistant",
                "text": text[:MAX_TURN_CHARS],
                "ts": int(time.time()),
            })
            del turns[:-self.max_turns]
            for message_id in message_ids or []:
                if message_id:
                    chat["messages"][str(message_id)] = conversation_id
            if len(chat["messages"]) > 400:
                chat["messages"] = dict(list(chat["messages"].items())[-400:])
            self._save()

    def context(self, chat_id: str, conversation_id: str) -> str:
        """Bounded transcript of one conversation, oldest first."""
        with self._lock:
            chat = self._chat(chat_id)
            conversation = chat["conversations"].get(conversation_id)
            if not isinstance(conversation, dict):
                return ""
            turns = conversation.get("turns") or []
        lines: List[str] = []
        total = 0
        for turn in reversed(turns):
            text = str(turn.get("text") or "").strip()
            if not text:
                continue
            speaker = "User" if turn.get("role") == "user" else "Assistant"
            line = "%s: %s" % (speaker, text)
            if total + len(line) > self.max_context_chars:
                break
            lines.append(line)
            total += len(line)
        lines.reverse()
        return "\n\n".join(lines)

    # -- controls --------------------------------------------------------
    def clear(self, chat_id: str) -> List[str]:
        """Forget every conversation in a chat and return its message ids."""
        with self._lock:
            chat = self._chat(chat_id)
            message_ids = [str(m) for m in chat.get("messages", {})]
            chat["conversations"] = {}
            chat["messages"] = {}
            chat["active"] = None
            self._save()
            return message_ids

    def forget(self, chat_id: str, message_ids: List[str]) -> None:
        with self._lock:
            chat = self._chat(chat_id)
            for message_id in message_ids:
                chat["messages"].pop(str(message_id), None)
            self._save()

    def stats(self, chat_id: str) -> Dict[str, int]:
        with self._lock:
            chat = self._chat(chat_id)
            conversations = chat.get("conversations") or {}
            turns = sum(len(c.get("turns") or []) for c in conversations.values() if isinstance(c, dict))
            return {
                "conversations": len(conversations),
                "turns": turns,
                "messages": len(chat.get("messages") or {}),
            }
