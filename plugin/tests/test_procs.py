"""Portable process helpers: the same calls on macOS, Linux and Windows (never os.kill(pid, 0) on Windows, where it
terminates the process)."""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from assay import procs


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(procs, "IS_WINDOWS", True)

    def no_kill(*a, **k):
        raise AssertionError("os.kill must never run on Windows")

    monkeypatch.setattr(os, "kill", no_kill)
    return monkeypatch


def test_alive_posix_uses_signal_zero():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert procs.alive(child.pid)
    finally:
        child.kill()
        child.wait()
    assert not procs.alive(child.pid)


def test_alive_windows_uses_exit_code(windows):
    codes = {42: 259, 43: 0}
    windows.setattr(procs, "_win_exit_code", lambda pid: codes.get(pid))
    assert procs.alive(42) is True
    assert procs.alive(43) is False
    assert procs.alive(44) is False  # no such process


def test_stop_windows_runs_taskkill_tree(windows):
    calls = []
    windows.setattr(procs, "_run", lambda argv, **k: calls.append(argv) or "")
    windows.setattr(procs, "_win_exit_code", lambda pid: 0)  # closes when asked
    procs.stop(42)
    procs.stop(42, force=True)
    procs.stop(42, tree=False)
    assert calls == [["taskkill", "/T", "/PID", "42"], ["taskkill", "/T", "/F", "/PID", "42"],
                     ["taskkill", "/PID", "42"]]


def test_stop_posix_group(monkeypatch):
    sent = []
    monkeypatch.setattr(procs, "IS_WINDOWS", False)
    monkeypatch.setattr(os, "killpg", lambda pid, sig: sent.append(("pg", pid, sig)))
    monkeypatch.setattr(os, "kill", lambda pid, sig: sent.append(("one", pid, sig)))
    import signal

    procs.stop(42)
    procs.stop(42, force=True)
    procs.stop(42, tree=False)
    assert sent == [("pg", 42, signal.SIGTERM), ("pg", 42, signal.SIGKILL), ("one", 42, signal.SIGTERM)]


def test_stop_gone_process_is_quiet(monkeypatch):
    monkeypatch.setattr(procs, "IS_WINDOWS", False)

    def gone(*a):
        raise ProcessLookupError

    monkeypatch.setattr(os, "killpg", gone)
    procs.stop(42)  # no exception


def test_command_of_windows_uses_cim(windows):
    seen = []

    def run(argv, **k):
        seen.append(argv)
        return "C:\\Apps\\acme.exe --flag\r\n"

    windows.setattr(procs, "_run", run)
    assert procs.command_of(42) == "C:\\Apps\\acme.exe --flag"
    assert seen[0][0] == "powershell" and "ProcessId=42" in seen[0][-1]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX ps")
def test_command_of_posix_is_never_cut_short():
    """Linux ps cuts the line to 80 columns without a terminal; the app path must still be in it, or close_session
    takes the app for another program and leaves it running."""
    long_arg = "x" * 300
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", long_arg])
    try:
        assert long_arg in procs.command_of(proc.pid)
    finally:
        proc.kill()
        proc.wait()


def test_command_of_failure_is_empty(windows):
    def boom(argv, **k):
        raise OSError("no powershell")

    windows.setattr(procs, "_run", boom)
    assert procs.command_of(42) == ""


def test_detached_windows_flags(windows):
    assert procs.detached() == {"creationflags": 0x08000000 | 0x200}


def test_detached_posix():
    if os.name == "nt":
        pytest.skip("POSIX only")
    assert procs.detached() == {"start_new_session": True}


def test_no_os_kill_zero_outside_procs():
    root = Path(procs.__file__).parent
    bad = []
    for f in root.rglob("*.py"):
        if f.name in ("procs.py", "ci_runner.py"):  # ci_runner: standalone CI script, killpg only after its own
            continue                                   # os.name == "nt" branch has returned (taskkill /T /F)
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"os\.kill\([^)]*,\s*(0|signal\.)", line) or "os.killpg(" in line:
                bad.append(f"{f.relative_to(root)}:{n}: {line.strip()}")
    assert bad == []


NPM_SHIM = r'''@ECHO off
GOTO start
:find_dp0
SET dp0=%~dp0
EXIT /b
:start
SETLOCAL
CALL :find_dp0

IF EXIST "%dp0%\node.exe" (
  SET "_prog=%dp0%\node.exe"
) ELSE (
  SET "_prog=node"
  SET PATHEXT=%PATHEXT:;.JS;=;%
)

endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\node_modules\@playwright\cli\cli.js" %*
'''


def _shim_dir(tmp_path, text=NPM_SHIM, node=True):
    d = tmp_path / "npm"
    (d / "node_modules" / "@playwright" / "cli").mkdir(parents=True)
    (d / "node_modules" / "@playwright" / "cli" / "cli.js").write_text("// cli", encoding="utf-8")
    shim = d / "playwright-cli.cmd"
    shim.write_text(text, encoding="utf-8")
    shim.chmod(0o755)
    if node:
        (d / "node.exe").write_text("", encoding="utf-8")
        (d / "node.exe").chmod(0o755)
    return d


def test_cli_windows_resolves_shim(tmp_path, windows):
    d = _shim_dir(tmp_path)
    windows.setenv("PATH", str(d))
    assert procs.cli("playwright-cli") == [str(d / "node.exe"), str(d / "node_modules" / "@playwright" / "cli" / "cli.js")]


def test_cli_windows_node_from_path_when_not_beside_shim(tmp_path, windows):
    d = _shim_dir(tmp_path, node=False)
    nodedir = tmp_path / "nodejs"
    nodedir.mkdir()
    (nodedir / "node").write_text("", encoding="utf-8")
    (nodedir / "node").chmod(0o755)
    windows.setenv("PATH", f"{d}{os.pathsep}{nodedir}")
    assert procs.cli("playwright-cli") == [str(nodedir / "node"), str(d / "node_modules" / "@playwright" / "cli" / "cli.js")]


def test_cli_windows_unparseable_shim_returns_none(tmp_path, windows):
    d = _shim_dir(tmp_path, text="@ECHO off\r\nsomething else %*\r\n")
    windows.setenv("PATH", str(d))
    assert procs.cli("playwright-cli") is None


def test_cli_posix_is_which(tmp_path, monkeypatch):
    monkeypatch.setattr(procs, "IS_WINDOWS", False)
    exe = tmp_path / "playwright-cli"
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert procs.cli("playwright-cli") == [str(exe)]
    monkeypatch.setenv("PATH", str(tmp_path / "none"))
    assert procs.cli("playwright-cli") is None
