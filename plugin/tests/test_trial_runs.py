import pytest

from conftest import pass_step, pass_steps, start_video
from assay.errors import Invalid, NotApproved
from assay.models import Step


@pytest.fixture
def proj(svc):
    return svc.create_project("ACME", "Acme", {"environments": {"staging": "https://staging.app.local",
                                                                 "prod": "https://app.example.test"}})


def draft(svc, **kw):
    return svc.draft_test("ACME", "Share list", "", [Step("Open", "Shows 1 person", "observed")], **kw)


def test_trial_run_of_draft(svc, proj):
    t = draft(svc)
    r = svc.start_run(t.key, 1, "staging", kind="trial")
    assert r.kind == "trial"
    pass_steps(svc, r.id)
    done = svc.finish_run(r.id, "Shows 1 person", "runnable")
    assert done.verdict == "runnable"


def test_trial_run_refuses_approved_version(svc, proj):
    t = draft(svc)
    svc.approve_test(t.key, 1, accept_observed=True)
    with pytest.raises(Invalid, match="officially"):
        svc.start_run(t.key, 1, "staging", kind="trial")


def test_trial_run_refuses_forbidden_environment(svc, proj):
    t = draft(svc)
    with pytest.raises(NotApproved, match="not open to exploration"):
        svc.start_run(t.key, 1, "prod", kind="trial")


def test_trial_verdicts_only(svc, proj):
    t = draft(svc)
    r = svc.start_run(t.key, 1, "staging", kind="trial")
    with pytest.raises(Invalid):
        pass_steps(svc, r.id)
        svc.finish_run(r.id, "x", "pass")
    svc.approve_test(t.key, 1, accept_observed=True)
    o = svc.start_run(t.key, 1, "staging")
    with pytest.raises(Invalid):
        pass_steps(svc, o.id)
        svc.finish_run(o.id, "x", "runnable")


def test_official_results_hide_trials(svc, proj):
    t = draft(svc)
    _run = svc.start_run(t.key, 1, "staging", kind="trial")
    pass_steps(svc, _run.id)
    svc.finish_run(_run.id, "x", "runnable")
    svc.approve_test(t.key, 1, accept_observed=True)
    _run = svc.start_run(t.key, 1, "staging")
    pass_steps(svc, _run.id)
    svc.finish_run(_run.id, "x", "pass")
    assert [r.kind for r in svc.list_runs(t.key)] == ["official"]
    assert sorted(r.kind for r in svc.list_runs(t.key, kind=None)) == ["official", "trial"]


def test_area_test_official_run_refuses_forbidden_env(svc, proj):
    area = svc.propose_area("ACME", "Sharing")
    t = draft(svc, area_ref=area.key)
    svc.approve_test(t.key, 1, accept_observed=True)
    with pytest.raises(NotApproved):
        svc.start_run(t.key, 1, "prod")
    s = draft(svc, story_ref="ACME-12")
    svc.approve_test(s.key, 1, accept_observed=True)
    assert svc.start_run(s.key, 1, "prod").kind == "official"


def test_trial_cli(run_cli, tmp_path):
    import json
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "set", "ACME", "environments.staging", "https://staging.app.local", "--base-version", 1)
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"title": "t", "steps": [{"action": "a", "expected": "b"}]}))
    key = run_cli("test", "draft", "--file", f, "--project", "ACME")["test"]["key"]
    err = run_cli("run", "start", key, "--version", 1, "--env", "staging", "--trial", ok=False)["error"]
    assert "trial start" in err["message"]  # a trial run always names its round
    run_cli("test", "review-skip", key)
    rnd = run_cli("trial", "start", "--env", "staging", "--test", key, "--project", "ACME")["round"]
    r = run_cli("run", "start", key, "--version", 1, "--env", "staging", "--trial", "--round", rnd["key"])["run"]
    assert r["kind"] == "trial"
    assert run_cli("run", "list", "--project", "ACME")["runs"] == []
    assert len(run_cli("run", "list", "--project", "ACME", "--kind", "all")["runs"]) == 1



def test_trial_rounds_know_their_drafts(svc, run_cli, tmp_path):
    """A round names its drafts, environment, author and goal; a run outside it is refused; finished rounds take no
    more runs; an exploration gives the round its goal."""
    import json

    from assay.errors import Conflict, Invalid, NotFound

    svc.create_project("ACME", "Acme", {"environments": {"staging": "https://staging.app.local",
                                                          "prod": {"url": "https://app", "exploration": "forbidden"}}})
    a = svc.draft_test("ACME", "A", "", [Step("a", "b")]).key
    b = svc.draft_test("ACME", "B", "", [Step("a", "b")]).key
    other = svc.draft_test("ACME", "Other", "", [Step("a", "b")]).key
    svc.skip_test_reviews([a, b, a])
    rnd = svc.start_trial_round("ACME", "staging", [a, b, a], goal="try the cart")
    assert (rnd["key"], rnd["test_keys"], rnd["goal"], rnd["started_by"], rnd["status"]) == (
        "ACME-R1", [a, b], "try the cart", "tester", "open")
    run = svc.start_run(a, 1, "staging", kind="trial", trial_round="ACME-R1")
    assert svc.get_trial_round("ACME-R1")["run_ids"] == [str(run.id)]
    with pytest.raises(Invalid):
        svc.start_run(other, 1, "staging", kind="trial", trial_round="ACME-R1")  # not one of its drafts
    with pytest.raises(Invalid):
        svc.start_trial_round("ACME", "prod", [a])  # closed to exploration
    with pytest.raises(Invalid):
        svc.start_trial_round("ACME", "staging", [])
    with pytest.raises(NotFound):
        svc.start_trial_round("ACME", "staging", ["ACME-T99"])
    svc.finish_trial_round("ACME-R1")
    with pytest.raises(Conflict):
        svc.start_run(b, 1, "staging", kind="trial", trial_round="ACME-R1")
    with svc.db.connect() as conn:
        eid = conn.execute("""insert into explorations (project_id, environment, roles, budget_minutes, budget_entries,
                                                        safety, started_by, goal)
                              select p.id, 'staging', '[]', 20, 40, '{}', u.id, 'explore the cart'
                              from projects p, users u where p.key = 'ACME' and u.name = 'tester'
                              returning id""").fetchone()["id"]
    svc.skip_test_reviews([b])
    assert svc.start_trial_round("ACME", "staging", [b], exploration_id=str(eid))["goal"] == "explore the cart"


def test_trial_data_issue_verdict(svc, proj):
    t = draft(svc)
    r = svc.start_run(t.key, 1, "staging", kind="trial")
    start_video(svc, r.id)
    svc.record_step(r.id, 1, "data_issue", "", "no suitable account")
    assert svc.finish_run(r.id, "x", "data_issue").verdict == "data_issue"
