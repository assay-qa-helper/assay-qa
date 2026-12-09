import pytest

from assay.errors import Invalid
from assay.service.sessions import PHASES


@pytest.fixture
def sess(svc, project):
    return svc.open_session("ACME", "ACME-12", "A", "analysis")


def _run(svc, sess):
    return svc.start_agent_run("ACME", "explorer", "ACME-12", "story", sess.key, None)


def test_phase_logged_on_entry(svc, db, sess):
    e = svc.log_phase("ACME-12", "grooming", project="ACME")
    assert e["phase"] == "grooming" and e["done"] is False and e["actor"] == "tester"
    with db.connect() as conn:
        rows = conn.execute("select * from session_events where kind = 'phase' and session_id = %s",
                            (sess.id,)).fetchall()
    assert len(rows) == 1 and rows[0]["phase"] == "grooming" and rows[0]["agent_run_id"] is None
    assert not rows[0]["done"]


def test_new_phase_ends_previous_for_same_person_only(svc, sess):
    run = _run(svc, sess)
    svc.log_phase("ACME-12", "grooming", project="ACME")
    svc.log_phase("ACME-12", "exploration", agent_run_id=str(run.id), project="ACME")
    svc.log_phase("ACME-12", "test_design", project="ACME")
    now = {n["agent_run_id"]: n for n in svc.session_now(sess.id)}
    assert len(now) == 2
    assert now[None]["phase"] == "test_design"
    agent = now[run.id] if run.id in now else now[str(run.id)]
    assert agent["phase"] == "exploration" and agent["agent"] == "explorer"


def test_done_flag(svc, sess):
    svc.log_phase("ACME-12", "analysis", step="reading", project="ACME")
    svc.log_phase("ACME-12", "analysis", done=True, project="ACME")
    (n,) = svc.session_now(sess.id)
    assert n["done"] is True and n["phase"] == "analysis"


def test_unknown_phase_invalid(svc, sess):
    with pytest.raises(Invalid):
        svc.log_phase("ACME-12", "napping", project="ACME")
    assert "knowledge" in PHASES and len(PHASES) == 10


def test_implicit_skips_same_phase_and_missing_session(svc, sess):
    assert svc.log_phase("ACME-12", "triage", implicit=True, project="ACME")
    assert svc.log_phase("ACME-12", "triage", implicit=True, project="ACME") is None
    assert svc.log_phase("ACME-12", "execution", implicit=True, project="ACME")
    assert svc.log_phase("ACME-99", "triage", implicit=True, project="ACME") is None
    with pytest.raises(Exception):
        svc.log_phase("ACME-99", "triage", project="ACME")


def test_cli_session_phase(svc, sess, run_cli):
    out = run_cli("session", "phase", "ACME-12", "challenge", "--step", "return paths", "--project", "ACME")
    assert out["phase"]["phase"] == "challenge" and out["phase"]["step"] == "return paths"
    out = run_cli("session", "phase", "ACME-12", "challenge", "--done", "--project", "ACME")
    assert out["phase"]["done"] is True


def test_implicit_phase_skips_closed_and_cancelled_sessions(svc, project):
    closed = svc.open_session("ACME", "ACME-20", "A", "analysis")
    cancelled = svc.open_session("ACME", "ACME-21", "B", "analysis")
    assert svc.log_phase("ACME-20", "triage", implicit=True, project="ACME")
    svc.close_session(closed.key, "ACME")
    svc.close_session(cancelled.key, "ACME", cancel=True)
    for ref in ("ACME-20", "ACME-21"):
        assert svc.log_phase(ref, "execution", implicit=True, project="ACME") is None
    assert svc.log_phase("ACME-20", "execution", project="ACME")["phase"] == "execution"  # explicit still logs
