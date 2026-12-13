import stat

import pytest


@pytest.fixture
def pw(tmp_path, monkeypatch):
    """A fake playwright-cli: each call appends one line, its arguments joined by ' | '."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.txt"
    script = bindir / "playwright-cli"
    script.write_text('#!/bin/sh\nline=""\nfor a in "$@"; do line="$line$a | "; done\n'
                      f'echo "$line" >> "{log}"\nexit 0\n')
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    return lambda: [ln.rstrip(" |").split(" | ") for ln in log.read_text().splitlines()] if log.exists() else []


@pytest.fixture(autouse=True)
def acme(run_cli, svc, project):
    run_cli("project", "use", "ACME")
    svc.update_project_settings("ACME", 1, {"environments": {"dev1": "https://dev1.acme.test"}})
    run_cli("app", "add", "admin", "--kind", "web", "--base-version", 2)
    run_cli("env", "app-set", "dev1", "admin", "--url", "https://admin.dev1.acme.test", "--base-version", 3)


def test_local_default_app_is_plain_open(run_cli, pw):
    out = run_cli("browser", "open", "--session", "assay-1", "--env", "dev1")
    assert pw() == [["-s=assay-1", "open", "https://dev1.acme.test"]]
    assert (out["mode"], out["machine"], out["app"]) == ("open", "local", "web")


def test_headed(run_cli, pw):
    run_cli("browser", "open", "--session", "assay-1", "--env", "dev1", "--headed")
    assert pw() == [["-s=assay-1", "open", "https://dev1.acme.test", "--headed"]]


def test_other_app_uses_its_url(run_cli, pw):
    run_cli("browser", "open", "--session", "assay-1-admin", "--env", "dev1", "--app", "admin")
    assert pw() == [["-s=assay-1-admin", "open", "https://admin.dev1.acme.test"]]


def test_playwright_server_attaches_then_goes_to_url(run_cli, pw):
    run_cli("machine", "add", "vm", "--kind", "playwright-server", "--endpoint", "ws://win-vm:3000/")
    run_cli("machine", "use", "vm", "--env", "dev1", "--app", "web")
    out = run_cli("browser", "open", "--session", "assay-1", "--env", "dev1")
    assert pw() == [["attach", "--endpoint=ws://win-vm:3000/?browser=chromium", "--session=assay-1"],
                    ["-s=assay-1", "goto", "https://dev1.acme.test"]]
    assert (out["mode"], out["machine"]) == ("attach", "vm")


def test_cdp_attaches(run_cli, pw):
    run_cli("machine", "add", "cdp", "--kind", "cdp", "--endpoint", "http://10.0.0.5:9222")
    run_cli("machine", "use", "cdp", "--env", "dev1", "--app", "admin")
    run_cli("browser", "open", "--session", "s-admin", "--env", "dev1", "--app", "admin")
    assert pw()[0] == ["attach", "--cdp=http://10.0.0.5:9222", "--session=s-admin"]


def test_close_detaches_attached(run_cli, pw):
    run_cli("machine", "add", "cdp", "--kind", "cdp", "--endpoint", "http://10.0.0.5:9222")
    run_cli("machine", "use", "cdp", "--env", "dev1", "--app", "web")
    run_cli("browser", "open", "--session", "assay-1", "--env", "dev1")
    run_cli("browser", "close", "--session", "assay-1")
    assert pw()[-1] == ["-s=assay-1", "detach"]


def test_close_closes_opened(run_cli, pw):
    run_cli("browser", "open", "--session", "assay-1", "--env", "dev1")
    out = run_cli("browser", "close", "--session", "assay-1")
    assert pw()[-1] == ["-s=assay-1", "close"] and out["closed"] == "assay-1"


def test_screen_machine_refused(run_cli, pw):
    run_cli("machine", "add", "rdp", "--kind", "screen", "--host", "vm.local", "--via", "rdp")
    run_cli("machine", "use", "rdp", "--env", "dev1", "--app", "web")
    out = run_cli("browser", "open", "--session", "assay-1", "--env", "dev1", ok=False)
    assert "screen" in out["error"]["message"] and pw() == []


def test_close_unknown_session_detaches_never_closes(run_cli, pw):
    out = run_cli("browser", "close", "--session", "never-opened")
    assert pw() == [["-s=never-opened", "detach"]] and out["mode"] == "unknown"


def test_reopening_an_open_session_is_refused(run_cli, pw):
    run_cli("browser", "open", "--session", "assay-1", "--env", "dev1")
    out = run_cli("browser", "open", "--session", "assay-1", "--env", "dev1", ok=False)
    assert out["error"]["code"] == "session_open"


def test_playwright_server_endpoint_keeps_a_given_browser(run_cli, pw):
    run_cli("machine", "add", "vm", "--kind", "playwright-server", "--endpoint", "ws://win-vm:3000/?browser=firefox")
    run_cli("machine", "use", "vm", "--env", "dev1", "--app", "web")
    run_cli("browser", "open", "--session", "assay-1", "--env", "dev1")
    assert pw()[0][1] == "--endpoint=ws://win-vm:3000/?browser=firefox"


def test_mcp_driver_has_no_assay_session_and_says_how_to_log_in(run_cli, pw):
    run_cli("config", "set", "browser_driver", "mcp")
    out = run_cli("browser", "open", "--session", "assay-1", "--env", "dev1", ok=False)
    msg = out["error"]["message"]
    assert "Playwright MCP" in msg and "browser_navigate" in msg and "assay secret name" in msg
    assert "not installed" not in msg and pw() == []
