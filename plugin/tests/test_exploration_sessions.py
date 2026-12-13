"""Explorations are sessions; test versions record where they came from (migration 0024)."""
import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from assay.errors import Invalid
from assay.models import Step
from assay.storage import migrate
from assay.storage.db import Database
from assay.ui import queries

MIGRATION = Path(migrate.__file__).parent / "migrations" / "0024_exploration_sessions.sql"


@pytest.fixture
def proj(svc):
    return svc.create_project("ACME", "Acme Notes", {
        "environments": {"staging": "https://staging.app.local"},
        "roles": {"member": {"description": "regular user"}}})


def mk(svc, title="Share a list", **kw):
    return svc.draft_test("ACME", title, "", [Step("Open", "Shows the list", "observed")], **kw)


def explore(svc, goal="Learn how sharing works"):
    return svc.start_exploration("ACME", "staging", ["member"], goal=goal)


def explorer_run(svc, e):
    return svc.start_agent_run("ACME", "explorer", str(e.id), "survey", e.session, None)


def forget(db):
    """Make the data look like it did before 0024: no exploration sessions, no provenance."""
    with db.connect() as conn:
        for table in ("questions", "knowledge_revisions", "sources", "runs", "test_versions"):
            conn.execute(f"update {table} set session_id = null")
        conn.execute("update test_versions set provenance = null")
        conn.execute("update agent_runs set session_id = null")
        conn.execute("update explorations set session_id = null")
        conn.execute("delete from sessions where subject_kind = 'exploration'")


def backfill(db):
    with db.connect() as conn:
        conn.execute(MIGRATION.read_text())


def set_times(db, exploration_id, created, finished=None):
    with db.connect() as conn:
        conn.execute("update explorations set created_at = %s, finished_at = %s where id = %s",
                     (created, finished, exploration_id))


def age_test(db, key, at):
    with db.connect() as conn:
        conn.execute("update test_versions set created_at = %s where version = 1 and test_id = "
                     "(select id from tests where key = %s)", (at, key))


def origin(svc, key):
    t = svc.get_test(key)
    return t.origin_session, t.provenance




def test_explore_start_opens_session(svc, proj):
    e = explore(svc)
    s = svc.get_session(e.session)
    assert (s.subject_kind, s.subject_ref, s.title, s.lifecycle) == ("exploration", str(e.id),
                                                                      "Learn how sharing works", "open")
    assert svc.get_exploration(e.id).session == e.session
    plain = svc.start_exploration("ACME", "staging", ["member"])
    assert svc.get_session(plain.session).title.startswith("Exploration staging ")


def test_explore_finish_closes_session(svc, proj):
    e = explore(svc)
    svc.approve_exploration(e.id)
    f = svc.finish_exploration(e.id, {"explored": 1})
    s = svc.get_session(f.session)
    assert (s.lifecycle, s.display_status) == ("closed", "Done")


def test_draft_with_agent_run_records_session(svc, proj):
    e = explore(svc)
    run = explorer_run(svc, e)
    t = mk(svc, agent_run_id=run.id)
    assert (t.provenance, t.origin_session, t.agent_run_id) == ("recorded", e.session, run.id)
    v2 = svc.revise_test(t.key, 1, agent_run_id=run.id, title="Share a list v2")
    assert (v2.agent_run_id, v2.origin_session, v2.provenance) == (run.id, e.session, "recorded")
    plain = mk(svc, "By hand")
    assert (plain.provenance, plain.origin_session, plain.agent_run_id) == ("unknown", None, None)
    with pytest.raises(Invalid, match="does not exist"):
        mk(svc, "Bad run", agent_run_id=str(uuid.uuid4()))


def test_exploration_session_page_lists_tests_knowledge_questions(svc, proj):
    e = explore(svc)
    run = explorer_run(svc, e)
    t = mk(svc, agent_run_id=run.id)
    rev = svc.propose_knowledge("ACME", "domain_rule", "Sharing", "Lists can be shared", [], agent_run_id=run.id)
    svc.open_question("ACME", "Who may share?", agent_run_id=run.id)
    svc.skip_test_reviews([t.key])
    rnd = svc.start_trial_round("ACME", "staging", [t.key], exploration_id=str(e.id))
    page = queries.session_page(svc, e.session)
    assert page["exploration"]["goal"] == "Learn how sharing works"
    assert page["exploration"]["environment"] == "staging" and page["exploration"]["roles"] == ["member"]
    assert [x["key"] for x in page["tests_created"]] == [t.key]
    assert [x["title"] for x in page["knowledge"]] == [rev.title]
    assert [q["text"] for q in page["questions"]] == ["Who may share?"]
    assert [r["key"] for r in page["trial_rounds"]] == [rnd["key"]]
    other = queries.session_page(svc, svc.open_session("ACME", "ACME-1", "A", "analysis").key)
    assert other["tests_created"] == [] and other["explorations"] == []  # nothing was made in it


def test_backfill_session_shows_earlier_output(svc, db, proj):
    e = explore(svc)
    run = explorer_run(svc, e)
    t = mk(svc, agent_run_id=run.id)
    svc.propose_knowledge("ACME", "domain_rule", "Sharing", "Lists can be shared", [], agent_run_id=run.id)
    svc.open_question("ACME", "Who may share?", agent_run_id=run.id)
    svc.skip_test_reviews([t.key])
    svc.start_trial_round("ACME", "staging", [t.key], exploration_id=str(e.id))
    forget(db)
    with db.connect() as conn:  # the earlier exploration finished before the session existed
        conn.execute("update explorations set status = 'finished', finished_at = now() where id = %s", (e.id,))
    assert svc.get_exploration(e.id).session is None
    backfill(db)
    session = svc.get_exploration(e.id).session
    assert session
    s = svc.get_session(session)
    assert (s.subject_kind, s.lifecycle, s.title) == ("exploration", "closed", "Learn how sharing works")
    page = queries.session_page(svc, session)
    assert [x["key"] for x in page["tests_created"]] == [t.key]
    assert [x["title"] for x in page["knowledge"]] == ["Sharing"]
    assert [q["text"] for q in page["questions"]] == ["Who may share?"]
    assert len(page["trial_rounds"]) == 1
    with db.connect() as conn:
        assert conn.execute("select session_id from agent_runs where id = %s", (run.id,)).fetchone()["session_id"] \
            == s.id
    backfill(db)  # running it again changes nothing
    assert svc.get_exploration(e.id).session == session
    assert len(svc.list_sessions("ACME", subject_kind="exploration")) == 1


def test_sessions_list_includes_exploration(svc, proj):
    e = explore(svc)
    keys = [s.key for s in svc.list_sessions("ACME", subject_kind="exploration")]
    assert keys == [e.session]


def test_backfill_provenance_exact_story_inferred_unknown(svc, db, proj):
    ea, eb, ec = explore(svc, "A"), explore(svc, "B"), explore(svc, "C")
    set_times(db, ea.id, "2026-03-01 09:00+00", "2026-03-01 12:00+00")
    set_times(db, eb.id, "2026-03-01 10:00+00", "2026-03-01 12:30+00")
    set_times(db, ec.id, "2026-03-05 08:00+00")
    story = svc.open_session("ACME", "ACME-12", "A", "analysis")
    t_exact, t_story = mk(svc, "Exact"), mk(svc, "Story", story_ref="ACME-12")
    t_both, t_over = mk(svc, "Overlap"), mk(svc, "Exact beats time")
    t_late, t_day, t_next, t_old = mk(svc, "Late"), mk(svc, "Same day"), mk(svc, "Next day"), mk(svc, "Old")
    svc.skip_test_reviews([t_over.key])
    svc.start_trial_round("ACME", "staging", [t_over.key], exploration_id=str(ea.id))
    svc.skip_test_reviews([t_exact.key])
    svc.start_trial_round("ACME", "staging", [t_exact.key], exploration_id=str(ea.id))
    at = [(t_exact, "2020-01-01 00:00+00"), (t_story, "2026-03-01 11:00+00"), (t_both, "2026-03-01 11:00+00"),
          (t_over, "2026-03-01 11:00+00"), (t_late, "2026-03-01 14:00+00"), (t_day, "2026-03-05 18:00+00"),
          (t_next, "2026-03-06 01:00+00"), (t_old, "2020-01-01 00:00+00")]
    for t, when in at:
        age_test(db, t.key, when)
    forget(db)
    backfill(db)
    sa, sb, sc = (svc.get_exploration(x.id).session for x in (ea, eb, ec))
    assert origin(svc, t_exact.key) == (sa, "exact")  # ran in a round of exploration A
    assert origin(svc, t_over.key) == (sa, "exact")  # exact beats the time guess
    assert origin(svc, t_story.key) == (story.key, "story")  # story beats the time guess
    assert origin(svc, t_both.key) == (sb, "inferred")  # A and B both match: the later start is B
    assert origin(svc, t_late.key) == (sb, "inferred")  # B finished 12:30, plus two hours
    assert origin(svc, t_day.key) == (sc, "inferred")  # C never finished: the same day only
    assert origin(svc, t_next.key) == (None, "unknown")
    assert origin(svc, t_old.key) == (None, "unknown")


def test_backfill_keeps_recorded_provenance(svc, db, proj):
    e1 = explore(svc, "First")
    e2 = explore(svc, "Second")
    run = explorer_run(svc, e1)
    recorded = mk(svc, "Recorded", agent_run_id=run.id)
    by_user = mk(svc, "Fixed by hand")
    svc.set_test_origin(by_user.key, e1.session)
    legacy = mk(svc, "Legacy")
    with db.connect() as conn:
        conn.execute("update test_versions set provenance = null, session_id = null where test_id = "
                     "(select id from tests where key = %s)", (legacy.key,))
    backfill(db)
    assert origin(svc, recorded.key) == (e1.session, "recorded")
    assert origin(svc, by_user.key) == (e1.session, "set_by_user")
    assert origin(svc, legacy.key) == (e2.session, "inferred")  # both started before it: the latest start


def test_show_includes_origin(svc, proj, run_cli):
    e = explore(svc)
    t = mk(svc, agent_run_id=explorer_run(svc, e).id)
    shown = run_cli("test", "show", t.key)["test"]
    assert (shown["origin_session"], shown["provenance"]) == (e.session, "recorded")
    listed = {x["key"]: x for x in run_cli("test", "list", "--project", "ACME")["tests"]}
    assert listed[t.key]["origin_session"] == e.session


def test_origin_set_by_user(svc, proj, run_cli):
    e = explore(svc)
    t = mk(svc)
    out = run_cli("test", "origin", t.key, "--session", e.session)["test"]
    assert (out["origin_session"], out["provenance"]) == (e.session, "set_by_user")
    with pytest.raises(Exception, match="no session"):
        run_cli("test", "origin", t.key, "--session", "ACME-W99")


def test_migration_adds_sessions_to_existing_explorations(pg_uri, request):
    name = f"assay_migration_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(pg_uri, autocommit=True) as admin:
        admin.execute(f"create database {name}")

    def drop():
        with psycopg.connect(pg_uri, autocommit=True) as admin:
            admin.execute(f"drop database if exists {name} with (force)")

    request.addfinalizer(drop)
    db = Database(make_conninfo(pg_uri, dbname=name))
    assert migrate.apply(db, upto=23) == 23
    with db.connect() as conn:
        uid = conn.execute("insert into users (name, is_local) values ('tester', true) returning id").fetchone()["id"]
        pid = conn.execute("insert into projects (key, name, settings) values ('ACME', 'ACME', '{}') returning id"
                           ).fetchone()["id"]
        eid = conn.execute("""insert into explorations (project_id, environment, roles, budget_minutes, budget_entries,
                                                        safety, started_by, goal, status, created_at, finished_at)
                              values (%s,'staging','[\"member\"]',20,40,'{}',%s,'Old goal','finished',
                                      '2026-03-01 09:00+00','2026-03-01 10:00+00') returning id""",
                           (pid, uid)).fetchone()["id"]
        for n, at in ((1, "2026-03-01 09:30+00"), (2, "2026-04-01 09:30+00")):
            tid = conn.execute("insert into tests (project_id, key, seq) values (%s,%s,%s) returning id",
                               (pid, f"ACME-T{n}", n)).fetchone()["id"]
            conn.execute("""insert into test_versions (test_id, version, title, steps, status, author_id, created_at)
                            values (%s,1,'t','[]','draft',%s,%s)""", (tid, uid, at))
    assert migrate.apply(db, upto=24) == 24
    with db.connect() as conn:
        s = conn.execute("""select s.* from explorations e join sessions s on s.id = e.session_id
                            where e.id = %s""", (eid,)).fetchone()
        assert (s["key"], s["subject_kind"], s["title"], s["lifecycle"]) == ("ACME-W1", "exploration", "Old goal",
                                                                              "closed")
        got = {r["key"]: (r["session_id"], r["provenance"]) for r in conn.execute(
            """select t.key, v.session_id, v.provenance from test_versions v join tests t on t.id = v.test_id""")}
        assert got == {"ACME-T1": (s["id"], "inferred"), "ACME-T2": (None, "unknown")}


def test_show_origin_in_page_payload(svc, proj):
    from assay.ui.api import _test_detail  # the test page's payload carries it too

    e = explore(svc)
    t = mk(svc, agent_run_id=explorer_run(svc, e).id)
    page = _test_detail(svc, t.key)["test"]
    assert (page["origin_session"], page["provenance"]) == (e.session, "recorded")


# ---- a story keeps one session (migration 0025) ----

MERGE = Path(migrate.__file__).parent / "migrations" / "0025_story_session_merge.sql"


def test_explore_with_story_uses_story_session(svc, proj):
    story = svc.open_session("ACME", "ACME-12", "A", "analysis")
    e = svc.start_exploration("ACME", "staging", ["member"], goal="Try sharing", story="ACME-12")
    assert e.session == story.key
    assert [s.key for s in svc.list_sessions("ACME")] == [story.key]  # no session of its own
    svc.approve_exploration(e.id)
    svc.finish_exploration(e.id, {})
    assert svc.get_session(story.key).lifecycle == "open"  # the story's session outlives the exploration


def test_explore_with_story_reopens_closed_story_session(svc, proj):
    story = svc.open_session("ACME", "ACME-12", "A", "analysis")
    svc.close_session(story.key)
    e = svc.start_exploration("ACME", "staging", ["member"], story="ACME-12")
    assert (e.session, svc.get_session(story.key).lifecycle) == (story.key, "open")


def test_survey_explore_opens_own_session(svc, proj):
    story = svc.open_session("ACME", "ACME-12", "A", "analysis")
    e = explore(svc)
    assert e.session != story.key
    s = svc.get_session(e.session)
    assert (s.subject_kind, s.subject_ref) == ("exploration", str(e.id))
    svc.approve_exploration(e.id)
    svc.finish_exploration(e.id, {})
    assert svc.get_session(e.session).lifecycle == "closed"


def test_cli_explore_start_story(run_cli, svc, proj):
    story = svc.open_session("ACME", "ACME-12", "A", "analysis")
    out = run_cli("explore", "start", "--project", "ACME", "--env", "staging", "--role", "member", "--story", "ACME-12")
    assert out["session"] == story.key


def test_backfill_moves_story_exploration(svc, db, proj):
    story = svc.open_session("ACME", "ACME-12", "A", "analysis")
    other = svc.open_session("ACME", "ACME-13", "A", "analysis")
    by_goal = explore(svc, "Explore ACME-12 sharing")
    survey = explore(svc, "Learn the app")
    two = explore(svc, "ACME-12 and ACME-13")  # names two stories: stays where it is
    by_round = explore(svc, "Round work")
    t = mk(svc, "Linked", story_ref="ACME-13")
    svc.skip_test_reviews([t.key])
    svc.start_trial_round("ACME", "staging", [t.key], exploration_id=str(by_round.id))
    run = explorer_run(svc, by_goal)
    q = svc.open_question("ACME", "Who may share?", agent_run_id=run.id)
    old = svc.get_exploration(by_goal.id).session
    backfill_story(db)
    assert svc.get_exploration(by_goal.id).session == story.key
    assert svc.get_exploration(by_round.id).session == other.key
    assert svc.get_exploration(survey.id).session != story.key
    assert svc.get_exploration(two.id).session not in (story.key, other.key)
    with db.connect() as conn:
        assert conn.execute("select merged_into from sessions where key = %s", (old,)).fetchone()["merged_into"] == story.id
        assert conn.execute("select session_id from agent_runs where id = %s", (run.id,)).fetchone()["session_id"] == story.id
        assert conn.execute("select session_id from questions where id = %s", (q.id,)).fetchone()["session_id"] == story.id
    shown = [s.key for s in svc.list_sessions("ACME")]
    assert old not in shown and story.key in shown
    backfill_story(db)  # running it again changes nothing
    assert svc.get_exploration(by_goal.id).session == story.key


def backfill_story(db):
    with db.connect() as conn:
        conn.execute(MERGE.read_text())


def test_story_session_shows_every_exploration_and_what_they_made(svc, proj):
    story = svc.open_session("ACME", "ACME-12", "A", "analysis")
    ea = svc.start_exploration("ACME", "staging", ["member"], goal="First look", story="ACME-12")
    eb = svc.start_exploration("ACME", "staging", ["member"], goal="Second look", story="ACME-12")
    ta = mk(svc, "From first", agent_run_id=explorer_run(svc, ea).id)
    tb = mk(svc, "From second", agent_run_id=explorer_run(svc, eb).id)
    svc.propose_knowledge("ACME", "domain_rule", "Sharing", "Lists can be shared", [],
                          agent_run_id=explorer_run(svc, eb).id)
    svc.skip_test_reviews([tb.key])
    rnd = svc.start_trial_round("ACME", "staging", [tb.key], exploration_id=str(eb.id))
    page = queries.session_page(svc, story.key)
    assert [x["goal"] for x in page["explorations"]] == ["First look", "Second look"]
    assert all("entries_used" in x and x["status"] for x in page["explorations"])
    assert {x["key"] for x in page["tests_created"]} == {ta.key, tb.key}
    assert [x["title"] for x in page["knowledge"]] == ["Sharing"]
    assert [r["key"] for r in page["trial_rounds"]] == [rnd["key"]]


def test_backfilled_story_exploration_tests_show_on_story_page(svc, db, proj):
    story = svc.open_session("ACME", "ACME-12", "A", "analysis")
    e = explore(svc, "Explore ACME-12 sharing")
    t = mk(svc, agent_run_id=explorer_run(svc, e).id)
    old = e.session
    backfill_story(db)
    page = queries.session_page(svc, story.key)
    assert [x["key"] for x in page["tests_created"]] == [t.key]
    assert [x["goal"] for x in page["explorations"]] == ["Explore ACME-12 sharing"]
    assert old not in [s.key for s in svc.list_sessions("ACME")]
