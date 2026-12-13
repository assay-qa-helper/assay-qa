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
    assert out == [{"name": "web", "kind": "web", "driver": None, "description": "", "effective_driver": None,
                    "default": True}]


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
    assert [(a["name"], a["kind"], a["driver"], a["machines"]) for a in out["apps"]] == [
        ("web", "web", "cli", {}), ("client", "desktop", None, {})]
    assert any("app client: set its driver" in h for h in out["hints"])


def test_project_browser_driver_still_works_after_app_add(run_cli, svc):
    run_cli("project", "set", "ACME", "browser_driver", "mcp", "--base-version", ver(svc))
    run_cli("app", "add", "client", "--kind", "desktop", "--base-version", ver(svc))
    assert svc.get_project("ACME").settings["apps"]["web"]["driver"] is None
    run_cli("project", "set", "ACME", "browser_driver", "cli", "--base-version", ver(svc))
    assert run_cli("setup", "check")["browser_driver"] == "cli"
    web = run_cli("app", "list")["apps"][0]
    assert (web["driver"], web["effective_driver"]) == (None, "cli")


def test_default_app_cannot_be_removed(run_cli, svc):
    svc.update_project_settings("ACME", ver(svc), {"environments": {"dev1": "https://web.dev1.test"}})
    run_cli("app", "add", "admin", "--kind", "web", "--base-version", ver(svc))
    run_cli("env", "app-set", "dev1", "admin", "--url", "https://admin.dev1.test", "--base-version", ver(svc))
    out = run_cli("app", "remove", "web", "--base-version", ver(svc), ok=False)
    assert out["error"]["code"] == "invalid" and "default" in out["error"]["message"]
    assert svc.environment_info("ACME", "dev1", "admin")["url"] == "https://admin.dev1.test"


def test_app_named_only_in_an_older_version_is_in_use(run_cli, svc, tmp_path):
    from assay.models import Step
    run_cli("app", "add", "client", "--kind", "desktop", "--base-version", ver(svc))
    t = svc.draft_test("ACME", "Share", "", [Step("Share", "Shared", app="client")], story_ref="ACME-1")
    svc.approve_test(t.key, 1)
    svc.revise_test(t.key, 1, steps=[Step("Share", "Shared")])
    out = run_cli("app", "remove", "client", "--base-version", ver(svc), ok=False)
    assert out["error"]["code"] == "app_in_use" and t.key in out["error"]["message"]


def test_setup_check_hints_cli_for_remote(run_cli, svc):
    svc.update_project_settings("ACME", ver(svc), {"browser_driver": "mcp",
                                                   "environments": {"dev1": "https://dev1.acme.test"}})
    run_cli("machine", "add", "vm", "--kind", "cdp", "--endpoint", "http://10.0.0.5:9222")
    run_cli("machine", "use", "vm", "--env", "dev1", "--app", "web")
    run_cli("app", "add", "client", "--kind", "desktop", "--driver", "cdp", "--base-version", ver(svc))
    out = run_cli("setup", "check")
    hints = " ".join(out["hints"])
    assert "web on dev1 runs on vm" in hints and "Playwright CLI" in hints
    client = next(a for a in out["apps"] if a["name"] == "client")
    assert client["driver"] == "cdp" and "cannot drive" not in hints


def test_add_set_remove_return_the_next_base_version(run_cli, svc):
    v = svc.get_project("ACME").settings_version
    out = run_cli("app", "add", "admin", "--kind", "web", "--base-version", v)
    assert out["settings_version"] == v + 1
    out = run_cli("app", "set", "admin", "--description", "back office", "--base-version", out["settings_version"])
    assert out["settings_version"] == v + 2
    assert run_cli("app", "remove", "admin", "--base-version", v + 2)["settings_version"] == v + 3
