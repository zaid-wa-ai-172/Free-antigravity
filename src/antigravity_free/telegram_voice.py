"""Voice-note transcription for the Telegram bridge.

Two routes, matching the reference project: a hosted OpenAI-compatible
transcription endpoint, or a local Whisper install. Nothing is enabled until a
provider is configured, and the bot says so instead of failing silently.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Dict, Optional, Tuple

PROVIDER_ENV = "TELEGRAM_VOICE_PROVIDER"
MODEL_ENV = "TELEGRAM_VOICE_MODEL"
KEY_ENV = "TELEGRAM_VOICE_API_KEY"
BASE_URL_ENV = "TELEGRAM_VOICE_BASE_URL"
MAX_AUDIO_BYTES = 20 * 1024 * 1024
TIMEOUT = 180

# provider id -> (default base URL, default key env var, default model)
HOSTED: Dict[str, Tuple[str, str, str]] = {
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY", "whisper-1"),
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY", "whisper-large-v3"),
    "together": ("https://api.together.xyz/v1", "TOGETHER_API_KEY", "openai/whisper-large-v3"),
}
PROVIDERS = tuple(sorted(("off", "local") + tuple(HOSTED)))

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class VoiceError(Exception):
    """Fixed, safe diagnostics only: never a URL, body, or key."""


def provider_from_env() -> str:
    value = (os.environ.get(PROVIDER_ENV) or "off").strip().lower()
    return value if value in PROVIDERS else "off"


def describe(provider: str) -> str:
    if provider == "off":
        return "voice notes are off"
    if provider == "local":
        return "local Whisper"
    return "%s (%s)" % (provider, os.environ.get(MODEL_ENV) or HOSTED[provider][2])


def transcribe(path: Path, provider: str) -> str:
    """Transcribe one audio file. Raises VoiceError with a fixed message."""
    size = path.stat().st_size
    if size <= 0:
        raise VoiceError("The voice note was empty.")
    if size > MAX_AUDIO_BYTES:
        raise VoiceError("The voice note is too large to transcribe.")
    if provider == "off":
        raise VoiceError("Voice notes are disabled. Set %s to a provider to enable them." % PROVIDER_ENV)
    if provider == "local":
        return _local(path)
    if provider not in HOSTED:
        raise VoiceError("Unknown voice provider. Set %s to off, local, or one of %s." % (
            PROVIDER_ENV, ", ".join(k for k in PROVIDERS if k not in ("off", "local"))))
    return _hosted(path, provider)


def _key(provider: str) -> str:
    key = (os.environ.get(KEY_ENV) or os.environ.get(HOSTED[provider][1]) or "").strip()
    if not key:
        raise VoiceError("No transcription key is set. Set %s or %s." % (KEY_ENV, HOSTED[provider][1]))
    return key


def _hosted(path: Path, provider: str) -> str:
    base = (os.environ.get(BASE_URL_ENV) or HOSTED[provider][0]).rstrip("/")
    model = (os.environ.get(MODEL_ENV) or HOSTED[provider][2]).strip()
    key = _key(provider)
    boundary = "----telegram" + uuid.uuid4().hex
    suffix = path.suffix.lower() or ".ogg"
    parts = []
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\n%s\r\n" % (boundary, model)).encode())
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"response_format\"\r\n\r\njson\r\n" % boundary).encode())
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"note%s\"\r\n"
                  "Content-Type: application/octet-stream\r\n\r\n" % (boundary, suffix)).encode())
    parts.append(path.read_bytes())
    parts.append(("\r\n--%s--\r\n" % boundary).encode())
    body = b"".join(parts)
    request = urllib.request.Request(
        base + "/audio/transcriptions", data=body, method="POST",
        headers={"Content-Type": "multipart/form-data; boundary=" + boundary,
                 "Authorization": "Bearer " + key})
    try:
        with OPENER.open(request, timeout=TIMEOUT) as response:
            raw = response.read(1 << 20)
    except urllib.error.HTTPError as exc:
        with exc:
            code = exc.code
        raise VoiceError("The transcription service answered HTTP %s. Check the key, model, and quota." % code) from None
    except (OSError, ValueError):
        raise VoiceError("Could not reach the transcription service.") from None
    try:
        data = json.loads(raw)
    except ValueError:
        raise VoiceError("The transcription service returned an unexpected reply.") from None
    text = data.get("text") if isinstance(data, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise VoiceError("The transcription came back empty.")
    return text.strip()


def _local(path: Path) -> str:
    model = (os.environ.get(MODEL_ENV) or "small").strip()
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except Exception:
        WhisperModel = None
    if WhisperModel is not None:
        try:
            engine = WhisperModel(model, device="auto", compute_type="int8")
            segments, _ = engine.transcribe(str(path))
            text = " ".join(segment.text.strip() for segment in segments).strip()
        except Exception:
            raise VoiceError("Local Whisper could not transcribe this note.") from None
        if not text:
            raise VoiceError("The transcription came back empty.")
        return text
    try:
        import whisper  # type: ignore
    except Exception:
        raise VoiceError("Install faster-whisper or openai-whisper to use local voice notes.") from None
    try:
        engine = whisper.load_model(model)
        result = engine.transcribe(str(path))
        text = str(result.get("text") or "").strip()
    except Exception:
        raise VoiceError("Local Whisper could not transcribe this note.") from None
    if not text:
        raise VoiceError("The transcription came back empty.")
    return text
