"""assay kb check: duplicates, evidence-backed contradictions, outdated rules, planned revisions that look shipped."""
from __future__ import annotations

import pytest

from assay.models import Citation

RULE = "A notebook title may not be longer than 80 characters and may not be empty when saving a notebook"
OTHER = "Sharing a notebook with another user always sends an email invitation to that user"


def _item(svc, title, body, type="domain_rule", cites=(), status="confirmed", area=None):
    r = svc.propose_knowledge("ACME", type, title, body, list(cites), area=area)
    return svc.revise_knowledge(r.item_id, 1, status=status) if status == "confirmed" else r


def _test(svc, rev, steps=None):
    steps = steps or [{"action": "Save", "expected": "Error shown", "basis": "rule"}]
    return svc.draft_test("ACME", "Title rule", "", steps, story_ref="ACME-1", knowledge_revision_ids=[rev.id])


def _run(db, tv, verdict, statuses, created="2026-01-01", session=None):
    """A finished official run of test version `tv` with the given step statuses ({step: status})."""
    with db.connect() as conn:
        uid = conn.execute("select id from users limit 1").fetchone()["id"]
        sid = conn.execute("select id from sessions where subject_ref = %s", (session,)).fetchone()["id"] if session else None
        rid = conn.execute("""insert into runs (test_version_id, environment, method, status, verdict, author_id, created_at,
                              session_id) values (%s, 'qa', 'manual', 'finished', %s, %s, %s, %s) returning id""",
                           (tv.id, verdict, uid, created, sid)).fetchone()["id"]
        for n, st in statuses.items():
            conn.execute("insert into run_steps (run_id, step, status, action) values (%s,%s,%s,'a')", (rid, n, st))
    return rid


def _counts(db):
    with db.connect() as conn:
        return [conn.execute(f"select count(*) as n from {t}").fetchone()["n"]
                for t in ("knowledge_revisions", "refs", "questions")]


def test_duplicate_found_with_trgm(svc, project):
    with svc.db.connect() as conn:
        if not conn.execute("select 1 from pg_extension where extname = 'pg_trgm'").fetchone():
            pytest.skip("pg_trgm is not installed")
    a = _item(svc, "Notebook title length", RULE)
    b = _item(svc, "Notebook title length", RULE + " today")
    _item(svc, "Sharing", OTHER)
    _item(svc, "Notebook title length", RULE, type="check")
    out = svc.kb_check("ACME")
    assert out["method"] == "trgm"
    assert [(d["a"], d["b"]) for d in out["duplicates"]] == [tuple(sorted((str(a.item_id), str(b.item_id))))]
    d = out["duplicates"][0]
    assert d["type"] == "domain_rule" and d["already_linked"] is False and d["similarity"] >= 0.6


def test_duplicate_found_without_trgm(svc, project):
    a = _item(svc, "Notebook title length", RULE)
    b = _item(svc, "Notebook title length", RULE + " today")
    _item(svc, "Sharing", OTHER)
    _item(svc, "Notebook title length", RULE, type="check")
    out = svc.kb_check("ACME", use_trgm=False)
    assert out["method"] == "lexeme"
    assert len(out["duplicates"]) == 1
    assert {out["duplicates"][0]["a"], out["duplicates"][0]["b"]} == {str(a.item_id), str(b.item_id)}


def test_duplicate_already_linked(svc, project):
    from assay.models import RefTarget

    a = _item(svc, "Notebook title length", RULE)
    b = _item(svc, "Notebook title length", RULE)
    svc.add_ref("ACME", RefTarget("knowledge", a.item_id), "duplicates", RefTarget("knowledge", b.item_id))
    assert svc.kb_check("ACME", use_trgm=False)["duplicates"][0]["already_linked"] is True


def test_contradiction_from_failed_rule_step(svc, db, project):
    r1 = _item(svc, "Rule one", RULE)
    r2 = _item(svc, "Rule two", OTHER)
    r3 = _item(svc, "Rule three", "Deleting a notebook moves it to the trash for thirty days")
    t1 = _test(svc, r1, [{"action": "a", "expected": "e", "basis": "rule"}, {"action": "b", "expected": "e", "basis": "observed"}])
    t2 = _test(svc, r2, [{"action": "a", "expected": "e", "basis": "observed"}])
    t3 = _test(svc, r3)
    run1 = _run(db, t1, "fail", {1: "assertion_failed", 2: "passed"})
    _run(db, t2, "fail", {1: "assertion_failed"})
    _run(db, t3, "fail", {1: "assertion_failed"}, created="2026-01-01")
    _run(db, t3, "pass", {1: "passed"}, created="2026-02-01")
    out = svc.kb_check("ACME")
    assert out["contradictions"] == [{"item": str(r1.item_id), "kind": "run", "test": t1.key, "run": str(run1),
                                      "step": 1, "ref": None}]


def test_failure_on_observed_step_of_mixed_test_not_flagged(svc, db, project):
    r1 = _item(svc, "Rule one", RULE)
    t1 = _test(svc, r1, [{"action": "a", "expected": "e", "basis": "rule"}, {"action": "b", "expected": "e", "basis": "observed"}])
    _run(db, t1, "fail", {1: "passed", 2: "assertion_failed"})
    assert svc.kb_check("ACME")["contradictions"] == []


def test_contradiction_from_agent_ref(svc, project):
    from assay.models import RefTarget

    r1 = _item(svc, "Rule one", RULE)
    q = svc.open_question("ACME", "Does the rule still hold?")
    svc.add_ref("ACME", RefTarget("question", q.id), "contradicts", RefTarget("knowledge", r1.item_id))
    out = svc.kb_check("ACME")
    assert [(c["item"], c["kind"], c["ref"]) for c in out["contradictions"]] == [
        (str(r1.item_id), "ref", f"question:{q.id}")]


def test_outdated_newer_snapshot_and_retired_tests(svc, db, project):
    old = svc.add_source("ACME", "document", "Spec", "v1 text", "https://wiki/spec")
    r1 = _item(svc, "Rule one", RULE, cites=[Citation(old.id, "v1 text")])
    new = svc.add_source("ACME", "document", "Spec", "v2 text", "https://wiki/spec")
    with db.connect() as conn:
        conn.execute("update sources set created_at = now() - interval '1 day' where id = %s", (old.id,))
    r2 = _item(svc, "Rule two", OTHER)
    tv = _test(svc, r2)
    with db.connect() as conn:
        conn.execute("update test_versions set status = 'retired' where id = %s", (tv.id,))
    r3 = _item(svc, "Rule three", "Deleting moves a notebook to the trash")  # no tests, no sources: not outdated
    out = svc.kb_check("ACME")
    assert sorted((o["item"], o["reason"]) for o in out["outdated"]) == sorted([
        (str(r1.item_id), "newer_source"), (str(r2.item_id), "tests_retired")])
    ns = next(o for o in out["outdated"] if o["reason"] == "newer_source")
    assert (ns["source"], ns["newer_source"]) == (str(old.id), str(new.id))
    assert str(r3.item_id) not in [o["item"] for o in out["outdated"]]


def _plan(svc, rule, story="ACME-12"):
    v = svc.revise_knowledge(rule.item_id, rule.version, body="planned body", planned_for=story, planned_flag="new_ui")
    return svc.accept_proposal(rule.item_id, v.version, planned=True)


def test_planned_ready_and_contradiction_exception(svc, db, project):
    rule = _item(svc, "Rule one", RULE)
    _plan(svc, rule)
    svc.add_source("ACME", "issue_snapshot", "ACME-12: New titles", "# ACME-12\nStatus: Done\n", "https://t/ACME-12",
                   {"key": "ACME-12", "status": "Done"})
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    svc.open_session("ACME", "ACME-13", "A", "analysis")
    t_in = _test(svc, rule)
    t_out = _test(svc, rule)
    _run(db, t_in, "fail", {1: "assertion_failed"}, session="ACME-12")
    run_out = _run(db, t_out, "fail", {1: "assertion_failed"}, session="ACME-13")
    out = svc.kb_check("ACME")
    assert [(c["kind"], c["run"]) for c in out["contradictions"]] == [("run", str(run_out))]
    signals = sorted((p["signal"], p["planned_for"], p["flag"], p["item"]) for p in out["planned_ready"])
    assert signals == [("seen_in_run", "ACME-12", "new_ui", str(rule.item_id)),
                       ("story_done", "ACME-12", "new_ui", str(rule.item_id))]


def test_planned_not_ready_while_story_open(svc, project):
    rule = _item(svc, "Rule one", RULE)
    _plan(svc, rule)
    svc.add_source("ACME", "issue_snapshot", "ACME-12: New titles", "Status: In Progress\n", "https://t/ACME-12",
                   {"key": "ACME-12", "status": "In Progress"})
    assert svc.kb_check("ACME")["planned_ready"] == []


def test_check_changes_nothing(svc, db, project):
    from assay.models import RefTarget

    r1 = _item(svc, "Rule one", RULE)
    _item(svc, "Rule two", RULE)
    q = svc.open_question("ACME", "Does it hold?")
    svc.add_ref("ACME", RefTarget("question", q.id), "contradicts", RefTarget("knowledge", r1.item_id))
    before = _counts(db)
    out = svc.kb_check("ACME")
    assert out["duplicates"] and out["contradictions"] and out["artifact"] is None
    assert _counts(db) == before


def test_cli_check_saves_artifact(run_cli, svc, project):
    _item(svc, "Notebook title length", RULE)
    _item(svc, "Notebook title limit", RULE)
    run_cli("session", "init", "ACME-1", "--project", "ACME", "--flow", "A", "--mode", "analysis")
    plain = run_cli("kb", "check", "--project", "ACME")
    assert plain["artifact"] is None and svc.list_artifacts("ACME", kind="kb_check") == []
    out = run_cli("kb", "check", "--project", "ACME", "--session", "ACME-1")
    assert out["artifact"] == "ACME-D1"
    art, ver = svc.get_artifact("ACME-D1")
    assert art.kind == "kb_check" and ver.title.startswith("Knowledge check ")
    assert ver.data["duplicates"] and "artifact" not in ver.data
    for heading in ("## Duplicates", "## Contradictions", "## Outdated"):
        assert heading in ver.body_md


def test_blocked_or_error_rule_step_is_not_evidence(svc, db, project):
    r1 = _item(svc, "Rule one", RULE)
    t1 = _test(svc, r1)
    for st in ("blocked", "error", "missing_prerequisite"):
        _run(db, t1, "fail", {1: st}, created="2026-03-01")
        assert svc.kb_check("ACME")["contradictions"] == []
    _run(db, t1, "fail", {1: "mismatch"}, created="2026-04-01")
    assert [c["step"] for c in svc.kb_check("ACME")["contradictions"]] == [1]


def test_contradiction_uses_the_runs_own_test_version(svc, db, project):
    r1 = _item(svc, "Rule one", RULE)
    t1 = _test(svc, r1)  # only v1 cites the rule
    with db.connect() as conn:
        conn.execute("""insert into test_versions (test_id, version, title, steps, status, author_id)
                        select test_id, 3, title, steps, status, author_id from test_versions where id = %s""", (t1.id,))
    v3 = svc.get_test(t1.key, 3)
    _run(db, v3, "fail", {1: "assertion_failed"})
    assert svc.kb_check("ACME")["contradictions"] == []
    _run(db, t1, "fail", {1: "assertion_failed"}, created="2026-05-01")
    # v1's run is now the newest: flagged through v1's link
    assert len(svc.kb_check("ACME")["contradictions"]) == 1


def test_trial_and_voided_runs_are_not_contradictions(svc, db, project):
    r1 = _item(svc, "Rule one", RULE)
    t1 = _test(svc, r1)
    t2 = _test(svc, r1)
    # A trial run cannot carry verdict 'fail' (runs_verdict_check), so make it look exactly like a failing official
    # run and flip only `kind`: the kind filter alone must keep it out. The constraint is restored afterwards.
    trial = _run(db, t1, "fail", {1: "assertion_failed"})
    assert len(svc.kb_check("ACME")["contradictions"]) == 1  # as an official run it would be evidence
    with db.connect() as conn:
        conn.execute("alter table runs drop constraint runs_verdict_check")
        conn.execute("update runs set kind = 'trial' where id = %s", (trial,))
    try:
        assert svc.kb_check("ACME")["contradictions"] == []
    finally:
        with db.connect() as conn:
            conn.execute("delete from run_steps where run_id = %s", (trial,))
            conn.execute("delete from runs where id = %s", (trial,))
            conn.execute("""alter table runs add constraint runs_verdict_check check (verdict is null
              or (kind = 'official' and verdict in ('pass','fail','blocked','data_issue'))
              or (kind = 'trial' and verdict in ('runnable','mismatch','not_runnable','data_issue')))""")
    voided = _run(db, t2, "fail", {1: "assertion_failed"})
    with db.connect() as conn:
        conn.execute("update runs set voided_at = now(), void_reason = 'x' where id = %s", (voided,))
    assert svc.kb_check("ACME")["contradictions"] == []


def test_outdated_not_flagged_when_item_cites_the_newer_source(svc, db, project):
    old = svc.add_source("ACME", "document", "Spec", "v1 text", "https://wiki/spec")
    new = svc.add_source("ACME", "document", "Spec", "v2 text", "https://wiki/spec")
    with db.connect() as conn:
        conn.execute("update sources set created_at = now() - interval '1 day' where id = %s", (old.id,))
    _item(svc, "Rule one", RULE, cites=[Citation(old.id, "v1 text"), Citation(new.id, "v2 text")])
    assert svc.kb_check("ACME")["outdated"] == []


def test_outdated_ignores_empty_origin(svc, db, project):
    old = svc.add_source("ACME", "document", "Spec", "v1 text", "x")
    svc.add_source("ACME", "document", "Spec", "v2 text", "x")
    with db.connect() as conn:
        conn.execute("update sources set created_at = now() - interval '1 day' where id = %s", (old.id,))
    _item(svc, "Rule one", RULE, cites=[Citation(old.id, "v1 text")])
    with db.connect() as conn:
        conn.execute("update sources set origin = ''")
    assert svc.kb_check("ACME")["outdated"] == []


def test_forced_trgm_without_extension_falls_back_to_lexeme(svc, project):
    _item(svc, "Notebook title length", RULE)
    _item(svc, "Notebook title limit", RULE)
    with svc.db.connect() as conn:
        installed = bool(conn.execute("select 1 from pg_extension where extname = 'pg_trgm'").fetchone())
    out = svc.kb_check("ACME", use_trgm=True)
    assert len(out["duplicates"]) == 1
    assert out["method"] == ("trgm" if installed else "lexeme")


def test_duplicate_pairs_are_capped(svc, project, monkeypatch):
    from assay.service import kbcheck

    monkeypatch.setattr(kbcheck, "MAX_DUP_PAIRS", 2)
    for i in range(3):
        _item(svc, f"Notebook title {i}", RULE)
    out = svc.kb_check("ACME", use_trgm=False)
    assert len(out["duplicates"]) == 2 and out["truncated"] is True
    assert svc.kb_check("ACME", use_trgm=False)["duplicates"][0]["similarity"] >= out["duplicates"][1]["similarity"]
