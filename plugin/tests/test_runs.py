import hashlib
import json
from pathlib import Path

import pytest

from conftest import pass_steps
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
    run_cli("run", "evidence", run["id"], f, "--label", "after")
    actual = tmp_path / "actual.md"
    actual.write_text("Shared as expected", encoding="utf-8")
    run_cli("run", "step", run["id"], 1, "--status", "passed")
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
        svc.record_step(run.id, 1, "passed", "ok")
        svc.record_step(run.id, 2, "assertion_failed", "bad", "why")
        svc.finish_run(run.id, "x", "fail")

    make_run()
    one = count_list()
    for _ in range(5):
        make_run()
    assert len(svc.list_runs(test_key=two_step.key)) == 6
    assert count_list() == one
