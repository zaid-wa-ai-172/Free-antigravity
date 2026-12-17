"""Run the installed launcher and vendor CLI against an isolated stub backend."""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import fake_upstream


def main() -> int:
    vendor = 'agy'
    launcher = 'antigravity-free'
    cli_args = ['--dangerously-skip-permissions', '-p', 'Run the echo command and report what it printed.']
    expected = 'hello-from-antigravity'
    for executable in (vendor, launcher):
        if not shutil.which(executable):
            print("FAIL: %s not installed" % executable)
            return 1
    subprocess.run([vendor, "--version"], check=True)
    fake_upstream._Handler.requests.clear()
    backend = fake_upstream.start(0)
    try:
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp) / "home"
            home.mkdir()
            env = dict(os.environ, HOME=str(home),
                       XDG_CONFIG_HOME=str(home / ".config"),
                       XDG_CACHE_HOME=str(home / ".cache"),
                       XDG_DATA_HOME=str(home / ".local/share"),
                       XDG_STATE_HOME=str(home / ".local/state"))
            command = [launcher, "run", "--provider", "custom", "--model", "stub-model",
                       "--upstream", "http://127.0.0.1:%d/v1" % backend.server_port,
                       "--port", "0", "--", *cli_args]
            result = subprocess.run(command, cwd=temp, env=env, capture_output=True,
                                    text=True, stdin=subprocess.DEVNULL, timeout=120)
    finally:
        backend.shutdown()
        backend.server_close()
    print(result.stdout)
    if result.returncode:
        print(result.stderr)
    requests = fake_upstream._Handler.requests
    last = requests[-1] if requests else {}
    tool_messages = [m for m in last.get("messages", []) if m.get("role") == "tool"]
    checks = {
        "CLI exited 0": result.returncode == 0,
        "shell tool ran and returned its output": any(expected in str(m.get("content")) for m in tool_messages),
        "assistant reply streamed": "tool said:" in result.stdout and expected in result.stdout,
        "two upstream turns": len(requests) == 2,
        "target model passed through": bool(requests) and all(r.get("model") == "stub-model" for r in requests),
    }
    for name, ok in checks.items():
        print(("PASS  " if ok else "FAIL  ") + name)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
