"""Attachment intake for the Telegram bridge.

Files land in one folder inside the allowed workspace so the native CLI can read
them, with fixed size and extension limits and sanitized names.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Optional, Tuple

INBOX_DIR = "telegram-inbox"
MAX_BYTES = 20 * 1024 * 1024
ALLOWED = {
    ".txt", ".md", ".py", ".js", ".ts", ".tsx", ".jsx", ".json", ".yaml", ".yml", ".toml",
    ".csv", ".html", ".css", ".sql", ".sh", ".ps1", ".bat", ".c", ".h", ".cpp", ".hpp",
    ".java", ".go", ".rs", ".rb", ".php", ".ini", ".cfg", ".xml", ".log", ".pdf", ".png",
    ".jpg", ".jpeg", ".gif", ".webp", ".zip", ".tar", ".gz", ".ipynb",
}


class MediaError(Exception):
    """Fixed, safe diagnostics only."""


def candidate(message: dict) -> Optional[Tuple[str, str, int]]:
    """Return (file_id, suggested name, size) for a document or photo message."""
    document = message.get("document")
    if isinstance(document, dict):
        file_id = document.get("file_id")
        size = document.get("file_size")
        name = document.get("file_name") or "attachment"
        if isinstance(file_id, str) and file_id:
            return file_id, str(name), size if type(size) is int else 0
        return None
    photos = message.get("photo")
    if isinstance(photos, list) and photos:
        best = None
        for entry in photos:
            if isinstance(entry, dict) and isinstance(entry.get("file_id"), str):
                if best is None or (entry.get("file_size") or 0) >= (best.get("file_size") or 0):
                    best = entry
        if best is not None:
            return best["file_id"], "photo.jpg", best.get("file_size") if type(best.get("file_size")) is int else 0
    return None


def safe_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (name or "").strip())[:80].strip(".-")
    if not cleaned or cleaned in {".", ".."}:
        cleaned = "attachment"
    if "." not in cleaned:
        cleaned += ".txt"
    return cleaned


def save(workspace: Path, chat_id: str, file_id: str, name: str, fetch) -> Path:
    """Download one attachment into the workspace inbox. `fetch` returns bytes."""
    filename = safe_name(name)
    extension = Path(filename).suffix.lower()
    if extension not in ALLOWED:
        raise MediaError("That file type is not accepted. Send text, code, data, PDF, image, or an archive.")
    inbox = workspace / INBOX_DIR
    try:
        inbox.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise MediaError("Could not create the attachment folder inside the workspace.") from None
    payload = fetch(file_id)
    if not payload:
        raise MediaError("The attachment came back empty.")
    if len(payload) > MAX_BYTES:
        raise MediaError("That attachment is too large (limit 20 MB).")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    stem = "%s-%s-%s" % (stamp, re.sub(r"[^0-9-]", "", str(chat_id))[:12], filename)
    target = inbox / stem
    counter = 1
    while target.exists():
        target = inbox / ("%d-%s" % (counter, stem))
        counter += 1
    try:
        target.write_bytes(payload)
    except OSError:
        raise MediaError("Could not save the attachment inside the workspace.") from None
    return target


def relative(workspace: Path, path: Path) -> str:
    try:
        return str(path.relative_to(workspace))
    except ValueError:
        return path.name
