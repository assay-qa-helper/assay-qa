"""Open and close the Playwright CLI session for one app of an environment, wherever this user runs it: `open` on this
computer, `attach --endpoint` for a Playwright server, `attach --cdp` for a CDP browser. Agents only name the app;
the machine (local config) decides how the session is made. Which sessions Assay opened, and how, is kept in
~/.assay/state/browser-sessions.json so closing never closes a browser Assay did not start."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import tempfile

from assay import paths
from assay.errors import Invalid

DRIVER = "playwright-cli"
TIMEOUT = 120
NOT_DRIVABLE = ("screen", "runner")


def _state_file():
    return paths.home() / "state" / "browser-sessions.json"


def _read() -> dict:
    try:
        data = json.loads(_state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(data: dict) -> None:
    f = _state_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=f.parent, prefix=".browser-sessions-")
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump(data, out, indent=1)
    os.replace(tmp, f)


def _remember(session: str, record: dict | None) -> None:
    data = _read()
    if record is None:
        data.pop(session, None)
    else:
        data[session] = record
    _write(data)


def _pw(*args: str) -> None:
    try:
        proc = subprocess.run([DRIVER, *args], capture_output=True, text=True, errors="replace", timeout=TIMEOUT)
    except FileNotFoundError:
        raise Invalid(f"{DRIVER} is not installed or not on PATH (npm install -g @playwright/cli@latest)") from None
    except subprocess.TimeoutExpired:
        raise Invalid(f"{DRIVER} {args[0] if args[0][:3] != '-s=' else args[1]} timed out") from None
    if proc.returncode != 0:
        tail = " ".join((proc.stderr or proc.stdout or "").strip().splitlines()[-3:])
        raise Invalid(f"{DRIVER} failed ({' '.join(a for a in args if not a.startswith('--endpoint') and not a.startswith('--cdp'))}): {tail}")


def attach(session: str, *, endpoint: str | None = None, cdp: str | None = None) -> None:
    _pw("attach", f"--endpoint={endpoint}" if endpoint else f"--cdp={cdp}", f"--session={session}")


def open_session(session: str, app: str, machine_name: str, machine: dict | None, url: str | None,
                 headed: bool = False) -> dict:
    """Open `session` for a web app at `url` on the given machine (None: this computer)."""
    kind = (machine or {}).get("kind", "local")
    if kind in NOT_DRIVABLE:
        raise Invalid(f"machine {machine_name} is a {kind} machine; Assay cannot drive apps there yet")
    if kind == "local":
        _pw(f"-s={session}", "open", *([url] if url else []), *(["--headed"] if headed else []))
        _remember(session, {"mode": "open", "app": app, "machine": machine_name})
        return {"session": session, "app": app, "machine": machine_name, "mode": "open", "url": url}
    if kind == "playwright-server":
        attach(session, endpoint=machine["endpoint"])
    elif kind == "cdp":
        attach(session, cdp=machine["endpoint"])
    else:
        raise Invalid(f"machine {machine_name}: kind {kind} is not supported here")
    _remember(session, {"mode": "attach", "app": app, "machine": machine_name})
    if url:
        _pw(f"-s={session}", "goto", url)
    return {"session": session, "app": app, "machine": machine_name, "mode": "attach", "url": url}


def close_session(session: str) -> dict:
    """Detach from a browser Assay attached to (it keeps running), close one it opened; stop an app it launched."""
    record = _read().get(session) or {"mode": "open"}
    _pw(f"-s={session}", "detach" if record.get("mode") == "attach" else "close")
    pid = record.get("pid")
    if pid:
        try:
            os.kill(int(pid), signal.SIGTERM)
        except (OSError, ValueError):
            pass
    _remember(session, None)
    return {"closed": session, "mode": record.get("mode")}
