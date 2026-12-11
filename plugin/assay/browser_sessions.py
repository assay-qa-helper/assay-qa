"""Open and close the Playwright CLI session for one app of an environment, wherever this user runs it: `open` on this
computer, `attach --endpoint` for a Playwright server, `attach --cdp` for a CDP browser. Agents only name the app;
the machine (local config) decides how the session is made. Which sessions Assay opened, and how, is kept in
~/.assay/state/browser-sessions.json so closing never closes a browser Assay did not start."""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from assay import paths
from assay.errors import Invalid

DRIVER = "playwright-cli"
TIMEOUT = 120
NOT_DRIVABLE = ("screen", "runner")
CONTAINER_PORT = 3000
START_TIMEOUT = 60
LAUNCH_TIMEOUT = 30  # seconds for a desktop app to open its debugging port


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


def playwright_version() -> str:
    """The playwright-core version playwright-cli uses: a Playwright server must have the same major.minor."""
    exe = shutil.which(DRIVER)
    if exe:
        root = Path(os.path.realpath(exe)).parent
        for candidate in (root / "node_modules" / "playwright-core" / "package.json",
                          root.parent / "lib" / "node_modules" / "@playwright" / "cli" / "node_modules"
                          / "playwright-core" / "package.json"):
            try:
                return json.loads(candidate.read_text(encoding="utf-8"))["version"]
            except (OSError, ValueError, KeyError):
                continue
    raise Invalid(f"cannot tell which Playwright version {DRIVER} uses, so no matching server image can be chosen; "
                  "give the machine an image yourself: assay machine add NAME --kind docker --image …",
                  code="playwright_version_unknown")


def _base(version: str) -> str:
    return re.match(r"\d+\.\d+\.\d+", version).group(0)


def default_image() -> str:
    return f"mcr.microsoft.com/playwright:v{_base(playwright_version())}-noble"


def server_version(image: str) -> str:
    """The Playwright version to run the server with: the image's own when its tag says it, else the client's."""
    m = re.search(r"playwright:v(\d+\.\d+\.\d+)", image)
    return m.group(1) if m else _base(playwright_version())


def _wait_port(port: int, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            time.sleep(0.5)
    raise Invalid(f"nothing answers on port {port} after {int(timeout)} s", code="machine_did_not_start")


def _docker(*args: str, check=True) -> str:
    try:
        proc = subprocess.run(["docker", *args], capture_output=True, text=True, errors="replace", timeout=TIMEOUT)
    except FileNotFoundError:
        raise Invalid("docker is not installed or not on PATH") from None
    if check and proc.returncode != 0:
        tail = " ".join((proc.stderr or proc.stdout or "").strip().splitlines()[-2:])
        raise Invalid(f"docker {args[0]} failed: {tail}")
    return proc.stdout


def container_name(machine_name: str) -> str:
    return f"assay-{machine_name}"


def ensure_container(machine_name: str, machine: dict) -> str:
    """Start the machine's Playwright server container unless it runs; its endpoint."""
    name, port = container_name(machine_name), int(machine.get("port") or CONTAINER_PORT)
    running = _docker("ps", "--filter", f"name=^{name}$", "--format", "{{.Names}}").split()
    if name not in running:
        image = machine.get("image") or default_image()
        command = f"npx -y playwright@{server_version(image)} run-server --port {CONTAINER_PORT} --host 0.0.0.0"
        _docker("run", "-d", "--rm", "--init", "--name", name, "-p", f"{port}:{CONTAINER_PORT}",
                *(["--network", machine["network"]] if machine.get("network") else []), image, "/bin/sh", "-c", command)
    _wait_port(port, START_TIMEOUT)
    return f"ws://127.0.0.1:{port}/"


def stop_container(machine_name: str) -> None:
    _docker("stop", container_name(machine_name), check=False)


def app_executable(build: str) -> str:
    """The program to start: a macOS .app bundle's Contents/MacOS/<name>, else the path itself."""
    p = Path(build)
    if p.suffix == ".app" and p.is_dir():
        found = sorted((p / "Contents" / "MacOS").glob("*"))
        executables = [f for f in found if f.is_file() and os.access(f, os.X_OK)]
        if executables:
            preferred = [f for f in executables if f.name == p.stem]
            return str((preferred or executables)[0])
    return str(p)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def launch_app(build: str) -> tuple[int, int]:
    """Start a Chromium-based desktop app with a debugging port; (pid, port) once it answers. Killed on timeout."""
    import urllib.request

    exe, port = app_executable(build), _free_port()
    try:
        proc = subprocess.Popen([exe, f"--remote-debugging-port={port}"], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        raise Invalid(f"could not start {build}: {exc.strerror or exc}", code="app_did_not_start") from None
    deadline = time.monotonic() + LAUNCH_TIMEOUT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1):
                return proc.pid, port
        except OSError:
            time.sleep(0.3)
    if proc.poll() is None:
        proc.kill()
        proc.wait(timeout=5)
    raise Invalid(f"{build} did not open its debugging port within {LAUNCH_TIMEOUT} s; is it a Chromium-based app "
                  "(Electron, WebView2) and the right path?", code="app_did_not_start")


def open_desktop(session: str, app: str, machine_name: str, machine: dict | None, build: str | None) -> dict:
    """A Chromium-based desktop app: started here with a debugging port, or already running on a cdp machine."""
    kind = (machine or {}).get("kind", "local")
    if kind == "local":
        if not build:
            raise Invalid(f"app {app} has no build in this environment (assay env app-set … --build)")
        pid, port = launch_app(build)
        try:
            attach(session, cdp=f"http://127.0.0.1:{port}")
        except Invalid:
            os.kill(pid, signal.SIGTERM)
            raise
        _remember(session, {"mode": "attach", "app": app, "machine": machine_name, "pid": pid})
        return {"session": session, "app": app, "machine": machine_name, "mode": "attach", "launched": True}
    if kind == "cdp":
        attach(session, cdp=machine["endpoint"])
        _remember(session, {"mode": "attach", "app": app, "machine": machine_name})
        return {"session": session, "app": app, "machine": machine_name, "mode": "attach", "launched": False}
    raise Invalid(f"machine {machine_name} is a {kind} machine; a desktop app runs on this computer or on a cdp machine")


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
    elif kind == "docker":
        attach(session, endpoint=ensure_container(machine_name, machine))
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
