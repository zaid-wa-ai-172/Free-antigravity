"""Single-user Telegram Bot API transport. No webhook or public listener."""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from typing import Callable


TOKEN_ENV = "TELEGRAM_BOT_TOKEN"
OWNER_ENV = "TELEGRAM_ALLOWED_USER_ID"
POLL_SECONDS = 25
MAX_RESPONSE_BYTES = 1 << 20
MAX_REPLY_CHARS = 12000
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


class TelegramError(Exception):
    """Only safe, fixed diagnostics are exposed; never the request URL or body."""

    def __init__(self, status: int = 0, retry_after: int = 0):
        super().__init__("Telegram request failed")
        self.status = status
        self.retry_after = retry_after


class Bot:
    def __init__(self, token: str):
        self._url = "https://api.telegram.org/bot" + token + "/"

    def request(self, method: str, **body):
        request = urllib.request.Request(
            self._url + method,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with OPENER.open(request, timeout=POLL_SECONDS + 10) as response:
                return _result(response.read(MAX_RESPONSE_BYTES + 1))
        except urllib.error.HTTPError as exc:
            retry_after = 0
            with exc:
                if exc.code == 429:
                    try:
                        _result(exc.read(MAX_RESPONSE_BYTES + 1))
                    except TelegramError as failure:
                        retry_after = failure.retry_after
                    except (OSError, ValueError):
                        pass
            raise TelegramError(exc.code, retry_after) from None
        except (OSError, ValueError):
            raise TelegramError() from None


def _result(raw: bytes):
    if len(raw) > MAX_RESPONSE_BYTES:
        raise TelegramError()
    body = json.loads(raw)
    if not isinstance(body, dict):
        raise TelegramError()
    if body.get("ok") is True and "result" in body:
        return body["result"]
    status = body.get("error_code")
    params = body.get("parameters")
    retry_after = params.get("retry_after") if isinstance(params, dict) else None
    raise TelegramError(
        status if type(status) is int else 0,
        retry_after if type(retry_after) is int and retry_after > 0 else 0,
    )


def _authorized_text(update: dict, owner: int, started_at: int):
    message = update.get("message")
    if not isinstance(message, dict) or "forward_origin" in message:
        return None
    sender, chat = message.get("from"), message.get("chat")
    if not isinstance(sender, dict) or not isinstance(chat, dict):
        return None
    date, text = message.get("date"), message.get("text")
    if (type(sender.get("id")) is not int or sender["id"] != owner
            or sender.get("is_bot") is not False or chat.get("type") != "private"
            or type(chat.get("id")) is not int or chat["id"] != owner
            or type(date) is not int or date < started_at
            or not isinstance(text, str) or not text.strip() or len(text) > 4096):
        return None
    return text


def _send(bot: Bot, owner: int, reply: str):
    # 2000 code points fit within 4096 UTF-16 code units, even with astral emoji.
    clipped = reply[:MAX_REPLY_CHARS] + ("\n[Reply truncated.]" if len(reply) > MAX_REPLY_CHARS else "")
    for start in range(0, len(clipped), 2000):
        bot.request("sendMessage", chat_id=owner, text=clipped[start:start + 2000],
                    link_preview_options={"is_disabled": True}, protect_content=True)


def serve(answer: Callable[[str], str]) -> int:
    token = os.environ.get(TOKEN_ENV, "")
    if not re.fullmatch(r"[0-9]{1,20}:[A-Za-z0-9_-]{15,100}", token):
        print("Set %s to the token from BotFather." % TOKEN_ENV, file=sys.stderr)
        return 2
    owner_id = os.environ.get(OWNER_ENV, "")
    if not re.fullmatch(r"[1-9][0-9]{0,15}", owner_id):
        print("Set %s to your positive numeric Telegram user ID." % OWNER_ENV, file=sys.stderr)
        return 2
    bot = Bot(token)
    owner = int(owner_id)
    started_at = int(time.time())
    offset, backoff, ready = 0, 1, False
    while True:
        try:
            updates = bot.request("getUpdates", offset=offset, timeout=POLL_SECONDS,
                                  limit=1, allowed_updates=["message"])
            if not isinstance(updates, list):
                raise TelegramError()
            if not ready:
                print("Telegram bot connected. Send a private text message. Ctrl+C to stop.", flush=True)
                ready = True
            backoff = 1
            for update in updates:
                if not isinstance(update, dict):
                    continue
                update_id = update.get("update_id")
                if type(update_id) is not int or update_id < offset:
                    continue
                offset = update_id + 1
                text = _authorized_text(update, owner, started_at)
                if text is None:
                    continue
                if text.startswith("/"):
                    reply = "Send a plain text question. Messages are answered one at a time, without chat history."
                elif token in text:
                    reply = "Do not send the bot token in a message. Rotate it with BotFather if you exposed it."
                else:
                    try:
                        reply = answer(text).strip() or "The model did not return a text reply."
                        # Belt and braces: do not send any accidental token echo to the chat.
                        reply = reply.replace(token, "[redacted]")
                    except Exception:
                        reply = "The coding task failed. Check the workspace, installed CLI, provider, and model on your computer."
                _send(bot, owner, reply)
        except KeyboardInterrupt:
            return 0
        except TelegramError as exc:
            if exc.status in (401, 404):
                print("Telegram rejected the bot token. Check %s." % TOKEN_ENV, file=sys.stderr)
                return 2
            if exc.status == 409:
                print("Telegram reports a conflict. Use a dedicated bot with no webhook or other poller.", file=sys.stderr)
                return 2
            wait = max(backoff, exc.retry_after)
            print("Telegram request failed. Retrying in %d seconds." % wait, file=sys.stderr)
            try:
                time.sleep(wait)
            except KeyboardInterrupt:
                return 0
            backoff = min(backoff * 2, 60)
