import pytest

from assay.errors import Invalid
from assay.models import Step


@pytest.fixture
def approved(svc, project):
    src = svc.add_source("ACME", "document", "Spec", "Owners can share a notebook.", "user")
    k = svc.propose_knowledge("ACME", "domain_rule", "Owner shares", "b", [])
    t = svc.draft_test("ACME", "Owner shares", "", [
        Step("Share", "Shared", basis="rule", citation=f"{src.id}::Owners can share"),
        Step("Unshare", "Gone", basis="observed")], knowledge_revision_ids=[k.id])
    svc._k, svc._src = k, src
    return svc.approve_test(t.key, 1, accept_observed=True)


@pytest.fixture
def run(svc, approved):
    return svc.start_run(approved.key, 1, "local")


def test_record_step_takes_action_and_expected_from_version(svc, run):
    s = svc.record_step(run.id, 1, "passed", "ok")
    assert (s.step, s.status, s.action, s.expected, s.actual) == (1, "passed", "Share", "Shared", "ok")
    assert svc.record_step(run.id, 2, "passed", expected="Other").expected == "Other"


def test_failing_status_requires_reason(svc, run):
    with pytest.raises(Invalid, match="reason"):
        svc.record_step(run.id, 1, "assertion_failed", "bad")


def test_assertion_failed_requires_actual(svc, run):
    with pytest.raises(Invalid, match="actual"):
        svc.record_step(run.id, 1, "assertion_failed", reason="why")


def test_credential_only_with_missing_prerequisite(svc, run):
    with pytest.raises(Invalid, match="credential"):
        svc.record_step(run.id, 1, "passed", credential_alias="paypal_test_account")


def test_missing_credential_default_reason(svc, run):
    s = svc.record_step(run.id, 1, "missing_prerequisite", credential_alias="paypal_test_account")
    assert s.reason == "needs credential `paypal_test_account` on this machine"


def test_step_out_of_range_invalid(svc, run):
    for n in (0, 3):
        with pytest.raises(Invalid):
            svc.record_step(run.id, n, "passed")


def test_step_rerecorded_replaces(svc, run):
    svc.record_step(run.id, 1, "error", reason="boom")
    svc.record_step(run.id, 1, "passed")
    got = svc.get_run(run.id)
    assert [(s.step, s.status) for s in got.steps] == [(1, "passed")]


def test_step_after_finish_refused(svc, run):
    svc.finish_run(run.id, "x", "fail")
    with pytest.raises(Invalid, match="finished"):
        svc.record_step(run.id, 1, "passed")


def test_pass_refused_with_failing_step(svc, run):
    svc.record_step(run.id, 1, "passed")
    svc.record_step(run.id, 2, "assertion_failed", "bad", "wrong")
    with pytest.raises(Invalid, match="step 2 is assertion_failed"):
        svc.finish_run(run.id, "x", "pass")


def test_pass_refused_with_unrecorded_step(svc, run):
    svc.record_step(run.id, 1, "passed")
    with pytest.raises(Invalid, match="step 2 has no result"):
        svc.finish_run(run.id, "x", "pass")


def test_runnable_trial_needs_all_passed(svc, project):
    svc.create_project("BETA", "Beta", {"environments": {"staging": "https://s.test"}})
    t = svc.draft_test("BETA", "Draft", "", [Step("A", "B", "observed"), Step("C", "D", "observed")])
    r = svc.start_run(t.key, 1, "staging", kind="trial")
    svc.record_step(r.id, 1, "passed")
    with pytest.raises(Invalid, match="step 2 has no result"):
        svc.finish_run(r.id, "x", "runnable")
    svc.record_step(r.id, 2, "skipped")
    with pytest.raises(Invalid, match="step 2 is skipped"):
        svc.finish_run(r.id, "x", "runnable")
    svc.record_step(r.id, 2, "passed")
    assert svc.finish_run(r.id, "x", "runnable").verdict == "runnable"


def test_fail_fills_unrecorded_as_not_run(svc, run):
    svc.record_step(run.id, 1, "passed")
    svc.finish_run(run.id, "x", "fail")
    got = svc.get_run(run.id)
    assert [(s.step, s.status) for s in got.steps] == [(1, "passed"), (2, "not_run")]


def test_run_show_has_rule_and_summary(svc, approved, run):
    svc.record_step(run.id, 1, "passed")
    svc.record_step(run.id, 2, "assertion_failed", "bad", "wrong")
    got = svc.get_run(run.id)
    assert got.steps[0].rule == {"basis": "rule", "citation": f"{svc._src.id}::Owners can share",
                                 "knowledge_revision_ids": [str(svc._k.id)]}
    assert got.steps[1].rule == {"basis": "observed"}
    assert got.failure_summary == "1 of 2 steps failed: step 2 assertion failed"


def test_old_run_without_steps_shows_empty(svc, run, db):
    with db.connect() as conn:
        conn.execute("update runs set status='finished', verdict='pass', finished_at=now() where id=%s", (run.id,))
    got = svc.get_run(run.id)
    assert got.steps == [] and got.failure_summary is None


def test_cli_run_step(run_cli, svc, run, tmp_path):
    out = run_cli("run", "step", run.id, 1, "--status", "passed", "--actual", "ok")
    assert out["step"]["status"] == "passed"
    f = tmp_path / "a.txt"
    f.write_text("nope")
    out = run_cli("run", "step", run.id, 2, "--status", "mismatch", "--actual-file", f, "--reason", "differs")
    assert out["step"]["actual"] == "nope"
    shown = run_cli("run", "show", run.id)
    assert shown["run"]["failure_summary"] == "1 of 2 steps failed: step 2 mismatch"
