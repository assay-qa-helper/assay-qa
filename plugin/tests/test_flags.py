"""Feature flag state per environment: declared or observed, history kept; planned knowledge follows the flag."""
from __future__ import annotations

import pytest

from assay.errors import Invalid

RULE = "Sharing a notebook sends an email invitation to the invited user, who must accept it to see the notebook"
FLAG = "new-sharing"


def _item(svc):
    r = svc.propose_knowledge("ACME", "domain_rule", "Sharing", RULE, [])
    return svc.revise_knowledge(r.item_id, 1, status="confirmed")


def _plan(svc, rule, story="ACME-12", flag=FLAG):
    v = svc.revise_knowledge(rule.item_id, rule.version, body="Sharing is immediate and sends no invitation",
                             planned_for=story, planned_flag=flag)
    return svc.accept_proposal(rule.item_id, v.version, planned=True)


def _test(svc, rule):
    return svc.draft_test("ACME", "Share a notebook", "", [{"action": "Share", "expected": "Invitation sent",
                                                            "basis": "rule"}],
                          story_ref="ACME-1", knowledge_revision_ids=[rule.id])


def _run(db, tv, env, day=0, kind="official", session=None):
    with db.connect() as conn:
        uid = conn.execute("select id from users limit 1").fetchone()["id"]
        sid = conn.execute("select id from sessions where subject_ref = %s", (session,)).fetchone()["id"] if session else None
        rid = conn.execute("""insert into runs (test_version_id, environment, method, status, verdict, author_id, created_at,
                              session_id, kind)
                              values (%s, %s, 'manual', 'finished', 'fail', %s, now() - make_interval(days => %s), %s, %s)
                              returning id""", (tv.id, env, uid, day, sid, kind)).fetchone()["id"]
        conn.execute("insert into run_steps (run_id, step, status, action) values (%s, 1, 'assertion_failed', 'a')", (rid,))
    return rid


def test_set_and_list_latest_per_env_with_history(svc, db, project):
    svc.set_flag_state("ACME", FLAG, "staging", "off")
    svc.set_flag_state("ACME", FLAG, "staging", "on", note="rolled out")
    svc.set_flag_state("ACME", FLAG, "prod", "off")
    svc.set_flag_state("ACME", "other", "prod", "on")
    got = {(f["flag"], f["environment"]): f for f in svc.flag_states("ACME")}
    assert {k: v["state"] for k, v in got.items()} == {(FLAG, "staging"): "on", (FLAG, "prod"): "off",
                                                      ("other", "prod"): "on"}
    assert got[(FLAG, "staging")]["basis"] == "declared" and got[(FLAG, "staging")]["note"] == "rolled out"
    assert [f["environment"] for f in svc.flag_states("ACME", FLAG)] == ["prod", "staging"]
    with db.connect() as conn:
        assert conn.execute("select count(*) as n from flag_states where flag = %s", (FLAG,)).fetchone()["n"] == 3
    with pytest.raises(Invalid):
        svc.set_flag_state("ACME", FLAG, "staging", "maybe")
    with pytest.raises(Invalid):
        svc.set_flag_state("ACME", FLAG, None, "on")


def test_observed_state_takes_env_from_run(svc, db, project):
    rule = _item(svc)
    run = _run(db, _test(svc, rule), "staging")
    out = svc.set_flag_state("ACME", FLAG, None, "on", observed_run=str(run))
    assert (out["environment"], out["basis"], out["evidence_run"]) == ("staging", "observed", str(run))
    assert svc.set_flag_state("ACME", FLAG, "staging", "off", observed_run=str(run))["basis"] == "observed"
    with pytest.raises(Invalid):
        svc.set_flag_state("ACME", FLAG, "prod", "on", observed_run=str(run))


def test_stale_after_14_days(svc, db, project):
    svc.set_flag_state("ACME", FLAG, "staging", "on")
    svc.set_flag_state("ACME", FLAG, "prod", "on")
    with db.connect() as conn:
        conn.execute("update flag_states set created_at = now() - interval '15 days', effective_at = now() - interval '15 days' where environment = 'prod'")
    got = {f["environment"]: f["stale"] for f in svc.flag_states("ACME")}
    assert got == {"staging": False, "prod": True}


def _setup_planned(svc, db):
    rule = _item(svc)
    planned = _plan(svc, rule)
    tv = _test(svc, rule)
    svc.set_flag_state("ACME", FLAG, "staging", "on")
    svc.set_flag_state("ACME", FLAG, "prod", "off")
    return rule, planned, tv


def _planned_of(svc, run_id):
    return svc.get_run(run_id).steps[0].rule.get("planned")


def test_planned_rule_applies_where_flag_on(svc, db, project):
    rule, planned, tv = _setup_planned(svc, db)
    staging, prod = _run(db, tv, "staging"), _run(db, tv, "prod")
    entry = {"item_id": str(rule.item_id), "version": planned.version, "flag": FLAG}
    assert _planned_of(svc, staging) == [{**entry, "applies": True}]
    assert _planned_of(svc, prod) == [{**entry, "applies": False}]
    # the test still cites the same revision
    assert svc.get_run(staging).steps[0].rule["knowledge_revision_ids"] == [str(rule.id)]
    with db.connect() as conn:
        pid = conn.execute("select id from projects where key = 'ACME'").fetchone()["id"]
        none = svc._current_for_story(conn, pid, None)[rule.item_id]
        story = svc._current_for_story(conn, pid, "ACME-12")[rule.item_id]
    assert none["version"] == rule.version  # no story: the current revision, whatever the flag says
    assert story["version"] == planned.version  # the story's own session sees the planned one


def test_partial_lists_both_variants(svc, db, project):
    rule, planned, tv = _setup_planned(svc, db)
    svc.set_flag_state("ACME", FLAG, "qa", "partial")
    run = _run(db, tv, "qa")
    assert _planned_of(svc, run) == [{"item_id": str(rule.item_id), "version": planned.version, "flag": FLAG,
                                      "applies": "partial"}]
    assert svc.get_run(run).steps[0].rule["knowledge_revision_ids"] == [str(rule.id)]
    with db.connect() as conn:
        pid = conn.execute("select id from projects where key = 'ACME'").fetchone()["id"]
        assert svc._current_for_story(conn, pid, None)[rule.item_id]["version"] == rule.version  # not switched


def test_kb_check_flag_signals(svc, db, project):
    rule = _item(svc)
    _plan(svc, rule)
    tv = _test(svc, rule)
    svc.set_flag_state("ACME", FLAG, "staging", "on")
    _run(db, tv, "staging")
    r_prod = _run(db, tv, "prod", day=1)
    out = svc.kb_check("ACME")
    assert out["flags_unknown"] == [{"flag": FLAG, "environment": "prod", "item": str(rule.item_id)}]
    assert not [p for p in out["planned_ready"] if p["signal"] == "flag_on_everywhere"]
    # the failure in staging, where the flag is on, is the planned rule showing; the latest run of the test is it
    assert out["contradictions"] == []
    assert [p["signal"] for p in out["planned_ready"]] == ["seen_in_run"]
    svc.set_flag_state("ACME", FLAG, "prod", "on")
    out = svc.kb_check("ACME")
    assert out["flags_unknown"] == []
    ready = [p for p in out["planned_ready"] if p["signal"] == "flag_on_everywhere"]
    assert len(ready) == 1 and ready[0]["environments"] == ["prod", "staging"] and ready[0]["flag"] == FLAG
    # an environment without recent runs does not count; an old run neither
    with db.connect() as conn:
        conn.execute("update runs set created_at = now() - interval '40 days' where id = %s", (r_prod,))
    svc.set_flag_state("ACME", FLAG, "prod", "off")
    assert [p for p in svc.kb_check("ACME")["planned_ready"] if p["signal"] == "flag_on_everywhere"]


def test_kb_check_flag_off_environment_is_a_contradiction(svc, db, project):
    rule = _item(svc)
    _plan(svc, rule)
    tv = _test(svc, rule)
    run = _run(db, tv, "prod")
    svc.set_flag_state("ACME", FLAG, "prod", "off")
    out = svc.kb_check("ACME")
    assert [(c["kind"], c["run"]) for c in out["contradictions"]] == [("run", str(run))]


def test_kb_check_flag_removed(svc, project):
    rule = _item(svc)
    _plan(svc, rule)
    svc.add_source("ACME", "code", "Impact analysis ACME-12", f"# Analysis\nThe diff drops it.\nflag removed: {FLAG}\n",
                   "code-analysis:ACME-12")
    out = svc.kb_check("ACME")
    assert [(p["signal"], p["flag"]) for p in out["planned_ready"]] == [("flag_removed", FLAG)]
    svc.add_source("ACME", "code", "Impact forecast ACME-9", "flag removed: other", "code-forecast:ACME-9")
    assert len(svc.kb_check("ACME")["planned_ready"]) == 1


def test_flag_removed_ignores_a_forecast_of_the_same_story(svc, project):
    rule = _item(svc)
    _plan(svc, rule)
    svc.add_source("ACME", "code", "Impact forecast ACME-12", f"Likely.\nflag removed: {FLAG}\n", "code-forecast:ACME-12")
    assert svc.kb_check("ACME")["planned_ready"] == []
    svc.add_source("ACME", "code", "Impact analysis ACME-12", f"flag removed: {FLAG}\n", "code-analysis:ACME-12")
    assert [p["signal"] for p in svc.kb_check("ACME")["planned_ready"]] == ["flag_removed"]


def test_flag_cli(run_cli, svc, project):
    run_cli("flag", "set", FLAG, "on", "--env", "staging", "--project", "ACME", "--note", "declared by Dana")
    out = run_cli("flag", "list", FLAG, "--project", "ACME")
    assert [(f["environment"], f["state"], f["basis"]) for f in out["flags"]] == [("staging", "on", "declared")]


def test_flag_removed_matches_the_exact_flag(svc, project):
    rule = _item(svc)
    _plan(svc, rule)
    svc.add_source("ACME", "code", "Impact analysis ACME-12", "Flag removed: new-sharing-v2\n", "code-analysis:ACME-12")
    assert svc.kb_check("ACME")["planned_ready"] == []
    svc.add_source("ACME", "code", "Impact analysis ACME-12", "Flag Removed:  new-sharing\n", "code-analysis:ACME-12")
    assert [p["signal"] for p in svc.kb_check("ACME")["planned_ready"]] == ["flag_removed"]


def test_flag_judged_at_run_time(svc, db, project):
    rule = _item(svc)
    planned = _plan(svc, rule)
    early = _run(db, _test(svc, rule), "staging")
    svc.set_flag_state("ACME", FLAG, "staging", "on")  # turned on after the failing run
    out = svc.kb_check("ACME")
    assert [(c["kind"], c["run"]) for c in out["contradictions"]] == [("run", str(early))]
    assert _planned_of(svc, early)[0]["applies"] is False
    late = _run(db, _test(svc, rule), "staging")  # the flag was on before this one
    out = svc.kb_check("ACME")
    assert [c["run"] for c in out["contradictions"]] == [str(early)]
    assert _planned_of(svc, late) == [{"item_id": str(rule.item_id), "version": planned.version, "flag": FLAG,
                                       "applies": True}]


def test_flag_on_everywhere_ignores_stale_states(svc, db, project):
    rule = _item(svc)
    _plan(svc, rule)
    tv = _test(svc, rule)
    svc.set_flag_state("ACME", FLAG, "staging", "on")
    _run(db, tv, "staging")
    assert [p["signal"] for p in svc.kb_check("ACME")["planned_ready"] if p["signal"] == "flag_on_everywhere"]
    with db.connect() as conn:
        conn.execute("update flag_states set created_at = now() - interval '15 days', effective_at = now() - interval '15 days'")
    assert not [p for p in svc.kb_check("ACME")["planned_ready"] if p["signal"] == "flag_on_everywhere"]


def test_voided_run_is_not_evidence(svc, db, project):
    rule = _item(svc)
    run = _run(db, _test(svc, rule), "staging")
    svc.void_run(run, "wrong environment")
    with pytest.raises(Invalid):
        svc.set_flag_state("ACME", FLAG, None, "on", observed_run=str(run))


def test_partial_in_the_stories_own_session_applies(svc, db, project):
    rule = _item(svc)
    planned = _plan(svc, rule)
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    svc.set_flag_state("ACME", FLAG, "qa", "partial")
    run = _run(db, _test(svc, rule), "qa", session="ACME-12")
    assert _planned_of(svc, run)[0] == {"item_id": str(rule.item_id), "version": planned.version, "flag": FLAG,
                                        "applies": True}


def test_migration_0028_reruns(db):
    from pathlib import Path

    from assay.storage import migrate

    sql = (Path(migrate.__file__).parent / "migrations" / "0028_flag_states.sql").read_text()
    with db.connect() as conn:
        conn.execute(sql)
        conn.execute(sql)


def test_observed_state_counts_from_its_run(svc, db, project):
    rule = _item(svc)
    planned = _plan(svc, rule)
    run = _run(db, _test(svc, rule), "staging")
    assert [c["run"] for c in svc.kb_check("ACME")["contradictions"]] == [str(run)]
    assert _planned_of(svc, run)[0]["applies"] is False
    svc.set_flag_state("ACME", FLAG, None, "on", observed_run=str(run))
    assert svc.kb_check("ACME")["contradictions"] == []
    assert _planned_of(svc, run) == [{"item_id": str(rule.item_id), "version": planned.version, "flag": FLAG,
                                      "applies": True}]


def test_flag_removed_accepts_a_closing_full_stop(svc, project):
    rule = _item(svc)
    _plan(svc, rule)
    for text in ("flag removed: new-sharing.v2", "flag removed: new-sharing-v2"):
        svc.add_source("ACME", "code", "Impact analysis ACME-12", text, "code-analysis:ACME-12")
        assert svc.kb_check("ACME")["planned_ready"] == [], text
    svc.add_source("ACME", "code", "Impact analysis ACME-12", "The flag removed: new-sharing.\nNext line", "code-analysis:ACME-12")
    assert [p["signal"] for p in svc.kb_check("ACME")["planned_ready"]] == ["flag_removed"]


def test_agent_run_may_cite_only_a_run_of_its_own_session(svc, db, project):
    rule = _item(svc)
    tv = _test(svc, rule)
    mine = svc.open_session("ACME", "ACME-12", "A", "analysis")
    svc.open_session("ACME", "ACME-13", "B", "analysis")
    agent = svc.start_agent_run("ACME", "test-executor", "ACME-12", "story", mine.key, None)
    own = _run(db, tv, "staging", session="ACME-12")
    foreign = _run(db, tv, "staging", session="ACME-13")
    loose = _run(db, tv, "staging")
    out = svc.set_flag_state("ACME", FLAG, None, "on", observed_run=str(own), agent_run_id=str(agent.id))
    assert out["basis"] == "observed" and out["evidence_run"] == str(own)
    for bad in (foreign, loose):
        with pytest.raises(Invalid, match="session"):
            svc.set_flag_state("ACME", FLAG, None, "on", observed_run=str(bad), agent_run_id=str(agent.id))
    with pytest.raises(Invalid, match="observed"):
        svc.set_flag_state("ACME", FLAG, "staging", "on", agent_run_id=str(agent.id))
