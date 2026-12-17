"""Narrow Telegram tool calls before the native agent receives them."""

from __future__ import annotations

import json
import re
from pathlib import Path


class DeniedTool(OSError):
    def __init__(self):
        super().__init__("The Telegram task requested a tool or path outside its file-edit policy.")


class ToolPolicy:
    def __init__(self, workspace: Path, backend_workspace: Path, vendor: str):
        self.workspace = workspace
        self.backend_workspace = backend_workspace
        self.vendor = vendor
        self.tools = ({"apply_patch", "exec_command", "shell_command"} if vendor == "codex"
                      else {"read_file", "write_file", "edit_file"})

    def select(self, payload):
        if "tools" in payload:
            payload["tools"] = [t for t in payload["tools"]
                                if (t.get("function") or {}).get("name") in self.tools]

    def path(self, value):
        if not isinstance(value, str) or not value or "\0" in value:
            raise DeniedTool()
        path = Path(value)
        if path.is_absolute():
            try:
                path = path.relative_to(self.backend_workspace)
            except ValueError:
                raise DeniedTool() from None
        if path.drive or any(p.lower() in ("..", ".git", ".ssh", ".codex", ".gemini", ".antigravity")
                             or p.lower().startswith(".env") or ":" in p
                             or p.rstrip(" .") != p for p in path.parts):
            raise DeniedTool()
        try:
            target = (self.workspace / path).resolve(strict=False)
            target.relative_to(self.workspace)
            if target == self.workspace and path.parts:
                raise DeniedTool()
        except (ValueError, RuntimeError, OSError):
            raise DeniedTool() from None
        return target

    def allow(self, name, raw):
        if name not in self.tools:
            raise DeniedTool()
        try:
            args = json.loads(raw or "{}")
        except ValueError:
            raise DeniedTool() from None
        if not isinstance(args, dict):
            raise DeniedTool()
        if self.vendor != "codex":
            if args.get("ArtifactMetadata") is not None:
                raise DeniedTool()
            self.path(args.get("Path"))
            return
        if name == "apply_patch":
            patch = args.get("input")
            if not isinstance(patch, str) or not patch.startswith("*** Begin Patch\n"):
                raise DeniedTool()
            changes = 0
            for line in patch.splitlines():
                match = re.match(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$", line)
                if match:
                    path = match[1]
                    if (path.strip() != path or not re.fullmatch(r"[A-Za-z0-9_./ -]+", path)
                            or self.path(path) == self.workspace):
                        raise DeniedTool()
                    changes += 1
            if not changes:
                raise DeniedTool()
            return
        # Only small, fixed read commands; no metacharacters, arbitrary switches,
        # executable selection, shell escalation, or persistent sessions.
        command = args.get("cmd") or args.get("command")
        if (args.get("sandbox_permissions") not in (None, "use_default")
                or any(args.get(flag) for flag in ("shell", "tty", "login", "prefix_rule"))
                or (args.get("workdir") is not None
                    and self.path(args["workdir"]) != self.workspace)
                or not isinstance(command, str)):
            raise DeniedTool()
        if command in {"pwd", "ls", "ls -a", "ls -la", "rg --files", "Get-Location", "Get-ChildItem"}:
            return
        match = re.fullmatch(r"(?:ls|cat|Get-Content|Get-ChildItem) ([A-Za-z0-9_./-]+)", command)
        if not match or match[1].startswith("-") or not self.path(match[1]).exists():
            raise DeniedTool()

    def stream(self, chunks):
        buffer, calls, size = [], {}, 0
        for chunk in chunks:
            size += len(json.dumps(chunk))
            if size > 2_000_000 or len(buffer) >= 10000:
                raise DeniedTool()
            buffer.append(chunk)
            self.check(chunk)
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                if delta.get("function_call"):
                    raise DeniedTool()
                for call in delta.get("tool_calls") or []:
                    key = (choice.get("index", 0), call.get("index", 0))
                    record = calls.setdefault(key, ["", ""])
                    function = call.get("function") or {}
                    record[0] += function.get("name") or ""
                    record[1] += function.get("arguments") or ""
        for name, args in calls.values():
            self.allow(name, args)
        yield from buffer

    def check(self, chunk):
        for choice in chunk.get("choices") or []:
            message = choice.get("message") or {}
            if message.get("function_call"):
                raise DeniedTool()
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                self.allow(function.get("name"), function.get("arguments"))
