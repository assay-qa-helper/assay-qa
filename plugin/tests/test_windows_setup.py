"""setup check names the platform and catches an ARM64 Python on Windows (the local database needs x64 3.12)."""
import platform
import sysconfig
from pathlib import Path

from assay.cli import flow


def test_setup_check_reports_platform(run_cli, svc):
    expected = {"darwin": "macos", "win32": "windows"}.get(__import__("sys").platform, "linux")
    assert run_cli("setup", "check")["platform"] == expected


def test_setup_check_windows_arm_python_hint(run_cli, svc, monkeypatch):
    monkeypatch.setattr(flow, "_platform", lambda: "windows")
    monkeypatch.setattr(platform, "machine", lambda: "ARM64")
    monkeypatch.setattr(sysconfig, "get_platform", lambda: "win-arm64")
    monkeypatch.setattr(flow, "_local_db", lambda cfg: True)
    out = run_cli("setup", "check")
    assert out["platform"] == "windows"
    assert any("ARM64" in h and "x64 Python 3.12" in h for h in out["hints"])


def test_setup_check_windows_x64_python_no_hint(run_cli, svc, monkeypatch):
    monkeypatch.setattr(flow, "_platform", lambda: "windows")
    monkeypatch.setattr(platform, "machine", lambda: "AMD64")
    monkeypatch.setattr(sysconfig, "get_platform", lambda: "win-amd64")
    monkeypatch.setattr(flow, "_local_db", lambda cfg: True)
    assert not any("ARM64" in h for h in run_cli("setup", "check")["hints"])


def test_setup_skill_covers_windows():
    text = (Path(flow.__file__).parents[2] / "skills" / "setup" / "SKILL.md").read_text(encoding="utf-8")
    section = text.split("## Windows", 1)[1].split("\n## ", 1)[0]
    for needle in ("Git for Windows", "Node", "/assay:setup", "x64 Python 3.12"):
        assert needle in section, needle


def test_setup_check_windows_arm_remote_db_no_hint(run_cli, svc, monkeypatch):
    monkeypatch.setattr(flow, "_platform", lambda: "windows")
    monkeypatch.setattr(platform, "machine", lambda: "ARM64")
    monkeypatch.setattr(flow, "_local_db", lambda cfg: False)
    assert not any("ARM64" in h for h in run_cli("setup", "check")["hints"])


def test_setup_check_x64_python_emulated_on_arm_no_hint(run_cli, svc, monkeypatch):
    """Under x64 emulation platform.machine() names the hardware (ARM64); the interpreter itself is x64."""
    monkeypatch.setattr(flow, "_platform", lambda: "windows")
    monkeypatch.setattr(platform, "machine", lambda: "ARM64")
    monkeypatch.setattr(sysconfig, "get_platform", lambda: "win-amd64")
    monkeypatch.setattr(flow, "_local_db", lambda cfg: True)
    assert not any("ARM64" in h for h in run_cli("setup", "check")["hints"])
