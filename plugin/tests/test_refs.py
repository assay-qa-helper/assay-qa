"""Refs link any two records; refs_all also reads the older link tables; agent runs give records their session."""
import pytest

from assay.errors import Invalid, NotFound
from assay.models import RefTarget, Step, parse_ref


@pytest.fixture
def world(svc, project):
    t = svc.draft_test("ACME", "Login", "", [Step("Log in", "Home")])
    src = svc.add_source("ACME", "document", "Spec", "Login needs a password", "doc:1")
    q = svc.open_question("ACME", "Is SSO in scope?")
    return {"test": t, "source": src, "question": q}


def test_add_and_list_ref_both_directions(svc, world):
    t, q = world["test"], world["question"]
    test_id = svc.parse_ref("ACME", f"test:{t.key}")[0].id
    r = svc.add_ref("ACME", RefTarget("question", q.id), "about", RefTarget("test", test_id, 1, 2), note="n")
    assert (r["rel"], r["to_version"], r["to_step"], r["note"]) == ("about", 1, 2, "n")
    out = svc.refs_from("question", q.id)
    assert [(x["to_kind"], x["to_id"], x["origin"]) for x in out] == [("test", test_id, "refs")]
    back = svc.refs_to("test", test_id)
    assert [(x["from_kind"], x["from_id"]) for x in back] == [("question", q.id)]


def test_ref_target_must_exist_in_project(svc, world):
    svc.create_project("OTHER", "Other", {})
    other = svc.add_source("OTHER", "document", "X", "x", "doc:2")
    q = world["question"]
    with pytest.raises(NotFound):
        svc.add_ref("ACME", RefTarget("question", q.id), "about", RefTarget("source", other.id))
    with pytest.raises(NotFound):
        svc.add_ref("ACME", RefTarget("question", q.id), "about", RefTarget("source", q.id))


def test_artifact_ref_with_missing_version_refused(svc, world, project):
    svc.open_session("ACME", "ACME-1", "A", "analysis")
    a, _ = svc.save_artifact("ACME", session="ACME-1", kind="note", title="T", body_md="x")
    q = RefTarget("question", world["question"].id)
    svc.add_ref("ACME", q, "about", RefTarget("artifact", a.id))
    svc.add_ref("ACME", q, "about", RefTarget("artifact", a.id, 1))
    with pytest.raises(NotFound, match="version 2"):
        svc.add_ref("ACME", q, "about", RefTarget("artifact", a.id, 2))
    target, rel = svc.parse_ref("ACME", "artifact:ACME-D1@1:evidence")
    assert (target.id, target.version, rel) == (a.id, 1, "evidence")
    with pytest.raises(NotFound):
        svc.add_ref("ACME", q, "about", RefTarget("artifact", world["question"].id))


def test_bad_rel_invalid(svc, world):
    with pytest.raises(Invalid):
        svc.add_ref("ACME", RefTarget("question", world["question"].id), "likes", RefTarget("source", world["source"].id))


def test_parse_ref_forms(svc, world):
    t = world["test"]
    target, rel = svc.parse_ref("ACME", f"test:{t.key}@2#4:verifies")
    assert (target.kind, target.version, target.step, rel) == ("test", 2, 4, "verifies")
    assert target.id == svc.parse_ref("ACME", f"test:{t.key}")[0].id
    src = world["source"]
    target, rel = parse_ref(f"source:{src.id}")
    assert (target, rel) == (RefTarget("source", src.id), "about")
    with pytest.raises(Invalid):
        parse_ref("source:ACME-S1")  # only keyed kinds resolve
    with pytest.raises(Invalid):
        parse_ref("nonsense:1")
    with pytest.raises(NotFound):
        svc.parse_ref("ACME", "test:ACME-T99")


def test_refs_all_includes_legacy_links(svc, project, world):
    q = svc.open_question("ACME", "About the spec", source_ids=[world["source"].id])
    out = svc.refs_from("question", q.id)
    assert [(x["to_kind"], x["to_id"], x["rel"], x["origin"]) for x in out] == [
        ("source", world["source"].id, "about", "question_links")]
    from assay.models import Citation
    rev = svc.propose_knowledge("ACME", "domain_rule", "Pw2", "Needs password",
                                [Citation(world["source"].id, "Login needs a password")])
    item = rev.item_id
    cites = svc.refs_from("knowledge", item)
    assert [(x["to_kind"], x["rel"], x["origin"], x["from_version"]) for x in cites] == [
        ("source", "evidence", "citations", 1)]
    assert {x["from_kind"] for x in svc.refs_to("source", world["source"].id)} == {"question", "knowledge"}


def test_legacy_bug_and_test_links(svc, project):
    t = svc.draft_test("ACME", "Login", "", [Step("Log in", "Home")])
    bug = svc.draft_bug("ACME", "Broken", test_keys=[t.key])
    out = svc.refs_from("bug", svc.parse_ref("ACME", f"bug:{bug.key}")[0].id)
    assert [(x["to_kind"], x["rel"], x["origin"]) for x in out] == [("test", "about", "bug_tests")]


def _agent_run(svc, session_ref):
    return svc.start_agent_run("ACME", "assay:analyst", "ACME-12", None, session_ref, None)


def test_provenance_from_agent_run(svc, project):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    run = _agent_run(svc, s.key)
    q = svc.open_question("ACME", "Which plan?", agent_run_id=run.id)
    with svc.db.connect() as conn:
        row = conn.execute("select session_id, agent_run_id from questions where id = %s", (q.id,)).fetchone()
    assert (row["session_id"], row["agent_run_id"]) == (s.id, run.id)
    assert svc.get_session(s.key).display_status == "Running"  # the agent is still working


def test_waiting_once_the_agent_has_finished(svc, project):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    run = _agent_run(svc, s.key)
    svc.open_question("ACME", "Which plan?", agent_run_id=run.id)
    with svc.db.connect() as conn:
        conn.execute("update agent_runs set status = 'done', finished_at = now() where id = %s", (run.id,))
    assert svc.get_session(s.key).display_status == "Waiting"


def test_agent_run_must_exist_and_match_project(svc, project):
    from uuid import uuid4
    with pytest.raises(Invalid):
        svc.open_question("ACME", "q", agent_run_id=uuid4())
    svc.create_project("OTHER", "Other", {})
    svc.open_session("OTHER", "OTHER-1", "A", "analysis")
    foreign = svc.start_agent_run("OTHER", "assay:analyst", "OTHER-1", None, "OTHER-1", None)
    with pytest.raises(Invalid):
        svc.open_question("ACME", "q", agent_run_id=foreign.id)
    with pytest.raises(Invalid):
        svc.add_source("ACME", "document", "T", "c", "o", agent_run_id=foreign.id)


def test_other_writers_record_provenance(svc, project):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    run = _agent_run(svc, s.key)
    t = svc.draft_test("ACME", "Login", "", [Step("Log in", "Home")])
    src = svc.add_source("ACME", "document", "T", "c", "o", agent_run_id=run.id)
    rev = svc.propose_knowledge("ACME", "domain_rule", "R", "b", [], agent_run_id=run.id)
    bug = svc.draft_bug("ACME", "B", agent_run_id=run.id)
    with svc.db.connect() as conn:
        got = [conn.execute(f"select session_id from {tbl} where id = %s", (i,)).fetchone()["session_id"]
               for tbl, i in (("sources", src.id), ("knowledge_revisions", rev.id),
                              ("bugs", svc.parse_ref("ACME", f"bug:{bug.key}")[0].id))]
    assert got == [s.id] * 3


def test_question_open_cli_with_refs(run_cli, svc, project, world):
    t = world["test"]
    out = run_cli("question", "open", "Does login verify?", "--project", "ACME",
                  "--ref", f"test:{t.key}@1#1:verifies", "--ref", f"source:{world['source'].id}")
    qid = out["question"]["id"]
    listed = run_cli("ref", "list", "question", qid, "--project", "ACME", "--direction", "from")
    assert sorted((r["to_kind"], r["rel"]) for r in listed["from"]) == [("source", "about"), ("test", "verifies")]
    assert listed["from"][0]["origin"] == "refs"


def test_ref_add_cli(run_cli, svc, project, world):
    out = run_cli("ref", "add", f"question:{world['question'].id}", "contradicts", f"test:{world['test'].key}",
                  "--project", "ACME", "--note", "why")
    assert out["ref"]["rel"] == "contradicts"
    run_cli("ref", "add", f"question:{world['question'].id}", "bogus", f"test:{world['test'].key}",
            "--project", "ACME", ok=False)


def test_ref_check_lists_dangling(run_cli, svc, project, world):
    q = svc.open_question("ACME", "gone soon")
    svc.add_ref("ACME", RefTarget("question", q.id), "about", RefTarget("source", world["source"].id))
    assert run_cli("ref", "check", "--project", "ACME")["count"] == 0
    with svc.db.connect() as conn:
        conn.execute("delete from question_links where question_id = %s", (q.id,))
        conn.execute("update refs set to_id = gen_random_uuid() where from_id = %s", (q.id,))
    out = run_cli("ref", "check", "--project", "ACME")
    assert out["count"] == 1 and out["dangling"][0]["missing"] == ["to"]


def test_kb_revise_cli_with_agent_run(run_cli, svc, project, tmp_path):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    run = _agent_run(svc, s.key)
    rev = svc.propose_knowledge("ACME", "domain_rule", "R", "b", [])
    body = tmp_path / "b.md"
    body.write_text("new body")
    out = run_cli("kb", "revise", str(rev.item_id), "--base-version", 1, "--body-file", body, "--agent-run", run.id)
    with svc.db.connect() as conn:
        row = conn.execute("select session_id, agent_run_id from knowledge_revisions where id = %s",
                           (out["revision"]["id"],)).fetchone()
    assert (row["session_id"], row["agent_run_id"]) == (s.id, run.id)


def test_bug_create_cli_with_agent_run(run_cli, svc, project, tmp_path, monkeypatch):
    import json
    from assay import connectors

    class FakeTracker:
        def create_issue(self, project, summary, description, fields=None, links=(), attachments=()):
            return "SHOP-1"

    monkeypatch.setattr(connectors, "for_project", lambda project: FakeTracker())
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    run = _agent_run(svc, s.key)
    f = tmp_path / "bug.json"
    f.write_text(json.dumps({"summary": "Broken", "description": "Steps"}))
    out = run_cli("bug", "create", "--file", f, "--project", "ACME", "--agent-run", run.id)
    with svc.db.connect() as conn:
        row = conn.execute("select session_id, agent_run_id from bugs where key = %s", (out["bug"]["key"],)).fetchone()
    assert (row["session_id"], row["agent_run_id"]) == (s.id, run.id)


def test_ref_add_rejects_rel_on_from(run_cli, svc, project, world):
    out = run_cli("ref", "add", f"question:{world['question'].id}:contradicts", "about",
                  f"test:{world['test'].key}", "--project", "ACME", ok=False)
    assert out["error"]["code"] == "invalid" and "REL, not on FROM" in out["error"]["message"]


def test_bug_create_key_rejects_agent_run(run_cli, svc, project):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    run = _agent_run(svc, s.key)
    bug = svc.draft_bug("ACME", "Broken", "Steps")
    out = run_cli("bug", "create", bug.key, "--agent-run", run.id, ok=False)
    assert out["error"]["code"] == "invalid" and "already records its agent run" in out["error"]["message"]
    out = run_cli("bug", "link", bug.key, "--tracker-key", "X-1", "--agent-run", run.id, ok=False)
    assert out["error"]["code"] == "invalid"
