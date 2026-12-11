import pytest


@pytest.fixture(autouse=True)
def envs(run_cli, project, svc):
    run_cli("project", "use", "ACME")
    p = svc.update_project_settings("ACME", 1, {"environments": {"dev1": "https://dev1.acme.test"}})
    svc.create_project("OTHER", "Other", {"environments": {"dev1": {"url": "https://dev1.other.test"}}})
    return p


def version(svc, key="ACME"):
    return svc.get_project(key).settings_version


def test_add_team_rule_converts_url_string(run_cli, svc):
    out = run_cli("env", "rule-add", "dev1", "--id", "reserve", "--when", "before", "--do", "Reserve dev1",
                  "--undo", "Release dev1", "--base-version", version(svc))
    assert out["rule"]["id"] == "reserve"
    env = svc.get_project("ACME").settings["environments"]["dev1"]
    assert env["url"] == "https://dev1.acme.test"
    assert env["rules"] == [{"id": "reserve", "when": "before", "do": "Reserve dev1", "for": {}, "undo": "Release dev1"}]
    assert svc.environment_info("ACME", "dev1")["url"] == "https://dev1.acme.test"


def test_local_rule_is_per_project(run_cli):
    run_cli("env", "rule-add", "dev1", "--id", "vpn", "--when", "before", "--do", "Connect the VPN", "--local")
    assert [r["id"] for r in run_cli("env", "rules", "dev1")["before"]] == ["vpn"]
    assert run_cli("env", "rules", "dev1", "--project", "OTHER")["before"] == []


def test_rules_lists_personal_first_and_scopes(run_cli, svc):
    run_cli("env", "rule-add", "dev1", "--id", "reserve", "--when", "before", "--do", "Reserve",
            "--base-version", version(svc))
    run_cli("env", "rule-add", "dev1", "--id", "reset", "--when", "before", "--do", "Reset data",
            "--kind", "run", "--base-version", version(svc))
    run_cli("env", "rule-add", "dev1", "--id", "window", "--when", "while", "--do", "No runs 12-13",
            "--base-version", version(svc))
    run_cli("env", "rule-add", "dev1", "--id", "vpn", "--when", "before", "--do", "VPN", "--local")
    out = run_cli("env", "rules", "dev1", "--kind", "run")
    assert [(r["id"], r["level"]) for r in out["before"]] == [("vpn", "personal"), ("reserve", "team"),
                                                               ("reset", "team")]
    assert [r["id"] for r in out["while"]] == ["window"]
    assert [r["id"] for r in run_cli("env", "rules", "dev1", "--kind", "trial")["before"]] == ["vpn", "reserve"]


def test_personal_reusing_team_id_refused(run_cli, svc):
    run_cli("env", "rule-add", "dev1", "--id", "reserve", "--when", "before", "--do", "Reserve",
            "--base-version", version(svc))
    out = run_cli("env", "rule-add", "dev1", "--id", "reserve", "--when", "before", "--do", "Mine", "--local",
                  ok=False)
    assert out["error"]["code"] == "rule_id_taken"


def test_duplicate_id_in_same_level_refused(run_cli):
    run_cli("env", "rule-add", "dev1", "--id", "vpn", "--when", "before", "--do", "VPN", "--local")
    out = run_cli("env", "rule-add", "dev1", "--id", "vpn", "--when", "before", "--do", "VPN", "--local", ok=False)
    assert out["error"]["code"] == "rule_id_taken"


def test_add_unknown_environment(run_cli):
    out = run_cli("env", "rule-add", "nope", "--id", "x", "--when", "before", "--do", "x", "--local", ok=False)
    assert out["error"]["code"] == "not_found"


def test_needs_local_or_base_version(run_cli):
    run_cli("env", "rule-add", "dev1", "--id", "x", "--when", "before", "--do", "x", ok=False)


def test_remove_rule(run_cli, svc):
    run_cli("env", "rule-add", "dev1", "--id", "reserve", "--when", "before", "--do", "Reserve",
            "--base-version", version(svc))
    run_cli("env", "rule-add", "dev1", "--id", "vpn", "--when", "before", "--do", "VPN", "--local")
    assert run_cli("env", "rule-remove", "dev1", "reserve", "--base-version", version(svc))["removed"] == "reserve"
    assert run_cli("env", "rule-remove", "dev1", "vpn", "--local")["removed"] == "vpn"
    assert run_cli("env", "rules", "dev1")["before"] == []
    run_cli("env", "rule-remove", "dev1", "vpn", "--local", ok=False)
