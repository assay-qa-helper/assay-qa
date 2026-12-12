"""Artifacts: versioned documents a session produces."""
import json

import pytest

from assay.errors import Invalid, NotFound
from assay.models import RefTarget, Step


@pytest.fixture
def session(svc, project):
    return svc.open_session("ACME", "ACME-1", "A", "analysis")


def test_save_creates_key_and_versions(svc, session):
    a, unchanged = svc.save_artifact("ACME", session="ACME-1", kind="analysis", title="T", body_md="# One")
    assert (a.key, a.kind, a.session_key, unchanged) == ("ACME-D1", "analysis", session.key, False)
    assert (a.latest.version, a.latest.status, a.latest.author, a.approved_version) == (1, "draft", "tester", None)
    b, unchanged = svc.save_artifact("ACME", artifact="ACME-D1", title="T", body_md="# Two")
    assert (b.key, b.latest.version, b.latest.body_md, unchanged) == ("ACME-D1", 2, "# Two", False)
    other, _ = svc.save_artifact("ACME", session="ACME-1", kind="note", title="N", body_md="x")
    assert other.key == "ACME-D2"
    assert [v.version for v in svc.artifact_history("ACME-D1")] == [1, 2]
    art, v1 = svc.get_artifact("ACME-D1", 1)
    assert (art.latest.version, v1.body_md) == (2, "# One")
    assert svc.get_artifact("ACME-D1")[1].version == 2
    with pytest.raises(NotFound):
        svc.get_artifact("ACME-D1", 9)


def test_save_validates_input(svc, session):
    with pytest.raises(Invalid):
        svc.save_artifact("ACME", session="ACME-1", kind="analysis", title="T", body_md="  ")
    with pytest.raises(Invalid):
        svc.save_artifact("ACME", session="ACME-1", kind="analysis", title="T", body_md="x" * (1024 * 1024 + 1))
    with pytest.raises(Invalid):
        svc.save_artifact("ACME", session="ACME-1", kind="bogus", title="T", body_md="x")
    with pytest.raises(Invalid):
        svc.save_artifact("ACME", title="T", body_md="x")
    with pytest.raises(Invalid):
        svc.save_artifact("ACME", session="ACME-1", kind="note", artifact="ACME-D1", title="T", body_md="x")
    with pytest.raises(NotFound):
        svc.save_artifact("ACME", artifact="ACME-D9", title="T", body_md="x")


def test_save_same_content_is_unchanged(svc, session):
    svc.save_artifact("ACME", session="ACME-1", kind="analysis", title="T", body_md="# One", data={"a": [1]})
    a, unchanged = svc.save_artifact("ACME", artifact="ACME-D1", title="T", body_md="# One", data={"a": [1]})
    assert (unchanged, a.latest.version) == (True, 1)
    a, unchanged = svc.save_artifact("ACME", artifact="ACME-D1", title="T", body_md="# One", data={"a": [2]})
    assert (unchanged, a.latest.version) == (False, 2)
    a, unchanged = svc.save_artifact("ACME", artifact="ACME-D1", title="T2", body_md="# One", data={"a": [2]})
    assert (unchanged, a.latest.version) == (False, 3)


def test_save_scrubs_known_secret(svc, session, monkeypatch):
    monkeypatch.setenv("ASSAY_SECRET_X_PASSWORD", "S3cr&t value!")
    a, _ = svc.save_artifact("ACME", session="ACME-1", kind="analysis", title="pw S3cr&t value!",
                             body_md="login with S3cr&t value! now",
                             data={"findings": [{"text": "uses S3cr&t value!", "n": 3}]})
    v = svc.get_artifact(a.key)[1]
    assert v.body_md == "login with [redacted secret] now"
    assert v.title == "pw [redacted secret]"
    assert v.data["findings"][0] == {"text": "uses [redacted secret]", "n": 3}


def test_approve_supersedes_previous_approved(svc, session):
    svc.save_artifact("ACME", session="ACME-1", kind="analysis", title="T", body_md="1")
    svc.save_artifact("ACME", artifact="ACME-D1", title="T", body_md="2")
    a = svc.approve_artifact("ACME-D1", 1)
    assert a.approved_version == 1
    a = svc.approve_artifact("ACME-D1", 2, note="ok")
    assert a.approved_version == 2
    assert [(v.version, v.status) for v in svc.artifact_history("ACME-D1")] == [(1, "superseded"), (2, "approved")]
    with pytest.raises(NotFound):
        svc.approve_artifact("ACME-D1", 5)


def test_findings_refs_stored_and_validated(svc, session):
    svc.draft_test("ACME", "Login", "", [Step("Log in", "Home"), Step("Out", "Gone")])
    a, _ = svc.save_artifact("ACME", session="ACME-1", kind="review", title="T", body_md="x",
                             data={"findings": [{"refs": ["test:ACME-T1#2:evidence"]}]})
    with svc.db.connect() as conn:
        rows = conn.execute("select * from refs where from_id = %s", (a.id,)).fetchall()
    assert [(r["rel"], r["to_kind"], r["to_step"], r["note"], r["from_version"]) for r in rows] == \
           [("evidence", "test", 2, "finding:0", 1)]
    with pytest.raises(NotFound):
        svc.save_artifact("ACME", session="ACME-1", kind="review", title="T2", body_md="y",
                          data={"findings": [{"id": "f1", "refs": ["test:ACME-T99"]}]})
    assert [x.key for x in svc.list_artifacts("ACME")] == ["ACME-D1"]


def test_explicit_refs_are_stored_with_the_version(svc, session):
    q = svc.open_question("ACME", "Is SSO in scope?")
    a, _ = svc.save_artifact("ACME", session="ACME-1", kind="note", title="T", body_md="x",
                             refs=[(RefTarget("question", q.id), "about")])
    svc.save_artifact("ACME", artifact=a.key, title="T", body_md="y")
    rows = svc.refs_from("artifact", a.id)
    assert [(r["to_kind"], r["from_version"]) for r in rows] == [("question", 1)]


def test_list_filters(svc, project):
    svc.open_session("ACME", "ACME-1", "A", "analysis")
    svc.open_session("ACME", "ACME-2", "A", "analysis")
    svc.save_artifact("ACME", session="ACME-1", kind="analysis", title="a", body_md="1")
    svc.save_artifact("ACME", session="ACME-2", kind="note", title="b", body_md="2")
    assert [a.key for a in svc.list_artifacts("ACME")] == ["ACME-D1", "ACME-D2"]
    assert [a.key for a in svc.list_artifacts("ACME", session="ACME-2")] == ["ACME-D2"]
    assert [a.key for a in svc.list_artifacts("ACME", kind="analysis")] == ["ACME-D1"]


def test_cli_artifact_roundtrip(run_cli, svc, project, tmp_path):
    run_cli("session", "init", "ACME-1", "--project", "ACME", "--flow", "A", "--mode", "analysis")
    body, data = tmp_path / "x.md", tmp_path / "x.json"
    body.write_text("# Doc")
    data.write_text(json.dumps({"findings": [{"text": "t"}]}))
    out = run_cli("artifact", "save", "--project", "ACME", "--session", "ACME-1", "--kind", "analysis",
                  "--title", "Doc", "--file", body, "--data", data)
    assert (out["artifact"]["key"], out["version"], out["unchanged"]) == ("ACME-D1", 1, False)
    out = run_cli("artifact", "save", "--project", "ACME", "--artifact", "ACME-D1", "--title", "Doc", "--file", body,
                  "--data", data)
    assert (out["version"], out["unchanged"]) == (1, True)
    body.write_text("# Doc 2")
    out = run_cli("artifact", "save", "--project", "ACME", "--artifact", "ACME-D1", "--title", "Doc", "--file", body)
    assert (out["version"], out["unchanged"]) == (2, False)
    shown = run_cli("artifact", "show", "ACME-D1", "--version", 1)
    assert shown["version"]["body_md"] == "# Doc"
    assert "latest" not in shown["artifact"] and "body_md" not in shown["artifact"]  # the body appears once
    assert [v["version"] for v in run_cli("artifact", "history", "ACME-D1")["versions"]] == [1, 2]
    listed = run_cli("artifact", "list", "--project", "ACME", "--session", "ACME-1", "--kind", "analysis")["artifacts"]
    assert [a["key"] for a in listed] == ["ACME-D1"]
    assert "body_md" not in listed[0]
    assert (listed[0]["kind"], listed[0]["title"], listed[0]["version"], listed[0]["status"],
            listed[0]["approved_version"]) == ("analysis", "Doc", 2, "draft", None)
    assert run_cli("artifact", "approve", "ACME-D1", "--version", 2)["artifact"]["approved_version"] == 2
    data.write_text("[1]")
    err = run_cli("artifact", "save", "--project", "ACME", "--artifact", "ACME-D1", "--title", "Doc", "--file", body,
                  "--data", data, ok=False)
    assert err["error"]["code"] == "invalid"
    run_cli("artifact", "save", "--project", "ACME", "--artifact", "ACME-D1", "--title", "Doc", "--file", body,
            "--agent-run", "not-a-uuid", ok=False)


def test_posted_records_matching_file(svc, session, tmp_path):
    svc.save_artifact("ACME", session="ACME-1", kind="pr_check", title="T", body_md="# Comment\n")
    f = tmp_path / "c.md"
    f.write_text("# Comment\n")
    post = svc.record_post("ACME-D1", 1, f, "acme/web#4", "https://example.test/c/1")
    assert (post["target"], post["url"], post["posted_by"]) == ("acme/web#4", "https://example.test/c/1", "tester")
    _, v = svc.get_artifact("ACME-D1")
    assert [(p["target"], p["url"], p["posted_by"]) for p in v.posts] == [
        ("acme/web#4", "https://example.test/c/1", "tester")]
    assert svc.artifact_history("ACME-D1")[0].posts[0]["target"] == "acme/web#4"


def test_posted_refuses_a_file_that_differs(svc, session, tmp_path):
    svc.save_artifact("ACME", session="ACME-1", kind="pr_check", title="T", body_md="# Comment\n")
    f = tmp_path / "c.md"
    f.write_text("# Comment, edited\n")
    with pytest.raises(Invalid, match=r"differs from ACME-D1 v1; save it as a new version first "
                                      r"\(assay artifact save --artifact ACME-D1 --file "):
        svc.record_post("ACME-D1", 1, f, "acme/web#4")
    assert svc.get_artifact("ACME-D1")[1].posts == []
    with pytest.raises(NotFound):
        svc.record_post("ACME-D1", 7, f, "acme/web#4")


def test_posted_accepts_a_crlf_file_matching_an_lf_body(svc, session, tmp_path):
    svc.save_artifact("ACME", session="ACME-1", kind="pr_check", title="T", body_md="# Comment\n\nLine two\n")
    f = tmp_path / "c.md"
    f.write_bytes(b"# Comment\r\n\r\nLine two\r\n")
    post = svc.record_post("ACME-D1", 1, f, "acme/web#4")
    assert post["target"] == "acme/web#4"
    assert [p["target"] for p in svc.get_artifact("ACME-D1")[1].posts] == ["acme/web#4"]


def test_cli_posted(run_cli, svc, session, tmp_path):
    svc.save_artifact("ACME", session="ACME-1", kind="pr_check", title="T", body_md="hello")
    f = tmp_path / "c.md"
    f.write_text("hello")
    out = run_cli("artifact", "posted", "ACME-D1", "--version", 1, "--file", f, "--target", "ACME-9")
    assert out["post"]["target"] == "ACME-9"
    f.write_text("other")
    assert run_cli("artifact", "posted", "ACME-D1", "--version", 1, "--file", f, "--target", "ACME-9",
                   ok=False)["error"]["code"] == "invalid"


def test_cli_save_inline_data_and_default_title(run_cli, svc, session, tmp_path):
    body = tmp_path / "b.md"
    body.write_text("one")
    run_cli("artifact", "save", "--project", "ACME", "--session", "ACME-1", "--kind", "pr_check", "--title", "Check",
            "--file", body, "--data", ' {"verdict": "approve"}')
    assert svc.get_artifact("ACME-D1")[1].data == {"verdict": "approve"}
    body.write_text("two")  # no --title: the latest title is kept
    out = run_cli("artifact", "save", "--project", "ACME", "--artifact", "ACME-D1", "--file", body)
    assert out["version"] == 2 and svc.get_artifact("ACME-D1")[1].title == "Check"
    err = run_cli("artifact", "save", "--project", "ACME", "--session", "ACME-1", "--kind", "note", "--file", body,
                  ok=False)
    assert err["error"]["code"] == "invalid"
    err = run_cli("artifact", "save", "--project", "ACME", "--artifact", "ACME-D1", "--file", body, "--data",
                  "{bad", ok=False)
    assert err["error"]["code"] == "invalid"
