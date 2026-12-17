"""Read-only localhost setup dashboard for the installed launcher."""

import json
import sys
import webbrowser
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files

from .providers import PROVIDERS

DEFAULT_PORT = 8769
COMMAND = "antigravity-free"
REPOSITORY = "Free-antigravity"
_BIND = "127.0.0.1"
_ASSETS = {
    "/": ("dashboard.html", "text/html; charset=utf-8"),
    "/dashboard.css": ("dashboard.css", "text/css; charset=utf-8"),
    "/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
}
_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)


class _DashboardHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        port = self.server.server_port
        hosts = self.headers.get_all("Host", [])
        if len(hosts) != 1 or hosts[0] not in (f"{_BIND}:{port}", f"localhost:{port}"):
            self.send_error(403)
            return
        if self.path == "/catalog.json":
            body = json.dumps({
                "command": COMMAND,
                "repository": REPOSITORY,
                "providers": [asdict(provider) for provider in PROVIDERS.values()],
            }).encode("utf-8")
            media = "application/json; charset=utf-8"
        elif self.path in _ASSETS:
            filename, media = _ASSETS[self.path]
            body = files(__package__).joinpath(filename).read_bytes()
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def make_dashboard(port=DEFAULT_PORT):
    """Create the read-only dashboard server on IPv4 loopback."""
    return ThreadingHTTPServer((_BIND, port), _DashboardHandler)


def cmd_dashboard(args):
    if not 0 <= args.port <= 65535:
        print("Dashboard port must be between 0 and 65535.", file=sys.stderr)
        return 2
    try:
        server = make_dashboard(args.port)
    except OSError as exc:
        print(f"Could not start dashboard: {exc}. Try --port 0.", file=sys.stderr)
        return 1
    with server:
        url = f"http://{_BIND}:{server.server_port}/"
        print(f"Dashboard: {url}  (Ctrl+C to stop)", flush=True)
        if not args.no_open:
            try:
                webbrowser.open(url)
            except (OSError, webbrowser.Error):
                pass  # The printed URL is also a manual fallback.
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
