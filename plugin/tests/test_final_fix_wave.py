"""Final whole-branch review fixes for Phase 3.1 (I1-I5)."""
import pytest
from conftest import pass_steps

from assay import export_md
from assay.models import Step
from assay.ui import queries


@pytest.fixture
def proj(svc):
    return svc.create_project("ACME", "Acme Notes", {
        "environments": {"staging": "https://staging.app.local"},
        "roles": {"member": {"description": "regular user"}}})


def mk(svc, title="Share", **kw):
    return svc.draft_test("ACME", title, "", [Step("Open", "Shows", "observed")], **kw)


# I1 -- a test drafted inline in a story session records the story session.
def test_inline_draft_in_story_session_records_story_provenance(svc, proj):
    story = svc.open_session("ACME", "ACME-12", flow="story", mode="analysis")
    t = mk(svc, story_ref="ACME-12")
    assert (t.version, t.provenance) == (1, "story")
    assert str(t.origin_session) == str(story.id) or t.origin_session == story.key
    page = queries.session_page(svc, story.key)
    assert [x["key"] for x in page["tests_created"]] == [t.key]
    files = export_md.render(svc, "tests", story.key)
    assert any(t.key in name for name in files)


def test_draft_without_story_session_stays_unknown(svc, proj):
    t = mk(svc, story_ref="ACME-99")
    assert (t.origin_session, t.provenance) == (None, "unknown")


# I2 / I3
def test_story_exploration_dispatch_uses_exploration_param_not_key(svc, proj, run_cli):
    story = svc.open_session("ACME", "ACME-12", flow="story", mode="analysis")
    e = svc.start_exploration("ACME", "staging", ["member"], goal="Try sharing", story="ACME-12")
    out = run_cli("dispatch", "start", "explorer", "ACME", "--project", "ACME", "--mode", "survey",
                  "--param", f"exploration_id={e.id}", "--param", "environment=staging", "--param", "goal=x")
    with svc.db.connect() as conn:
        run = conn.execute("select s.key from agent_runs a join sessions s on s.id = a.session_id where a.id = %s",
                           (out["agent_run_id"],)).fetchone()
    assert run["key"] == story.key
    assert [s.key for s in svc.list_sessions("ACME", include_merged=True)] == [story.key]


def test_dispatch_on_closed_story_session_points_at_reopening(svc, proj, run_cli):
    s = svc.open_session("ACME", "ACME-12", flow="story", mode="analysis")
    svc.close_session(s.key)
    err = run_cli("dispatch", "start", "test-reviewer", "ACME-12", "--project", "ACME", ok=False)
    msg = err["error"]["message"]
    assert "--new" not in msg and "assay session init ACME-12 --flow" in msg
    again = run_cli("session", "init", "ACME-12", "--project", "ACME", "--flow", "story", "--mode", "analysis")
    assert again["session"]["key"] == s.key and again["session"]["lifecycle"] == "open"


def test_session_init_help_says_story_session_is_reopened(run_cli):
    cmds = run_cli("--help-json")["commands"]
    assert "reopened when closed" in cmds["session init"]


# I4
def test_session_page_round_counts_match_round_pages(svc, proj):
    story = svc.open_session("ACME", "ACME-12", flow="story", mode="analysis")
    e = svc.start_exploration("ACME", "staging", ["member"], goal="Try", story="ACME-12")
    a, b = mk(svc, "A").key, mk(svc, "B").key
    svc.skip_test_reviews([a, b])
    rnd = svc.start_trial_round("ACME", "staging", [a, b], exploration_id=str(e.id))
    r1 = svc.start_run(a, 1, "staging", kind="trial", trial_round=rnd["key"])
    svc.finish_run(r1.id, "no", "mismatch")
    r2 = svc.start_run(a, 1, "staging", kind="trial", trial_round=rnd["key"])
    pass_steps(svc, r2.id)
    svc.finish_run(r2.id, "ok", "runnable")
    page = queries.session_page(svc, story.key)
    (row,) = page["trial_rounds"]
    assert sorted(row["verdicts"]) == ["not_run", "runnable"]
    round_page = queries.trial_round(svc, "ACME", rnd["key"])["round"]
    assert (round_page["verdicts"]["runnable"], round_page["verdicts"]["mismatch"],
            round_page["verdicts"]["not_run"]) == (1, 0, 1)


def test_session_runs_list_says_data_issue_in_words():
    from pathlib import Path

    src = (Path(queries.__file__).parent / "static" / "pages-sessions.mjs").read_text()
    assert '"Data issue"' in src and "words(r.verdict)" in src


# I5
def test_trial_runs_carry_a_voided_flag(svc, proj):
    t = mk(svc).key
    r = svc.start_run(t, 1, "staging", kind="trial")
    pass_steps(svc, r.id)
    svc.finish_run(r.id, "ok", "runnable")
    assert queries.trial_runs(svc, "ACME", t)["runs"][0]["voided"] is False
    svc.void_run(r.id, "wrong data")
    row = queries.trial_runs(svc, "ACME", t)["runs"][0]
    assert row["voided"] is True and row["void_reason"] == "wrong data"
