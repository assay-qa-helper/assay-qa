"""A question can name its session: on open (`--session`) or afterwards (`question link`)."""
import pytest

from assay.errors import Conflict, Invalid, NotFound


def _session_questions(db, session_id):
    with db.connect() as conn:
        return [r["text"] for r in conn.execute("select text from questions where session_id = %s order by created_at",
                                                (session_id,)).fetchall()]


def test_open_with_session_key_or_story(svc, project, db):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    a = svc.open_question("ACME", "By key?", session=s.key)
    b = svc.open_question("ACME", "By story?", session="ACME-12")
    assert a.session_key == s.key and b.session_key == s.key
    assert _session_questions(db, s.id) == ["By key?", "By story?"]
    assert svc.get_session(s.key).waiting["open_questions"] == 2


def test_open_without_session_has_none(svc, project):
    assert svc.open_question("ACME", "Loose?").session_key is None


def test_open_with_unknown_session_is_refused(svc, project):
    with pytest.raises(NotFound):
        svc.open_question("ACME", "Where?", session="ACME-W99")


def test_open_refuses_session_of_another_project(svc, project):
    svc.create_project("OTHER", "Other", {})
    s = svc.open_session("OTHER", "OTHER-1", "A", "analysis")
    with pytest.raises(NotFound):
        svc.open_question("ACME", "Cross?", session=s.key)


def test_agent_run_session_wins(svc, project):
    s1 = svc.open_session("ACME", "ACME-12", "A", "analysis")
    s2 = svc.open_session("ACME", "ACME-13", "A", "analysis")
    run = svc.start_agent_run("ACME", "explorer", "ACME-12", "story", s1.key, None)
    q = svc.open_question("ACME", "Run?", agent_run_id=str(run.id), session=s2.key)
    assert q.session_key == s1.key


def test_link_existing_question(svc, project, db):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    q = svc.open_question("ACME", "Later?")
    assert svc.link_question_session(str(q.id), s.key).session_key == s.key
    assert _session_questions(db, s.id) == ["Later?"]
    assert svc.link_question_session(str(q.id), "ACME-12").session_key == s.key  # same session again: no-op


def test_link_refuses_a_question_in_another_session(svc, project):
    s1 = svc.open_session("ACME", "ACME-12", "A", "analysis")
    s2 = svc.open_session("ACME", "ACME-13", "A", "analysis")
    q = svc.open_question("ACME", "Taken?", session=s1.key)
    with pytest.raises(Conflict):
        svc.link_question_session(str(q.id), s2.key)


def test_link_refuses_session_of_another_project(svc, project):
    svc.create_project("OTHER", "Other", {})
    s = svc.open_session("OTHER", "OTHER-1", "A", "analysis")
    q = svc.open_question("ACME", "Cross?")
    with pytest.raises(NotFound):
        svc.link_question_session(str(q.id), s.key)


def test_link_unknown_question(svc, project):
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    with pytest.raises(NotFound):
        svc.link_question_session("00000000-0000-0000-0000-000000000000", "ACME-12")
    with pytest.raises(Invalid):
        svc.link_question_session("not-a-uuid", "ACME-12")


def test_cli_open_and_link(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    key = run_cli("session", "init", "ACME-12", "--flow", "A", "--mode", "analysis")["session"]["key"]
    q = run_cli("question", "open", "With session?", "--session", "ACME-12")["question"]
    assert q["session_key"] == key
    loose = run_cli("question", "open", "Without?")["question"]
    assert loose["session_key"] is None
    assert run_cli("question", "link", loose["id"], "--session", key)["question"]["session_key"] == key
