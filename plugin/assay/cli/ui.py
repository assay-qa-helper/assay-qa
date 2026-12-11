"""`assay ui`: start the local web UI and open the person's browser with a one-time login link.

The login key is minted here, handed to the new server process on stdin, and otherwise goes only into the URL
fragment given to the browser: it is never printed, put in argv or env, or written to a file. No other credential
exists. The running server is recorded in ~/.assay/state/ui.json ({port, pid, instance}, mode 0600); the instance id
grants nothing and only proves that a recorded pid is still our server before it is signalled. A second `assay ui`
replaces the running server (open UI tabs are signed out), and `assay ui --stop` stops it.
"""
from __future__ import annotations

import http.client
import json
import os
import secrets
import selectors
import signal
import subprocess
import sys
import time
import webbrowser
from urllib.parse import quote

from assay import paths
from assay.cli import arg, command
from assay.errors import Unavailable

START_TIMEOUT = 30


def _read_state() -> dict | None:
    try:
        st = json.loads(paths.ui_state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(st, dict) or not all(isinstance(st.get(k), t) for k, t in
                                           (("port", int), ("pid", int), ("instance", str))):
        return None
    return st


def _write_state(st: dict) -> None:
    f = paths.ui_state_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f".ui.json.{secrets.token_hex(8)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(st, fh)
        os.replace(tmp, f)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _alive(pid: int) -> bool:
    try:
        os.waitpid(pid, os.WNOHANG)  # reap it if it is our own exited child
    except ChildProcessError:
        pass
    except OSError:
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _instance(st: dict) -> str | None:
    """The instance id the server on the recorded port reports; None when nothing answers."""
    try:
        conn = http.client.HTTPConnection("127.0.0.1", st["port"], timeout=5)
        conn.request("GET", "/instance")
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return json.loads(data).get("instance") if resp.status == 200 else None
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return None


def _spawn(port: int, key: str) -> dict:
    """Start `python -m assay.ui.server` detached; the login key goes on stdin, never argv or env."""
    log_dir = paths.home() / "state"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_fd = os.open(log_dir / "ui.log", os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    os.fchmod(log_fd, 0o600)
    # The server must run the same `assay` as this process: left to the interpreter's install or the working
    # directory it may resolve another checkout with an older schema, which refuses the (newer) database.
    env = dict(os.environ)
    code_root = os.path.dirname(os.path.dirname(os.path.abspath(paths.__file__)))
    env["PYTHONPATH"] = os.pathsep.join(p for p in (code_root, env.get("PYTHONPATH")) if p)
    with os.fdopen(log_fd, "ab") as log:
        proc = subprocess.Popen([sys.executable, "-m", "assay.ui.server", "--port", str(port)], env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                                start_new_session=True, close_fds=True)
    try:
        proc.stdin.write((key + "\n").encode())
        proc.stdin.close()
        line = b""
        sel = selectors.DefaultSelector()
        sel.register(proc.stdout, selectors.EVENT_READ)
        deadline = time.monotonic() + START_TIMEOUT
        while not line.endswith(b"\n") and time.monotonic() < deadline:
            if sel.select(timeout=max(0.0, deadline - time.monotonic())):
                chunk = os.read(proc.stdout.fileno(), 64)
                if not chunk:
                    break
                line += chunk
        sel.close()
        proc.stdout.close()
    except OSError:
        line = b""
    parts = line.decode("ascii", "replace").split()
    if len(parts) != 2 or not parts[0].isdigit():
        try:
            code = proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            code = None
        proc.kill()
        try:
            tail = (log_dir / "ui.log").read_text(errors="replace").strip().splitlines()[-5:]
        except OSError:
            tail = []
        why = f" (exit code {code})" if code is not None else " (no answer within the start timeout)"
        detail = (": " + " | ".join(tail)) if tail else ""
        raise Unavailable(f"the UI server did not start{why}; log {log_dir / 'ui.log'}{detail}")
    return {"port": int(parts[0]), "pid": proc.pid, "instance": parts[1]}


def _is_ui_process(pid: int) -> bool:
    try:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return "assay.ui.server" in out.stdout


def _stop_running(st: dict | None) -> None:
    """Stop the recorded server, signalling its pid only when it is proven to be ours (a recycled pid may belong to
    anything): the server on the recorded port reports the recorded instance id, or the process is assay.ui.server."""
    if st is None or not _alive(st["pid"]):
        return
    ours = _instance(st) == st["instance"] or _is_ui_process(st["pid"])
    if not ours:
        return
    try:
        os.kill(st["pid"], signal.SIGTERM)
    except OSError:
        return
    deadline = time.monotonic() + 5
    while _alive(st["pid"]) and time.monotonic() < deadline:
        time.sleep(0.05)


def _stop() -> dict:
    _stop_running(_read_state())
    paths.ui_state_file().unlink(missing_ok=True)
    return {"running": False}


@command("ui", "", help="Open the local web UI in your browser (starts a fresh server; --stop stops it)",
         args=[arg("--project", default=None, help="open this project's tests"),
               arg("--port", type=int, default=0, help="port for a new server (default: any free port)"),
               arg("--stop", action="store_true", help="stop the running UI server")])
def ui(args):
    if args.stop:
        return _stop()
    _stop_running(_read_state())
    key = secrets.token_urlsafe(32)
    st = _spawn(args.port, key)
    _write_state(st)
    query = f"?project={quote(args.project, safe='')}" if args.project else ""
    opened = webbrowser.open(f"http://127.0.0.1:{st['port']}/login{query}#{key}")
    out = {"url": f"http://127.0.0.1:{st['port']}/", "running": True}
    if not opened:
        out.update(opened=False, hint="No browser could be opened; run assay ui on a machine with a browser")
    return out
