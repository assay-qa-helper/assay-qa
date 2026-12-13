import json
from datetime import datetime, timezone

import pytest

from assay.models import Step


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
    run = run_cli("run", "start", cross, "--version", 1, "--env", "dev1", "--driver", "cli")["run"]
    assert run["apps"] == {"client": {"driver": "cdp", "machine_kind": "cdp"},
                           "web": {"driver": "cli", "machine_kind": "local"}}


def test_no_machine_details_recorded(run_cli, svc, cross):
    run_cli("machine", "add", "win", "--kind", "cdp", "--endpoint", "http://10.0.0.7:9222")
    run_cli("machine", "use", "win", "--env", "dev1", "--app", "client")
    run = run_cli("run", "start", cross, "--version", 1, "--env", "dev1")["run"]
    text = json.dumps(run)
    assert "10.0.0.7" not in text and "win" not in json.dumps(run["apps"])


def test_run_without_apps_records_default_app(run_cli, svc, project):
    run_cli("project", "use", "ACME")
    svc.update_project_settings("ACME", 1, {"browser_driver": "mcp", "environments": {"dev1": "https://dev1.acme.test"}})
    t = svc.draft_test("ACME", "Plain", "", [Step("Look", "Seen")], story_ref="ACME-2")
    svc.approve_test(t.key, 1)
    run = run_cli("run", "start", t.key, "--version", 1, "--env", "dev1")["run"]
    assert run["apps"] == {"web": {"driver": "mcp", "machine_kind": "local"}}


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
