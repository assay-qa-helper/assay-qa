import pytest

from assay.errors import Invalid, NotApproved


@pytest.fixture
def explorable(svc):
    return svc.create_project("ACME", "Acme Notes", {
        "environments": {"staging": "https://staging.app.local", "prod": "https://app.example.test",
                         "sandbox-eu": {"url": "https://sb.app.local", "exploration": "disposable"},
                         "customer-eu": "https://eu.example.test",
                         "live": {"url": "https://live.example.test", "exploration": "allowed"}},
        "roles": {"member": {"description": "regular user"}, "admin": {"description": "administrator"}}})


def test_unknown_or_prod_environment_forbidden(svc, explorable):
    flags = {n: svc.environment_info("ACME", n)["exploration"]
             for n in ("staging", "prod", "customer-eu", "sandbox-eu", "live")}
    assert flags == {"staging": "allowed", "prod": "forbidden", "customer-eu": "forbidden",
                     "sandbox-eu": "disposable", "live": "allowed"}
    for name in ("production", "local", "dev-2"):
        assert svc._default_exploration_flag(name) == ("forbidden" if name == "production" else "allowed")
    info = svc.environment_info("ACME", "staging")
    assert info["url"] == "https://staging.app.local" and info["origin"] == "https://staging.app.local"


def test_start_on_forbidden_environment_refused(svc, explorable):
    with pytest.raises(NotApproved, match="not open to exploration"):
        svc.start_exploration("ACME", "prod", ["member"])


def test_exploration_needs_approval_before_active(svc, explorable):
    e = svc.start_exploration("ACME", "staging", ["member"])
    assert e.status == "awaiting_approval" and e.safety["allowed_origins"] == ["https://staging.app.local"]
    a = svc.approve_exploration(e.id, "ok")
    assert a.status == "active" and a.approved_by == svc.actor.name
    with svc.db.connect() as conn:
        assert conn.execute("select gate from gate_approvals where exploration_id = %s", (e.id,)).fetchone()["gate"] == "explore"
    f = svc.finish_exploration(e.id, {"explored": 3})
    assert f.status == "finished" and f.counts == {"explored": 3}


def test_unknown_role_rejected(svc, explorable):
    with pytest.raises(Invalid, match="guest"):
        svc.start_exploration("ACME", "staging", ["guest"])


def test_budget_defaults(svc, explorable):
    e = svc.start_exploration("ACME", "staging", ["member"])
    assert (e.budget_minutes, e.budget_entries) == (20, 40)
    assert svc.budget_left(e.id) == {"minutes": 20, "entries": 40}


def test_explore_cli(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "set", "ACME", "environments.staging", "https://staging.app.local", "--base-version", 1)
    run_cli("project", "set", "ACME", "roles.member.description", "user", "--base-version", 2)
    e = run_cli("explore", "start", "--project", "ACME", "--env", "staging", "--role", "member")["exploration"]
    assert run_cli("explore", "approve", e["id"])["exploration"]["status"] == "active"
    assert run_cli("explore", "status", e["id"])["budget_left"]["entries"] == 40


def test_exploration_records_goal(svc, explorable):
    e = svc.start_exploration("ACME", "staging", ["member"], goal="how sharing works for editors")
    assert e.goal == "how sharing works for editors"
    assert svc.get_exploration(e.id).goal == "how sharing works for editors"
    assert svc.start_exploration("ACME", "staging", ["member"]).goal is None


def test_explore_cli_goal(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "set", "ACME", "environments.staging", "https://staging.app.local", "--base-version", 1)
    run_cli("project", "set", "ACME", "roles.member.description", "user", "--base-version", 2)
    e = run_cli("explore", "start", "--project", "ACME", "--env", "staging", "--role", "member",
                "--goal", "checkout with a coupon")["exploration"]
    assert e["goal"] == "checkout with a coupon"
