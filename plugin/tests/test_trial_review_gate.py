"""A trial round starts only for drafts that were reviewed (by a test-reviewer run that finished done) or whose
review the user skipped; the round shows each draft's state."""
import json

import pytest

from assay.errors import Invalid
from assay.models import Step


@pytest.fixture
def proj(svc):
    return svc.create_project("ACME", "Acme", {"environments": {"staging": "https://staging.app.local"}})


def _draft(svc, title):
    return svc.draft_test("ACME", title, "", [Step("Open", "Shows 1 person", "observed")]).key


def _reviewer_run(svc):
    return svc.start_agent_run("ACME", "test-reviewer", "ACME", None, None, None)


def _review_done(svc, keys):
    run = _reviewer_run(svc)
    svc.record_test_reviews(keys, str(run.id))
    svc.finish_agent_run(run.id, "done")


def _pending(svc, keys):
    with pytest.raises(Invalid) as e:
        svc.start_trial_round("ACME", "staging", keys)
    assert e.value.code == "review_pending"
    return e.value.message


def test_round_without_review_or_skip_is_refused(svc, proj):
    a = _draft(svc, "A")
    message = _pending(svc, [a])
    assert a in message and f"assay test review-skip {a}" in message
    with svc.db.connect() as conn:
        assert conn.execute("select count(*) as n from trial_rounds").fetchone()["n"] == 0


def test_review_pending_names_only_the_blocking_tests(svc, proj):
    a, b, c = _draft(svc, "A"), _draft(svc, "B"), _draft(svc, "C")
    _review_done(svc, [a])
    svc.skip_test_reviews([b])
    message = _pending(svc, [a, b, c])
    assert c in message and a not in message and b not in message


def test_mixed_round_starts_and_shows_each_state(svc, proj):
    a, b = _draft(svc, "A"), _draft(svc, "B")
    _review_done(svc, [a])
    svc.skip_test_reviews([b])
    rnd = svc.start_trial_round("ACME", "staging", [a, b])
    assert rnd["reviews"] == {a: "reviewed", b: "skipped"}
    assert svc.get_trial_round(rnd["key"])["reviews"] == {a: "reviewed", b: "skipped"}


def test_review_of_a_failed_run_does_not_count(svc, proj):
    a = _draft(svc, "A")
    for end in ("failed", "aborted"):
        run = _reviewer_run(svc)
        svc.record_test_reviews([a], str(run.id))
        svc.finish_agent_run(run.id, end)
    _pending(svc, [a])


def test_review_still_running_does_not_count(svc, proj):
    a = _draft(svc, "A")
    svc.record_test_reviews([a], str(_reviewer_run(svc).id))
    _pending(svc, [a])


def test_draft_revised_after_review_stays_reviewed(svc, proj):
    a = _draft(svc, "A")
    _review_done(svc, [a])
    svc.revise_test(a, 1, title="A, fixed")
    assert svc.start_trial_round("ACME", "staging", [a])["reviews"] == {a: "reviewed"}


def test_new_draft_of_a_reviewed_test_stays_reviewed(svc, proj):
    a = _draft(svc, "A")
    _review_done(svc, [a])
    svc.approve_test(a, 1, accept_observed=True)
    svc.revise_test(a, 1, title="A, changed")  # a new draft version of an approved test
    assert svc.start_trial_round("ACME", "staging", [a])["reviews"] == {a: "reviewed"}


def test_old_round_without_rows_shows_unknown(svc, proj, db):
    a = _draft(svc, "A")
    svc.skip_test_reviews([a])
    rnd = svc.start_trial_round("ACME", "staging", [a])
    with db.connect() as conn:  # what a round from before the review records looks like
        conn.execute("delete from test_reviews")
    assert svc.get_trial_round(rnd["key"])["reviews"] == {a: "unknown"}


def test_cli_refusal_and_show(run_cli, tmp_path):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "set", "ACME", "environments.staging", "https://staging.app.local", "--base-version", 1)
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"title": "t", "steps": [{"action": "a", "expected": "b"}]}))
    key = run_cli("test", "draft", "--file", f, "--project", "ACME")["test"]["key"]
    err = run_cli("trial", "start", "--env", "staging", "--test", key, "--project", "ACME", ok=False)["error"]
    assert err["code"] == "review_pending" and "assay test review-skip" in err["message"]
    run_cli("test", "review-skip", key)
    rnd = run_cli("trial", "start", "--env", "staging", "--test", key, "--project", "ACME")["round"]
    assert run_cli("trial", "show", rnd["key"])["round"]["reviews"] == {key: "skipped"}
