import json

import pytest

from assay import apps


@pytest.fixture(autouse=True)
def acme(run_cli, project):
    run_cli("project", "use", "ACME")


def ver(svc):
    return svc.get_project("ACME").settings_version


def test_project_without_apps_has_web(run_cli):
    out = run_cli("app", "list")["apps"]
    assert out == [{"name": "web", "kind": "web", "driver": None, "description": "", "default": True}]


def test_add_keeps_implicit_web(run_cli, svc):
    run_cli("app", "add", "client", "--kind", "desktop", "--description", "Windows client", "--base-version", ver(svc))
    names = [a["name"] for a in run_cli("app", "list")["apps"]]
    assert names == ["web", "client"]
    assert set(svc.get_project("ACME").settings["apps"]) == {"web", "client"}


@pytest.mark.parametrize("argv", [("Web", "--kind", "web"), ("x", "--kind", "mobile"),
                                  ("x", "--kind", "web", "--driver", "winapp")])
def test_bad_name_kind_driver_refused(run_cli, svc, argv):
    run_cli("app", "add", *argv, "--base-version", ver(svc), ok=False)


def test_desktop_without_driver_ok(run_cli, svc):
    out = run_cli("app", "add", "client", "--kind", "desktop", "--base-version", ver(svc))["app"]
    assert out["driver"] is None and out["kind"] == "desktop"


def test_set_driver_and_description(run_cli, svc):
    run_cli("app", "set", "web", "--driver", "cli", "--description", "customer site", "--base-version", ver(svc))
    web = run_cli("app", "list")["apps"][0]
    assert (web["driver"], web["description"]) == ("cli", "customer site")


def test_cannot_remove_last_app(run_cli, svc):
    out = run_cli("app", "remove", "web", "--base-version", ver(svc), ok=False)
    assert out["error"]["code"] == "invalid"


@pytest.mark.xfail(strict=True, reason="steps name apps from Task 4")
def test_cannot_remove_app_in_use(run_cli, svc, tmp_path):
    run_cli("app", "add", "client", "--kind", "desktop", "--base-version", ver(svc))
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"title": "Share", "steps": [{"action": "Share", "expected": "Shared", "app": "client"}],
                             "story_ref": "ACME-1"}))
    key = run_cli("test", "draft", "--file", f)["test"]["key"]
    out = run_cli("app", "remove", "client", "--base-version", ver(svc), ok=False)
    assert out["error"]["code"] == "app_in_use" and key in out["error"]["message"]


def test_default_app():
    assert apps.default_app({}) == "web"
    assert apps.default_app({"apps": {"client": {"kind": "desktop"}}}) == "client"
    assert apps.default_app({"apps": {"client": {"kind": "desktop"}, "portal": {"kind": "web"}}}) == "portal"


def test_personal_driver_wins_for_web_app():
    settings = {"browser_driver": "mcp", "apps": {"web": {"kind": "web", "driver": "mcp"}}}
    assert apps.effective_driver({"browser_driver": "cli"}, settings, "web") == "cli"


def test_app_driver_over_project_driver():
    settings = {"browser_driver": "mcp", "apps": {"web": {"kind": "web", "driver": "cli"}}}
    assert apps.effective_driver({}, settings, "web") == "cli"
    assert apps.effective_driver({}, {"browser_driver": "mcp"}, "web") == "mcp"


def test_desktop_app_has_no_driver_yet():
    settings = {"apps": {"web": {"kind": "web"}, "client": {"kind": "desktop"}}}
    assert apps.effective_driver({"browser_driver": "cli"}, settings, "client") is None


def test_setup_check_lists_apps(run_cli, svc):
    run_cli("project", "set", "ACME", "browser_driver", "cli", "--base-version", ver(svc))
    run_cli("app", "add", "client", "--kind", "desktop", "--base-version", ver(svc))
    out = run_cli("setup", "check")
    assert out["browser_driver"] == "cli" and "driver_available" in out
    assert [(a["name"], a["kind"], a["driver"], a["machine"]) for a in out["apps"]] == [
        ("web", "web", "cli", "local"), ("client", "desktop", None, "local")]
    assert any("desktop" in h for h in out["hints"])
