"""PR comment drafts left in the temp folder become pr_check artifacts."""
import json

import pytest

from assay import paths, pr_drafts
from assay.errors import Invalid


def _draft(name, text="# Findings\n"):
    d = paths.tmp_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(text)
    return name


def test_scan_matches_dashed_owner_and_name(tmp_path):
    (tmp_path / "pr-check-acme-co-web-app-12-Ab12Cd").write_text("x")
    out = pr_drafts.scan(tmp_path, {"acme-co/web-app#12", "other/web-app#12"})
    assert [(i["file"], i["ref"]) for i in out["identified"]] == [("pr-check-acme-co-web-app-12-Ab12Cd", "acme-co/web-app#12")]
    assert out["identified"][0]["sha256"] and out["unidentified"] == []
    # case-insensitive
    assert pr_drafts.scan(tmp_path, {"ACME-co/Web-App#12"})["identified"][0]["ref"] == "ACME-co/Web-App#12"


def test_scan_ambiguous_split_is_unidentified(tmp_path):
    (tmp_path / "pr-check-a-b-c-1-Ab12Cd").write_text("x")
    out = pr_drafts.scan(tmp_path, {"a-b/c#1", "a/b-c#1"})
    assert out["identified"] == []
    assert out["unidentified"] == [{"file": "pr-check-a-b-c-1-Ab12Cd", "reason": "several PR sessions match"}]
    out = pr_drafts.scan(tmp_path, {"z/z#1"})
    assert out["unidentified"][0]["reason"] == "no matching PR session"


def test_scan_ignores_other_files(tmp_path):
    for n in ("pr-comment-XXXXXX", "pr-check-x", "pr-check-a-b-1-short", "notes.md"):
        (tmp_path / n).write_text("x")
    assert pr_drafts.scan(tmp_path, {"a/b#1"}) == {"identified": [], "unidentified": []}
    assert pr_drafts.scan(tmp_path / "missing", set()) == {"identified": [], "unidentified": []}


def test_import_drafts_idempotent_and_marked(svc, project):
    svc.open_session("ACME", "acme/web#4", "pr", "pr", subject_kind="pr")
    name = _draft("pr-check-acme-web-4-Ab12Cd")
    _draft("pr-check-nobody-repo-9-Zz9Zz9")
    out = svc.import_pr_drafts("ACME", dry_run=True)
    assert [i["file"] for i in out["imported"]] == [name] and svc.list_artifacts("ACME") == []
    out = svc.import_pr_drafts("ACME")
    assert [(i["file"], i["ref"], i["artifact"]) for i in out["imported"]] == [(name, "acme/web#4", "ACME-D1")]
    assert [u["file"] for u in out["unidentified"]] == ["pr-check-nobody-repo-9-Zz9Zz9"]
    art, v = svc.get_artifact("ACME-D1")
    assert (art.kind, v.title, v.status, art.session_key) == ("pr_check", "PR check acme/web#4", "draft", "ACME-W1")
    assert v.body_md == "# Findings\n"
    assert (v.data["posting"], v.data["imported_from"]) == ("not_recorded", name)
    assert v.data["sha256"] == pr_drafts.sha256_of(paths.tmp_dir() / name)
    again = svc.import_pr_drafts("ACME")
    assert again["imported"] == [] and again["already_imported"][0]["artifact"] == "ACME-D1"
    assert len(svc.list_artifacts("ACME")) == 1


def test_assign_creates_closed_pr_session(svc, project, run_cli):
    name = _draft("pr-check-weird-name-Ab12Cd".replace("name", "name-3"))
    assert [u["file"] for u in svc.import_pr_drafts("ACME")["unidentified"]] == [name]
    out = run_cli("artifact", "import-drafts", "--project", "ACME", "--assign", f"{name}=Acme/Web#3")
    imp = out["imported"][0]
    s = svc.get_session(imp["session"], "ACME")
    assert (s.subject_kind, s.subject_ref, s.lifecycle) == ("pr", "Acme/Web#3", "closed")
    assert svc.get_artifact(imp["artifact"])[0].session_key == s.key
    # a second import finds that session and does not repeat
    assert run_cli("artifact", "import-drafts", "--project", "ACME", "--assign",
                   f"{name}=acme/web#3")["already_imported"][0]["file"] == name
    with pytest.raises(Invalid):
        svc.import_pr_drafts("ACME", assign={name: "not a ref"})
    with pytest.raises(Invalid):
        svc.import_pr_drafts("ACME", assign={"pr-check-missing-1-Ab12Cd": "a/b#1"})


def test_skip_is_remembered(svc, project, run_cli):
    name = _draft("pr-check-weird-5-Ab12Cd")
    out = run_cli("artifact", "import-drafts", "--project", "ACME", "--skip", name)
    assert out["skipped"] == [name] and out["unidentified"] == []
    assert json.loads((paths.home() / "state" / "pr-drafts-skipped.json").read_text()) == [name]
    out = run_cli("artifact", "import-drafts", "--project", "ACME")
    assert {k: v for k, v in out.items() if k != "ok"} == {"imported": [], "already_imported": [], "unidentified": [], "skipped": []}


def test_draft_saved_with_artifact_save_is_not_reimported(svc, project, run_cli):
    svc.open_session("ACME", "acme/web#4", "pr", "pr", subject_kind="pr")
    name = _draft("pr-check-acme-web-4-Ab12Cd")
    saved = run_cli("artifact", "save", "--project", "ACME", "--session", "ACME-W1", "--kind", "pr_check",
                    "--title", "PR check", "--file", paths.tmp_dir() / name)
    out = run_cli("artifact", "import-drafts", "--project", "ACME")
    assert out["imported"] == []
    assert [(a["file"], a["artifact"]) for a in out["already_imported"]] == [(name, saved["artifact"]["key"])]


def test_crlf_draft_is_recognised_once_saved_and_body_is_lf(svc, project, run_cli):
    svc.open_session("ACME", "acme/web#6", "pr", "pr", subject_kind="pr")
    name = "pr-check-acme-web-6-Ab12Cd"
    d = paths.tmp_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_bytes(b"# Findings\r\n\r\nline\r\n")
    saved = run_cli("artifact", "save", "--project", "ACME", "--session", "ACME-W1", "--kind", "pr_check",
                    "--title", "PR check", "--file", d / name)
    out = run_cli("artifact", "import-drafts", "--project", "ACME")
    assert out["imported"] == []
    assert [(a["file"], a["artifact"]) for a in out["already_imported"]] == [(name, saved["artifact"]["key"])]
    assert svc.get_artifact(saved["artifact"]["key"])[1].body_md == "# Findings\n\nline\n"
