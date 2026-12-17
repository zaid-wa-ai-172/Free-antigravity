"""Loopback Gemini API to Chat Completions proxy for Antigravity CLI."""

from __future__ import annotations

import hmac
import json
import os
import sys
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Iterator, Optional
from urllib.parse import parse_qs, urlsplit

from . import gemini
from . import providers as provider_registry

DEFAULT_PORT = 8792
UPSTREAM_TIMEOUT = float(os.environ.get("ANTIGRAVITY_FREE_TIMEOUT", "900"))


@dataclass
class Route:
    provider_id: str
    base_url: str
    model: str
    api_key: Optional[str]


@dataclass
class Config:
    provider: str = "ollama"
    model: str = ""
    upstream: Optional[str] = None
    key_env: Optional[str] = None
    api_key: Optional[str] = None
    reasoning_effort: Optional[str] = None
    verbose: bool = False
    client_token: Optional[str] = None
    tool_policy: Any = None

    def route_for(self, requested_model: str) -> Route:
        provider_id, model = provider_registry.split_model_slug(requested_model)
        if provider_id and provider_id != self.provider:
            provider = provider_registry.get(provider_id)
            return Route(
                provider_id=provider.id,
                base_url=provider.base_url,
                model=model,
                api_key=os.environ.get(provider.key_env or "", "") or None,
            )
        provider = provider_registry.get(self.provider)
        return Route(
            provider_id=provider.id,
            base_url=self.upstream or provider.base_url,
            model=self.model or model or (provider.models or ("local-model",))[0],
            api_key=self.api_key
            or (os.environ.get(self.key_env, "") if self.key_env else None)
            or (os.environ.get(provider.key_env, "") if provider.key_env else None),
        )


def log(config: Config, message: str) -> None:
    if config.verbose:
        sys.stderr.write("[antigravity-free] %s\n" % message)
        sys.stderr.flush()


def _chat_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


UPSTREAM_OPENER = urllib.request.build_opener(NoRedirect)


def open_upstream(route: Route, payload: Dict[str, Any]):
    headers = {
        "content-type": "application/json",
        "accept": "text/event-stream",
    }
    if route.api_key:
        headers["authorization"] = "Bearer " + route.api_key
    request = urllib.request.Request(
        _chat_url(route.base_url),
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    return UPSTREAM_OPENER.open(request, timeout=UPSTREAM_TIMEOUT)


def iter_chunks(response) -> Iterator[Dict[str, Any]]:
    """Yield decoded SSE payloads from an upstream chat completion stream."""
    while True:
        line = response.readline()
        if not line:
            return
        line = line.strip()
        if not line or not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            return
        try:
            yield json.loads(data)
        except json.JSONDecodeError:
            continue


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "antigravity-free"
    config: Config = Config()

    def log_message(self, fmt, *args):
        # Client request URLs can contain a Gemini compatibility key.
        pass

    # -- plumbing --------------------------------------------------------
    def _upstream_chunks(self, upstream):
        chunks = iter_chunks(upstream)
        guard = self.config.tool_policy
        return guard.stream(chunks) if guard else chunks

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            return json.loads(raw or b"{}")
        except json.JSONDecodeError as error:
            raise ValueError("invalid JSON body: %s" % error) from error

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _start_sse(self) -> None:
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("cache-control", "no-cache")
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()

    def _write_chunk(self, data: bytes) -> None:
        if not data:
            return
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
        self.wfile.flush()

    def _end_chunked(self) -> None:
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()

    # -- routes ----------------------------------------------------------
    def do_GET(self):  # noqa: N802 - http.server naming
        path = self.path.split("?")[0].rstrip("/")
        if path in ("/health", ""):
            self._send_json(200, {"status": "ok", "provider": self.config.provider})
            return
        if path in ("/v1beta/models", "/v1/models"):
            data = []
            for provider in provider_registry.PROVIDERS.values():
                for model in provider.models:
                    slug = "%s/%s" % (provider.id, model)
                    data.append(
                        {
                            "name": "models/" + slug,
                            "displayName": slug,
                            "supportedGenerationMethods": [
                                "generateContent", "streamGenerateContent"],
                        }
                    )
            self._send_json(200, {"models": data})
            return
        self._send_json(404, {"error": {"message": "not found: %s" % path}})

    def do_POST(self):  # noqa: N802 - http.server naming
        token = self.config.client_token
        supplied = self.headers.get("Authorization", "").removeprefix("Bearer ")
        supplied = (self.headers.get("x-goog-api-key") or supplied
                    or parse_qs(urlsplit(self.path).query).get("key", [""])[0])
        if token and not hmac.compare_digest(supplied.encode("utf-8"), token.encode("utf-8")):
            self.close_connection = True
            self._send_json(401, {"error": {"code": 401, "message": "Invalid local proxy token"}})
            return
        self._handle_gemini()

    # -- Gemini API (Antigravity CLI) ------------------------------------
    def _handle_gemini(self) -> None:
        model_id, method, stream = gemini.parse_path(self.path)
        if not model_id or method not in ("generateContent", "streamGenerateContent"):
            self._send_json(
                404, {"error": {"code": 404, "message": "unsupported path"}})
            return
        try:
            body = self._read_json()
        except ValueError as error:
            self._send_json(400, {"error": {"code": 400, "message": str(error)}})
            return

        route = self.config.route_for(model_id)
        log(self.config, "gemini model=%s -> %s (%s)"
            % (model_id, route.model, route.provider_id))
        try:
            payload, _ = gemini.build_chat_request(
                body,
                model=route.model,
                reasoning_effort=self.config.reasoning_effort,
            )
        except ValueError as error:
            self._send_json(400, {"error": {"code": 400, "message": str(error)}})
            return

        if self.config.tool_policy:
            self.config.tool_policy.select(payload)

        reply = gemini.GeminiReply(route.model)
        if stream:
            self._start_sse()
            try:
                with open_upstream(route, payload) as upstream:
                    for chunk in self._upstream_chunks(upstream):
                        for piece in reply.feed(chunk):
                            self._write_chunk(
                                ("data: %s\n\n" % json.dumps(piece)).encode())
                self._write_chunk(
                    ("data: %s\n\n" % json.dumps(reply.stream_final())).encode())
            except Exception as error:  # noqa: BLE001 - surfaced to the client
                self._write_chunk(
                    ("data: %s\n\n" % json.dumps(
                        {"error": {"code": 502, "message": str(error)}})).encode())
            self._end_chunked()
            return

        payload = dict(payload, stream=False)
        payload.pop("stream_options", None)
        try:
            with open_upstream(route, payload) as upstream:
                chunk = json.loads(upstream.read() or b"{}")
                if self.config.tool_policy:
                    self.config.tool_policy.check(chunk)
        except Exception as error:  # noqa: BLE001 - surfaced to the client
            self._send_json(
                502, {"error": {"code": 502, "message": str(error)}})
            return
        reply.feed(chunk)
        self._send_json(200, reply.full_response())


class ProxyServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(config: Config, port: int = DEFAULT_PORT) -> ProxyServer:
    handler = type("BoundHandler", (Handler,), {"config": config})
    server = ProxyServer(("127.0.0.1", port), handler)
    return server


def serve_in_thread(config: Config, port: int = DEFAULT_PORT):
    server = make_server(config, port)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server
