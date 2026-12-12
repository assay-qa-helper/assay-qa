"""Process helpers that work the same on macOS, Linux and Windows.

On Windows, os.kill(pid, sig) with any signal but CTRL_C/CTRL_BREAK terminates the process, so "is it alive?" never
uses it there; os.killpg, os.WNOHANG and start_new_session do not exist either."""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess

IS_WINDOWS = os.name == "nt"
_STILL_ACTIVE = 259
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_CREATE_NEW_PROCESS_GROUP = 0x200
_DETACHED_PROCESS = 0x8


def _run(argv: list[str], timeout: float = 15) -> str:
    return subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=timeout).stdout


def _win_exit_code(pid: int) -> int | None:
    """The process's exit code (259 while it runs), or None when there is no such process."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return None
        return code.value
    finally:
        kernel32.CloseHandle(handle)


def alive(pid: int) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if IS_WINDOWS:
        return _win_exit_code(pid) == _STILL_ACTIVE
    try:
        os.waitpid(pid, os.WNOHANG)  # reap it if it is our own exited child
    except OSError:
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def command_of(pid: int) -> str:
    """The process's command line, or "" when it cannot be read."""
    try:
        if IS_WINDOWS:
            out = _run(["powershell", "-NoProfile", "-Command",
                        f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"])
        else:
            out = _run(["ps", "-o", "command=", "-p", str(int(pid))], timeout=10)
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    return out.strip()


def stop(pid: int, *, tree: bool = True, force: bool = False) -> None:
    """Stop a process (with its group or tree by default); a process that is already gone is not an error."""
    try:
        if IS_WINDOWS:
            _run(["taskkill", *(["/T"] if tree else []), *(["/F"] if force else []), "/PID", str(int(pid))])
            return
        sig = signal.SIGKILL if force else signal.SIGTERM
        if tree:
            os.killpg(int(pid), sig)
        else:
            os.kill(int(pid), sig)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass


def interrupt(pid: int) -> None:
    """Ask a process to shut down quickly but cleanly: SIGINT on POSIX (Postgres: fast shutdown), a plain taskkill
    (no /F, so it may close itself) on Windows."""
    try:
        if IS_WINDOWS:
            _run(["taskkill", "/PID", str(int(pid))])
        else:
            os.kill(int(pid), signal.SIGINT)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass


_SHIM_TARGET = re.compile(r'"%dp0%\\(node_modules\\[^"]+?\.js)"', re.I)


def cli(name: str) -> list[str] | None:
    """The argv prefix that runs an npm-installed CLI, or None when it is not installed. On Windows npm installs a
    .cmd shim, and cmd.exe re-parses a .cmd's arguments (% ^ & | < > "), so a secret passed through it could be
    mangled or run as a command: there the CLI's own script runs under node instead, or None if the shim cannot be
    read (never the shim itself)."""
    if not IS_WINDOWS:
        exe = shutil.which(name)
        return [exe] if exe else None
    shim = shutil.which(name + ".cmd")
    if not shim:
        exe = shutil.which(name + ".exe")
        return [exe] if exe else None
    try:
        text = open(shim, encoding="utf-8", errors="replace").read()
    except OSError:
        return None
    m = _SHIM_TARGET.search(text)
    if not m:
        return None
    folder = os.path.dirname(shim)
    script = os.path.join(folder, *m.group(1).split("\\"))
    beside = os.path.join(folder, "node.exe")
    node = beside if os.path.isfile(beside) else shutil.which("node")
    if not node or not os.path.isfile(script):
        return None
    return [node, script]


def detached() -> dict:
    """Popen keyword arguments for a background process that owns its own group and outlives us."""
    if IS_WINDOWS:
        return {"creationflags": _CREATE_NEW_PROCESS_GROUP | _DETACHED_PROCESS}
    return {"start_new_session": True}
