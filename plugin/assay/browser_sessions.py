"""Open and close the Playwright CLI session for one app of an environment, wherever this user runs it: `open` on this
computer, `attach --endpoint` for a Playwright server, `attach --cdp` for a CDP browser. Agents only name the app;
the machine (local config) decides how the session is made. Which sessions Assay opened, and how, is kept in
~/.assay/state/browser-sessions.json so closing never closes a browser Assay did not start."""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from assay import paths
from assay import filelock, procs
from assay.errors import Invalid

DRIVER = "playwright-cli"
TIMEOUT = 120
NOT_DRIVABLE = ("screen", "runner")
CONTAINER_PORT = 3000
START_TIMEOUT = 60
LAUNCH_TIMEOUT = 30  # seconds for a desktop app to open its debugging port
FLAUI_START_TIMEOUT = 20  # seconds for a native Windows app to show its window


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


@contextlib.contextmanager
def _locked():
    """Serialise read-modify-write of the state file across parallel runs (a lost record could close a remote browser)."""
    with filelock.locked(_state_file().with_suffix(".lock")):
        yield


def _remember(session: str, record: dict | None) -> None:
    with _locked():
        data = _read()
        if record is None:
            data.pop(session, None)
        else:
            data[session] = record
        _write(data)


def _refuse_if_open(session: str) -> None:
    if session in _read():
        raise Invalid(f"session {session} is already open; assay browser close --session {session} first",
                      code="session_open")


def _pw(*args: str) -> None:
    try:
        proc = subprocess.run([*(procs.cli(DRIVER) or [DRIVER]), *args], capture_output=True, text=True,
                              errors="replace", timeout=TIMEOUT)
    except FileNotFoundError:
        raise Invalid(f"{DRIVER} is not installed or not on PATH (npm install -g @playwright/cli@latest)") from None
    except subprocess.TimeoutExpired:
        raise Invalid(f"{DRIVER} {args[0] if args[0][:3] != '-s=' else args[1]} timed out") from None
    if proc.returncode != 0:
        tail = " ".join((proc.stderr or proc.stdout or "").strip().splitlines()[-3:])
        raise Invalid(f"{DRIVER} failed ({' '.join(a for a in args if not a.startswith('--endpoint') and not a.startswith('--cdp'))}): {tail}")


def server_endpoint(endpoint: str) -> str:
    """A Playwright `run-server` needs the browser named in its address; without it the server drops the connection
    silently. Chromium unless the address already names one."""
    if "browser=" in endpoint:
        return endpoint
    return endpoint + ("&" if "?" in endpoint else "?") + "browser=chromium"


def attach(session: str, *, endpoint: str | None = None, cdp: str | None = None) -> None:
    _pw("attach", f"--endpoint={endpoint}" if endpoint else f"--cdp={cdp}", f"--session={session}")


def playwright_version() -> str:
    """The playwright-core version playwright-cli uses: a Playwright server must have the same major.minor."""
    cmd = procs.cli(DRIVER)
    if cmd:
        root = Path(os.path.realpath(cmd[-1])).parent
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
    m = re.match(r"\d+\.\d+\.\d+", version or "")
    if not m:
        raise Invalid(f"{DRIVER} reports Playwright version '{version}', which names no release; give the machine an "
                      "image yourself: assay machine add NAME --kind docker --image …", code="playwright_version_unknown")
    return m.group(0)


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
        lines = [ln.strip() for ln in (proc.stderr or proc.stdout or "").splitlines()
                 if ln.strip() and "--help' for more information" not in ln]
        cause = " ".join(lines[-2:]) or f"exit {proc.returncode}"
        hint = ""
        if "docker-credential-desktop" in cause:
            hint = (" (Docker Desktop's helpers are not on PATH: add /Applications/Docker.app/Contents/Resources/bin "
                    "to PATH, or sign in to Docker Desktop once)")
        raise Invalid(f"docker {args[0]} failed: {cause}{hint}")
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
        # Bound to this computer only: a Playwright server has no authentication.
        _docker("run", "-d", "--rm", "--init", "--name", name, "-p", f"127.0.0.1:{port}:{CONTAINER_PORT}",
                *(["--network", machine["network"]] if machine.get("network") else []), image, "/bin/sh", "-c", command)
    _wait_port(port, START_TIMEOUT)
    return server_endpoint(f"ws://127.0.0.1:{port}/")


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


def validate_build(build: str | None) -> str:
    """The program to start for a desktop app: an absolute path to an existing executable or .app. The build comes
    from shared project settings, so nothing else (a version, a bare name found on PATH, a relative path) is run."""
    p = Path(build or "")
    ok = p.is_absolute() and ((p.suffix == ".app" and p.is_dir()) or (p.is_file() and os.access(p, os.X_OK)))
    if not ok:
        raise Invalid(f"build '{build}' is not an absolute path to an installed app or program on this computer; "
                      "set it with assay env app-set … --build /full/path (or run the app on a cdp machine)",
                      code="bad_build")
    return app_executable(str(p))


def _command_of(pid: int) -> str:
    return procs.command_of(pid)


def _stop_launched(record: dict | None) -> None:
    """Stop an app Assay launched, with its helper processes (its own process group); only if that pid still runs
    the program Assay started (a stale pid may belong to something else by now)."""
    pid, exe = (record or {}).get("pid"), (record or {}).get("exe")
    if not pid or not exe or exe not in _command_of(int(pid)):
        return
    procs.stop(int(pid))


def launch_app(build: str) -> tuple[int, int, str]:
    """Start a Chromium-based desktop app with a debugging port; (pid, port, executable) once it answers. On a
    timeout it is killed with its helpers."""
    import urllib.request

    exe, port = validate_build(build), _free_port()
    no_proxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        proc = subprocess.Popen([exe, f"--remote-debugging-port={port}"], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, **procs.detached())
    except OSError as exc:
        raise Invalid(f"could not start {build}: {exc.strerror or exc}", code="app_did_not_start") from None
    deadline = time.monotonic() + LAUNCH_TIMEOUT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        try:
            with no_proxy.open(f"http://127.0.0.1:{port}/json/version", timeout=1):
                return proc.pid, port, exe
        except OSError:
            time.sleep(0.3)
    if proc.poll() is None:
        procs.stop(proc.pid, force=True)
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)
    raise Invalid(f"{build} did not open its debugging port within {LAUNCH_TIMEOUT} s; is it a Chromium-based app "
                  "(Electron, WebView2) and the right path?", code="app_did_not_start")


def open_desktop(session: str, app: str, machine_name: str, machine: dict | None, build: str | None) -> dict:
    """A Chromium-based desktop app: started here with a debugging port, or already running on a cdp machine."""
    _refuse_if_open(session)
    kind = (machine or {}).get("kind", "local")
    if kind == "local":
        if not build:
            raise Invalid(f"app {app} has no build in this environment (assay env app-set … --build)")
        pid, port, exe = launch_app(build)
        record = {"mode": "attach", "app": app, "machine": machine_name, "pid": pid, "exe": exe}
        try:
            attach(session, cdp=f"http://127.0.0.1:{port}")
        except Invalid:
            _stop_launched(record)
            raise
        _remember(session, record)
        return {"session": session, "app": app, "machine": machine_name, "mode": "attach", "launched": True}
    if kind == "cdp":
        attach(session, cdp=machine["endpoint"])
        _remember(session, {"mode": "attach", "app": app, "machine": machine_name})
        return {"session": session, "app": app, "machine": machine_name, "mode": "attach", "launched": False}
    raise Invalid(f"machine {machine_name} is a {kind} machine; a desktop app runs on this computer or on a cdp machine")


def _alive(pid: int) -> bool:
    return procs.alive(pid)


def _bundle_id(app_path: Path) -> str:
    import plistlib

    try:
        with open(app_path / "Contents" / "Info.plist", "rb") as fh:
            bundle = plistlib.load(fh).get("CFBundleIdentifier")
    except (OSError, ValueError, plistlib.InvalidFileException):
        bundle = None
    if not bundle:
        raise Invalid(f"{app_path} has no bundle identifier (Contents/Info.plist)", code="bad_build")
    return bundle


def _apps_running() -> list[dict]:
    from assay import peekaboo

    try:
        listing = json.loads(peekaboo.run("app", "list", "--json"))
        return list((listing.get("data") or {}).get("apps") or [])
    except (ValueError, AttributeError, TypeError):
        raise Invalid("peekaboo app list: unexpected output; check `peekaboo app list --json` by hand") from None


def _running_copy(bundle: str) -> dict | None:
    return next((a for a in _apps_running() if a.get("bundle_id") == bundle and a.get("pid")), None)


def open_peekaboo(session: str, app: str, machine_name: str, build: str | None) -> dict:
    """A native macOS app through Peekaboo, identified by its bundle ID, pinned to its process (`PID:<pid>`). An app
    the user already runs from the same place is used as it is (and never quit); a copy of the same app running
    from elsewhere is refused (it is not the build under test)."""
    from assay import peekaboo

    _refuse_if_open(session)
    if machine_name != "local":
        raise Invalid(f"Peekaboo drives apps on this Mac only; {app} is set to run on {machine_name}")
    p = Path(build or "")
    if not (p.is_absolute() and p.suffix == ".app" and p.is_dir()):
        raise Invalid(f"build '{build}' is not an absolute path to an installed .app on this Mac", code="bad_build")
    bundle, inside = _bundle_id(p), str(p.resolve()) + "/"
    found = _running_copy(bundle)
    if found and not os.path.realpath(_command_of(int(found["pid"])).split(" -", 1)[0]).startswith(inside):
        raise Invalid(f"{bundle} already runs from another place ({_command_of(int(found['pid']))[:200]}); quit that "
                      f"copy first, so the build under test ({p}) is the one Assay drives", code="app_conflict")
    launched = found is None
    if launched:
        peekaboo.run("app", "launch", str(p), "--wait-ready", "--foreground")
        deadline = time.monotonic() + 15
        while found is None and time.monotonic() < deadline:
            found = _running_copy(bundle)
            if found is None:
                time.sleep(0.5)
        if found is None:
            raise Invalid(f"{p} did not show up as running after launch", code="app_did_not_start")
    pid = int(found["pid"])
    other = next((name for name, r in _read().items() if r.get("mode") == "peekaboo" and r.get("pid") == pid), None)
    if other:
        raise Invalid(f"session {other} already drives {app}; assay browser close --session {other} first",
                      code="session_open")
    target = f"PID:{pid}"
    _remember(session, {"mode": "peekaboo", "app": app, "machine": machine_name, "app_target": target, "pid": pid,
                        "identity": found.get("process_start_identity_decimal"), "bundle_id": bundle,
                        "launched": launched})
    return {"session": session, "app": app, "driver": "peekaboo", "app_target": target, "launched": launched}


def open_flaui(session: str, app: str, machine_name: str, build: str | None) -> dict:
    """A native Windows app for the flaui driver, identified by its exe path and pinned to its process (pid and start
    time). An app the user already runs from that path is used as it is (and never closed); the same program running
    from another path is refused (it is not the build under test). A launcher that hands off to another process is
    fine: the app is found by its path, not by the pid Assay started."""
    from assay import winui

    _refuse_if_open(session)
    if machine_name != "local":
        raise Invalid(f"the flaui driver drives Windows apps on this computer only; {app} is set to run on "
                      f"{machine_name}")
    p = Path(build or "")
    if not (p.is_absolute() and p.suffix.lower() == ".exe" and p.is_file()):
        raise Invalid(f"build '{build}' is not an absolute path to an installed .exe on this computer; set it with "
                      "assay env app-set … --build C:\\full\\path\\App.exe", code="bad_build")
    exe = os.path.realpath(p)  # the program's own path (links, junctions, short names resolved), as Windows reports it
    other = winui.same_name_elsewhere(exe)
    if other:
        raise Invalid(f"{p.name} already runs from another place ({other['path']}); close that copy first, so the build "
                      f"under test ({exe}) is the one Assay drives", code="app_conflict")
    launched = not winui.processes(exe)
    if launched:
        try:
            subprocess.Popen([exe], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             **procs.detached())
        except OSError as exc:
            raise Invalid(f"could not start {exe}: {exc.strerror or exc}", code="app_did_not_start") from None
    found, window = None, None
    deadline = time.monotonic() + FLAUI_START_TIMEOUT
    while True:
        for proc in winui.processes(exe):
            window = winui.main_window(proc["pid"])
            if window:
                found = proc
                break
        if found or time.monotonic() >= deadline:
            break
        time.sleep(0.3)
    if not found:
        if launched:  # nothing ran before: whatever runs now is what Assay started; never leave it behind
            for proc in winui.processes(exe):
                procs.stop(proc["pid"], tree=True, force=True)
        raise Invalid(f"{exe} showed no window within {FLAUI_START_TIMEOUT:.0f} s", code="app_did_not_start")
    pid = int(found["pid"])
    other_session = next((name for name, r in _read().items() if r.get("mode") == "flaui" and r.get("pid") == pid),
                         None)
    if other_session:
        raise Invalid(f"session {other_session} already drives {app}; assay browser close --session {other_session} "
                      "first", code="session_open")
    _remember(session, {"mode": "flaui", "app": app, "machine": machine_name, "pid": pid,
                        "created": found.get("created"), "exe": exe, "window": window, "launched": launched})
    return {"session": session, "app": app, "driver": "flaui", "pid": pid, "window": window, "launched": launched}


def open_session(session: str, app: str, machine_name: str, machine: dict | None, url: str | None,
                 headed: bool = False) -> dict:
    """Open `session` for a web app at `url` on the given machine (None: this computer)."""
    _refuse_if_open(session)
    kind = (machine or {}).get("kind", "local")
    if kind in NOT_DRIVABLE:
        raise Invalid(f"machine {machine_name} is a {kind} machine; Assay cannot drive apps there yet")
    if kind == "local":
        _pw(f"-s={session}", "open", *([url] if url else []), *(["--headed"] if headed else []))
        _remember(session, {"mode": "open", "app": app, "machine": machine_name})
        return {"session": session, "app": app, "machine": machine_name, "mode": "open", "url": url}
    if kind == "playwright-server":
        attach(session, endpoint=server_endpoint(machine["endpoint"]))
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
    """Close a browser Assay opened; detach from one it attached to (it keeps running) and stop an app it launched.
    A session Assay has no record of is only detached: closing could shut a remote browser Assay did not start."""
    record = _read().get(session)
    mode = (record or {}).get("mode", "unknown")
    if mode == "flaui":
        from assay import winui

        try:
            pid, created = record.get("pid"), record.get("created")
            same = [x for x in winui.processes(record.get("exe") or "") if x["pid"] == pid and x.get("created") == created]
            if record.get("launched") and same:  # never an app the user had open, never a recycled pid
                winui.close_app(pid)
        finally:
            _remember(session, None)
        return {"closed": session, "mode": mode}
    if mode == "peekaboo":
        from assay import peekaboo

        try:
            pid = record.get("pid")
            if record.get("launched") and pid and _alive(pid):
                args = ["app", "quit", "--pid", str(pid)]
                if record.get("identity"):  # Peekaboo refuses if the pid now belongs to another process
                    args += ["--expected-process-start-identity", str(record["identity"])]
                peekaboo.run(*args)
        finally:
            _remember(session, None)
        return {"closed": session, "mode": mode}
    try:
        _pw(f"-s={session}", "close" if mode == "open" else "detach")
    finally:
        _stop_launched(record)
        _remember(session, None)
    return {"closed": session, "mode": mode}
