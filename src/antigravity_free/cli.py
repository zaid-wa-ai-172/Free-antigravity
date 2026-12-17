"""Command line entry point for antigravity-free."""

from __future__ import annotations

import argparse
import json
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Optional

from . import providers, server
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="antigravity-free",
        description="Run the Antigravity CLI against free-tier or local models.",
    )
    sub = parser.add_subparsers(dest="command")

    def common(p, with_model=True):
        p.add_argument("--provider", default="ollama", choices=sorted(providers.PROVIDERS))
        if with_model:
            p.add_argument("--model", help="upstream model id")
        p.add_argument("--upstream", help="override the provider base URL")
        p.add_argument("--key-env", help="env var holding the API key")
        p.add_argument("--port", type=int, default=DEFAULT_PORT)
        p.add_argument("--reasoning-effort", choices=["low", "medium", "high"],
                       help="forward a reasoning effort to the upstream")
        p.add_argument("--verbose", action="store_true")

    run = sub.add_parser(
        "run",
        help="start the proxy and launch Antigravity CLI against it",
    )
    common(run)
    run.add_argument("agy_args", nargs=argparse.REMAINDER,
                             help="arguments passed to agy (put them after --)")
    run.set_defaults(func=cmd_run)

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
