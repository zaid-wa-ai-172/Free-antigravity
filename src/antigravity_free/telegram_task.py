"""Run a native coding CLI in a Linux workspace sandbox for Telegram."""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
import selectors
import shutil
import socket
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import time


NATIVE_PROXY_PORT = 18270
TASK_TIMEOUT = 900
MAX_WORKSPACE_ENTRIES = 60000
# No message content comes through this script or argv. The CLI receives it on stdin.
START = '''
/usr/bin/socat TCP4-LISTEN:18270,bind=127.0.0.1,reuseaddr,fork UNIX-CONNECT:/bridge/provider.sock &
relay_pid=$!
for attempt in 1 2 3 4 5 6 7 8 9 10; do
    if /usr/bin/socat -T1 - TCP4:127.0.0.1:18270,connect-timeout=1 </dev/null >/dev/null 2>&1; then
        exec "$@"
    fi
    kill -0 "$relay_pid" 2>/dev/null || exit 1
    sleep 0.1
done
exit 1
'''


def workspace_root(path: str) -> Path:
    original = Path(path).expanduser()
    if not original.is_absolute():
        raise ValueError("--workspace must be an absolute path to a dedicated project folder.")
    root = original.resolve(strict=True)
    home = Path.home().resolve()
    if not root.is_dir() or root == home or root in home.parents:
        raise ValueError("--workspace must be a project folder, not your home or disk root.")
    return root


def verify_workspace(root: Path):
    """Refuse hard links, symlinks, mount crossings, and special files."""
    count = 0
    if root.resolve(strict=True) != root:
        raise ValueError("Workspace path changed after startup.")
    device = root.stat().st_dev
    todo = [root]
    while todo:
        with os.scandir(todo.pop()) as directory:
            for entry in directory:
                count += 1
                if count > MAX_WORKSPACE_ENTRIES:
                    raise ValueError("Workspace is too large; use a small disposable copy.")
                info = entry.stat(follow_symlinks=False)
                if (info.st_dev != device or entry.is_symlink()
                        or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
                    raise ValueError("Workspace contains a symlink or mounted filesystem.")
                if stat.S_ISDIR(info.st_mode):
                    if Path(entry.path).is_mount():
                        raise ValueError("Workspace contains a mounted filesystem.")
                    todo.append(entry.path)
                elif not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
                    raise ValueError("Workspace contains a special file or hard link.")


def native_binary(name: str, explicit) -> Path:
    found = explicit or shutil.which(name)
    if not found:
        raise ValueError("Install the vendor CLI or pass --cli-binary with its native binary path.")
    try:
        binary = Path(found).expanduser().resolve(strict=True)
        if _elf(binary):
            return binary
        if name == "codex" and binary.name == "codex.js":
            for package in (binary.parent.parent, binary.parent.parent.parent):
                for candidate in package.glob("**/vendor/*linux-musl/bin/codex"):
                    if _elf(candidate):
                        return candidate.resolve(strict=True)
    except OSError:
        pass
    raise ValueError("Pass --cli-binary with the absolute path to the vendor's Linux native binary (not a script).")


def _elf(path: Path) -> bool:
    if not path.is_file() or not os.access(path, os.X_OK):
        return False
    with path.open("rb") as executable:
        return executable.read(4) == b"\x7fELF"


class TaskCancelled(Exception):
    """Raised when the owner stops a task from the chat."""


def _stop(process):
    try:
        process.kill()
    except OSError:
        pass


def _run_process(argv, stdin_text, env, cancel=None, cwd=None):
    """Run one CLI process, killing it promptly when the owner sends /stop."""
    process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, cwd=cwd, env=env, text=True,
                               encoding="utf-8", errors="replace")
    deadline = time.monotonic() + TASK_TIMEOUT
    payload = stdin_text
    while True:
        try:
            out, _err = process.communicate(input=payload, timeout=0.25)
            return process.returncode, out
        except subprocess.TimeoutExpired:
            payload = None
            if cancel is not None and cancel.is_set():
                _stop(process)
                process.communicate()
                raise TaskCancelled() from None
            if time.monotonic() > deadline:
                _stop(process)
                process.communicate()
                raise RuntimeError("The coding task timed out.") from None


class _Relay(getattr(socketserver, "ThreadingUnixStreamServer", object)):
    daemon_threads = True
    block_on_close = False


class _RelayHandler(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            with socket.create_connection(("127.0.0.1", self.server.port), timeout=5) as upstream:
                upstream.settimeout(TASK_TIMEOUT)
                self.request.settimeout(TASK_TIMEOUT)
                with selectors.DefaultSelector() as active:
                    active.register(upstream, selectors.EVENT_READ, self.request)
                    active.register(self.request, selectors.EVENT_READ, upstream)
                    while active.get_map():
                        ready = active.select(TASK_TIMEOUT)
                        if not ready:
                            return
                        for key, _ in ready:
                            chunk = key.fileobj.recv(65536)
                            if chunk:
                                key.data.sendall(chunk)
                            else:
                                active.unregister(key.fileobj)
                                with contextlib.suppress(OSError):
                                    key.data.shutdown(socket.SHUT_WR)
        except OSError:
            pass


@contextlib.contextmanager
def provider_socket(directory: Path, port: int):
    server = _Relay(str(directory / "provider.sock"), _RelayHandler)
    server.port = port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class Sandbox:
    def __init__(self, root: Path, cli: Path):
        if sys.platform != "linux":
            raise ValueError("This Telegram runner currently requires Linux with bubblewrap and socat.")
        self.bwrap = shutil.which("bwrap")
        if not self.bwrap or not Path("/usr/bin/socat").is_file():
            raise ValueError("Install bubblewrap and socat (system packages) to use Telegram coding tasks.")
        self.root = root
        self.cli = cli

    def _prefix(self):
        flags = [self.bwrap, "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
                 "--clearenv", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
                 "--dir", "/home/agent", "--dir", "/bridge", "--dir", "/etc",
                 "--setenv", "HOME", "/home/agent", "--setenv", "PATH", "/usr/bin:/bin",
                 "--setenv", "LANG", "C.UTF-8", "--setenv", "TMPDIR", "/tmp"]
        for path in ("/usr/bin", "/usr/lib", "/usr/lib64", "/usr/libexec", "/usr/share", "/bin", "/lib", "/lib64"):
            if os.path.islink(path):
                flags.extend(["--symlink", os.readlink(path), path])
            elif os.path.isdir(path):
                flags.extend(["--ro-bind", path, path])
        return flags

    def preflight(self):
        verify_workspace(self.root)
        flags = [*self._prefix(), "--ro-bind", str(self.cli), "/vendor-cli", "--",
                 "/vendor-cli", "--version"]
        try:
            result = subprocess.run(flags, env={}, capture_output=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError("Could not start the native CLI in the Linux sandbox.") from None
        if result.returncode:
            raise ValueError("Linux sandbox is unavailable or incompatible; no unsandboxed tasks will run.")

    def run(self, runtime: Path, vendor_args, client_env, prompt: str, cancel=None) -> str:
        verify_workspace(self.root)
        flags = [*self._prefix(), "--bind", str(self.root), "/workspace", "--chdir", "/workspace",
                 "--ro-bind", str(runtime), "/bridge", "--ro-bind", str(self.cli), "/vendor-cli"]
        for name, value in client_env.items():
            flags.extend(["--setenv", name, value])
        code, out = _run_process(
            [*flags, "--", "/usr/bin/sh", "-c", START, "vendor", "/vendor-cli", *vendor_args],
            prompt, {}, cancel=cancel,
        )
        if code:
            raise RuntimeError("The native CLI task failed.")
        return out


class NativeGuardrails:
    def __init__(self, root: Path, cli: Path):
        self.root, self.cli = root, cli

    def preflight(self):
        verify_workspace(self.root)
        if not self.cli.is_file():
            raise ValueError("Install the vendor CLI or pass --cli-binary with its path.")

    def run(self, runtime: Path, vendor_args, client_env, prompt: str, cancel=None) -> str:
        verify_workspace(self.root)
        home = runtime / "home"
        home.mkdir()
        (home / ".codex").mkdir()
        scratch = runtime / "scratch"
        scratch.mkdir()
        env = {key: os.environ[key] for key in
               ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL")
               if key in os.environ}
        env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home / ".codex"),
                   XDG_CONFIG_HOME=str(home / ".config"), XDG_CACHE_HOME=str(home / ".cache"),
                   XDG_DATA_HOME=str(home / ".local/share"), XDG_STATE_HOME=str(home / ".local/state"),
                   APPDATA=str(home / "AppData/Roaming"), LOCALAPPDATA=str(home / "AppData/Local"),
                   TMP=str(scratch), TEMP=str(scratch), TMPDIR=str(scratch),
                   GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_TERMINAL_PROMPT="0")
        env.update(client_env)
        if self.cli.suffix.lower() in {".cmd", ".bat"}:
            raise ValueError("Pass --cli-binary with the native .exe rather than a shell wrapper.")
        code, out = _run_process([str(self.cli), *vendor_args], prompt, env, cancel=cancel,
                                 cwd=str(self.root))
        if code:
            raise RuntimeError("The native CLI task failed.")
        return out


def run_task(runner, make_proxy, configure, prompt: str, cancel=None):
    """The Bot API token never enters a native CLI subprocess or its workspace."""
    isolated = isinstance(runner, Sandbox)
    with tempfile.TemporaryDirectory(prefix="free-telegram-", dir="/tmp" if isolated else None) as path:
        runtime = Path(path)
        handle = make_proxy()
        try:
            port = NATIVE_PROXY_PORT if isolated else handle.server_port
            relay = provider_socket(runtime, handle.server_port) if isolated else contextlib.nullcontext()
            with relay:
                argv, env, stdin, extract = configure(runtime, port, isolated, prompt)
                return extract(runner.run(runtime, argv, env, stdin, cancel))
        finally:
            handle.shutdown()
            handle.server_close()
