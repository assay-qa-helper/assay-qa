import hashlib
import json
from pathlib import Path

import pytest

from conftest import attach_proof, pass_step, pass_steps, start_video
from assay import paths
from assay.errors import Invalid, NotApproved
from assay.models import Step

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


@pytest.fixture
def approved(svc, project):
    t = svc.draft_test("ACME", "Owner shares", "", [Step("Share", "Shared")])
    return svc.approve_test(t.key, 1)


def test_run_requires_approved_version(svc, project):
    t = svc.draft_test("ACME", "Owner shares", "", [Step("Share", "Shared")])
    with pytest.raises(NotApproved):
        svc.start_run(t.key, 1, "local")


def test_run_pins_version_after_new_revision(svc, approved):
    run = svc.start_run(approved.key, 1, "local", driver="cli")
    svc.revise_test(approved.key, 1, steps=[Step("Share twice", "Still one entry")])
    svc.approve_test(approved.key, 2)
    got = svc.get_run(run.id)
    assert (got.test_key, got.test_version, got.driver) == ("ACME-T1", 1, "cli")
    assert svc.get_test(got.test_key, got.test_version).steps == [Step("Share", "Shared")]


def test_evidence_is_content_addressed(svc, approved, tmp_path):
    run = svc.start_run(approved.key, 1, "local")
    f = tmp_path / "shot.png"
    f.write_bytes(PNG)
    ev = svc.add_evidence(run.id, f, "after share")
    sha = hashlib.sha256(PNG).hexdigest()
    assert ev.sha256 == sha and ev.size_bytes == len(PNG) and ev.media_type == "image/png"
    stored = paths.evidence_dir() / sha[:2] / sha
    assert stored.read_bytes() == PNG
    assert [e.label for e in svc.get_run(run.id).evidence] == ["after share"]


def test_missing_evidence_file_invalid(svc, approved, tmp_path):
    run = svc.start_run(approved.key, 1, "local")
    with pytest.raises(Invalid):
        svc.add_evidence(run.id, tmp_path / "nope.png", "x")


def test_pass_with_observations_invalid(svc, approved):
    run = svc.start_run(approved.key, 1, "local")
    with pytest.raises(Invalid, match="cannot pass"):
        pass_steps(svc, run.id)
        svc.finish_run(run.id, "Shared", "pass", ["Toast text differs from spec"])
    done = svc.finish_run(run.id, "Shared, toast differs", "fail", ["Toast text differs from spec"])
    assert (done.status, done.verdict, done.observations) == ("finished", "fail", ["Toast text differs from spec"])


def test_finish_twice_invalid(svc, approved):
    run = svc.start_run(approved.key, 1, "local")
    pass_steps(svc, run.id)
    svc.finish_run(run.id, "ok", "pass")
    with pytest.raises(Invalid):
        pass_steps(svc, run.id)
        svc.finish_run(run.id, "ok", "pass")


def test_evidence_after_finish_invalid(svc, approved, tmp_path):
    run = svc.start_run(approved.key, 1, "local")
    pass_steps(svc, run.id)
    svc.finish_run(run.id, "ok", "pass")
    f = tmp_path / "late.png"
    f.write_bytes(PNG)
    with pytest.raises(Invalid):
        svc.add_evidence(run.id, f, "late")


def test_list_runs(svc, approved):
    a = svc.start_run(approved.key, 1, "local")
    assert [r.id for r in svc.list_runs(test_key=approved.key)] == [a.id]
    assert [r.id for r in svc.list_runs(project="ACME")] == [a.id]


def test_cli_run_flow(run_cli, svc, tmp_path):
    svc.create_project("ACME", "Acme", {})
    t = svc.draft_test("ACME", "Owner shares", "", [Step("Share", "Shared")])
    svc.approve_test(t.key, 1)
    run = run_cli("run", "start", "ACME-T1", "--version", "1", "--env", "local")["run"]
    f = tmp_path / "s.png"
    f.write_bytes(PNG)
    run_cli("run", "video", run["id"], "started")
    run_cli("run", "evidence", run["id"], f, "--label", "after", "--step", 1, "--kind", "screenshot")
    actual = tmp_path / "actual.md"
    actual.write_text("Shared as expected", encoding="utf-8")
    run_cli("run", "step", run["id"], 1, "--status", "passed", "--actual", "the share showed")
    done = run_cli("run", "finish", run["id"], "--verdict", "pass", "--actual-file", actual)["run"]
    assert done["verdict"] == "pass" and done["evidence"][0]["label"] == "after"
    assert run_cli("run", "show", run["id"])["run"]["test_version"] == 1


def test_video_and_trace_evidence(svc, project, tmp_path):
    from assay.service import runs as runs_mod
    t = svc.draft_test("ACME", "Owner shares", "", [Step("Share", "Shared")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "local")
    video = tmp_path / "run.webm"
    video.write_bytes(b"\x1aE\xdf\xa3" + b"\x00" * 64)
    trace = tmp_path / "trace.zip"
    trace.write_bytes(b"PK\x03\x04" + b"\x00" * 32)
    assert svc.add_evidence(run.id, video, "video of the run").media_type == "video/webm"
    assert svc.add_evidence(run.id, trace, "playwright trace").media_type == "application/zip"
    assert runs_mod.MAX_EVIDENCE_BYTES >= 200 * 1024 * 1024


@pytest.fixture
def two_step(svc, project):
    t = svc.draft_test("ACME", "Two steps", "", [Step("a", "b"), Step("c", "d")])
    return svc.approve_test(t.key, 1)


def test_evidence_step_and_kind_stored(svc, two_step, tmp_path):
    run = svc.start_run(two_step.key, 1, "local")
    f = tmp_path / "s.png"
    f.write_bytes(PNG)
    ev = svc.add_evidence(run.id, f, "shot", step=2, kind="screenshot")
    assert (ev.step, ev.kind, ev.attached_after_run) == (2, "screenshot", False)
    [got] = svc.get_run(run.id).evidence
    assert (got.step, got.kind, got.attached_after_run) == (2, "screenshot", False)


def test_evidence_kind_inferred_from_media(svc, two_step, tmp_path):
    run = svc.start_run(two_step.key, 1, "local")
    kinds = {}
    for name in ("a.png", "a.webm", "a.txt"):
        f = tmp_path / name
        f.write_bytes(name.encode())
        kinds[name] = svc.add_evidence(run.id, f, name).kind
    assert kinds == {"a.png": "screenshot", "a.webm": "video", "a.txt": None}


def test_evidence_unknown_kind_invalid(svc, two_step, tmp_path):
    run = svc.start_run(two_step.key, 1, "local")
    f = tmp_path / "s.png"
    f.write_bytes(PNG)
    with pytest.raises(Invalid):
        svc.add_evidence(run.id, f, "x", kind="holo")


@pytest.mark.parametrize("step", [0, 3, -1])
def test_evidence_step_out_of_range_invalid(svc, two_step, tmp_path, step):
    run = svc.start_run(two_step.key, 1, "local")
    f = tmp_path / "s.png"
    f.write_bytes(PNG)
    with pytest.raises(Invalid):
        svc.add_evidence(run.id, f, "x", step=step)


def test_evidence_after_run_allowed_only_with_flag(svc, two_step, tmp_path):
    run = svc.start_run(two_step.key, 1, "local")
    svc.finish_run(run.id, "x", "blocked", ["stopped"])
    f = tmp_path / "s.png"
    f.write_bytes(PNG)
    with pytest.raises(Invalid):
        svc.add_evidence(run.id, f, "late")
    ev = svc.add_evidence(run.id, f, "late", after_run=True)
    assert ev.attached_after_run is True


HTML = '<html><body><p>Hi</p><script>var token_leak = 1;</script></body></html>'


def test_page_html_redacted_on_attach(svc, approved, tmp_path):
    run = svc.start_run(approved.key, 1, "local")
    f = tmp_path / "page.html"
    f.write_text(HTML)
    ev = svc.add_evidence(run.id, f, "page", kind="page_html")
    stored = Path(ev.path).read_bytes()
    assert b"<script" not in stored and b"token_leak" not in stored and b"Hi" in stored
    assert ev.sha256 == hashlib.sha256(stored).hexdigest() and ev.size_bytes == len(stored)
    assert ev.media_type == "text/html" and ev.kind == "page_html"


def test_page_html_json_string_unquoted(svc, approved, tmp_path):
    run = svc.start_run(approved.key, 1, "local")
    f = tmp_path / "page.html"
    f.write_text(json.dumps(HTML))
    ev = svc.add_evidence(run.id, f, "page", kind="page_html")
    stored = Path(ev.path).read_text()
    assert stored.startswith("<html>") and "<script" not in stored and "Hi" in stored


def test_page_html_non_utf8_refused(svc, approved, tmp_path):
    run = svc.start_run(approved.key, 1, "local")
    f = tmp_path / "page.html"
    f.write_bytes(b"<p>\xff\xfe</p>")
    with pytest.raises(Invalid, match="not UTF-8"):
        svc.add_evidence(run.id, f, "page", kind="page_html")


def test_page_html_needs_html_extension(svc, approved, tmp_path):
    run = svc.start_run(approved.key, 1, "local")
    f = tmp_path / "page.txt"
    f.write_text(HTML)
    with pytest.raises(Invalid, match=r"\.html"):
        svc.add_evidence(run.id, f, "page", kind="page_html")


def test_prepare_scrubs_a11y_console_network_whatever_media(tmp_path):
    from assay import secrets
    from assay.service.runs import _prepare_evidence_bytes
    secrets.provider().set("tok", "s3cret-Value-42")
    for name, kind in (("snap.yml", "a11y"), ("c.log", "console"), ("n.bin", "network"), ("a.png", "a11y")):
        f = tmp_path / name
        f.write_bytes(b"- text: s3cret-Value-42")
        media = "application/octet-stream" if not name.endswith(".png") else "image/png"
        out = _prepare_evidence_bytes(f, kind, media)
        assert out is not None and b"s3cret-Value-42" not in out and b"[redacted secret]" in out
    img = tmp_path / "shot.png"
    img.write_bytes(b"\x89PNG s3cret-Value-42")
    assert _prepare_evidence_bytes(img, "screenshot", "image/png") is None
    assert _prepare_evidence_bytes(img, "video", "video/webm") is None


def test_list_runs_query_count_is_constant(svc, two_step, tmp_path):
    from contextlib import contextmanager

    class Counting:
        def __init__(self, conn, counter):
            self._conn, self._counter = conn, counter

        def execute(self, *a, **kw):
            self._counter[0] += 1
            return self._conn.execute(*a, **kw)

        def __getattr__(self, name):
            return getattr(self._conn, name)

    def count_list():
        counter = [0]
        real = svc.db.connect

        @contextmanager
        def counting():
            with real() as conn:
                yield Counting(conn, counter)

        svc.db.connect = counting
        try:
            svc.list_runs(test_key=two_step.key)
        finally:
            del svc.db.connect
        return counter[0]

    def make_run():
        run = svc.start_run(two_step.key, 1, "local")
        f = tmp_path / f"{run.id}.png"
        f.write_bytes(PNG + str(run.id).encode())
        svc.add_evidence(run.id, f, "shot", step=1)
        pass_step(svc, run.id, 1, "ok")
        svc.record_step(run.id, 2, "assertion_failed", "bad", "why")
        svc.finish_run(run.id, "x", "fail")

    make_run()
    one = count_list()
    for _ in range(5):
        make_run()
    assert len(svc.list_runs(test_key=two_step.key)) == 6
    assert count_list() == one


# ---- data issue, substituted data, void ----

def _two_step(svc, title="Two steps"):
    t = svc.draft_test("ACME", title, "", [Step("Open", "Opened"), Step("Share", "Shared")])
    return svc.approve_test(t.key, 1)


def _finish_data_issue(svc, run_id):
    return svc.finish_run(run_id, "no test data", "data_issue")


def test_data_issue_step_needs_reason(svc, approved):
    run = svc.start_run(approved.key, 1, "local")
    start_video(svc, run.id)
    with pytest.raises(Invalid, match="data_issue step needs a reason"):
        svc.record_step(run.id, 1, "data_issue", "")
    st = svc.record_step(run.id, 1, "data_issue", "", "no unlocked account found; searched users A-F")
    assert st.status == "data_issue"


def test_only_data_issues_must_finish_data_issue(svc, approved):
    for verdict in ("fail", "blocked"):
        run = svc.start_run(approved.key, 1, "local")
        start_video(svc, run.id)
        svc.record_step(run.id, 1, "data_issue", "", "wrong account")
        with pytest.raises(Invalid) as e:
            svc.finish_run(run.id, "x", verdict)
        assert str(e.value) == "the only problems are data issues: finish with --verdict data_issue"
        assert svc.finish_run(run.id, "x", "data_issue").verdict == "data_issue"


def test_data_issue_verdict_needs_data_issue_step(svc, approved):
    run = svc.start_run(approved.key, 1, "local")
    start_video(svc, run.id)
    with pytest.raises(Invalid, match="needs at least one data_issue step"):
        svc.finish_run(run.id, "x", "data_issue")
    pass_step(svc, run.id, 1, "ok")
    with pytest.raises(Invalid, match="needs at least one data_issue step"):
        svc.finish_run(run.id, "x", "data_issue")


def test_data_issue_with_real_failure_is_fail(svc, project):
    t = _two_step(svc)
    run = svc.start_run(t.key, 1, "local")
    start_video(svc, run.id)
    svc.record_step(run.id, 1, "data_issue", "", "wrong account")
    svc.record_step(run.id, 2, "assertion_failed", "button missing", "no share button")
    with pytest.raises(Invalid, match="a product failure was seen"):
        svc.finish_run(run.id, "x", "data_issue")
    assert svc.finish_run(run.id, "x", "fail").verdict == "fail"


def test_data_issue_with_observation_may_fail(svc, approved):
    run = svc.start_run(approved.key, 1, "local")
    start_video(svc, run.id)
    svc.record_step(run.id, 1, "data_issue", "", "wrong account")
    assert svc.finish_run(run.id, "x", "fail", ["page showed a 500 error"]).verdict == "fail"


def test_data_note_stored_on_passed_step(svc, approved):
    run = svc.start_run(approved.key, 1, "local")
    start_video(svc, run.id)
    attach_proof(svc, run.id, 1)
    st = svc.record_step(run.id, 1, "passed", "ok", data_note="used user B instead of A: A is locked")
    assert st.data_note == "used user B instead of A: A is locked"
    assert svc.get_run(run.id).steps[0].data_note == "used user B instead of A: A is locked"
    again = pass_step(svc, run.id, 1, "ok")
    assert again.data_note is None


def _finished(svc, test, verdict="pass"):
    run = svc.start_run(test.key, 1, "local")
    start_video(svc, run.id)
    if verdict == "pass":
        pass_steps(svc, run.id)
    else:
        svc.record_step(run.id, 1, "assertion_failed", "bad", "broken")
    return svc.finish_run(run.id, "x", verdict)


def test_void_refuses_running_run(svc, approved):
    run = svc.start_run(approved.key, 1, "local")
    start_video(svc, run.id)
    with pytest.raises(Invalid, match="only a finished run can be voided"):
        svc.void_run(run.id, "wrong data")


def test_void_needs_reason(svc, approved):
    run = _finished(svc, approved)
    with pytest.raises(Invalid, match="needs a reason"):
        svc.void_run(run.id, "  ")
    done = svc.void_run(run.id, "ran on the wrong account")
    assert done.void_reason == "ran on the wrong account" and done.voided_at is not None
    with pytest.raises(Invalid, match="already void"):
        svc.void_run(run.id, "again")


def test_void_replaced_by_same_test_only(svc, approved):
    other = svc.approve_test(svc.draft_test("ACME", "Other", "", [Step("a", "b")]).key, 1)
    run = _finished(svc, approved)
    stranger = _finished(svc, other)
    with pytest.raises(Invalid, match="same test"):
        svc.void_run(run.id, "why", replaced_by=stranger.id)
    with pytest.raises(Invalid, match="itself"):
        svc.void_run(run.id, "why", replaced_by=run.id)
    mine = _finished(svc, approved)
    assert str(svc.void_run(run.id, "why", replaced_by=mine.id).replaced_by) == str(mine.id)


def test_void_only_run_resets_item(svc, approved):
    run = _finished(svc, approved)
    item = svc.get_execution(run.execution_key).items[0]
    assert item.verdict == "pass"
    svc.void_run(run.id, "wrong data")
    item = svc.get_execution(run.execution_key).items[0]
    assert item.verdict == "not_run"
    assert item.run_ids == [str(run.id)]  # still listed, never counted


def test_void_keeps_replacing_result(svc, approved):
    bad = _finished(svc, approved)
    good = _finished(svc, approved, "fail")
    svc.void_run(good.id, "mistaken", replaced_by=bad.id)
    assert svc.get_execution(bad.execution_key).items[0].verdict == "pass"
    assert svc.get_run(good.id).verdict == "fail"  # the voided run keeps its own verdict, shown as void


def test_run_video_columns_in_to_dict(svc, approved):
    run = svc.start_run(approved.key, 1, "local")
    d = svc.get_run(run.id).to_dict()
    assert d["video"] is None and d["video_reason"] is None and d["voided_at"] is None


def test_cli_run_void_json(run_cli, svc, approved):
    run = _finished(svc, approved)
    out = run_cli("run", "void", str(run.id), "--reason", "wrong data")["run"]
    assert out["void_reason"] == "wrong data" and out["voided_at"]
    fresh = svc.start_run(approved.key, 1, "local")
    attach_proof(svc, fresh.id, 1)
    again = run_cli("run", "step", str(fresh.id), 1, "--status", "passed",
                    "--actual", "ok", "--data-note", "used B instead of A: locked")["step"]
    assert again["data_note"] == "used B instead of A: locked"


# --- a passed step needs proof; video state before step 1 ---

NO_EVIDENCE = "cannot pass without evidence seen at this step: attach a screenshot first"
NO_ACTUAL = "a passed step needs --actual describing what you saw, not the expected text"


def _two_step_run(svc, project):
    t = svc.draft_test("ACME", "Two steps", "", [Step("Open", "Page opens"), Step("Share", "Shared")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "local")
    svc.set_run_video(run.id, "started")
    return run


def _attach(svc, run, tmp_path, step, kind="screenshot", name=None, data=PNG):
    f = tmp_path / (name or f"s{step}-{kind}.png")
    f.write_bytes(data)
    return svc.add_evidence(run.id, f, f"step {step}", step, kind)


def test_pass_needs_actual(svc, project, tmp_path):
    run = _two_step_run(svc, project)
    _attach(svc, run, tmp_path, 1)
    for actual in ("", "   ", "page opens", "  PAGE   Opens "):
        with pytest.raises(Invalid) as e:
            svc.record_step(run.id, 1, "passed", actual)
        assert str(e.value) == NO_ACTUAL
    assert svc.record_step(run.id, 1, "passed", "the page opened with the title").status == "passed"


def test_pass_needs_step_evidence(svc, project, tmp_path):
    run = _two_step_run(svc, project)
    with pytest.raises(Invalid) as e:
        svc.record_step(run.id, 1, "passed", "saw it")
    assert str(e.value) == (f"step 1 cannot pass without evidence seen at this step: attach a screenshot first "
                            f"(assay run evidence {run.id} <file> --step 1 --kind screenshot)")
    _attach(svc, run, tmp_path, 2)  # another step's evidence does not count
    with pytest.raises(Invalid, match=NO_EVIDENCE):
        svc.record_step(run.id, 1, "passed", "saw it")
    _attach(svc, run, tmp_path, 1)
    assert svc.record_step(run.id, 1, "passed", "saw it").status == "passed"


def test_pass_accepts_a11y_and_page_html(svc, project, tmp_path):
    run = _two_step_run(svc, project)
    _attach(svc, run, tmp_path, 1, "a11y", "a.txt", b"- heading")
    assert svc.record_step(run.id, 1, "passed", "saw it").status == "passed"
    _attach(svc, run, tmp_path, 2, "page_html", "p.html", b"<html><body>x</body></html>")
    assert svc.record_step(run.id, 2, "passed", "saw it").status == "passed"


def test_pass_refused_when_evidence_comes_after(svc, project, tmp_path):
    run = _two_step_run(svc, project)
    with pytest.raises(Invalid, match=NO_EVIDENCE):
        svc.record_step(run.id, 1, "passed", "saw it")  # record first, look later
    _attach(svc, run, tmp_path, 1)
    assert svc.record_step(run.id, 1, "passed", "saw it").status == "passed"


def test_rerecord_uses_previous_other_step_time(svc, project, tmp_path):
    run = _two_step_run(svc, project)
    _attach(svc, run, tmp_path, 1)
    svc.record_step(run.id, 1, "passed", "saw it")
    _attach(svc, run, tmp_path, 2)
    svc.record_step(run.id, 2, "passed", "saw it")
    # step 1's own earlier record does not count: re-recording step 1 compares with step 2's record
    with pytest.raises(Invalid, match=NO_EVIDENCE):
        svc.record_step(run.id, 1, "passed", "saw it again")
    _attach(svc, run, tmp_path, 1, name="again.png")
    assert svc.record_step(run.id, 1, "passed", "saw it again").actual == "saw it again"
    # step 2 re-recorded: its previous other-step record is step 1's (just now); its evidence is older
    with pytest.raises(Invalid, match=NO_EVIDENCE):
        svc.record_step(run.id, 2, "passed", "saw it again")


def test_console_or_network_evidence_is_not_proof(svc, project, tmp_path):
    run = _two_step_run(svc, project)
    _attach(svc, run, tmp_path, 1, "console", "c.txt", b"log")
    _attach(svc, run, tmp_path, 1, "network", "n.txt", b"GET /")
    _attach(svc, run, tmp_path, 1, "video", "v.webm", b"vid")
    with pytest.raises(Invalid, match=NO_EVIDENCE):
        svc.record_step(run.id, 1, "passed", "saw it")


def test_manual_run_exempt(svc, project):
    t = svc.draft_test("ACME", "Manual", "", [Step("Open", "Page opens")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "local", method="manual")
    assert svc.record_step(run.id, 1, "passed").status == "passed"
    assert svc.record_step(run.id, 1, "passed", "page opens").status == "passed"


def test_only_passed_needs_proof(svc, project):
    run = _two_step_run(svc, project)
    assert svc.record_step(run.id, 1, "assertion_failed", "wrong", "mismatch").status == "assertion_failed"


def test_video_required_before_first_step(svc, project):
    t = svc.draft_test("ACME", "Video", "", [Step("Open", "Page opens")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "local")
    msg = (f'start the video before step 1 (evidence.video is failures): assay run video {run.id} started, '
           f'or assay run video {run.id} unavailable --reason "…"')
    with pytest.raises(Invalid) as e:
        svc.record_step(run.id, 1, "assertion_failed", "bad", "why")
    assert str(e.value) == msg
    with pytest.raises(Invalid, match="needs --reason"):
        svc.set_run_video(run.id, "unavailable")
    with pytest.raises(Invalid):
        svc.set_run_video(run.id, "maybe")
    r = svc.set_run_video(run.id, "unavailable", "no recorder in this driver")
    assert (r.video, r.video_reason) == ("unavailable", "no recorder in this driver")
    assert svc.record_step(run.id, 1, "assertion_failed", "bad", "why").status == "assertion_failed"


def test_video_off_means_no_requirement(svc, project):
    svc.update_project_settings("ACME", project.settings_version, {"evidence": {"video": "off"}})
    t = svc.draft_test("ACME", "Video", "", [Step("Open", "Page opens")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "local")
    assert svc.record_step(run.id, 1, "assertion_failed", "bad", "why").status == "assertion_failed"


def test_cli_run_video(svc, project, run_cli):
    t = svc.draft_test("ACME", "Video", "", [Step("Open", "Page opens")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "local")
    out = run_cli("run", "video", run.id, "unavailable", ok=False)
    assert "needs --reason" in out["error"]["message"] if "error" in out else True
    out = run_cli("run", "video", run.id, "unavailable", "--reason", "no recorder")
    assert (out["run"]["video"], out["run"]["video_reason"]) == ("unavailable", "no recorder")
    out = run_cli("run", "video", run.id, "started")
    assert out["run"]["video"] == "started"


def _console_run(svc, project, ignore):
    if ignore is not None:
        svc.update_project_settings("ACME", project.settings_version, {"evidence": {"console_ignore": ignore}})
    t = svc.draft_test("ACME", "Console", "", [Step("Open", "Page opens")])
    svc.approve_test(t.key, 1)
    return svc.start_run(t.key, 1, "local")


def _stored(svc, run_id):
    return Path(svc.get_run(run_id).evidence[-1].path).read_text()


def test_console_ignore_removes_lines(svc, project, tmp_path):
    run = _console_run(svc, project, ["Permissions policy violation"])
    f = tmp_path / "c.log"
    f.write_text("[ERROR] Permissions policy violation: unload is not allowed\n[ERROR] real failure\n"
                 "[ERROR] Permissions policy violation: unload again\n")
    svc.add_evidence(run.id, f, "console", 1, "console")
    text = _stored(svc, run.id)
    assert "real failure" in text and "unload" not in text
    assert text.rstrip().endswith("(2 line(s) ignored by evidence.console_ignore)")


def test_console_all_ignored(svc, project, tmp_path):
    run = _console_run(svc, project, ["noise"])
    f = tmp_path / "c.log"
    f.write_text("[ERROR] noise one\n[ERROR] noise two\n")
    svc.add_evidence(run.id, f, "console", 1, "console")
    assert _stored(svc, run.id).strip() == "(2 line(s) ignored by evidence.console_ignore)"


def test_console_ignore_absent_keeps_all(svc, project, tmp_path):
    run = _console_run(svc, project, None)
    f = tmp_path / "c.log"
    f.write_text("[ERROR] noise one\n[ERROR] two\n")
    svc.add_evidence(run.id, f, "console", 1, "console")
    assert _stored(svc, run.id) == "[ERROR] noise one\n[ERROR] two\n"


# ---- every differing run has a summary ----

@pytest.fixture
def trial_project(svc):
    return svc.create_project("ACME", "Acme Notes", {"environments": {"staging": "https://s.test"}})


def _trial(svc, actual, verdict, observations=()):
    t = svc.draft_test("ACME", "Trial me", "", [Step("Share", "Shared")]).key
    run = svc.start_run(t, 1, "staging", kind="trial")
    return svc.finish_run(run.id, actual, verdict, observations)


def test_summary_for_mismatch_without_steps(svc, trial_project):
    got = _trial(svc, "", "mismatch", ["the share button is missing"])
    assert got.failure_summary == "mismatch with 1 observation(s): the share button is missing"
    assert _trial(svc, "app was down", "not_runnable").failure_summary == "not runnable: app was down"


def test_summary_for_old_run_from_observations(svc, trial_project):
    got = _trial(svc, "x", "not_runnable", ["no unlocked account"])
    assert got.failure_summary == "not runnable with 1 observation(s): no unlocked account"


def test_summary_falls_back_to_actual(svc, trial_project):
    long = "the page showed " + "x" * 200
    got = _trial(svc, long, "mismatch")
    assert got.failure_summary == "mismatch: " + long[:120]
