"""Native Windows apps for the flaui driver (FlaUI-MCP, or WinPilot.Mcp with the same tools): availability, finding,
launching and closing the app under test, and filling secrets into its focused field.

Agents drive the app through the MCP server's windows_* tools; Assay does what agents must not: launch and close
the app, and type secrets."""
from __future__ import annotations

import os

IS_WINDOWS = os.name == "nt"
SERVER_MARKERS = ("flaui.mcp", "winpilot-mcp")  # in the MCP server's command


def available() -> bool:
    """Windows, and comtypes (native UI Automation, for secret fill) importable."""
    if not IS_WINDOWS:
        return False
    try:
        import comtypes  # noqa: F401
    except ImportError:
        return False
    return True


def servers() -> list[str]:
    """Claude Code MCP servers that run FlaUI-MCP or WinPilot.Mcp."""
    from assay import plugin_config

    return [name for name, where in plugin_config._mcp_servers()
            if any(m in where.lower() for m in SERVER_MARKERS)]


def setup_hint(app: str) -> str | None:
    if not IS_WINDOWS:
        return (f"app {app}: the flaui driver drives Windows apps; run Assay (Claude Code) on that Windows machine")
    if not available():
        return "the flaui driver needs comtypes in Assay's environment: run /assay:setup again"
    if not servers():
        return ("add FlaUI-MCP to Claude Code: claude mcp add flaui -- <path>\\FlaUI.Mcp.exe (WinPilot.Mcp works the "
                "same way)")
    return None


# --- the app's process and windows ----------------------------------------------------------------------------------

_CIM = ("$ErrorActionPreference = 'SilentlyContinue'; "
        "Get-CimInstance Win32_Process | Where-Object { %s } | "
        "Select-Object ProcessId, ExecutablePath, @{n='Created'; e={ $_.CreationDate.ToFileTimeUtc() }} | "
        "ConvertTo-Json -Compress")


def _cim(where: str, exe_path: str) -> list[dict]:
    """Processes matching a PowerShell condition; the path and its file name reach PowerShell as environment
    variables (ASSAY_EXE, ASSAY_EXE_NAME), never inside the script."""
    import json
    import subprocess

    env = dict(os.environ, ASSAY_EXE=exe_path, ASSAY_EXE_NAME=os.path.basename(exe_path))
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", _CIM % where], capture_output=True, text=True,
                             errors="replace", timeout=30, env=env).stdout.strip()
        data = json.loads(out) if out else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    rows = data if isinstance(data, list) else [data]
    return [{"pid": int(r["ProcessId"]), "path": r.get("ExecutablePath") or "", "created": r.get("Created")}
            for r in rows if isinstance(r, dict) and r.get("ProcessId")]


def processes(exe_path: str) -> list[dict]:
    """Every process running exactly this program ({pid, path, created}; created is the start time, FILETIME UTC)."""
    return _cim("$_.ExecutablePath -ieq $env:ASSAY_EXE", exe_path)


def same_name_elsewhere(exe_path: str) -> dict | None:
    """A process with the same file name running from another path (a different build of the app)."""
    found = _cim("$_.Name -ieq $env:ASSAY_EXE_NAME -and $_.ExecutablePath -and $_.ExecutablePath -ine $env:ASSAY_EXE",
                 exe_path)
    return found[0] if found else None


def _windows_of(pid: int) -> list[tuple[int, str]]:
    """(hwnd, title) of the process's visible, titled top-level windows."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    found: list[tuple[int, str]] = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def each(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                found.append((hwnd, buf.value))
        return True

    user32.EnumWindows(proc(each), 0)
    return found


def main_window(pid: int) -> str | None:
    """The title of the process's first visible, titled top-level window."""
    windows = _windows_of(int(pid))
    return windows[0][1] if windows else None


def close_app(pid: int) -> None:
    """Ask each of its windows to close (WM_CLOSE, as clicking X); after 5 s end the process tree."""
    import ctypes
    import time

    from assay import procs

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    for hwnd, _ in _windows_of(int(pid)):
        user32.PostMessageW(hwnd, 0x0010, 0, 0)
    deadline = time.monotonic() + 5
    while procs.alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    if procs.alive(pid):
        procs.stop(pid, tree=True, force=True)
