"""Review fixes for Assay on Windows: setup under Git Bash (\\r\\n, UTF-8, which Python), stopping windowless processes,
hidden consoles, Git's bash not WSL's, and the last places that still assumed macOS or Linux."""
import os
import subprocess
import sys

import pytest

from assay import plugin_config, procs
from tests.test_launchers import FAKE_PY, PLUGIN, _exe, sandbox  # noqa: F401 - sandbox is a fixture

WIN = "MINGW64_NT-10.0-26100"


def _setup(sandbox, **env):
    e = dict(sandbox["env"], ASSAY_UNAME=WIN, CLAUDE_PLUGIN_ROOT=str(PLUGIN), **env)
    return subprocess.run(["sh", str(PLUGIN / "bin" / "assay-setup")], env=e, capture_output=True, text=True,
                          timeout=60)


def test_setup_strips_cr_from_python_path(sandbox):
    """Python on Windows prints \\r\\n even into a pipe; Git Bash's $(...) keeps the \\r."""
    crlf_py = FAKE_PY.replace('-c) echo "$0" ;;', '-c) printf \'%s\\r\\n\' "$0" ;;')
    fake = _exe(sandbox["tmp"] / "py312" / "python.exe", crlf_py)
    _exe(sandbox["fakebin"] / "uv", f'#!/bin/sh\ncase "$*" in *"python find"*) printf "%s\\r\\n" "{fake}" ;; esac\n')
    _setup(sandbox)
    log = sandbox["log"].read_text()
    assert f"ARGS -m venv {sandbox['home']}/venv" in log, log
    assert (sandbox["home"] / "venv" / "Scripts" / "python.exe").exists()


def test_launcher_and_setup_force_utf8(sandbox):
    py = FAKE_PY.replace("printf 'PYTHONPATH", "printf 'UTF8=%s\\n' \"$PYTHONUTF8\" >> \"$LAUNCH_LOG\"\nprintf 'PYTHONPATH")
    _exe(sandbox["home"] / "venv" / "Scripts" / "python.exe", py)
    subprocess.run(["sh", str(PLUGIN / "bin" / "assay"), "setup", "check"],
                   env=dict(sandbox["env"], ASSAY_UNAME=WIN), check=True)
    assert "UTF8=1" in sandbox["log"].read_text()


def test_setup_windows_finds_python_named_python(sandbox):
    """python.org's installer gives python.exe (no python3); without uv setup must still find it."""
    _exe(sandbox["fakebin"] / "python", FAKE_PY)
    _setup(sandbox)
    assert f"ARGS -m venv {sandbox['home']}/venv" in sandbox["log"].read_text()


def test_setup_windows_rejects_arm64_python(sandbox):
    """pgserver has no ARM64 wheel: an ARM64 Python 3.12 is not usable for Assay's venv."""
    arm = FAKE_PY.replace('case "$1" in', 'case "$2" in *get_platform*) exit 1 ;; esac\ncase "$1" in')
    _exe(sandbox["fakebin"] / "python", arm)
    _exe(sandbox["fakebin"] / "python3", arm)  # shadows a system python3 (and keeps the test off the network)
    out = _setup(sandbox)
    assert f"-m venv {sandbox['home']}/venv" not in sandbox["log"].read_text() and out.returncode != 0
    assert "x64" in (sandbox["home"] / "state" / "setup.failed").read_text()


def test_setup_windows_accepts_x64_python_emulated_on_arm(sandbox):
    """Under x64 emulation platform.machine() names the hardware (ARM64): the check asks the interpreter's build."""
    emulated = FAKE_PY.replace('case "$1" in', 'case "$2" in *machine*) exit 1 ;; esac\ncase "$1" in')
    _exe(sandbox["fakebin"] / "python", emulated)
    _exe(sandbox["fakebin"] / "python3", emulated)
    _setup(sandbox)
    assert f"-m venv {sandbox['home']}/venv" in sandbox["log"].read_text()


@pytest.fixture
def win(monkeypatch):
    monkeypatch.setattr(procs, "IS_WINDOWS", True)
    calls = []
    monkeypatch.setattr(procs, "_run", lambda argv, **k: calls.append(argv) or "")
    monkeypatch.setattr(procs, "GRACE", 0.2)
    return monkeypatch, calls


def test_stop_windows_forces_after_grace(win):
    mp, calls = win
    mp.setattr(procs, "_win_exit_code", lambda pid: 259)  # still running after the polite ask
    procs.stop(42)
    assert calls == [["taskkill", "/T", "/PID", "42"], ["taskkill", "/T", "/F", "/PID", "42"]]


def test_stop_windows_no_force_when_it_exits(win):
    mp, calls = win
    mp.setattr(procs, "_win_exit_code", lambda pid: 0)
    procs.stop(42)
    assert calls == [["taskkill", "/T", "/PID", "42"]]


def test_interrupt_windows_forces_after_grace(win):
    mp, calls = win
    mp.setattr(procs, "_win_exit_code", lambda pid: 259)
    procs.interrupt(42)
    assert calls[-1] == ["taskkill", "/F", "/PID", "42"]


def test_ui_stop_ends_the_whole_tree(monkeypatch):
    """In a Windows venv python.exe is a launcher stub: the server is its child."""
    from assay.cli import ui as ui_cli

    seen = []
    monkeypatch.setattr(ui_cli, "_alive", lambda pid: not seen)
    monkeypatch.setattr(ui_cli, "_instance", lambda st: st["instance"])
    monkeypatch.setattr(procs, "stop", lambda pid, **k: seen.append((pid, k)))
    ui_cli._stop_running({"pid": 42, "port": 1, "instance": "x"})
    assert seen and seen[0][1].get("tree", True) is True


def test_detached_windows_hides_consoles(monkeypatch):
    monkeypatch.setattr(procs, "IS_WINDOWS", True)
    assert procs.detached() == {"creationflags": 0x08000000 | 0x200}


def test_spawn_setup_skips_wsl_bash(monkeypatch, tmp_path):
    where = {"bash": "C:\\Windows\\System32\\bash.exe", "sh": "C:\\Program Files\\Git\\usr\\bin\\sh.exe"}
    seen = []
    monkeypatch.setattr(plugin_config.shutil, "which", lambda name: where.get(name))
    monkeypatch.setattr(plugin_config.subprocess, "Popen", lambda argv, **k: seen.append((argv, k)))
    plugin_config._spawn_setup(tmp_path / "setup.log")
    argv, kwargs = seen[0]
    assert argv[0] == where["sh"]
    assert kwargs["env"]["CLAUDE_PLUGIN_ROOT"] == str(plugin_config.PLUGIN_ROOT)


def test_totp_capture_goes_through_procs_cli(monkeypatch, tmp_path):
    from assay import totp_capture

    monkeypatch.setattr(procs, "cli", lambda name: ["C:/npm/node.exe", "C:/npm/node_modules/@playwright/cli/cli.js"])
    seen = []

    def run(argv, **k):
        seen.append(argv)
        open(argv[argv.index("--filename") + 1], "w").write("page")
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(totp_capture.subprocess, "run", run)
    assert totp_capture._page_text("s1") == "page"
    assert seen[0][:2] == ["C:/npm/node.exe", "C:/npm/node_modules/@playwright/cli/cli.js"]


def test_report_open_on_windows_uses_startfile(monkeypatch, tmp_path):
    from assay.cli import report as report_cli

    opened = []
    monkeypatch.setattr(report_cli.sys, "platform", "win32")
    monkeypatch.setattr(report_cli.os, "startfile", lambda p: opened.append(p), raising=False)
    monkeypatch.setattr(report_cli.subprocess, "run", lambda *a, **k: pytest.fail("no xdg-open on Windows"))
    report_cli._open(tmp_path / "r.html")
    assert opened == [str(tmp_path / "r.html")]
