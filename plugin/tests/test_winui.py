"""The flaui desktop driver: native Windows apps through FlaUI-MCP (or WinPilot.Mcp, same tools). Windows-only code
is reached through small seams the tests replace, so this runs on any OS."""
import sys
import types

import pytest

from assay import apps, plugin_config, winui


@pytest.fixture
def on_windows(monkeypatch):
    monkeypatch.setattr(winui, "IS_WINDOWS", True)
    monkeypatch.setitem(sys.modules, "comtypes", types.ModuleType("comtypes"))
    return monkeypatch


def test_flaui_driver_allowed_for_desktop():
    assert "flaui" in apps.DRIVERS["desktop"]


def test_available_needs_windows_and_comtypes(monkeypatch):
    monkeypatch.setattr(winui, "IS_WINDOWS", False)
    assert winui.available() is False
    monkeypatch.setattr(winui, "IS_WINDOWS", True)
    monkeypatch.setitem(sys.modules, "comtypes", None)  # import fails
    assert winui.available() is False
    monkeypatch.setitem(sys.modules, "comtypes", types.ModuleType("comtypes"))
    assert winui.available() is True


def test_servers_found_by_command(monkeypatch):
    monkeypatch.setattr(plugin_config, "_mcp_servers", lambda: [
        ("flaui", "C:\\tools\\FlaUI.Mcp.exe"), ("wp", "C:\\x\\winpilot-mcp.exe"), ("jira", "npx"),
        ("desk", "windows-mcp.exe")])
    assert winui.servers() == ["flaui", "wp"]


def test_setup_check_hints_flaui_server_missing(run_cli, svc, project, on_windows):
    on_windows.setattr(plugin_config, "_mcp_servers", lambda: [("jira", "npx")])
    run_cli("project", "use", "ACME")
    run_cli("app", "add", "client", "--kind", "desktop", "--driver", "flaui", "--base-version", 1)
    out = run_cli("setup", "check")
    client = next(a for a in out["apps"] if a["name"] == "client")
    assert client["driver"] == "flaui" and client["driver_available"] is True
    assert any("claude mcp add flaui" in h for h in out["hints"])


def test_setup_check_hints_flaui_off_windows(run_cli, svc, project, monkeypatch):
    monkeypatch.setattr(winui, "IS_WINDOWS", False)
    run_cli("project", "use", "ACME")
    run_cli("app", "add", "client", "--kind", "desktop", "--driver", "flaui", "--base-version", 1)
    out = run_cli("setup", "check")
    assert next(a for a in out["apps"] if a["name"] == "client")["driver_available"] is False
    assert any("drives Windows apps" in h for h in out["hints"])


def test_setup_check_no_server_hint_when_registered(run_cli, svc, project, on_windows):
    on_windows.setattr(plugin_config, "_mcp_servers", lambda: [("flaui", "C:\\t\\FlaUI.Mcp.exe")])
    run_cli("project", "use", "ACME")
    run_cli("app", "add", "client", "--kind", "desktop", "--driver", "flaui", "--base-version", 1)
    assert not any("claude mcp add flaui" in h for h in run_cli("setup", "check")["hints"])
