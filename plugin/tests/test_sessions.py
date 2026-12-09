import pytest

from assay.errors import Conflict, Invalid, NotFound


def test_init_is_idempotent(svc, project):
    s1 = svc.open_session("ACME", "ACME-12", "A", "analysis")
    assert s1.state == {"flow": "A", "mode": "analysis", "status": "active", "agents": {}, "artifacts": {}}
    s2 = svc.open_session("ACME", "ACME-12", "B", "grooming")
    assert (s2.id, s2.version, s2.state["flow"]) == (s1.id, 1, "A")


def test_stale_session_update_conflicts(svc, project):
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    svc.update_session("ACME-12", 1, {"agents": {"analyst": "done"}})
    with pytest.raises(Conflict) as exc:
        svc.update_session("ACME-12", 1, {"agents": {"analyst": "running"}})
    assert exc.value.current["version"] == 2
    assert exc.value.current["state"]["agents"]["analyst"] == "done"


def test_deep_merge_and_delete(svc, project):
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    s = svc.update_session("ACME-12", 1, {"agents": {"analyst": "done"}, "artifacts": {"analysis": "src-1"}})
    s = svc.update_session("ACME-12", 2, {"agents": {"designer": "running"}, "artifacts": {"analysis": None}})
    assert s.state["agents"] == {"analyst": "done", "designer": "running"}
    assert s.state["artifacts"] == {}
    assert s.updated_by == "tester"


def test_gate_approve_status_clear(svc, project):
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    g = svc.approve_gate("ACME-12", "tracker_write", note="post 3 questions")
    assert (g.gate, g.approver, g.note) == ("tracker_write", "tester", "post 3 questions")
    assert set(svc.gate_status("ACME-12")) == {"tracker_write"}
    assert svc.clear_gate("ACME-12", "tracker_write") is True
    assert svc.gate_status("ACME-12") == {}
    assert svc.clear_gate("ACME-12", "tracker_write") is False


def test_invalid_gate_name(svc, project):
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    with pytest.raises(Invalid):
        svc.approve_gate("ACME-12", "Bad Gate!")


def test_unknown_session(svc, project):
    with pytest.raises(NotFound):
        svc.get_session("ACME-99")
    with pytest.raises(NotFound):
        svc.approve_gate("ACME-99", "analysis")


def test_list_sessions(svc, project):
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    assert [s.story_key for s in svc.list_sessions("ACME")] == ["ACME-12"]


def test_cli_session_and_gate(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    run_cli("session", "init", "ACME-12", "--flow", "A", "--mode", "analysis")
    s = run_cli("session", "set", "ACME-12", "--base-version", "1", "agents.analyst=done", "question_mode=batch")["session"]
    assert s["state"]["agents"]["analyst"] == "done" and s["version"] == 2
    run_cli("gate", "approve", "ACME-12", "analysis")
    assert "analysis" in run_cli("gate", "status", "ACME-12")["gates"]
    assert run_cli("session", "show", "ACME-12")["session"]["version"] == 2


def test_concurrent_init_makes_one_session(svc, project, db):
    from concurrent.futures import ThreadPoolExecutor
    from assay.service import Service

    def init(_):
        return Service.for_local_user(db, "tester").open_session("ACME", "ACME-12", "A", "analysis")

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(init, range(8)))
    with db.connect() as conn:
        assert conn.execute("select count(*) as n from sessions where story_key = 'ACME-12'").fetchone()["n"] == 1


def test_init_reuses_newest_open(svc, project):
    s1 = svc.open_session("ACME", "ACME-12", "A", "analysis")
    assert svc.open_session("ACME", "ACME-12", "A", "analysis").id == s1.id
    s2 = svc.open_session("ACME", "ACME-12", "A", "analysis", new=True, title="second")
    assert s2.id != s1.id and (s1.key, s2.key) == ("ACME-W1", "ACME-W2")
    assert s2.title == "second" and s2.story_key == "ACME-12" == s2.subject_ref
    assert svc.open_session("ACME", "ACME-12", "A", "analysis").id == s2.id


def test_init_reopens_closed_story_session(svc, project):
    s1 = svc.open_session("ACME", "ACME-12", "A", "analysis")
    closed = svc.close_session("ACME-12")
    assert (closed.id, closed.lifecycle) == (s1.id, "closed")
    s2 = svc.open_session("ACME", "ACME-12", "A", "analysis")
    assert (s2.id, s2.key, s2.lifecycle) == (s1.id, "ACME-W1", "open")
    assert len(svc.list_sessions("ACME")) == 1


def test_init_new_flag_makes_second_session(svc, project):
    s1 = svc.open_session("ACME", "ACME-12", "A", "analysis")
    svc.close_session("ACME-12")
    s2 = svc.open_session("ACME", "ACME-12", "A", "analysis", new=True)
    assert s2.id != s1.id and s2.key == "ACME-W2"
    assert svc.get_session("ACME-W1").lifecycle == "closed"
    assert svc.open_session("ACME", "ACME-12", "A", "analysis").id == s2.id


def test_reopen_recorded_in_timeline(svc, project):
    from assay.ui import queries
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    svc.close_session("ACME-12")
    assert not [e for e in queries.session_page(svc, "ACME-W1")["timeline"] if e["kind"] == "reopened"]
    svc.open_session("ACME", "ACME-12", "A", "grooming")
    events = [e for e in queries.session_page(svc, "ACME-W1")["timeline"] if e["kind"] == "reopened"]
    assert [e["label"] for e in events] == ["reopened by tester"]
    svc.open_session("ACME", "ACME-12", "A", "grooming")  # already open: nothing more is recorded
    assert len([e for e in queries.session_page(svc, "ACME-W1")["timeline"] if e["kind"] == "reopened"]) == 1


def test_cancelled_story_session_is_not_reopened(svc, project):
    s1 = svc.open_session("ACME", "ACME-12", "A", "analysis")
    svc.close_session("ACME-12", cancel=True)
    s2 = svc.open_session("ACME", "ACME-12", "A", "analysis")
    assert s2.id != s1.id


def test_pr_check_links_story_session(svc, project):
    story = svc.open_session("ACME", "ACME-12", "A", "analysis")
    pr = svc.open_session("ACME", "acme/web#7", "pr", "pr", subject_kind="pr")
    svc.save_artifact("ACME", session=pr.key, kind="pr_check", title="PR check acme/web#7", body_md="ok",
                      data={"verdict": "Ready with concerns", "items": ["ACME-12"]})
    refs = [r for r in svc.refs_from("session", pr.id) if r["rel"] == "relates_to"]
    assert [(r["to_kind"], str(r["to_id"])) for r in refs] == [("session", str(story.id))]
    # a second check of the same PR does not add the link twice
    svc.save_artifact("ACME", session=pr.key, kind="pr_check", title="PR check again", body_md="ok2",
                      data={"verdict": "Ready", "items": ["ACME-12"]})
    assert len([r for r in svc.refs_from("session", pr.id) if r["rel"] == "relates_to"]) == 1


def test_pr_check_names_story_in_body_and_ignores_unknown(svc, project):
    story = svc.open_session("ACME", "ACME-12", "A", "analysis")
    pr = svc.open_session("ACME", "acme/web#8", "pr", "pr", subject_kind="pr")
    svc.save_artifact("ACME", session=pr.key, kind="pr_check", title="PR check",
                      body_md="## Assay PR check: Ready\n\n**Item:** ACME-12 - Share (feature)\n",
                      data={"verdict": "Ready"})
    assert [str(r["to_id"]) for r in svc.refs_from("session", pr.id) if r["rel"] == "relates_to"] == [str(story.id)]
    pr2 = svc.open_session("ACME", "acme/web#9", "pr", "pr", subject_kind="pr")
    svc.save_artifact("ACME", session=pr2.key, kind="pr_check", title="PR check", body_md="x",
                      data={"items": ["ACME-99"]})  # no story session: nothing is created
    assert not svc.refs_from("session", pr2.id)


def test_merged_session_hidden_by_default(svc, project, db):
    a = svc.open_session("ACME", "ACME-12", "A", "analysis")
    b = svc.open_session("ACME", "ACME-13", "A", "analysis")
    with db.connect() as conn:
        conn.execute("update sessions set merged_into = %s where id = %s", (a.id, b.id))
    assert [s.key for s in svc.list_sessions("ACME")] == [a.key]
    assert {s.key for s in svc.list_sessions("ACME", include_merged=True)} == {a.key, b.key}
    assert svc.get_session(b.key).key == b.key  # still reachable by key


def test_session_by_key_or_subject(svc, project):
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    assert svc.get_session("ACME-W1").id == svc.get_session("ACME-12").id


def test_ambiguous_subject_across_projects(svc, project):
    svc.create_project("BETA", "Beta", {})
    a = svc.open_session("ACME", "ACME-12", "A", "analysis")
    b = svc.open_session("BETA", "ACME-12", "A", "analysis")
    with pytest.raises(Invalid) as exc:
        svc.get_session("ACME-12")
    assert "ACME" in str(exc.value) and "BETA" in str(exc.value) and "--project" in str(exc.value)
    assert svc.get_session("ACME-12", project="BETA").id == b.id
    assert svc.get_session("ACME-12", project="ACME").id == a.id
    svc.close_session("ACME-12", project="BETA")
    assert svc.get_session("ACME-12").id == a.id  # only one project has an open session


def test_gates_are_per_session(svc, project):
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    svc.approve_gate("ACME-W1", "analysis")
    assert "analysis" in svc.gate_status("ACME-12")
    svc.open_session("ACME", "ACME-12", "A", "analysis", new=True)
    assert svc.gate_status("ACME-12") == {}
    assert "analysis" in svc.gate_status("ACME-W1")


def test_display_status(svc, project, db):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    assert svc.get_session("ACME-12").display_status == "Ongoing"
    with db.connect() as conn:
        pid = conn.execute("select id from projects where key='ACME'").fetchone()["id"]
        uid = conn.execute("select id from users limit 1").fetchone()["id"]
        conn.execute("""insert into agent_runs (project_id, session_id, agent, item, host, started_by)
                        values (%s,%s,'analyst','ACME-12','h',%s)""", (pid, s.id, uid))
    got = svc.get_session("ACME-12")
    assert got.display_status == "Running" and got.running_agents[0]["agent"] == "analyst"
    with db.connect() as conn:
        conn.execute("update agent_runs set status='done' where session_id=%s", (s.id,))
    assert svc.get_session("ACME-12").display_status == "Ongoing"
    svc.close_session("ACME-12")
    assert svc.get_session("ACME-W1").display_status == "Done"
    s2 = svc.open_session("ACME", "ACME-12", "A", "analysis", new=True)
    svc.close_session("ACME-12", cancel=True)
    assert svc.get_session(s2.key).display_status == "Cancelled"
    assert [x.key for x in svc.list_sessions("ACME", status="Cancelled")] == [s2.key]
    assert [x.key for x in svc.list_sessions("ACME", status="Done")] == [s.key]
    assert svc.list_sessions("ACME", subject_kind="pr") == []


def test_display_status_waiting(svc, project, db):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    q = svc.open_question("ACME", "Is it ok?")
    with db.connect() as conn:
        conn.execute("update questions set session_id = %s where id = %s", (s.id, q.id))
    got = svc.get_session("ACME-12")
    assert got.display_status == "Waiting" and got.waiting["open_questions"] == 1


def test_cancel_aborts_running_agents(svc, project, db):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    with db.connect() as conn:
        pid = conn.execute("select id from projects where key='ACME'").fetchone()["id"]
        uid = conn.execute("select id from users limit 1").fetchone()["id"]
        conn.execute("""insert into agent_runs (project_id, session_id, agent, item, host, started_by)
                        values (%s,%s,'analyst','ACME-12','h',%s)""", (pid, s.id, uid))
    svc.close_session("ACME-W1", cancel=True)
    with db.connect() as conn:
        r = conn.execute("select status, finished_at from agent_runs where session_id=%s", (s.id,)).fetchone()
    assert r["status"] == "aborted" and r["finished_at"] is not None


def test_cli_session_new_close_cancel(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    run_cli("session", "init", "ACME-12", "--flow", "A", "--mode", "analysis")
    w2 = run_cli("session", "init", "ACME-12", "--flow", "A", "--mode", "analysis", "--new", "--title", "again")["session"]
    assert w2["key"] == "ACME-W2" and w2["display_status"] == "Ongoing"
    assert run_cli("session", "close", "ACME-W1")["session"]["display_status"] == "Done"
    assert run_cli("session", "cancel", "ACME-12", "--project", "ACME")["session"]["display_status"] == "Cancelled"
    assert [s["key"] for s in run_cli("session", "list", "--status", "Done")["sessions"]] == ["ACME-W1"]


def test_state_artifacts_read_view_and_write_refused(svc, project, run_cli, db):
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    svc.update_session("ACME-12", 1, {"artifacts": {"analysis": "legacy-src", "design": "legacy-design"}})
    svc.save_artifact("ACME", session="ACME-12", kind="analysis", title="a", body_md="1")
    svc.save_artifact("ACME", session="ACME-12", kind="analysis", title="b", body_md="2")
    svc.save_artifact("ACME", session="ACME-12", kind="review", title="r", body_md="3")
    want = {"analysis": "ACME-D2", "design": "legacy-design", "review": "ACME-D3"}
    assert svc.get_session("ACME-12").state["artifacts"] == want
    assert svc.list_sessions("ACME")[0].state["artifacts"] == want
    with db.connect() as conn:  # the stored column holds none of the view's keys
        stored = conn.execute("select state from sessions where subject_ref = 'ACME-12'").fetchone()["state"]
    assert stored["artifacts"] == {"analysis": "legacy-src", "design": "legacy-design"}
    # the view is never stored: a later write merges into the stored value only
    s = svc.update_session("ACME-12", 2, {"agents": {"a": "done"}})
    assert s.state["artifacts"] == want
    s = svc.update_session("ACME-12", 3, {"artifacts": {"analysis": None, "design": None}})
    assert s.state["artifacts"] == {"analysis": "ACME-D2", "review": "ACME-D3"}
    err = run_cli("session", "set", "ACME-12", "--project", "ACME", "--base-version", 4,
                  "artifacts.analysis=src-9", ok=False)
    assert "assay artifact save" in err["error"]["message"]
    run_cli("session", "set", "ACME-12", "--project", "ACME", "--base-version", 4, "artifacts=null", ok=False)


def test_sessions_list_default_and_filters(svc, project, db):
    from assay.service import Service

    open_s = svc.open_session("ACME", "ACME-1", "A", "analysis")
    done = svc.open_session("ACME", "ACME-2", "A", "analysis")
    gone = svc.open_session("ACME", "ACME-3", "A", "analysis")
    pr = svc.open_session("ACME", "pr-9", "A", "analysis", subject_kind="pr")
    other = Service.for_local_user(db, "other").open_session("ACME", "ACME-4", "A", "analysis")
    svc.close_session(done.key)
    svc.close_session(gone.key, cancel=True)
    live = ["Ongoing", "Waiting", "Running"]
    assert {s.key for s in svc.list_sessions("ACME", statuses=live)} == {open_s.key, pr.key, other.key}
    assert {s.key for s in svc.list_sessions("ACME", statuses=["done", "Cancelled"])} == {done.key, gone.key}
    assert [s.key for s in svc.list_sessions("ACME", statuses=live, subject_kind="pr")] == [pr.key]
    assert [s.key for s in svc.list_sessions("ACME", statuses=live, person="other")] == [other.key]
    assert svc.list_sessions("ACME", statuses=live, person="nobody") == []
