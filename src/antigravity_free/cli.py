"""Command line entry point for antigravity-free."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Optional

from . import providers, server
from . import telegram_bridge, telegram_task, telegram_voice
from .telegram_policy import ToolPolicy
from .dashboard import DEFAULT_PORT as DASHBOARD_PORT, cmd_dashboard
from .server import Config, DEFAULT_PORT

def cmd_models(args) -> int:
    for provider in providers.PROVIDERS.values():
        kind = "local" if provider.local else "cloud"
        key = provider.key_env or "-"
        print("%-12s %-26s %-6s key=%-20s %s" % (
            provider.id, provider.label, kind, key, provider.base_url))
        if provider.models:
            for model in provider.models:
                print("    %s/%s" % (provider.id, model))
    return 0


AGY_INSTALL_HINT = (
    "Install Antigravity CLI with: "
    "curl -fsSL https://antigravity.google/cli/install.sh | bash"
)


def _antigravity_settings(provider_id: str, model: str, *, label: str,
                          supports_thinking: bool) -> dict:
    slug = "%s/%s" % (provider_id, model)
    return {
        "modelProvider": "gemini",
        "customModelsConfig": {
            "customModels": {
                slug: {
                    "modelName": "gemini-api:///models/" + slug,
                    "label": label,
                    "toolFormatterType": "TOOL_FORMATTER_TYPE_NONE",
                    "modelFeatures": {
                        "supportsImages": False,
                        "supportsVideo": False,
                        "supportsAudio": False,
                        "supportsPdf": False,
                        "supportsToolCalls": True,
                        "supportsThinking": supports_thinking,
                    },
                }
            }
        },
    }


def cmd_run(args) -> int:
    agy = shutil.which("agy")
    if not agy:
        print("agy not found on PATH. " + AGY_INSTALL_HINT)
        return 1
    provider = providers.get(args.provider)
    model = args.model or (provider.models[0] if provider.models else "local-model")
    config = Config(
        provider=args.provider,
        model=model,
        upstream=args.upstream,
        key_env=args.key_env,
        reasoning_effort=args.reasoning_effort,
        verbose=args.verbose,
    )
    settings = _antigravity_settings(
        args.provider,
        model,
        label="%s (%s)" % (model, provider.label),
        supports_thinking=bool(args.reasoning_effort),
    )
    with tempfile.TemporaryDirectory(prefix="antigravity-free-") as directory:
        settings_path = Path(directory) / "settings.json"
        settings_path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
        config.client_token = secrets.token_urlsafe(32)
        handle = server.serve_in_thread(config, args.port)
        env = providers.client_env(args.key_env)
        env["GOOGLE_GEMINI_BASE_URL"] = "http://127.0.0.1:%d" % handle.server_port
        env["GEMINI_API_KEY"] = config.client_token
        slug = "%s/%s" % (args.provider, model)
        command = [agy, "--settings", str(settings_path), "--model", slug] + args.agy_args
        try:
            return subprocess.call(command, env=env)
        except KeyboardInterrupt:
            return 130
        finally:
            handle.shutdown()
            handle.server_close()



class _TelegramConfig(Config):
    def route_for(self, requested_model: str):
        # A Telegram task cannot switch the proxy to another provider or endpoint.
        return super().route_for("")


def _telegram_reply(stdout: str) -> str:
    answer = ""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue

        result = event.get("result") or {}
        if event.get("event") == "result":
            if result.get("status") not in ("SUCCESS", "OK", "COMPLETED"):
                raise RuntimeError("Antigravity could not complete the task.")
            answer = result.get("response", "")

    return answer


def cmd_telegram(args) -> int:
    try:
        workspace = telegram_task.workspace_root(args.workspace)
        if args.isolated:
            binary = telegram_task.native_binary("agy", args.cli_binary)
            runner = telegram_task.Sandbox(workspace, binary)
        else:
            binary_path = args.cli_binary or shutil.which("agy")
            if not binary_path:
                raise ValueError("Install agy or set --cli-binary first.")
            binary = Path(binary_path).expanduser().resolve(strict=True)
            runner = telegram_task.NativeGuardrails(workspace, binary)
        runner.preflight()
    except (OSError, ValueError) as error:
        print("Telegram cannot start: %s" % error, file=sys.stderr)
        return 2

    provider = providers.get(args.provider)
    model = args.model or (provider.models or ("local-model",))[0]
    token = secrets.token_urlsafe(32)
    config = _TelegramConfig(provider=args.provider, model=model, upstream=args.upstream,
                             key_env=args.key_env, reasoning_effort=args.reasoning_effort,
                             client_token=token,
                             tool_policy=ToolPolicy(workspace, Path("/workspace") if args.isolated else workspace,
                                                    "antigravity"))
    bot_token = os.environ.get(telegram_bridge.TOKEN_ENV)
    if bot_token and config.route_for("").api_key == bot_token:
        print("The Telegram token cannot also be used as the provider API key.", file=sys.stderr)
        return 2

    def configure(runtime, port, isolated, prompt):
        prompt = ("This is a Telegram coding task. Use only the advertised file tools inside the startup workspace. Do not use terminal, web, MCP, or subagent tools. "
                  "Do not claim you ran tests. User request follows:\n\n" + prompt)
        settings = _antigravity_settings(args.provider, model, label=provider.label,
                                         supports_thinking=bool(args.reasoning_effort))
        settings.update(toolPermission="request-review", allowNonWorkspaceAccess=False,
                        disableSlashCommands=True, permissions={"deny": [
                            "command(*)", "unsandboxed(*)", "read_url(*)", "execute_url(*)", "mcp(*)",
                        ]})
        (runtime / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        settings_location = "/bridge/settings.json" if isolated else str(runtime / "settings.json")
        command = ["--no-server", "--settings", settings_location, "--model", "%s/%s" % (args.provider, model),
                   "--mode", "accept-edits", "--disable-slash-commands", "--input-format", "stream-json",
                   "--output-format", "stream-json", "--print-timeout", "180s"]
        stdin = json.dumps({"event": "user", "message": {"content": prompt}}) + "\n"
        env = {"GOOGLE_GEMINI_BASE_URL": "http://127.0.0.1:%d" % port, "GEMINI_API_KEY": token}
        return command, env, stdin, _telegram_reply

    bridge_config = telegram_bridge.config_from_env(
        label="antigravity-free", workspace=workspace, voice_provider=args.voice,
        allowed_chats=args.allowed_chat or None,
        state_dir=Path(args.state_dir).expanduser() if args.state_dir else None)
    bridge_config.history_turns = args.history_turns

    def answer(prompt, cancel):
        return telegram_task.run_task(
            runner, lambda: server.serve_in_thread(config, 0), configure, prompt, cancel)

    print("Telegram workspace: %s" % workspace, flush=True)
    print("Mode: %s" % ("Linux isolation" if args.isolated else "native CLI guardrails (not OS isolation)"),
          flush=True)
    print("Voice notes: %s" % telegram_voice.describe(bridge_config.voice_provider), flush=True)
    print("Chat history: on (%d turns per conversation)" % bridge_config.history_turns, flush=True)
    print("Groups: %s" % (", ".join(str(c) for c in sorted(bridge_config.allowed_chats))
                          if bridge_config.allowed_chats else "private chat only"), flush=True)
    return telegram_bridge.serve(answer, bridge_config)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="antigravity-free",
        description="Run the Antigravity CLI against free-tier or local models.",
    )
    sub = parser.add_subparsers(dest="command")

    def common(p, with_model=True, launcher_flags=True):
        p.add_argument("--provider", default="ollama", choices=sorted(providers.PROVIDERS))
        if with_model:
            p.add_argument("--model", help="upstream model id")
        p.add_argument("--upstream", help="override the provider base URL")
        p.add_argument("--key-env", help="env var holding the API key")
        if launcher_flags:
            p.add_argument("--port", type=int, default=DEFAULT_PORT)
        p.add_argument("--reasoning-effort", choices=["low", "medium", "high"],
                       help="forward a reasoning effort to the upstream")
        if launcher_flags:
            p.add_argument("--verbose", action="store_true")

    run = sub.add_parser(
        "run",
        help="start the proxy and launch Antigravity CLI against it",
    )
    common(run)
    run.add_argument("agy_args", nargs=argparse.REMAINDER,
                             help="arguments passed to agy (put them after --)")
    run.set_defaults(func=cmd_run)

    telegram = sub.add_parser("telegram", help="run a private Telegram coding bot in the foreground")
    common(telegram, launcher_flags=False)
    telegram.add_argument("--workspace", required=True, help="absolute path to one dedicated project folder")
    telegram.add_argument("--cli-binary", help="path to the installed native CLI binary")
    telegram.add_argument("--isolated", action="store_true", help="require Linux bubblewrap isolation")
    telegram.add_argument("--voice", choices=sorted(telegram_voice.PROVIDERS),
                          help="voice-note transcription: off, local Whisper, or a hosted provider")
    telegram.add_argument("--allowed-chat", type=int, action="append",
                          help="extra numeric Telegram chat id the bot may answer in (group/supergroup)")
    telegram.add_argument("--state-dir", help="folder for conversation history (default: user state folder)")
    telegram.add_argument("--history-turns", type=int, default=40,
                          help="how many earlier turns to send with each task")
    telegram.set_defaults(func=cmd_telegram)

    dashboard = sub.add_parser("dashboard", help="open the local setup dashboard")
    dashboard.add_argument("--port", type=int, default=DASHBOARD_PORT,
                           help="dashboard port (0 picks a free port)")
    dashboard.add_argument("--no-open", action="store_true", help="print the URL without opening a browser")
    dashboard.set_defaults(func=cmd_dashboard)

    models = sub.add_parser("models", help="list known providers and models")
    models.set_defaults(func=cmd_models)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 1
    if getattr(args, "agy_args", None) and args.agy_args and args.agy_args[0] == "--":
        args.agy_args = args.agy_args[1:]
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
