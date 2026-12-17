"""Telegram Bot API bridge: text, voice notes, attachments, groups, history.

One owner, no webhook and no public listener. Every message is gated to the
configured numeric Telegram user id; group chats are refused unless their chat
id is listed explicitly. Commands follow the reference project: /stats, /stop,
/clear, plus /new and /help.
"""

from __future__ import annotations

import json
import os
import queue
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set

from . import telegram_media, telegram_voice
from .telegram_history import HistoryStore

TOKEN_ENV = "TELEGRAM_BOT_TOKEN"
OWNER_ENV = "TELEGRAM_ALLOWED_USER_ID"
CHATS_ENV = "TELEGRAM_ALLOWED_CHAT_IDS"
STATE_ENV = "TELEGRAM_STATE_DIR"
POLL_SECONDS = 25
MAX_RESPONSE_BYTES = 1 << 20
MAX_REPLY_CHARS = 12000
CHUNK_CHARS = 2000
EDIT_LIMIT = 4000
MAX_TEXT_CHARS = 4096
QUEUE_DEPTH = 8
GROUP_TYPES = ("group", "supergroup")
TASK_FAILED = ("The coding task failed. Check the workspace, installed CLI, provider, "
               "and model on your computer.")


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

    def download(self, file_id: str) -> bytes:
        """Fetch one file through the Bot API file endpoint."""
        info = self.request("getFile", file_id=file_id)
        path = info.get("file_path") if isinstance(info, dict) else None
        if not isinstance(path, str) or not path or ".." in path:
            raise TelegramError()
        url = self._url.replace("/bot", "/file/bot", 1) + path
        try:
            with OPENER.open(urllib.request.Request(url), timeout=POLL_SECONDS + 10) as response:
                return response.read(telegram_media.MAX_BYTES + 1)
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


@dataclass
class Config:
    token: str
    owner: int
    label: str = "the CLI"
    workspace: Optional[Path] = None
    allowed_chats: Set[int] = field(default_factory=set)
    state_dir: Optional[Path] = None
    voice_provider: str = "off"
    history_turns: int = 40
    inline: bool = False


@dataclass
class Job:
    message_id: str
    chat_id: int
    text: str = ""
    kind: str = "text"
    reply_to: Optional[str] = None
    thread_id: Optional[int] = None
    voice_file_id: str = ""
    media: Optional[tuple] = None
    resolved: str = ""
    conversation: str = ""
    status_message_id: Optional[str] = None
    cancel: threading.Event = field(default_factory=threading.Event)


def config_from_env(label: str = "the CLI", workspace: Optional[Path] = None,
                    voice_provider: Optional[str] = None,
                    allowed_chats: Optional[List[int]] = None,
                    state_dir: Optional[Path] = None) -> Config:
    token = os.environ.get(TOKEN_ENV, "")
    owner_id = os.environ.get(OWNER_ENV, "")
    chats: Set[int] = set(allowed_chats or [])
    if not chats:
        for part in (os.environ.get(CHATS_ENV) or "").split(","):
            part = part.strip()
            if part.lstrip("-").isdigit():
                chats.add(int(part))
    directory = state_dir
    if directory is None and os.environ.get(STATE_ENV):
        directory = Path(os.environ[STATE_ENV]).expanduser()
    return Config(
        token=token,
        owner=int(owner_id) if owner_id.isdigit() else 0,
        label=label,
        workspace=workspace,
        allowed_chats=chats,
        state_dir=directory,
        voice_provider=voice_provider or telegram_voice.provider_from_env(),
    )


def default_state_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    else:
        base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "telegram-bot"


def _chunks(text: str) -> List[str]:
    clipped = text[:MAX_REPLY_CHARS]
    if len(text) > MAX_REPLY_CHARS:
        clipped += "\n[Reply truncated.]"
    return [clipped[start:start + CHUNK_CHARS] for start in range(0, len(clipped), CHUNK_CHARS)] or [""]


def _command(text: str, username: Optional[str]):
    """Parse /name@bot arguments. Returns (name, rest) or None."""
    match = re.match(r"^/([A-Za-z_]+)(?:@([A-Za-z0-9_]+))?(?:\s+(.*))?$", text.strip(), re.S)
    if not match:
        return None
    name = match.group(1).lower()
    target = match.group(2)
    if target and username and target.lower() != username.lower():
        return None
    return name, (match.group(3) or "").strip()


class Bridge:
    def __init__(self, answer: Callable, config: Config):
        self.answer = answer
        self.config = config
        self.bot = Bot(config.token)
        self.username: Optional[str] = None
        self.started_at = int(time.time())
        self.jobs: Dict[str, Job] = {}
        self.pending: "queue.Queue[Optional[Job]]" = queue.Queue(maxsize=QUEUE_DEPTH)
        self.current: Optional[Job] = None
        self.lock = threading.Lock()
        self.store = HistoryStore(self.state_dir() / "history.json", max_turns=config.history_turns)

    def state_dir(self) -> Path:
        return Path(self.config.state_dir or default_state_dir())

    # -- output ----------------------------------------------------------
    def send(self, chat_id: int, text: str, thread_id: Optional[int] = None,
             reply_to: Optional[str] = None) -> Optional[str]:
        token = self.config.token
        safe = text.replace(token, "[redacted]") if token else text
        first = None
        for chunk in _chunks(safe):
            body = dict(chat_id=chat_id, text=chunk, link_preview_options={"is_disabled": True},
                        protect_content=True)
            if thread_id is not None:
                body["message_thread_id"] = thread_id
            if reply_to is not None and first is None:
                try:
                    body["reply_to_message_id"] = int(reply_to)
                    body["allow_sending_without_reply"] = True
                except (TypeError, ValueError):
                    pass
            result = self.bot.request("sendMessage", **body)
            message_id = result.get("message_id") if isinstance(result, dict) else None
            if first is None:
                first = str(message_id) if message_id is not None else None
        return first

    def edit(self, chat_id: int, message_id: Optional[str], text: str) -> None:
        if message_id is None:
            return
        token = self.config.token
        safe = (text.replace(token, "[redacted]") if token else text)[:EDIT_LIMIT]
        try:
            self.bot.request("editMessageText", chat_id=chat_id, message_id=int(message_id), text=safe,
                             link_preview_options={"is_disabled": True})
        except (TelegramError, ValueError):
            pass

    def delete(self, chat_id: int, message_ids: List[str]) -> None:
        for message_id in message_ids:
            try:
                self.bot.request("deleteMessage", chat_id=chat_id, message_id=int(message_id))
            except (TelegramError, ValueError):
                continue

    # -- authorization ---------------------------------------------------
    def incoming(self, update: dict) -> Optional[dict]:
        message = update.get("message")
        if not isinstance(message, dict):
            return None
        if "forward_origin" in message or "forward_from" in message or "forward_from_chat" in message:
            return None
        sender, chat = message.get("from"), message.get("chat")
        if not isinstance(sender, dict) or not isinstance(chat, dict):
            return None
        if (type(sender.get("id")) is not int or sender["id"] != self.config.owner
                or sender.get("is_bot") is not False):
            return None
        chat_type = chat.get("type")
        chat_id = chat.get("id")
        if type(chat_id) is not int:
            return None
        if chat_type == "private":
            if chat_id != self.config.owner:
                return None
        elif chat_type in GROUP_TYPES:
            if chat_id not in self.config.allowed_chats:
                return None
        else:
            return None
        date = message.get("date")
        if type(date) is not int or date < self.started_at:
            return None
        return message

    def addressed(self, message: dict) -> bool:
        """In groups the bot answers only when mentioned or replied to."""
        chat = message.get("chat") or {}
        if chat.get("type") == "private":
            return True
        reply = message.get("reply_to_message")
        if isinstance(reply, dict):
            author = reply.get("from") or {}
            if isinstance(author, dict) and author.get("is_bot") is True:
                return True
        text = message.get("text") or message.get("caption") or ""
        if self.username and ("@" + self.username.lower()) in text.lower():
            return True
        return False

    def clean_text(self, message: dict) -> str:
        text = message.get("text") or ""
        if self.username:
            text = re.sub(r"@" + re.escape(self.username), " ", text, flags=re.I)
        return text.strip()

    # -- dispatch --------------------------------------------------------
    def dispatch(self, update: dict) -> None:
        message = self.incoming(update)
        if message is None or not self.addressed(message):
            return
        chat_id = message["chat"]["id"]
        message_id = str(message.get("message_id"))
        thread_id = message.get("message_thread_id")
        thread_id = thread_id if type(thread_id) is int else None
        reply = message.get("reply_to_message")
        reply_id = (str(reply.get("message_id"))
                    if isinstance(reply, dict) and reply.get("message_id") is not None else None)
        text = self.clean_text(message)
        if text.startswith("/"):
            parsed = _command(text, self.username)
            if parsed:
                self.handle_command(parsed[0], parsed[1], chat_id, message_id, thread_id, reply_id)
                return
        if text and self.config.token and self.config.token in text:
            self.send(chat_id, "Do not send the bot token in a message. Rotate it with BotFather "
                               "if you exposed it.", thread_id, reply_id)
            return
        voice = message.get("voice")
        media = telegram_media.candidate(message)
        if isinstance(voice, dict) and voice.get("file_id"):
            self.enqueue(Job(message_id=message_id, chat_id=chat_id, kind="voice", reply_to=reply_id,
                             thread_id=thread_id, voice_file_id=str(voice["file_id"])),
                         "Transcribing voice note...")
            return
        if media is not None:
            self.enqueue(Job(message_id=message_id, chat_id=chat_id, kind="file", reply_to=reply_id,
                             thread_id=thread_id, media=media, text=text),
                         "Downloading attachment...")
            return
        if not text:
            return
        if len(text) > MAX_TEXT_CHARS:
            self.send(chat_id, "That message is too long for one task. Split it into smaller messages.",
                      thread_id, reply_id)
            return
        self.enqueue(Job(message_id=message_id, chat_id=chat_id, text=text, reply_to=reply_id,
                         thread_id=thread_id), "Working...")

    def enqueue(self, job: Job, status: str) -> None:
        job.conversation = (self.store.route(str(job.chat_id), job.reply_to)
                            or self.store.active(str(job.chat_id)))
        job.status_message_id = self.send(job.chat_id, "\u23f3 " + status, job.thread_id, job.reply_to)
        with self.lock:
            self.jobs[job.message_id] = job
            if job.status_message_id:
                self.jobs[job.status_message_id] = job
        if self.config.inline:
            self.run_job(job)
            return
        try:
            self.pending.put_nowait(job)
        except queue.Full:
            for key in [k for k, value in self.jobs.items() if value is job]:
                self.jobs.pop(key, None)
            self.send(job.chat_id, "The queue is full. Wait for the current task to finish.",
                      job.thread_id, job.reply_to)

    def worker(self) -> None:
        while True:
            job = self.pending.get()
            if job is None:
                return
            with self.lock:
                self.current = job
            try:
                self.run_job(job)
            except Exception:
                try:
                    self.send(job.chat_id, TASK_FAILED, job.thread_id, job.reply_to)
                except Exception:
                    pass
            finally:
                with self.lock:
                    self.current = None
                    for key in [k for k, value in self.jobs.items() if value is job]:
                        self.jobs.pop(key, None)

    # -- one task --------------------------------------------------------
    def run_job(self, job: Job) -> None:
        if job.cancel.is_set():
            self.send(job.chat_id, "\u23f9 Stopped.", job.thread_id, job.reply_to)
            return
        try:
            prompt = self.build_prompt(job)
        except (telegram_voice.VoiceError, telegram_media.MediaError) as error:
            self.edit(job.chat_id, job.status_message_id, "\u26a0\ufe0f " + str(error))
            return
        except TelegramError:
            self.edit(job.chat_id, job.status_message_id,
                      "\u26a0\ufe0f Could not download that file from Telegram.")
            return
        except OSError:
            self.edit(job.chat_id, job.status_message_id,
                      "\u26a0\ufe0f Could not prepare that message on disk.")
            return
        if not prompt or job.cancel.is_set():
            self.edit(job.chat_id, job.status_message_id, "\u23f9 Stopped.")
            return
        try:
            reply = self.answer(prompt, job.cancel)
        except Exception:
            reply = TASK_FAILED
        reply = (reply or "").strip() or "The model did not return a text reply."
        if job.cancel.is_set():
            reply = "\u23f9 Stopped."
        try:
            self.finish(job, reply)
        except TelegramError:
            pass

    def build_prompt(self, job: Job) -> str:
        text = job.text
        if job.kind == "voice":
            self.edit(job.chat_id, job.status_message_id, "\u23f3 Transcribing voice note...")
            audio = self.state_dir() / ("voice-%s.ogg" % re.sub(r"[^0-9A-Za-z_-]", "", job.message_id))
            try:
                audio.parent.mkdir(parents=True, exist_ok=True)
                audio.write_bytes(self.bot.download(job.voice_file_id))
                text = telegram_voice.transcribe(audio, self.config.voice_provider)
            finally:
                try:
                    audio.unlink()
                except OSError:
                    pass
            self.edit(job.chat_id, job.status_message_id, "\U0001f3a4 " + text[:EDIT_LIMIT])
        elif job.kind == "file":
            self.edit(job.chat_id, job.status_message_id, "\u2b07\ufe0f Downloading attachment...")
            workspace = self.config.workspace
            if workspace is None:
                raise telegram_media.MediaError("Attachments need a configured workspace.")
            file_id, name, _size = job.media
            saved = telegram_media.save(workspace, job.chat_id, file_id, name, self.bot.download)
            relative = telegram_media.relative(workspace, saved)
            self.edit(job.chat_id, job.status_message_id, "\U0001f4ce " + relative)
            note = ("\n\nA file from Telegram is saved in the workspace at %s. Read it from there."
                    % relative)
            text = (text + note) if text else (
                "A file from Telegram is saved in the workspace at %s. Open it and summarise what it "
                "contains, then ask what to do with it." % relative)
        self.edit(job.chat_id, job.status_message_id, "\u23f3 Working...")
        job.resolved = text
        context = self.store.context(str(job.chat_id), job.conversation)
        if context:
            return ("Earlier messages in this Telegram conversation, oldest first. Continue from them and "
                    "do not repeat finished work.\n\n" + context + "\n\nNew request:\n" + text)
        return text

    def finish(self, job: Job, reply: str) -> None:
        chat = str(job.chat_id)
        self.store.add(chat, job.conversation, "user", job.resolved or job.text or job.kind,
                       [job.message_id])
        if job.status_message_id and len(reply) <= EDIT_LIMIT:
            self.edit(job.chat_id, job.status_message_id, reply)
            self.store.add(chat, job.conversation, "assistant", reply, [job.status_message_id])
            return
        if job.status_message_id:
            self.delete(job.chat_id, [job.status_message_id])
        first = self.send(job.chat_id, reply, job.thread_id, job.reply_to)
        self.store.add(chat, job.conversation, "assistant", reply, [first] if first else [])

    # -- commands --------------------------------------------------------
    def handle_command(self, name: str, rest: str, chat_id: int, message_id: str,
                       thread_id: Optional[int], reply_id: Optional[str]) -> None:
        if name in ("start", "help"):
            self.send(chat_id, self.help_text(), thread_id)
        elif name == "stats":
            self.send(chat_id, self.stats_text(chat_id), thread_id, reply_id)
        elif name == "new":
            conversation = self.store.new(str(chat_id))
            self.send(chat_id, "Started a new conversation. Earlier messages stay on disk but are not "
                               "sent with your next task.\nConversation: %s" % conversation,
                      thread_id, reply_id)
        elif name == "stop":
            self.stop(chat_id, message_id, thread_id, reply_id)
        elif name == "clear":
            self.clear(chat_id, message_id, thread_id, reply_id)
        else:
            self.send(chat_id, "Unknown command. " + self.help_text(), thread_id, reply_id)

    def help_text(self) -> str:
        return ("Send a message and %s runs it as a coding task in the workspace folder. Voice notes, "
                "files, and group chats work too.\n\n"
                "/new - start a fresh conversation\n"
                "/stats - show session state\n"
                "/stop - cancel the running task (reply to one message to cancel only that)\n"
                "/clear - forget conversations and delete their messages\n\n"
                "Voice: %s." % (self.config.label,
                                telegram_voice.describe(self.config.voice_provider)))

    def stats_text(self, chat_id: int) -> str:
        stats = self.store.stats(str(chat_id))
        with self.lock:
            running = self.current is not None
            queued = len(self.jobs) - (1 if running else 0)
        return ("\U0001f4ca Stats\n"
                "Active task: %s\n"
                "Queued: %d\n"
                "Conversations: %d\n"
                "Stored turns: %d\n"
                "Voice: %s" % ("yes" if running else "no", max(0, queued),
                               stats["conversations"], stats["turns"],
                               telegram_voice.describe(self.config.voice_provider)))

    def stop(self, chat_id: int, message_id: str, thread_id: Optional[int],
             reply_id: Optional[str]) -> None:
        with self.lock:
            target = self.jobs.get(reply_id) if reply_id else None
            running = self.current
            queued = [job for job in self.jobs.values() if job is not running]
        if target is not None:
            target.cancel.set()
            self.send(chat_id, "\u23f9 Cancelling that task.", thread_id, reply_id)
            return
        stopped = 0
        if running is not None:
            running.cancel.set()
            stopped += 1
        for job in queued:
            job.cancel.set()
            stopped += 1
        self.send(chat_id, "\u23f9 Stopped." if stopped else "\u23f9 Nothing to stop.",
                  thread_id, reply_id)

    def clear(self, chat_id: int, message_id: str, thread_id: Optional[int],
              reply_id: Optional[str]) -> None:
        if reply_id:
            conversation = self.store.route(str(chat_id), reply_id)
            if conversation is None:
                self.send(chat_id, "\U0001f5d1 Nothing to clear for that message.", thread_id, reply_id)
                return
            self.store.forget(str(chat_id), [reply_id])
            self.send(chat_id, "\U0001f5d1 Cleared that message from the conversation history.",
                      thread_id, reply_id)
            return
        message_ids = self.store.clear(str(chat_id))
        message_ids.append(message_id)
        self.delete(chat_id, message_ids)
        self.send(chat_id, "\U0001f5d1 Cleared. Started a new conversation.", thread_id)

    # -- loop ------------------------------------------------------------
    def serve(self) -> int:
        try:
            me = self.bot.request("getMe")
            username = me.get("username") if isinstance(me, dict) else None
            self.username = username if isinstance(username, str) else None
        except TelegramError as exc:
            if exc.status in (401, 404):
                print("Telegram rejected the bot token. Check %s." % TOKEN_ENV, file=sys.stderr)
                return 2
            self.username = None
        if self.config.allowed_chats and not self.username:
            print("Group chats are configured but the bot identity could not be read; refusing to start.",
                  file=sys.stderr)
            return 2
        if not self.config.inline:
            threading.Thread(target=self.worker, name="telegram-worker", daemon=True).start()
        offset, backoff, ready = 0, 1, False
        while True:
            try:
                updates = self.bot.request("getUpdates", offset=offset, timeout=POLL_SECONDS,
                                           limit=10, allowed_updates=["message"])
                if not isinstance(updates, list):
                    raise TelegramError()
                if not ready:
                    print("Telegram bot connected as @%s. Owner id %d. %s. Ctrl+C to stop." % (
                        self.username or "unknown", self.config.owner,
                        "Groups: " + ", ".join(str(c) for c in sorted(self.config.allowed_chats))
                        if self.config.allowed_chats else "Private chat only"), flush=True)
                    ready = True
                backoff = 1
                for update in updates:
                    if not isinstance(update, dict):
                        continue
                    update_id = update.get("update_id")
                    if type(update_id) is not int or update_id < offset:
                        continue
                    offset = update_id + 1
                    self.dispatch(update)
            except KeyboardInterrupt:
                return 0
            except TelegramError as exc:
                if exc.status in (401, 404):
                    print("Telegram rejected the bot token. Check %s." % TOKEN_ENV, file=sys.stderr)
                    return 2
                if exc.status == 409:
                    print("Telegram reports a conflict. Use a dedicated bot with no webhook or "
                          "other poller.", file=sys.stderr)
                    return 2
                wait = max(backoff, exc.retry_after)
                print("Telegram request failed. Retrying in %d seconds." % wait, file=sys.stderr)
                try:
                    time.sleep(wait)
                except KeyboardInterrupt:
                    return 0
                backoff = min(backoff * 2, 60)


def serve(answer: Callable, config: Optional[Config] = None, **kwargs) -> int:
    """Run the bridge in the foreground. `answer(prompt, cancel_event)` does the work."""
    resolved = config or config_from_env(**kwargs)
    if not re.fullmatch(r"[0-9]{1,20}:[A-Za-z0-9_-]{15,100}", resolved.token or ""):
        print("Set %s to the token from BotFather." % TOKEN_ENV, file=sys.stderr)
        return 2
    if not resolved.owner:
        print("Set %s to your positive numeric Telegram user ID." % OWNER_ENV, file=sys.stderr)
        return 2
    return Bridge(answer, resolved).serve()
