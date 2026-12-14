import pytest

from conftest import pass_steps
from assay import hooks
from assay.models import Citation, Step


@pytest.fixture
def explored(svc):
    svc.create_project("DEMO", "Demo", {"environments": {"staging": "https://app.local"}, "roles": {"member": {}},
                                        "tracker": {"type": "youtrack", "base_url": "https://yt"}})
    story_src = svc.add_source("DEMO", "issue_snapshot", "DEMO-1: Checkout", "Only the owner can pay.", "https://yt/DEMO-1")
    story_rule = svc.propose_knowledge("DEMO", "domain_rule", "Owner pays", "b", [Citation(story_src.id, "Only the owner")])
    story_test = svc.draft_test("DEMO", "Owner pays", "", [Step("Pay", "Paid")], story_ref="DEMO-1")
    svc.approve_test(story_test.key, 1)
    _run = svc.start_run(story_test.key, 1, "staging")
    pass_steps(svc, _run.id)
    svc.finish_run(_run.id, "ok", "pass")

    area = svc.propose_area("DEMO", "Checkout")
    e = svc.approve_exploration(svc.start_exploration("DEMO", "staging", ["member"], [area.key]).id)
    [entry] = svc.add_frontier(e.id, "/checkout", "Checkout", area=area.key)
    svc.claim_frontier(e.id)
    obs = svc.add_source("DEMO", "observation", "Checkout", "Delivery: Standard, Express", "https://app.local/checkout")
    svc.mark_explored(entry.id, e.id, [obs.id])
    page = svc.propose_knowledge("DEMO", "page", "Checkout", "b", [Citation(obs.id, "Delivery: Standard")], area=area.key,
                                 structured={"controls": [{"name": "Delivery", "kind": "choice", "options": ["Standard"]}]})
    svc.open_question("DEMO", "Docs say three options?", source_ids=[obs.id], knowledge_item_ids=[page.item_id])
    t = svc.draft_test("DEMO", "Standard delivery", "", [Step("Choose Standard", "Fee shows", "observed")], area_ref=area.key)
    _run = svc.start_run(t.key, 1, "staging", kind="trial")
    pass_steps(svc, _run.id)
    svc.finish_run(_run.id, "ok", "runnable")
    svc.confirm_area_review(area.key, 1)
    return {"story_test": story_test.key, "story_rule": story_rule.item_id, "area_test": t.key}


def counts(svc):
    with svc.db.connect() as conn:
        q = lambda sql: conn.execute(sql).fetchone()["n"]
        return {"areas": q("select count(*) as n from areas"), "explorations": q("select count(*) as n from explorations"),
                "frontier": q("select count(*) as n from frontier_entries"),
                "knowledge": q("select count(*) as n from knowledge_items"), "tests": q("select count(*) as n from tests"),
                "runs": q("select count(*) as n from runs"), "questions": q("select count(*) as n from questions"),
                "sources": q("select count(*) as n from sources")}


def test_dry_run_reports_and_deletes_nothing(svc, explored):
    before = counts(svc)
    out = svc.reset_project_exploration("DEMO", confirm=False)
    assert out["deleted"] is False
    assert out["counts"]["areas"] == 1 and out["counts"]["tests"] == 1 and out["counts"]["knowledge_items"] == 1
    assert counts(svc) == before


def test_reset_clears_exploration_and_keeps_story_work(svc, explored):
    out = svc.reset_project_exploration("DEMO", confirm=True)
    assert out["deleted"] is True
    c = counts(svc)
    assert (c["areas"], c["explorations"], c["frontier"], c["questions"]) == (0, 0, 0, 0)
    assert c["knowledge"] == 1 and c["tests"] == 1 and c["runs"] == 1 and c["sources"] == 1
    assert svc.get_test(explored["story_test"]).status == "approved"
    assert svc.get_project("DEMO").settings["roles"] == {"member": {}}
    assert svc.propose_area("DEMO", "Checkout").key == "DEMO-A1"


def test_reset_cli_and_only_main_session(run_cli):
    run_cli("project", "create", "DEMO", "--name", "Demo")
    out = run_cli("project", "reset", "DEMO", "--exploration")
    assert out["deleted"] is False
    assert run_cli("project", "reset", "DEMO", "--exploration", "--yes")["deleted"] is True
    policy = hooks.load_policy()
    sub = {"tool_name": "Bash", "tool_input": {"command": "assay project reset DEMO --exploration --yes"},
           "agent_id": "a", "agent_type": "assay:explorer"}
    assert not hooks.pre_tool_use(sub, policy, lambda: None).allow


def test_reset_with_area_linked_set(svc, explored):
    kept = svc.create_set("DEMO", "Checkout set", area="DEMO-A1")
    svc.add_to_set(kept.key, [explored["area_test"]])
    before = counts(svc)
    svc.reset_project_exploration("DEMO", confirm=False)
    assert counts(svc) == before
    svc.reset_project_exploration("DEMO", confirm=True)
    s = svc.get_set(kept.key)
    assert s.archived is True or getattr(s, "archived_at", None)
    with svc.db.connect() as conn:
        assert conn.execute("select area_id from test_sets where key = %s", (kept.key,)).fetchone()["area_id"] is None


def test_reset_drops_story_test_memberships_and_keeps_the_test(svc, explored):
    area = svc.list_areas("DEMO")[0].key
    svc.add_test_areas(explored["story_test"], [area])
    with svc.db.connect() as conn:
        conn.execute("""insert into area_suggestions (project_id, test_id, area_id, reason, created_by)
                        select t.project_id, t.id, a.id, 'fits', %s from tests t, areas a
                        where t.key = %s and a.key = %s""", (svc.actor.id, explored["story_test"], area))
    assert svc.reset_project_exploration("DEMO", confirm=True)["deleted"] is True
    t = svc.get_test(explored["story_test"])
    assert (t.status, t.areas) == ("approved", [])
    with svc.db.connect() as conn:
        for table in ("test_areas", "test_area_events", "area_suggestions"):
            assert conn.execute(f"select count(*) as n from {table}").fetchone()["n"] == 0


def test_reset_keeps_flag_history_without_the_forgotten_run(svc, explored):
    with svc.db.connect() as conn:
        run = conn.execute("select r.id from runs r join test_versions v on v.id = r.test_version_id join tests t "
                           "on t.id = v.test_id where t.origin = 'exploration'").fetchone()["id"]
    svc.set_flag_state("DEMO", "f", None, "on", note="seen", observed_run=str(run))
    svc.reset_project_exploration("DEMO", confirm=True)
    [flag] = svc.flag_states("DEMO", "f")
    assert (flag["state"], flag["basis"], flag["evidence_run"]) == ("on", "declared", None)
    assert flag["note"] == "seen; evidence run forgotten by reset"


def test_reset_removes_review_records_of_exploration_tests_only(svc, explored):
    run = svc.start_agent_run("DEMO", "test-reviewer", "DEMO", None, None, None)
    svc.record_test_reviews([explored["area_test"], explored["story_test"]], str(run.id))
    svc.finish_agent_run(run.id, "done")
    svc.skip_test_reviews([explored["area_test"], explored["story_test"]])
    assert svc.reset_project_exploration("DEMO", confirm=False)["deleted"] is False  # the dry run runs the deletes too
    assert svc.reset_project_exploration("DEMO", confirm=True)["deleted"] is True
    with svc.db.connect() as conn:
        left = conn.execute("""select t.key, r.state from test_reviews r join tests t on t.id = r.test_id
                               order by r.state""").fetchall()
    assert [(r["key"], r["state"]) for r in left] == [(explored["story_test"], "reviewed"),
                                                     (explored["story_test"], "skipped")]


def test_reset_removes_anomalies(svc, explored, tmp_path):
    from conftest import PNG_1X1

    with svc.db.connect() as conn:
        exploration = str(conn.execute("select id from explorations").fetchone()["id"])
        observation = str(conn.execute("select id from sources where kind = 'observation'").fetchone()["id"])
    shot = tmp_path / "shot.png"
    shot.write_bytes(PNG_1X1)
    ev = str(svc.add_loose_evidence("DEMO", shot, "console").id)
    svc.record_anomaly("DEMO", "error", "Console error", "", "/checkout", "TypeError", exploration_id=exploration,
                       source_id=observation, evidence_ids=[ev])
    svc.record_anomaly("DEMO", "other", "In an area", "", "/checkout", "x", area="DEMO-A1")
    bug = svc.draft_bug("DEMO", "Console error on checkout")
    svc.record_anomaly("DEMO", "error", "Became a bug", "", "/pay", "boom", exploration_id=exploration)
    svc.link_anomaly_bug("DEMO-N3", bug.key)
    svc.record_anomaly("DEMO", "other", "Reported by hand", "", "/help", "odd", source_id=observation)
    out = svc.reset_project_exploration("DEMO", confirm=False)  # the dry run runs the deletes too
    assert out["deleted"] is False and out["counts"]["anomalies"] == 3
    assert svc.reset_project_exploration("DEMO", confirm=True)["deleted"] is True
    assert [a.key for a in svc.list_anomalies("DEMO", status=None)] == ["DEMO-N4"]
    assert svc.get_bug(bug.key).status == "draft"  # the bug stays


def test_reset_with_an_anomaly_that_links_a_trial_runs_evidence(svc, explored):
    with svc.db.connect() as conn:
        run = conn.execute("select r.id from runs r where r.kind = 'trial'").fetchone()["id"]
        ev = conn.execute("select id from evidence where run_id = %s limit 1", (run,)).fetchone()
    assert ev, "the explored fixture's trial run has evidence"
    svc.record_anomaly("DEMO", "other", "Reported by hand", "", "/help", "odd", evidence_ids=[str(ev["id"])])
    assert svc.reset_project_exploration("DEMO", confirm=False)["deleted"] is False
    assert svc.reset_project_exploration("DEMO", confirm=True)["deleted"] is True
    assert svc.get_anomaly("DEMO-N1").to_dict()["evidence"] == []
