import os
import uuid

import pytest

from assay import evidence_sweep, paths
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
