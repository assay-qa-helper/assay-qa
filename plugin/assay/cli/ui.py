"""`assay ui`: start (or reuse) the local web UI and open the person's browser with a one-time login link.

The login key is never printed or written: it goes only into the URL fragment handed to the browser. The running
server is recorded in ~/.assay/state/ui.json ({port, pid, control}, mode 0600); the control secret lets a later
`assay ui` ask the same server for a fresh login key, and `assay ui --stop` stop it.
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
                                           (("port", int), ("pid", int), ("control", str))):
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


def _control(st: dict, path: str) -> tuple[int, bytes] | None:
    """POST to the running server's control endpoint; None when it cannot be reached."""
    try:
        conn = http.client.HTTPConnection("127.0.0.1", st["port"], timeout=5)
        conn.request("POST", path, body=b"", headers={"X-Control": st["control"]})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data
    except (OSError, http.client.HTTPException):
        return None


def _login_key(st: dict) -> str | None:
    got = _control(st, "/control/login-key")
    if not got or got[0] != 200:
        return None
    try:
        key = json.loads(got[1]).get("key")
    except ValueError:
        return None
    return key if isinstance(key, str) and key else None


def _spawn(port: int) -> dict:
    """Start `python -m assay.ui.server` detached; the control secret goes on stdin, never argv or env."""
    control = secrets.token_urlsafe(32)
    log_dir = paths.home() / "state"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_fd = os.open(log_dir / "ui.log", os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    os.fchmod(log_fd, 0o600)
    with os.fdopen(log_fd, "ab") as log:
        proc = subprocess.Popen([sys.executable, "-m", "assay.ui.server", "--port", str(port)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                                start_new_session=True, close_fds=True)
    try:
        proc.stdin.write((control + "\n").encode())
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
    if not line.strip().isdigit():
        proc.kill()
        raise Unavailable(f"the UI server did not start; see {log_dir / 'ui.log'}")
    return {"port": int(line.strip()), "pid": proc.pid, "control": control}


def _is_ui_process(pid: int) -> bool:
    try:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return "assay.ui.server" in out.stdout


def _stop() -> dict:
    st = _read_state()
    f = paths.ui_state_file()
    if st is None:
        f.unlink(missing_ok=True)
        return {"running": False}
    acknowledged = (_control(st, "/control/stop") or (0,))[0] == 204
    deadline = time.monotonic() + 3
    while _alive(st["pid"]) and time.monotonic() < deadline:
        time.sleep(0.05)
    # Only signal a pid proven to be our server: a recycled pid may belong to anything.
    if _alive(st["pid"]) and (acknowledged or _is_ui_process(st["pid"])):
        try:
            os.kill(st["pid"], signal.SIGTERM)
        except OSError:
            pass
    f.unlink(missing_ok=True)
    return {"running": False}


@command("ui", "", help="Open the local web UI in your browser (starts it if needed; --stop stops it)",
         args=[arg("--project", default=None, help="open this project's tests"),
               arg("--port", type=int, default=0, help="port for a new server (default: any free port)"),
               arg("--stop", action="store_true", help="stop the running UI server")])
def ui(args):
    if args.stop:
        return _stop()
    st = _read_state()
    key = _login_key(st) if st and _alive(st["pid"]) else None
    if key is None:
        st = _spawn(args.port)
        _write_state(st)
        key = _login_key(st)
        if key is None:
            raise Unavailable("the UI server started but does not answer; run assay ui --stop, then assay ui")
    query = f"?project={quote(args.project, safe='')}" if args.project else ""
    webbrowser.open(f"http://127.0.0.1:{st['port']}/login{query}#{key}")
    return {"url": f"http://127.0.0.1:{st['port']}/", "running": True}
