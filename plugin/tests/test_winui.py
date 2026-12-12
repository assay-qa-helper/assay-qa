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


# --- open and close -------------------------------------------------------------------------------------------------

import subprocess  # noqa: E402

from assay import browser_sessions  # noqa: E402


class World:
    """Stands in for Windows: running processes (pid, path, created), their windows, and what Assay did."""

    def __init__(self):
        self.procs, self.titles, self.launched, self.closed = [], {}, [], []
        self.on_launch = None  # (pid, path, title) the launch creates

    def run(self, pid, path, title="Acme Client", created=1000):
        self.procs.append({"pid": pid, "path": path, "created": created})
        self.titles[pid] = title


@pytest.fixture
def world(monkeypatch, tmp_path):
    w = World()
    norm = lambda p: str(p).lower()  # noqa: E731
    monkeypatch.setattr(winui, "processes", lambda exe: [p for p in w.procs if norm(p["path"]) == norm(exe)])
    monkeypatch.setattr(winui, "same_name_elsewhere", lambda exe: next(
        (p for p in w.procs if norm(p["path"]).rsplit("/", 1)[-1] == norm(exe).rsplit("/", 1)[-1]
         and norm(p["path"]) != norm(exe)), None))
    monkeypatch.setattr(winui, "main_window", lambda pid: w.titles.get(pid))
    monkeypatch.setattr(winui, "close_app", lambda pid: w.closed.append(pid))

    class FakePopen:
        def __init__(self, argv, **kw):
            w.launched.append(argv)
            self.pid = 1
            if w.on_launch:
                w.run(*w.on_launch)

    monkeypatch.setattr(browser_sessions.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(browser_sessions, "FLAUI_START_TIMEOUT", 1.0)
    return w


@pytest.fixture
def client(run_cli, svc, project, tmp_path):
    run_cli("project", "use", "ACME")
    svc.update_project_settings("ACME", 1, {"environments": {"dev1": "https://dev1.acme.test"}})
    run_cli("app", "add", "client", "--kind", "desktop", "--driver", "flaui", "--base-version", 2)
    exe = tmp_path / "Acme" / "Acme.exe"
    exe.parent.mkdir()
    exe.write_text("", encoding="utf-8")
    run_cli("env", "app-set", "dev1", "client", "--build", str(exe), "--base-version", 3)
    return str(exe)


def _open(run_cli, ok=True):
    return run_cli("browser", "open", "--session", "s-client", "--env", "dev1", "--app", "client", ok=ok)


def test_browser_open_routes_flaui(run_cli, world, client):
    world.on_launch = (4321, client, "Acme Client")
    out = _open(run_cli)
    out.pop("ok", None)
    assert out == {"session": "s-client", "app": "client", "driver": "flaui", "pid": 4321, "window": "Acme Client",
                   "launched": True}


def test_open_launches_and_records(run_cli, world, client):
    world.on_launch = (4321, client, "Acme Client", 555)
    _open(run_cli)
    assert world.launched == [[client]]
    rec = browser_sessions._read()["s-client"]
    assert (rec["mode"], rec["pid"], rec["created"], rec["launched"], rec["exe"]) == ("flaui", 4321, 555, True, client)


def test_open_uses_running_app_not_launched(run_cli, world, client):
    world.run(77, client, "Acme Client — dev")
    out = _open(run_cli)
    assert (out["launched"], out["pid"], out["window"]) == (False, 77, "Acme Client — dev")
    assert world.launched == []
    run_cli("browser", "close", "--session", "s-client")
    assert world.closed == []


def test_open_finds_handoff_process_by_path(run_cli, world, client):
    world.on_launch = (9876, client, "Acme Client")  # Popen's pid is 1: the launcher handed off
    assert _open(run_cli)["pid"] == 9876


def test_open_refuses_copy_elsewhere(run_cli, world, client, tmp_path):
    world.run(88, str(tmp_path / "other" / "Acme.exe"))
    out = _open(run_cli, ok=False)
    assert out["error"]["code"] == "app_conflict"
    assert world.launched == []


def test_open_refuses_relative_or_non_exe_build(run_cli, svc, world, client, tmp_path):
    for build in ("Acme.exe", str(tmp_path / "Acme" / "missing.exe"), str(tmp_path / "Acme")):
        run_cli("env", "app-set", "dev1", "client", "--build", build, "--base-version", svc.get_project("ACME").settings_version)
        assert _open(run_cli, ok=False)["error"]["code"] == "bad_build", build
    assert world.launched == []


def test_open_times_out_when_no_window(run_cli, world, client):
    out = _open(run_cli, ok=False)  # launching creates nothing
    assert out["error"]["code"] == "app_did_not_start"


def test_open_refuses_second_session_same_pid(run_cli, world, client):
    world.run(77, client)
    _open(run_cli)
    out = run_cli("browser", "open", "--session", "s-other", "--env", "dev1", "--app", "client", ok=False)
    assert out["error"]["code"] == "session_open" and "s-client" in out["error"]["message"]


def test_close_closes_only_launched(run_cli, world, client):
    world.on_launch = (4321, client, "Acme Client", 555)
    _open(run_cli)
    run_cli("browser", "close", "--session", "s-client")
    assert world.closed == [4321]
    assert "s-client" not in browser_sessions._read()


def test_close_skips_recycled_pid(run_cli, world, client):
    world.on_launch = (4321, client, "Acme Client", 555)
    _open(run_cli)
    world.procs = [{"pid": 4321, "path": client, "created": 999}]  # same pid, another process now
    run_cli("browser", "close", "--session", "s-client")
    assert world.closed == []
    assert "s-client" not in browser_sessions._read()


def test_open_refuses_remote_machine(run_cli, world, client):
    run_cli("machine", "add", "vm1", "--kind", "cdp", "--endpoint", "http://10.0.0.5:9222")
    run_cli("machine", "use", "vm1", "--env", "dev1", "--app", "client")
    assert "this computer" in _open(run_cli, ok=False)["error"]["message"]


# --- secret fill ----------------------------------------------------------------------------------------------------

import json  # noqa: E402

SECRET = "s3cr%t&^\"x"


class FakeElement:
    def __init__(self, pid, value_pattern=True, password=False, read_only=False):
        self.CurrentProcessId, self.CurrentIsPassword = pid, password
        self.value_pattern, self.read_only, self.CurrentValue, self.set_calls = value_pattern, read_only, "", []

    def set_value(self, v):
        self.set_calls.append(v)
        self.CurrentValue = "" if self.CurrentIsPassword else v


@pytest.fixture
def uia(monkeypatch):
    """The focused element, the foreground window's process, and keystrokes sent."""
    state = {"element": FakeElement(4321), "foreground": 4321, "keys": []}
    monkeypatch.setattr(winui, "IS_WINDOWS", True)
    monkeypatch.setattr(winui, "_parent_pid", lambda pid: None)  # no PowerShell in tests
    monkeypatch.setattr(winui, "_focused", lambda: state["element"])
    monkeypatch.setattr(winui, "_foreground_pid", lambda: state["foreground"])
    monkeypatch.setattr(winui, "_send_unicode", lambda text: state["keys"].append(text))
    return state


def test_fill_sets_value_on_focused_field(uia):
    out = winui.fill_focused(4321, "editor@acme.test", app="client")
    assert uia["element"].set_calls == ["editor@acme.test"] and uia["keys"] == []
    assert out == {"method": "setvalue", "password": False, "confirmed": True}


def test_fill_password_not_read_back(uia):
    uia["element"] = FakeElement(4321, password=True)
    out = winui.fill_focused(4321, SECRET, app="client")
    assert uia["element"].set_calls == [SECRET]
    assert out == {"method": "setvalue", "password": True, "confirmed": False}


def test_fill_refuses_focus_in_other_process(uia):
    from assay.errors import Invalid

    uia["element"] = FakeElement(999)
    with pytest.raises(Invalid) as exc:
        winui.fill_focused(4321, SECRET, app="client")
    assert exc.value.code == "focus_elsewhere" and "client" in exc.value.message
    assert uia["element"].set_calls == [] and uia["keys"] == []


def test_fill_falls_back_to_unicode_input(uia):
    uia["element"] = FakeElement(4321, value_pattern=False)
    out = winui.fill_focused(4321, SECRET, app="client")
    assert uia["keys"] == [SECRET]
    assert out == {"method": "keys", "password": False, "confirmed": False}


def test_fill_read_only_field_uses_keys_not_setvalue(uia):
    uia["element"] = FakeElement(4321, read_only=True)
    winui.fill_focused(4321, "x", app="client")
    assert uia["element"].set_calls == [] and uia["keys"] == ["x"]


def test_fill_keys_refused_when_app_not_in_front(uia):
    from assay.errors import Invalid

    uia["element"] = FakeElement(4321, value_pattern=False)
    uia["foreground"] = 999
    with pytest.raises(Invalid) as exc:
        winui.fill_focused(4321, SECRET, app="client")
    assert exc.value.code == "focus_elsewhere" and uia["keys"] == []


def test_fill_focused_off_windows_refused(monkeypatch):
    from assay.errors import Invalid

    monkeypatch.setattr(winui, "IS_WINDOWS", False)
    with pytest.raises(Invalid):
        winui.fill_focused(4321, "x", app="client")


@pytest.fixture
def cred(svc, project):
    from assay import secrets

    svc.add_credential("ACME", "editor", "login")
    secrets.provider().set("editor.password", SECRET)
    secrets.provider().set("editor.username", "editor@acme.test")


def test_fill_desktop_routes_flaui_session(run_cli, world, client, cred, uia, monkeypatch):
    monkeypatch.setattr(winui, "IS_WINDOWS", True)
    world.run(4321, client)
    run_cli("browser", "open", "--session", "s-client", "--env", "dev1", "--app", "client")
    uia["element"] = FakeElement(4321, password=True)
    out = run_cli("secret", "fill", "editor", "--field", "password", "--session", "s-client", "--app", "client")
    assert out["filled"] is True and out["password"] is True and out["confirmed"] is False
    assert uia["element"].set_calls == [SECRET]


def test_fill_value_never_in_output(run_cli, world, client, cred, uia, monkeypatch, capsys):
    monkeypatch.setattr(winui, "IS_WINDOWS", True)
    world.run(4321, client)
    run_cli("browser", "open", "--session", "s-client", "--env", "dev1", "--app", "client")
    out = run_cli("secret", "fill", "editor", "--field", "password", "--session", "s-client", "--app", "client")
    captured = capsys.readouterr()
    assert SECRET not in json.dumps(out) and SECRET not in captured.out + captured.err
    uia["element"] = FakeElement(999)
    refused = run_cli("secret", "fill", "editor", "--field", "password", "--session", "s-client", "--app", "client",
                      ok=False)
    assert refused["error"]["code"] == "focus_elsewhere" and SECRET not in json.dumps(refused)


# --- review fixes ---------------------------------------------------------------------------------------------------

def test_open_timeout_ends_the_app_it_launched(run_cli, world, client, monkeypatch):
    """A launched app that never shows a window is not left running (the next open would take it as the user's)."""
    from assay import procs

    stopped = []
    monkeypatch.setattr(procs, "stop", lambda pid, **k: stopped.append((pid, k)))
    world.on_launch = (4321, client, None)  # runs, no window
    world.titles[4321] = None
    assert _open(run_cli, ok=False)["error"]["code"] == "app_did_not_start"
    assert stopped == [(4321, {"tree": True, "force": True})]


def test_open_timeout_never_ends_an_app_already_running(run_cli, world, client, monkeypatch):
    from assay import procs

    stopped = []
    monkeypatch.setattr(procs, "stop", lambda pid, **k: stopped.append(pid))
    world.run(77, client, None)  # the user's, windowless (in the tray)
    world.titles[77] = None
    assert _open(run_cli, ok=False)["error"]["code"] == "app_did_not_start"
    assert stopped == []


def test_open_records_real_path_of_build(run_cli, svc, world, client, tmp_path):
    """A build reached through a link is matched by the program's real path."""
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "Acme")
    run_cli("env", "app-set", "dev1", "client", "--build", str(link / "Acme.exe"), "--base-version",
            svc.get_project("ACME").settings_version)
    world.run(77, client)
    assert _open(run_cli)["pid"] == 77
    assert browser_sessions._read()["s-client"]["exe"] == client


def test_fill_accepts_focus_in_a_child_process_of_the_app(uia, monkeypatch):
    """WebView2 and helper UI processes are children of the app: focus there is in the app."""
    monkeypatch.setattr(winui, "_parent_pid", lambda pid: {555: 4321, 4321: 1}.get(pid))
    uia["element"] = FakeElement(555)
    assert winui.fill_focused(4321, "x", app="client")["method"] == "setvalue"


def test_fill_still_refuses_unrelated_process(uia, monkeypatch):
    from assay.errors import Invalid

    monkeypatch.setattr(winui, "_parent_pid", lambda pid: {999: 600, 600: 1}.get(pid))
    uia["element"] = FakeElement(999)
    with pytest.raises(Invalid) as exc:
        winui.fill_focused(4321, "x", app="client")
    assert exc.value.code == "focus_elsewhere"


def test_fill_uia_error_is_a_clear_refusal(uia, monkeypatch):
    from assay.errors import Invalid

    def boom():
        raise OSError("COMError -2147024891 access denied, value s3cr")

    monkeypatch.setattr(winui, "_focused", boom)
    with pytest.raises(Invalid) as exc:
        winui.fill_focused(4321, SECRET, app="client")
    assert exc.value.code == "uia_failed" and "elevated" in exc.value.message and SECRET not in exc.value.message
