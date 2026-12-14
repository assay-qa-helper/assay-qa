import json
import sys
from datetime import datetime, timezone

import pytest

from assay.models import Step

HOST_OS = {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux")


@pytest.fixture
def cross(run_cli, svc, project):
    run_cli("project", "use", "ACME")
    svc.update_project_settings("ACME", 1, {"browser_driver": "cli", "environments": {"dev1": "https://dev1.acme.test"}})
    run_cli("app", "add", "client", "--kind", "desktop", "--driver", "cdp", "--base-version", 2)
    t = svc.draft_test("ACME", "Share across apps", "", [Step("Create notebook", "Created", app="client"),
                                                         Step("Open shared", "Listed")], story_ref="ACME-1")
    svc.approve_test(t.key, 1)
    return t.key


def test_run_records_apps_used(run_cli, svc, cross):
    run_cli("machine", "add", "win", "--kind", "cdp", "--endpoint", "http://10.0.0.7:9222")
    run_cli("machine", "use", "win", "--env", "dev1", "--app", "client")
    run_cli("env", "app-set", "dev1", "client", "--build", "4.2.0", "--server", "https://api.dev1.acme.test",
            "--base-version", 3)
    run = run_cli("run", "start", cross, "--version", 1, "--env", "dev1", "--driver", "cli")["run"]
    # where each app was: the environment's address for it (the team's, in the project) and, for an app on this
    # computer, this computer's system. A machine of yours that is elsewhere says only its kind.
    assert run["apps"] == {"client": {"driver": "cdp", "machine_kind": "cdp", "build": "4.2.0",
                                      "server": "https://api.dev1.acme.test"},
                           "web": {"driver": "cli", "machine_kind": "local", "os": HOST_OS,
                                   "url": "https://dev1.acme.test"}}


def test_no_machine_details_recorded(run_cli, svc, cross):
    run_cli("machine", "add", "labbox", "--kind", "cdp", "--endpoint", "http://10.0.0.7:9222")
    run_cli("machine", "use", "labbox", "--env", "dev1", "--app", "client")
    run = run_cli("run", "start", cross, "--version", 1, "--env", "dev1")["run"]
    text = json.dumps(run)
    assert "10.0.0.7" not in text and "labbox" not in json.dumps(run["apps"])
    assert "os" not in run["apps"]["client"]  # this computer's system says nothing about a machine elsewhere


def test_run_without_apps_records_default_app(run_cli, svc, project):
    run_cli("project", "use", "ACME")
    svc.update_project_settings("ACME", 1, {"browser_driver": "mcp", "environments": {"dev1": "https://dev1.acme.test"}})
    t = svc.draft_test("ACME", "Plain", "", [Step("Look", "Seen")], story_ref="ACME-2")
    svc.approve_test(t.key, 1)
    run = run_cli("run", "start", t.key, "--version", 1, "--env", "dev1")["run"]
    assert run["apps"] == {"web": {"driver": "mcp", "machine_kind": "local", "os": HOST_OS,
                                   "url": "https://dev1.acme.test"}}


def test_run_step_records_app(run_cli, svc, cross):
    run = svc.start_run(cross, 1, "dev1", method="manual")
    svc.record_step(run.id, 1, "error", reason="app did not start")
    steps = svc.get_run(run.id).steps
    assert steps[0].app == "client"
    assert "app" not in svc.get_run(run.id).to_dict()["steps"][0] or steps[0].app


def test_run_doc_shows_step_app(svc, cross):
    from assay.export_md import _run_doc
    run = svc.start_run(cross, 1, "dev1", method="manual")
    text = _run_doc(svc, run.id, datetime.now(timezone.utc), None)[1]
    assert "### Step 1: [client] Create notebook" in text and "### Step 2: Open shared" in text


def test_run_json_unchanged_without_apps(svc, project):
    t = svc.draft_test("ACME", "Plain", "", [Step("Look", "Seen")], story_ref="ACME-2")
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "local", method="manual")
    svc.record_step(run.id, 1, "error", reason="x")
    d = svc.get_run(run.id).to_dict()
    assert "apps" not in d and "app" not in d["steps"][0]


def test_where_lines_say_address_system_and_driver():
    from assay import apps
    assert apps.where_lines({
        "web": {"driver": "mcp", "machine_kind": "local", "os": "macos", "url": "https://acme.cool.com"},
        "sender": {"driver": "flaui", "machine_kind": "local", "os": "windows", "build": "4.2.0",
                   "server": "https://api.acme.test"},
        "client": {"driver": "cdp", "machine_kind": "docker"},
        "old": {"driver": "cli", "machine_kind": "local"}}) == [
        "client: a Docker container · CDP",
        "old: the tester's computer · Playwright CLI",
        "sender: build 4.2.0, server https://api.acme.test · Windows · FlaUI",
        "web: https://acme.cool.com · macOS · Playwright MCP"]
    assert apps.where_lines(None) == []


def test_run_export_says_where_each_app_was(run_cli, svc, cross):
    run = run_cli("run", "start", cross, "--version", 1, "--env", "dev1", "--driver", "cli")["run"]
    from assay import export_md
    text = "\n".join(export_md.render(svc, "run", run["id"]).values())
    assert "- Where: " in text and "web: https://dev1.acme.test" in text
