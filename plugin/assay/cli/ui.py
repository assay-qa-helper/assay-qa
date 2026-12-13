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
import subprocess
import sys
import time
import webbrowser
from urllib.parse import quote

from assay import paths, procs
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
    return procs.alive(pid)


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


def _read_line(stream, timeout: float) -> bytes:
    """The first line the stream writes (with its newline), or what arrived before `timeout` or the end. A reader
    thread does the reading (Windows cannot wait on a pipe with select). The stream is closed by the thread when it
    finishes, so a server that keeps running never blocks us."""
    import queue
    import threading

    chunks: queue.Queue = queue.Queue()

    def reader():
        try:
            while True:
                chunk = os.read(stream.fileno(), 64)
                chunks.put(chunk)
                if not chunk or b"\n" in chunk:
                    break
        except OSError:
            chunks.put(b"")
        finally:
            try:
                stream.close()
            except OSError:
                pass

    threading.Thread(target=reader, daemon=True).start()
    line, deadline = b"", time.monotonic() + timeout
    while not line.endswith(b"\n"):
        try:
            chunk = chunks.get(timeout=max(0.0, deadline - time.monotonic()))
        except queue.Empty:
            break
        if not chunk:
            break
        line += chunk
        if b"\n" in line:
            line = line[:line.index(b"\n") + 1]
            break
    return line


def _spawn(port: int, key: str) -> dict:
    """Start `python -m assay.ui.server` detached; the login key goes on stdin, never argv or env."""
    log_dir = paths.home() / "state"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_fd = os.open(log_dir / "ui.log", os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    if hasattr(os, "fchmod"):  # not on Windows before Python 3.13
        os.fchmod(log_fd, 0o600)
    # The server must run the same `assay` as this process: left to the interpreter's install or the working
    # directory it may resolve another checkout with an older schema, which refuses the (newer) database.
    env = dict(os.environ)
    code_root = os.path.dirname(os.path.dirname(os.path.abspath(paths.__file__)))
    env["PYTHONPATH"] = os.pathsep.join(p for p in (code_root, env.get("PYTHONPATH")) if p)
    with os.fdopen(log_fd, "ab") as log:
        proc = subprocess.Popen([sys.executable, "-m", "assay.ui.server", "--port", str(port)], env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                                close_fds=True, **procs.detached())
    try:
        proc.stdin.write((key + "\n").encode())
        proc.stdin.close()
        line = _read_line(proc.stdout, START_TIMEOUT)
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
    return "assay.ui.server" in procs.command_of(pid)


def _stop_running(st: dict | None) -> None:
    """Stop the recorded server, signalling its pid only when it is proven to be ours (a recycled pid may belong to
    anything): the server on the recorded port reports the recorded instance id, or the process is assay.ui.server."""
    if st is None or not _alive(st["pid"]):
        return
    ours = _instance(st) == st["instance"] or _is_ui_process(st["pid"])
    if not ours:
        return
    procs.stop(st["pid"])  # the tree: in a Windows venv python.exe is a stub and the server its child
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
