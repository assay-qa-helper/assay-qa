"""Canonical PR refs in GitHub (owner/name#n) and GitLab-style (group/sub/project!n) forms, and subject-kind lookups."""
from datetime import datetime, timedelta, timezone

from assay import ci, pr_drafts
from assay.service.artifacts import PR_REF_RE


def test_pr_ref_re_accepts_github_and_bang_forms():
    for ok in ("acme/web#4", "g/sub/proj!12", "proj/repo!3"):
        assert PR_REF_RE.match(ok)
    for bad in ("g/sub/proj#12", "acme#4", "acme/web#x", "acme/web!", "ACME-12"):
        assert not PR_REF_RE.match(bad)


def test_flat():
    assert pr_drafts.flat("g/sub/proj!12") == "g-sub-proj-12"
    assert pr_drafts.flat("ACME-co/Web-App#12") == "acme-co-web-app-12"


def test_scan_multi_part_and_bang_refs(tmp_path):
    for name in ("pr-check-g-sub-proj-12-Ab3dE6", "pr-check-a-b-c-7-Zz9yY8"):
        (tmp_path / name).write_text("x")
    out = pr_drafts.scan(tmp_path, {"g/sub/proj!12", "a/b-c#7", "a-b/c#7"})
    assert [i["ref"] for i in out["identified"]] == ["g/sub/proj!12"]
    assert out["unidentified"][0]["reason"] == "several PR sessions match"


def test_gate_status_filters_by_subject_kind(svc, project):
    story = svc.open_session("ACME", "acme/web#12", "A", "analysis")
    svc.open_session("ACME", "acme/web#12", "pr", "pr", subject_kind="pr")
    svc.approve_gate(story.key, "tracker_write")
    assert "tracker_write" in svc.gate_status("acme/web#12", "ACME", kind="story")
    assert "tracker_write" not in svc.gate_status("acme/web#12", "ACME", kind="pr")


def test_connector_tracker_write_gate_ignores_pr_sessions(svc, project):
    import pytest

    from assay import connectors
    from assay.errors import NotApproved

    pr = svc.open_session("ACME", "ACME-12", "pr", "pr", subject_kind="pr")
    svc.approve_gate(pr.key, "tracker_write")  # approved on the PR session: that is not a story approval
    with pytest.raises(NotApproved, match="assay gate approve ACME-12 tracker_write"):
        connectors._require_gate(svc, "ACME-12", "ACME")
    story = svc.open_session("ACME", "ACME-12", "A", "analysis")
    svc.approve_gate(story.key, "tracker_write")
    connectors._require_gate(svc, "ACME-12", "ACME")


def test_find_pr_check_title_uses_the_hosts_ref(svc, project):
    s = svc.open_session("ACME", "acme/web#4", "pr", "pr", subject_kind="pr")
    art, _ = svc.save_artifact("ACME", session=s.key, kind="pr_check", title="PR check acme/web#4", body_md="ok\n")
    state = {"mode": "knowledge", "project": "ACME", "repo": "acme/web", "pr": 4,
             "started_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()}
    assert ci.find_pr_check(svc, state).artifact_key == art.key
