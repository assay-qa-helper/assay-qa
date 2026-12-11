import json
from datetime import datetime, timedelta, timezone

import pytest

from assay import env_checkins, paths


@pytest.fixture
def acme(run_cli, tmp_path):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    run_cli("project", "set", "ACME", "environments.dev1.url", "https://dev1.acme.test", "--base-version", 1)
    run_cli("project", "set", "ACME", "environments.dev1.exploration", "allowed", "--base-version", 2)
    run_cli("project", "set", "ACME", "roles.Editor.description", "edits", "--base-version", 3)
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"title": "Owner shares", "steps": [{"action": "Share", "expected": "Shared"}],
                             "story_ref": "ACME-1"}))
    key = run_cli("test", "draft", "--file", f)["test"]["key"]
    run_cli("test", "approve", key, "--version", 1)
    return key


def team_rule(run_cli, svc, *extra, key="ACME"):
    run_cli("env", "rule-add", "dev1", *extra, "--base-version", svc.get_project(key).settings_version,
            "--project", key)


def start(run_cli, key, ok=True):
    return run_cli("run", "start", key, "--version", 1, "--env", "dev1", ok=ok)


def test_no_rules_no_gate(run_cli, acme):
    assert start(run_cli, acme)["run"]


def test_run_start_refused_until_checked_in(run_cli, svc, acme):
    team_rule(run_cli, svc, "--id", "reserve", "--when", "before", "--do", "Reserve dev1", "--undo", "Release")
    out = start(run_cli, acme, ok=False)
    assert out["error"]["code"] == "env_rules_pending"
    assert "reserve" in out["error"]["message"] and "assay env checkin dev1 --done reserve" in out["error"]["message"]
    run_cli("env", "checkin", "dev1", "--done", "reserve")
    assert start(run_cli, acme)["run"]


def test_explore_start_refused_until_checked_in(run_cli, svc, acme):
    run_cli("env", "rule-add", "dev1", "--id", "vpn", "--when", "before", "--do", "Connect the VPN", "--local")
    args = ("explore", "start", "--env", "dev1", "--role", "Editor")
    assert run_cli(*args, ok=False)["error"]["code"] == "env_rules_pending"
    run_cli("env", "checkin", "dev1", "--done", "vpn")
    assert run_cli(*args)["exploration"]


def test_trial_not_blocked_by_run_only_rule(acme, run_cli, svc):
    team_rule(run_cli, svc, "--id", "reset", "--when", "before", "--do", "Reset data", "--kind", "run")
    rules = run_cli("env", "rules", "dev1", "--kind", "trial")
    assert rules["before"] == []
    env_checkins.require("ACME", "dev1", "trial", [], env_rules_of(svc))  # no error


def env_rules_of(svc):
    from assay.cli.env import load_rules
    return load_rules("ACME", "dev1", svc)


def test_scoped_rule_applies_to_test_in_area(acme, run_cli, svc):
    team_rule(run_cli, svc, "--id", "reset", "--when", "before", "--do", "Reset", "--area", "billing")
    env_checkins.require("ACME", "dev1", "run", ["auth"], env_rules_of(svc))
    with pytest.raises(Exception) as e:
        env_checkins.require("ACME", "dev1", "run", ["auth", "billing"], env_rules_of(svc))
    assert e.value.code == "env_rules_pending"


def test_new_rule_after_checkin_refuses_again(run_cli, svc, acme):
    team_rule(run_cli, svc, "--id", "reserve", "--when", "before", "--do", "Reserve")
    run_cli("env", "checkin", "dev1", "--done", "reserve")
    team_rule(run_cli, svc, "--id", "badge", "--when", "before", "--do", "Badge in")
    out = start(run_cli, acme, ok=False)
    assert out["error"]["code"] == "env_rules_pending" and "badge" in out["error"]["message"]
    assert "reserve:" not in out["error"]["message"]


def test_removed_rule_in_checkin_is_ignored(run_cli, svc, acme):
    team_rule(run_cli, svc, "--id", "reserve", "--when", "before", "--do", "Reserve")
    team_rule(run_cli, svc, "--id", "badge", "--when", "before", "--do", "Badge in")
    run_cli("env", "checkin", "dev1", "--done", "reserve", "--done", "badge")
    run_cli("env", "rule-remove", "dev1", "badge", "--base-version", svc.get_project("ACME").settings_version)
    assert start(run_cli, acme)["run"]


def test_checkin_unknown_rule_refused(run_cli, svc, acme):
    team_rule(run_cli, svc, "--id", "window", "--when", "while", "--do", "No runs 12-13")
    run_cli("env", "checkin", "dev1", "--done", "window", ok=False)
    run_cli("env", "checkin", "dev1", "--done", "nope", ok=False)


def test_stale_checkin_counts_as_missing(run_cli, svc, acme):
    team_rule(run_cli, svc, "--id", "reserve", "--when", "before", "--do", "Reserve")
    run_cli("env", "checkin", "dev1", "--done", "reserve")
    f = paths.home() / "state" / "env-checkins.json"
    data = json.loads(f.read_text())
    data["ACME"]["dev1"]["at"] = (datetime.now(timezone.utc) - timedelta(hours=13)).isoformat()
    f.write_text(json.dumps(data))
    assert start(run_cli, acme, ok=False)["error"]["code"] == "env_rules_pending"
    assert run_cli("env", "status")["checkins"][0]["stale"] is True


def test_ci_refuses_person_rules(run_cli, svc, acme, monkeypatch):
    team_rule(run_cli, svc, "--id", "reserve", "--when", "before", "--do", "Reserve")
    team_rule(run_cli, svc, "--id", "seed", "--when", "before", "--do", "Seed data", "--ci", "auto")
    monkeypatch.setenv("ASSAY_CI", "1")
    assert start(run_cli, acme, ok=False)["error"]["code"] == "env_rules_need_person"
    assert run_cli("env", "checkin", "dev1", "--done", "reserve", ok=False)["error"]["code"] == "env_rules_need_person"
    run_cli("env", "checkin", "dev1", "--done", "seed")


def test_checkout_reports_pending_in_reverse_order_and_clears(run_cli, svc, acme):
    run_cli("env", "rule-add", "dev1", "--id", "vm", "--when", "before", "--do", "Start VM", "--undo", "Stop VM",
            "--local")
    team_rule(run_cli, svc, "--id", "reserve", "--when", "before", "--do", "Reserve", "--undo", "Release")
    run_cli("env", "checkin", "dev1", "--done", "vm", "--done", "reserve")
    assert run_cli("env", "rules", "dev1")["checked_in"]["done"] == ["vm", "reserve"]
    out = run_cli("env", "checkout", "dev1")
    assert [p["id"] for p in out["pending"]] == ["reserve", "vm"] and out["checked_out"] is False
    out = run_cli("env", "checkout", "dev1", "--undone", "reserve")
    assert [p["id"] for p in out["pending"]] == ["vm"]
    out = run_cli("env", "checkout", "dev1", "--undone", "vm")
    assert out == {"ok": True, "pending": [], "checked_out": True}
    assert run_cli("env", "status")["checkins"] == []


def test_checkins_are_per_project(run_cli, svc, acme):
    svc.create_project("OTHER", "Other", {"environments": {"dev1": {"url": "https://dev1.other.test"}}})
    team_rule(run_cli, svc, "--id", "reserve", "--when", "before", "--do", "Reserve")
    team_rule(run_cli, svc, "--id", "reserve", "--when", "before", "--do", "Reserve", key="OTHER")
    run_cli("env", "checkin", "dev1", "--done", "reserve", "--project", "OTHER")
    assert start(run_cli, acme, ok=False)["error"]["code"] == "env_rules_pending"


def test_environment_not_in_settings_has_no_gate(run_cli, acme):
    assert run_cli("run", "start", acme, "--version", 1, "--env", "qa")["run"]


def test_undone_rule_no_longer_counts_as_done(run_cli, svc, acme):
    run_cli("env", "rule-add", "dev1", "--id", "vpn", "--when", "before", "--do", "VPN", "--undo", "VPN off", "--local")
    team_rule(run_cli, svc, "--id", "reserve", "--when", "before", "--do", "Reserve", "--undo", "Release")
    run_cli("env", "checkin", "dev1", "--done", "vpn", "--done", "reserve")
    run_cli("env", "checkout", "dev1", "--undone", "reserve")
    out = start(run_cli, acme, ok=False)
    assert out["error"]["code"] == "env_rules_pending" and "reserve" in out["error"]["message"]


def test_redone_rule_is_pending_again(run_cli, svc, acme):
    run_cli("env", "rule-add", "dev1", "--id", "vpn", "--when", "before", "--do", "VPN", "--undo", "VPN off", "--local")
    team_rule(run_cli, svc, "--id", "reserve", "--when", "before", "--do", "Reserve", "--undo", "Release")
    run_cli("env", "checkin", "dev1", "--done", "vpn", "--done", "reserve")
    run_cli("env", "checkout", "dev1", "--undone", "reserve")
    run_cli("env", "checkin", "dev1", "--done", "reserve")
    assert [p["id"] for p in run_cli("env", "status")["checkins"][0]["pending"]] == ["reserve", "vpn"]


def test_new_checkin_after_stale_keeps_pending_undo(run_cli, svc, acme):
    team_rule(run_cli, svc, "--id", "reserve", "--when", "before", "--do", "Reserve", "--undo", "Release")
    run_cli("env", "rule-add", "dev1", "--id", "vpn", "--when", "before", "--do", "VPN", "--local")
    run_cli("env", "checkin", "dev1", "--done", "reserve")
    f = paths.home() / "state" / "env-checkins.json"
    data = json.loads(f.read_text())
    data["ACME"]["dev1"]["at"] = (datetime.now(timezone.utc) - timedelta(hours=13)).isoformat()
    f.write_text(json.dumps(data))
    out = run_cli("env", "checkin", "dev1", "--done", "vpn")["checkin"]
    assert [p["id"] for p in out["pending"]] == ["reserve"]
    assert out["done"] == ["vpn"]  # the stale reservation no longer counts for the gate
