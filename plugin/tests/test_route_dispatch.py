import pytest

from assay import dispatch, route


@pytest.mark.parametrize("message,intent", [
    ("analyse ACME-12", "analyse"),
    ("prepare grooming for ACME-12", "groom"),
    ("create tests for ACME-12", "design_tests"),
    ("run tests ACME-T1 ACME-T2", "execute"),
    ("run plan ACME-P1 on staging", "execute"),
    ("rerun the failures of ACME-E3", "execute"),
    ("run the Cart set and ACME-T7 on local", "execute"),
    ("run ACME-S2 on staging", "execute"),
    ("run ACME-P1 on staging", "execute"),
    ("load docs from ./docs/sharing.md", "knowledge"),
    ("import our release checklist from ./qa/release.csv", "knowledge"),
    ("load the user documentation folder ./help", "knowledge"),
    ("bring in the youtrack article KB-A-12 and its children", "knowledge"),
    ("test the checkout feature", "explore_and_test"),
    ("check the acceptance criteria of ACME-12 against the branch", "tech_analysis"),
    ("are the ACs of ACME-12 met in the code?", "tech_analysis"),
    ("explore the sharing dialog", "explore"),
    ("review tests for ACME-12", "review_tests"),
    ("ACME-12", "auto_route"),
    ("hello there", "ambiguous"),
    ("open the ui", "ui"),
    ("show my tests in the browser", "ui"),
    ("open assay ui", "ui"),
    ("rerun ACME-T5 ACME-T9 from ACME-E7 on staging", "execute"),
])
def test_route_intents(message, intent):
    assert route.route(message)["intent"] == intent


@pytest.mark.parametrize("message", ["start ui tests on staging", "launch the ui tests for ACME-12",
                                     "show the ui bugs for ACME-12", "start the web ui exploration"])
def test_ui_intent_is_only_opening_the_assay_ui(message):
    assert route.route(message)["intent"] != "ui"


def test_route_extracts_keys():
    r = route.route("run tests ACME-T1, ACME-T2 on staging")
    assert r["key"] == "ACME-T1" and r["keys"] == ["ACME-T1", "ACME-T2"]


def test_dispatch_writes_marker_and_prompt(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    run_cli("session", "init", "ACME-12", "--flow", "A", "--mode", "analysis")
    out = run_cli("dispatch", "start", "test-executor", "ACME-12", "--param", "test_keys=ACME-T1",
                  "--param", "environment=local")
    assert out["subagent_type"] == "assay:test-executor"
    assert out["attempts"][0] == {"subagent_type": "assay:test-executor", "model": "sonnet", "effort": "medium"}
    assert "assay:test-executor" in out["prompt"] and "ACME-T1" in out["prompt"]
    assert dispatch.read_marker() is None  # no marker file any more: the run is a database record
    runs = run_cli("dispatch", "status")["agent_runs"]
    assert [(r["agent"], r["item"]) for r in runs] == [("test-executor", "ACME-12")]
    assert run_cli("dispatch", "done", "test-executor", "ACME-12")["agent_run"]["status"] == "done"
    assert run_cli("dispatch", "status")["agent_runs"] == []


def test_dispatch_missing_param(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    run_cli("session", "init", "ACME-12", "--flow", "A", "--mode", "analysis")
    err = run_cli("dispatch", "start", "test-executor", "ACME-12", ok=False)
    assert err["error"]["code"] == "invalid" and "environment" in err["error"]["message"]
    assert run_cli("dispatch", "status")["agent_runs"] == []


def test_dispatch_start_twice_returns_two_runs(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    run_cli("session", "init", "ACME-12", "--flow", "A", "--mode", "analysis")
    one = run_cli("dispatch", "start", "test-reviewer", "ACME-12")
    two = run_cli("dispatch", "start", "explorer", "ACME-12", "--param", "focus=sharing")
    assert one["agent_run_id"] != two["agent_run_id"]
    for out in (one, two):
        rid = out["agent_run_id"]
        assert f"- agent run: {rid}" in out["prompt"] and f"assay dispatch bind {rid}" in out["prompt"]
    assert len(run_cli("dispatch", "status")["agent_runs"]) == 2
    run_cli("dispatch", "abort", one["agent_run_id"])
    assert len(run_cli("dispatch", "list")["agent_runs"]) == 1
    assert len(run_cli("dispatch", "list", "--status", "aborted")["agent_runs"]) == 1


def test_done_legacy_form_ambiguous_lists_ids(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    run_cli("session", "init", "ACME-12", "--flow", "A", "--mode", "analysis")
    ids = [run_cli("dispatch", "start", "test-reviewer", "ACME-12")["agent_run_id"] for _ in range(2)]
    err = run_cli("dispatch", "done", "test-reviewer", "ACME-12", ok=False)
    assert err["error"]["code"] == "invalid" and all(i in err["error"]["message"] for i in ids)
    assert run_cli("dispatch", "done", ids[0])["agent_run"]["status"] == "done"
    assert run_cli("dispatch", "done", "test-reviewer", "ACME-12")["agent_run"]["id"] == ids[1]


def test_dispatch_bind_needs_the_hook_first(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    run_cli("session", "init", "ACME-12", "--flow", "A", "--mode", "analysis")
    rid = run_cli("dispatch", "start", "test-reviewer", "ACME-12")["agent_run_id"]
    err = run_cli("dispatch", "bind", rid, ok=False)
    assert "first command" in err["error"]["message"]


def test_dispatch_browser_session_and_stale_abort(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    run_cli("config", "set", "browser_driver", "cli")
    run_cli("session", "init", "ACME-12", "--flow", "A", "--mode", "analysis")
    out = run_cli("dispatch", "start", "explorer", "ACME-12", "--param", "goal=x")
    rid = out["agent_run_id"]
    assert f"- browser session: assay-{rid[:8]}" in out["prompt"]
    assert "Only one browser agent" not in out["prompt"]
    assert run_cli("dispatch", "abort")["aborted"] == []  # no id: aborts nothing
    assert run_cli("dispatch", "abort", rid)["agent_run"]["status"] == "aborted"


def test_dispatch_pr_mode_opens_a_pr_session(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    out = run_cli("dispatch", "start", "tech-analyst", "PR-45", "--mode", "pr",
                  "--param", "change=https://github.com/acme/shop/pull/45")
    run = run_cli("dispatch", "status")["agent_runs"][0]
    assert run["id"] == out["agent_run_id"] and run["session_key"].startswith("ACME-W")


def test_dispatch_pairs_mode_needs_no_session(run_cli, db, svc):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    out = run_cli("dispatch", "start", "test-reviewer", "ACME", "--project", "ACME", "--mode", "pairs")
    assert "mode: pairs" in out["prompt"] and "assay mark list" in out["prompt"]
    assert "draft tests" not in out["prompt"] and "story:" not in out["prompt"]
    assert "draft" not in out["description"].lower()
    with db.connect() as conn:
        assert conn.execute("select count(*) as n from sessions").fetchone()["n"] == 0
        row = conn.execute("select session_id, mode, item from agent_runs").fetchone()
    assert row["session_id"] is None and row["mode"] == "pairs"
    # a relabel by that run records the run id
    from tests.test_pair_marks import _item, _record
    a = _item(svc, "Delete allowed", "Users can delete any notebook they own")
    b = _item(svc, "Delete refused", "Users can't delete a notebook once it is shared")
    _record(svc, db, a.item_id, b.item_id)
    mid = svc.list_pair_marks("ACME")[0]["id"]
    svc.relabel_pair_mark(mid, "A: 'Users can delete any notebook'; B: 'Users can't delete a notebook'",
                          agent_run_id=out["agent_run_id"])
    with db.connect() as conn:
        assert str(conn.execute("select agent_run_id from pair_marks").fetchone()["agent_run_id"]) == out["agent_run_id"]
    # the plain reviewer dispatch still wants a story session
    err = run_cli("dispatch", "start", "test-reviewer", "ACME-99", ok=False)
    assert err["error"]["code"] == "not_found"


def test_route_cli_single_level(run_cli):
    assert run_cli("route", "analyse ACME-12")["intent"] == "analyse"


def test_setup_check_reports_state(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    out = run_cli("setup", "check")
    assert out["database"] == "ok" and out["project"] == "ACME"
    assert out["tracker"] == "not_configured" and out["browser_driver"] is None
    assert any("browser_driver" in h for h in out["hints"])
    run_cli("project", "set", "ACME", "browser_driver", "cli", "--base-version", "1")
    out = run_cli("setup", "check")
    assert out["browser_driver"] == "cli" and isinstance(out["driver_available"], bool)


@pytest.mark.parametrize("msg,intent", [
    ("impact analysis ACME-12", "tech_analysis"),
    ("what does the code do for ACME-12", "tech_analysis"),
    ("technical analysis of ACME-12", "tech_analysis"),
    ("triage the failures of ACME-T3", "bug_triage"),
    ("report a bug: share button missing for editors", "bug_triage"),
    ("file a bug for ACME-12", "bug_triage"),
    ("automate ACME-T1", "automation_handoff"),
    ("hand off ACME-T1 to automation", "automation_handoff"),
    ("analyse ACME-12", "analyse"),
])
def test_route_new_flows(msg, intent):
    assert route.route(msg)["intent"] == intent


@pytest.mark.parametrize("msg,intent", [
    ("explore the app", "survey"),
    ("map the app on staging", "survey"),
    ("learn the sharing area", "survey"),
    ("survey the billing pages", "survey"),
    ("explore and test the sharing feature", "explore_and_test"),
    ("test the existing export function", "explore_and_test"),
    ("cover the sharing feature with tests", "explore_and_test"),
    ("explore the sharing dialog for ACME-12", "explore"),
])
def test_route_exploration_flows(msg, intent):
    assert route.route(msg)["intent"] == intent


def test_explorer_template_has_mode():
    out = dispatch.build("explorer", "ACME-A1", "ACME", "survey",
                         {"exploration_id": "e1", "focus": "Sharing", "environment": "staging"}, agent_run_id="r1")
    assert "survey" in out["prompt"] and "e1" in out["prompt"] and out["agent_run_id"] == "r1"


@pytest.mark.parametrize("msg,intent", [
    ("explore the sharing area", "survey"),
    ("explore the app", "survey"),
    ("create tests from exploration for sharing", "design_from_exploration"),
    ("design tests based on the exploration of billing", "design_from_exploration"),
    ("create tests for the sharing area", "design_from_exploration"),
    ("create tests for ACME-12", "design_tests"),
    ("test the sharing feature", "explore_and_test"),
    ("test the app", "explore_and_test"),
    ("explore and test the sharing feature", "explore_and_test"),
    ("explore the sharing dialog for ACME-12", "explore"),
])
def test_route_three_exploration_requests(msg, intent):
    assert route.route(msg)["intent"] == intent


@pytest.mark.parametrize("msg", ["forget everything you learned about the app", "start from scratch",
                                 "reset the exploration", "forget the exploration of DEMO"])
def test_route_reset(msg):
    assert route.route(msg)["intent"] == "reset_exploration"


@pytest.mark.parametrize("msg", ["show the report for the checkout area", "open the report for DEMO-1",
                                 "report for run 3f2a", "show me the results page for DEMO-T4"])
def test_route_report(msg):
    assert route.route(msg)["intent"] == "report"


def test_route_recognises_set_plan_execution_keys():
    from assay import route
    assert route.route("run plan ACME-P1 and set ACME-S2")["keys"] == ["ACME-P1", "ACME-S2"]
    assert route.route("rerun ACME-E3")["keys"] == ["ACME-E3"]
    assert route.route("explore ACME-A1")["keys"] == ["ACME-A1"]


def _story(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    run_cli("session", "init", "ACME-12", "--flow", "A", "--mode", "analysis")
    return run_cli("project", "show", "ACME")["project"]["settings_version"]


def test_dispatch_uses_project_then_personal_model(run_cli):
    v = _story(run_cli)
    run_cli("project", "set", "ACME", "agents.test-reviewer.model", "opus", "--base-version", str(v))
    out = run_cli("dispatch", "start", "test-reviewer", "ACME-12")
    assert [a["model"] for a in out["attempts"]] == ["opus", "sonnet", None]
    assert out["subagent_type"] == out["attempts"][0]["subagent_type"] == "assay:test-reviewer"
    run_cli("dispatch", "abort", out["agent_run_id"])
    run_cli("config", "set", "agents.test-reviewer.model", "sonnet")
    out = run_cli("dispatch", "start", "test-reviewer", "ACME-12")
    assert out["attempts"][0]["model"] == "sonnet"
    run_cli("dispatch", "abort", out["agent_run_id"])


def test_dispatch_invalid_override_leaves_no_marker(run_cli):
    from assay import config

    _story(run_cli)
    cfg = config.load()  # a hand-edited config.yml: `config set` would refuse this value
    cfg["agents"] = {"explorer": {"effort": "extreme"}}
    config.save(cfg)
    err = run_cli("dispatch", "start", "explorer", "ACME-12", "--param", "focus=sharing", ok=False)
    assert "xhigh" in str(err)
    assert run_cli("dispatch", "status")["agent_runs"] == []


def test_project_set_rejects_bad_agent_model(run_cli):
    v = _story(run_cli)
    err = run_cli("project", "set", "ACME", "agents.explorer.model", "gpt-4", "--base-version", str(v), ok=False)
    assert "sonnet" in str(err)
    err = run_cli("project", "set", "ACME", "agents.explorer", "opus", "--base-version", str(v), ok=False)
    assert "agents.explorer.model" in str(err)


def test_explorer_dispatch_accepts_goal(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    run_cli("session", "init", "ACME-12", "--flow", "A", "--mode", "analysis")
    out = run_cli("dispatch", "start", "explorer", "ACME-12", "--param", "goal=how sharing works for editors")
    assert "goal: how sharing works for editors" in out["prompt"]


def test_a_bug_draft_key_routes_to_triage():
    from assay import route

    assert route.route("file bug ACME-B3") == {"intent": "bug_triage", "mode": None, "key": "ACME-B3",
                                               "keys": ["ACME-B3"]}


@pytest.mark.parametrize("msg,key", [("check PR 123", None), ("review the pull request for ACME-12", "ACME-12"),
                                     ("https://github.com/acme/shop/pull/45", None),
                                     ("is PR 12 safe to merge?", None), ("check the PR #77 for RND-866", "RND-866")])
def test_route_pr_check(msg, key):
    from assay import route

    r = route.route(msg)
    assert (r["intent"], r["key"]) == ("pr_check", key)


def test_pr_check_dispatch_needs_no_session_but_a_pull_request(run_cli, project):
    run_cli("project", "use", "ACME")
    err = run_cli("dispatch", "start", "tech-analyst", "PR-45", "--mode", "pr", ok=False)
    assert "--param change=" in err["error"]["message"]
    out = run_cli("dispatch", "start", "tech-analyst", "PR-45", "--mode", "pr",
                  "--param", "change=https://github.com/acme/shop/pull/45")
    assert "mode `pr`" in out["prompt"] and "change: https://github.com/acme/shop/pull/45" in out["prompt"]
    assert "- mode: pr" in out["prompt"]
    run_cli("dispatch", "done", out["agent_run_id"])
    assert run_cli("dispatch", "start", "tech-analyst", "ACME-99", ok=False)["error"]["code"] == "not_found"
