"""Test reviews: a draft is `reviewed` when a test-reviewer run recorded it and finished done, or `skipped` when the
user said to skip the review (main session). A trial round needs one of the two for each draft."""
import json

import pytest

from assay.errors import Invalid, NotFound
from assay.models import Step


@pytest.fixture
def proj(svc):
    return svc.create_project("ACME", "Acme", {"environments": {"staging": "https://staging.app.local"}})


def _draft(svc, title, project="ACME"):
    return svc.draft_test(project, title, "", [Step("Open", "Shows 1 person", "observed")]).key


def _run(svc, agent, mode=None, project="ACME"):
    return svc.start_agent_run(project, agent, project, mode, None, None)


def _reviewer_run(svc, mode=None, project="ACME"):
    return _run(svc, "test-reviewer", mode, project)


def _count(svc, key):
    with svc.db.connect() as conn:
        return conn.execute("""select count(*) as n from test_reviews r join tests t on t.id = r.test_id
                               where t.key = %s""", (key,)).fetchone()["n"]


def _state(svc, key):
    with svc.db.connect() as conn:
        tid = conn.execute("select id from tests where key = %s", (key,)).fetchone()["id"]
        return svc._test_review_states(conn, [tid])[tid]


def test_reviewer_records_the_tests_it_covered(svc, proj):
    a, b = _draft(svc, "A"), _draft(svc, "B")
    run = _reviewer_run(svc)
    out = svc.record_test_reviews([a, b, a], str(run.id))
    assert [(r["test_key"], r["state"]) for r in out] == [(a, "reviewed"), (b, "reviewed")]
    assert out[0]["agent_run_id"] == str(run.id) and out[0]["by"] == "tester" and out[0]["at"]
    again = svc.record_test_reviews([a], str(run.id))  # again by the same run: no error, no second row
    assert [(r["test_key"], r["state"]) for r in again] == [(a, "reviewed")]
    assert _count(svc, a) == 1


def test_reviewed_needs_a_running_reviewer_run_of_the_same_project(svc, proj):
    svc.create_project("BETA", "Beta", {})
    a = _draft(svc, "A")
    done = _reviewer_run(svc)
    svc.finish_agent_run(done.id, "done")
    for run, error in ((_run(svc, "explorer"), Invalid), (_reviewer_run(svc, mode="pairs"), Invalid),
                       (_reviewer_run(svc, project="BETA"), NotFound), (done, Invalid)):
        with pytest.raises(error):
            svc.record_test_reviews([a], str(run.id))
    with pytest.raises(NotFound):
        svc.record_test_reviews([a], "00000000-0000-0000-0000-000000000000")
    assert _count(svc, a) == 0


def test_a_review_counts_only_once_its_run_is_done(svc, proj):
    a = _draft(svc, "A")
    assert _state(svc, a) == "unknown"
    run = _reviewer_run(svc)
    svc.record_test_reviews([a], str(run.id))
    assert _state(svc, a) == "unknown"  # still running
    svc.finish_agent_run(run.id, "done")
    assert _state(svc, a) == "reviewed"


def test_skip_records_who_when_and_note(svc, proj):
    a = _draft(svc, "A")
    (row,) = svc.skip_test_reviews([a], note="user: skip the review")
    assert (row["test_key"], row["state"], row["note"], row["agent_run_id"]) == (
        a, "skipped", "user: skip the review", None)
    assert row["by"] == "tester" and row["at"]
    assert _state(svc, a) == "skipped"


def test_skip_and_review_of_one_test_coexist(svc, proj):
    a = _draft(svc, "A")
    run = _reviewer_run(svc)
    svc.skip_test_reviews([a])
    svc.record_test_reviews([a], str(run.id))
    assert _state(svc, a) == "skipped"
    svc.finish_agent_run(run.id, "done")
    assert _state(svc, a) == "reviewed"


def test_unknown_test_key_is_refused_and_nothing_is_written(svc, proj):
    a = _draft(svc, "A")
    with pytest.raises(NotFound):
        svc.skip_test_reviews([a, "ACME-T999"])
    with pytest.raises(Invalid):
        svc.skip_test_reviews([])
    assert _count(svc, a) == 0


def test_cli(run_cli, db, tmp_path):
    run_cli("project", "create", "ACME", "--name", "Acme")
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"title": "t", "steps": [{"action": "a", "expected": "b"}]}))
    key = run_cli("test", "draft", "--file", f, "--project", "ACME")["test"]["key"]
    (row,) = run_cli("test", "review-skip", key, "--note", "said so")["reviews"]
    assert (row["test_key"], row["state"], row["note"]) == (key, "skipped", "said so")
    err = run_cli("test", "reviewed", key, "--agent-run", "not-a-run", ok=False)["error"]
    assert err["code"] in ("invalid", "not_found")
    from assay.service import Service

    run_id = str(_reviewer_run(Service.for_local_user(db, "tester")).id)
    (row,) = run_cli("test", "reviewed", key, "--agent-run", run_id)["reviews"]
    assert (row["test_key"], row["state"], row["agent_run_id"]) == (key, "reviewed", run_id)


def test_refusal_names_the_agent_and_pairs_mode_only_when_it_is_pairs(svc, proj):
    a = _draft(svc, "A")
    with pytest.raises(Invalid) as e:
        svc.record_test_reviews([a], str(_run(svc, "explorer", mode="survey").id))
    assert "is explorer" in e.value.message and "pairs" not in e.value.message
    with pytest.raises(Invalid) as e:
        svc.record_test_reviews([a], str(_reviewer_run(svc, mode="pairs").id))
    assert "in pairs mode" in e.value.message
