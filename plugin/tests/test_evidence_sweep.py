import json
import os
import shutil
import uuid
from pathlib import Path

import pytest

from assay import evidence_sweep, late_attach, paths
from assay.errors import Invalid
from assay.models import Step


@pytest.fixture
def run(svc, project):
    t = svc.draft_test("ACME", "Owner shares", "", [Step("Share", "Shared")])
    svc.approve_test(t.key, 1)
    return svc.start_run(t.key, 1, "local")


def test_sweep_lists_unattached_only(svc, run, tmp_path):
    folder = paths.tmp_dir() / str(run.id)
    (folder / "net").mkdir(parents=True)
    kept = folder / "shot.png"
    kept.write_bytes(b"attached")
    svc.add_evidence(str(run.id), kept, "shot")
    (folder / "extra.txt").write_text("extra")
    (folder / "net" / "cap.har").write_text("raw")
    before = {p: p.stat().st_mtime_ns for p in folder.rglob("*") if p.is_file()}
    out = evidence_sweep.sweep(svc)
    assert out["unknown_folders"] == []
    assert len(out["runs"]) == 1
    r = out["runs"][0]
    assert (r["run_id"], r["test_key"], r["run_status"]) == (str(run.id), "ACME-T1", "running")
    got = {(f["path"].split(str(folder) + os.sep)[-1], f["raw_network"], f["size_bytes"]) for f in r["unattached"]}
    assert got == {("extra.txt", False, 5), (os.path.join("net", "cap.har"), True, 3)}
    assert all(len(f["sha256"]) == 64 for f in r["unattached"])
    assert {p: p.stat().st_mtime_ns for p in folder.rglob("*") if p.is_file()} == before
    assert evidence_sweep.sweep(svc, project="ACME")["runs"] and not evidence_sweep.sweep(svc, run_id=str(uuid.uuid4()))["runs"]


def test_sweep_omits_runs_with_nothing_unattached(svc, run):
    folder = paths.tmp_dir() / str(run.id)
    folder.mkdir(parents=True)
    f = folder / "a.txt"
    f.write_text("a")
    svc.add_evidence(str(run.id), f, "a")
    assert evidence_sweep.sweep(svc)["runs"] == []


def test_sweep_unknown_folder(svc, run):
    ghost = paths.tmp_dir() / str(uuid.uuid4())
    ghost.mkdir(parents=True)
    (paths.tmp_dir() / "pr-check-1").mkdir()
    assert evidence_sweep.sweep(svc)["unknown_folders"] == [str(ghost)]


def test_sweep_large_file_not_hashed(svc, run, monkeypatch):
    from assay.service import runs as runs_mod
    monkeypatch.setattr(runs_mod, "MAX_EVIDENCE_BYTES", 4)
    folder = paths.tmp_dir() / str(run.id)
    folder.mkdir(parents=True)
    (folder / "big.bin").write_bytes(b"123456789")
    (folder / "small.bin").write_bytes(b"12")
    files = {Path(f["path"]).name: f for f in evidence_sweep.sweep(svc)["runs"][0]["unattached"]}
    assert files["big.bin"]["sha256"] is None and files["big.bin"]["too_large"] is True
    assert len(files["small.bin"]["sha256"]) == 64 and not files["small.bin"].get("too_large")


# ---- late attach ----
NET_FIX = Path(__file__).parent / "fixtures" / "network"


@pytest.fixture
def two_steps(svc, project):
    t = svc.draft_test("ACME", "Two steps", "", [Step("A", "a"), Step("B", "b")])
    svc.approve_test(t.key, 1)
    return svc.start_run(t.key, 1, "local")


def _folder(run):
    f = paths.tmp_dir() / str(run.id)
    f.mkdir(parents=True, exist_ok=True)
    return f


def test_attach_marks_after_run_and_step_from_name(svc, two_steps):
    f = _folder(two_steps) / "step-03-shot.png"
    f.write_bytes(b"png")
    g = _folder(two_steps) / "step-02.png"
    g.write_bytes(b"png2")
    svc.finish_run(two_steps.id, "x", "blocked", ["stopped"])
    out = late_attach.attach(svc, str(two_steps.id), g, None, None, None)
    ev = out["evidence"][0]
    assert ev["step"] == 2 and ev["attached_after_run"] is True and ev["kind"] == "screenshot"
    assert ev["label"] == "step-02.png (attached after the run)"
    with pytest.raises(Invalid):  # step 3 is inferred but this test has 2 steps
        late_attach.attach(svc, str(two_steps.id), f, None, None, None)


def test_attach_running_run_refused(svc, run):
    f = _folder(run) / "step-1.png"
    f.write_bytes(b"x")
    with pytest.raises(Invalid, match="still running"):
        late_attach.attach(svc, str(run.id), f, 1, None, None)


def test_attach_outside_run_folder_refused(svc, run, tmp_path):
    svc.finish_run(run.id, "x", "blocked", ["stopped"])
    folder = _folder(run)
    (folder / "ok.png").write_bytes(b"ok")
    outside = tmp_path / "other" / "x.png"
    outside.parent.mkdir()
    outside.write_bytes(b"out")
    for bad in (folder / ".." / "other" / "x.png", outside):
        with pytest.raises(Invalid):
            late_attach.attach(svc, str(run.id), bad, 1, None, None)
    link = folder / "link.png"
    link.symlink_to(outside)
    with pytest.raises(Invalid):
        late_attach.attach(svc, str(run.id), link, 1, None, None)
    other = paths.tmp_dir() / str(uuid.uuid4())
    other.mkdir()
    (other / "o.png").write_bytes(b"o")
    with pytest.raises(Invalid):
        late_attach.attach(svc, str(run.id), other / "o.png", 1, None, None)


def test_attach_raw_network_file_refused(svc, run):
    svc.finish_run(run.id, "x", "blocked", ["stopped"])
    net = _folder(run) / "net"
    net.mkdir()
    (net / "2.txt").write_text("authorization: Bearer abc")
    with pytest.raises(Invalid, match="--network"):
        late_attach.attach(svc, str(run.id), net / "2.txt", None, "network", None)


def test_attach_network_redacts(svc, run):
    svc.finish_run(run.id, "x", "blocked", ["stopped"])
    shutil.copytree(NET_FIX, _folder(run) / "net")
    out = late_attach.attach(svc, str(run.id), None, None, None, None, network=True)
    ev = out["evidence"][0]
    assert ev["kind"] == "network" and ev["attached_after_run"] is True
    text = Path(ev["path"]).read_text()
    stored = json.loads(text)
    q = [r for r in stored["requests"] if r["method"] == "POST"][0]
    assert q["request_headers"]["authorization"].startswith("[redacted")
    assert "secret-token-123" not in text
    assert (_folder(run) / "net" / "2.txt").exists()  # raw files stay


def test_attached_file_leaves_sweep(svc, two_steps):
    svc.finish_run(two_steps.id, "x", "blocked", ["stopped"])
    f = _folder(two_steps) / "step-01.png"
    f.write_bytes(b"pic")
    assert evidence_sweep.sweep(svc)["runs"]
    late_attach.attach(svc, str(two_steps.id), f, None, None, None)
    assert evidence_sweep.sweep(svc)["runs"] == []


def test_attach_step_required_unless_network_video_console(svc, run):
    svc.finish_run(run.id, "x", "blocked", ["stopped"])
    f = _folder(run) / "notes.txt"
    f.write_text("n")
    with pytest.raises(Invalid, match="step"):
        late_attach.attach(svc, str(run.id), f, None, None, None)
    out = late_attach.attach(svc, str(run.id), f, None, "console", "log")
    assert out["evidence"][0]["step"] is None and out["evidence"][0]["label"] == "log"


def test_attach_cli_needs_exactly_one_of_file_or_network(svc, run, run_cli):
    svc.finish_run(run.id, "x", "blocked", ["stopped"])
    run_cli("evidence", "attach", str(run.id), ok=False)
    f = _folder(run) / "step-1.png"
    f.write_bytes(b"p")
    run_cli("evidence", "attach", str(run.id), str(f), "--network", ok=False)
    assert run_cli("evidence", "attach", str(run.id), str(f))["evidence"][0]["step"] == 1


# ---- page HTML: kind inference and the sweep ----
def test_html_without_kind_is_page_html_and_redacted(svc, run, tmp_path):
    f = tmp_path / "step-01.html"
    f.write_text('<html><body><script>token()</script><input type="hidden" name="csrf" value="CSRFSECRET">'
                 '<p>hello</p></body></html>')
    ev = svc.add_evidence(str(run.id), f, "page")
    assert ev.kind == "page_html"
    stored = Path(ev.path).read_text()
    assert "CSRFSECRET" not in stored and "token()" not in stored and "hello" in stored
    g = tmp_path / "other.htm"
    g.write_text("<p>x</p>")
    assert svc.add_evidence(str(run.id), g, "page2").kind == "page_html"
    txt = tmp_path / "notes.txt"
    txt.write_text("plain")
    assert svc.add_evidence(str(run.id), txt, "notes").kind is None


def test_sweep_treats_raw_page_html_as_attached_once_page_html_exists_for_that_step(svc, two_steps):
    folder = _folder(two_steps)
    raw = folder / "step-01.html"
    raw.write_text('<html><body><input type="hidden" name="csrf" value="CSRFSECRET"><p>a</p></body></html>')
    other = folder / "step-02.html"
    other.write_text("<p>b</p>")
    assert {Path(f["path"]).name for f in evidence_sweep.sweep(svc)["runs"][0]["unattached"]} == {
        "step-01.html", "step-02.html"}
    svc.add_evidence(str(two_steps.id), raw, "page", 1, "page_html")
    left = {Path(f["path"]).name for f in evidence_sweep.sweep(svc)["runs"][0]["unattached"]}
    assert left == {"step-02.html"}  # the stored copy is redacted, so the hash differs; step and kind match


def test_late_attach_html_without_kind_is_redacted_and_kept_from_the_tracker(svc, two_steps):
    folder = _folder(two_steps)
    raw = folder / "step-02.html"
    raw.write_text('<html><body><input type="hidden" name="csrf" value="CSRFSECRET"><p>b</p></body></html>')
    svc.finish_run(two_steps.id, "x", "fail", ["stopped"])
    ev = late_attach.attach(svc, str(two_steps.id), raw, None, None, None)["evidence"][0]
    assert ev["kind"] == "page_html" and ev["step"] == 2
    assert "CSRFSECRET" not in Path(ev["path"]).read_text()
    assert ev["path"] in svc.page_html_paths()
