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
