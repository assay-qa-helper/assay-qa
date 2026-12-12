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


# --- secret fill ----------------------------------------------------------------------------------------------------

class _Focused:
    """The focused UI Automation element (native UIA through comtypes), with just what secret fill needs."""

    def __init__(self):
        import comtypes.client

        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as U

        uia = comtypes.client.CreateObject(U.CUIAutomation, interface=U.IUIAutomation)
        self._el = uia.GetFocusedElement()
        self.CurrentProcessId = int(self._el.CurrentProcessId)
        self.CurrentIsPassword = bool(self._el.CurrentIsPassword)
        pattern = self._el.GetCurrentPattern(U.UIA_ValuePatternId)
        self._vp = pattern.QueryInterface(U.IUIAutomationValuePattern) if pattern else None
        self.value_pattern = self._vp is not None
        self.read_only = bool(self._vp.CurrentIsReadOnly) if self._vp else True

    @property
    def CurrentValue(self) -> str:  # noqa: N802 - mirrors UIA's name
        return str(self._vp.CurrentValue) if self._vp else ""

    def set_value(self, value: str) -> None:
        self._vp.SetValue(value)


def _focused():
    return _Focused()


def _foreground_pid() -> int:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    owner = wintypes.DWORD()
    user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(owner))
    return int(owner.value)


def _send_unicode(text: str) -> None:
    """Type text as Unicode characters (no key codes, so no Shift state or keyboard layout involved)."""
    import ctypes
    from ctypes import wintypes

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class MOUSEINPUT(ctypes.Structure):  # sizes the union like the real INPUT
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    data = text.encode("utf-16-le")
    for i in range(0, len(data), 2):
        unit = int.from_bytes(data[i:i + 2], "little")
        pair = (INPUT * 2)(INPUT(type=1, u=_U(ki=KEYBDINPUT(0, unit, 4, 0, 0))),
                           INPUT(type=1, u=_U(ki=KEYBDINPUT(0, unit, 4 | 2, 0, 0))))
        if user32.SendInput(2, pair, ctypes.sizeof(INPUT)) != 2:
            raise OSError("SendInput was blocked")


def _parent_pid(pid: int) -> int | None:
    import json
    import subprocess

    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').ParentProcessId"],
                             capture_output=True, text=True, errors="replace", timeout=15).stdout.strip()
        return int(json.loads(out)) if out else None
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return None


def _in_app(pid: int, app_pid: int) -> bool:
    """The process is the app's, or one it started (WebView2, a separate UI process), a few levels down."""
    for _ in range(6):
        if pid == app_pid:
            return True
        parent = _parent_pid(pid) if pid else None
        if not parent or parent == pid:
            return False
        pid = parent
    return False


def fill_focused(pid: int, value: str, *, app: str) -> dict:
    """Put `value` into the focused field of the app's process: set it directly through UI Automation (no keystrokes),
    or, for a field without a settable value, type it as Unicode characters while the app owns the foreground window.
    Refused, with nothing set or typed, when focus is anywhere else. A password is never read back."""
    from assay.errors import Invalid

    if not IS_WINDOWS:
        raise Invalid("the flaui driver fills fields of Windows apps only")
    elsewhere = Invalid(f"focus is not in {app}: click the field in its window first; nothing was typed",
                        code="focus_elsewhere")
    try:
        el = _focused()
        if not _in_app(el.CurrentProcessId, int(pid)):
            raise elsewhere
        password = bool(el.CurrentIsPassword)
        if el.value_pattern and not el.read_only:
            el.set_value(value)
            return {"method": "setvalue", "password": password,
                    "confirmed": (not password) and el.CurrentValue == value}
        in_front = _in_app(_foreground_pid(), int(pid))
    except Invalid:
        raise
    except Exception:  # noqa: BLE001 - COM errors carry no secret, but their text is not passed on either
        raise Invalid(f"Windows UI Automation could not reach the field in {app} (is the app running elevated, as "
                      "administrator? then run Claude Code elevated too); nothing was typed", code="uia_failed") from None
    if not in_front:
        raise elsewhere
    try:
        _send_unicode(value)
    except OSError:
        raise Invalid(f"Windows blocked the keystrokes into {app} (a window of higher privilege in front?)") from None
    return {"method": "keys", "password": password, "confirmed": False}
