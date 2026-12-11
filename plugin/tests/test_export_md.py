"""Markdown export: documents that stand alone, the secrets pass, links only with ui.base_url, no page HTML."""
import io
import json
import os
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from assay import config, export_md
from assay.models import RefTarget, Step

from test_ui_server import PNG, call, get, login  # noqa: F401  (server helpers)
from test_ui_server import ui  # noqa: F401  (fixture)
from conftest import pass_step, start_video

NOW = datetime(2026, 12, 8, 9, 30, tzinfo=timezone.utc)
GOLDEN = Path(__file__).parent / "fixtures" / "export"
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
SHORT = re.compile(r"\b(run|knowledge|source|question)-[0-9a-f]{8}\b")
STAMP = re.compile(r"\d{4}-\d\d-\d\d[T ][\d:.]+(?:[+-]\d\d:?\d\d|Z)?")


def norm(text: str) -> str:
    text = re.sub(r'assay_version: ".*"', 'assay_version: "<v>"', text)
    return STAMP.sub("<ts>", SHORT.sub(r"\1-<id8>", UUID.sub("<uuid>", text)))


def check_golden(name: str, text: str):
    path = GOLDEN / name
    text = norm(text)
    if os.environ.get("ASSAY_UPDATE_GOLDENS"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    assert text == path.read_text(encoding="utf-8"), f"{name} differs (ASSAY_UPDATE_GOLDENS=1 rewrites it)"


@pytest.fixture
def world(svc, project, tmp_path):
    """One session with an approved test, a failed run with a screenshot, an artifact with a finding that points at
    the run's step, and a question with its answer."""
    s = svc.open_session("ACME", "ACME-1", "Exporting", "analysis")
    test = svc.draft_test("ACME", "Login works", "", [Step("Open the login page", "The form shows"),
                                                      Step("Log in", "Home is shown")])
    svc.approve_test(test.key, 1)
    run = svc.start_run(test.key, 1, "local")
    pass_step(svc, run.id, 1, "form shown")
    svc.record_step(run.id, 2, "assertion_failed", "error page shown", "login rejected")
    shot = tmp_path / "step2.png"
    shot.write_bytes(PNG)
    ev = svc.add_evidence(run.id, shot, "step 2: error", step=2, kind="screenshot")
    page = tmp_path / "page.html"
    page.write_text("<html><body>PAGE-HTML-MARKER</body></html>")
    html = svc.add_evidence(run.id, page, "saved page", step=2, kind="page_html")
    svc.finish_run(run.id, "Login failed with an error page", "fail", ["the error page has no message"])
    art, _ = svc.save_artifact(
        "ACME", session=s.key, kind="analysis", title="Login analysis", body_md="# Login\n\nThe flow was tried.",
        data={"findings": [{"id": "f1", "text": "Login is rejected", "severity": "high",
                            "refs": [f"run:{run.id}#2:evidence", f"test:{test.key}@1"]}]},
        refs=[svc.parse_ref("ACME", f"test:{test.key}@1")])
    src = svc.add_source("ACME", "document", "Login spec", "Users log in.", "doc:1")
    q = svc.open_question("ACME", "Can a locked user log in?", source_ids=[src.id])
    with svc.db.connect() as conn:
        conn.execute("update questions set session_id = %s where id = %s", (s.id, q.id))
    svc.resolve_question(q.id, "No, a locked user is refused.")
    return {"session": s.key, "test": test.key, "run": str(run.id), "art": art.key, "ev": str(ev.id),
            "html": str(html.id), "execution": svc.get_run(run.id).execution_key, "tmp": tmp_path}


@pytest.mark.parametrize("kind, key, name", [
    ("artifact", "art", "artifact.md"), ("run", "run", "run.md"), ("execution", "execution", "execution.md"),
    ("questions", "session", "questions.md")])
def test_export_golden(svc, world, kind, key, name):
    [(_, text)] = export_md.render(svc, kind, world[key], now=NOW).items()
    check_golden(name, text)


def test_export_golden_session(svc, world):
    files = export_md.render(svc, "session", world["session"], now=NOW)
    assert sorted(files) == [f"ACME-W1/ACME-D1-v1.md", "ACME-W1/index.md"]
    check_golden("session/index.md", files["ACME-W1/index.md"])


def test_export_writes_files_and_names(svc, world, tmp_path):
    res = export_md.export(svc, "session", world["session"], out_dir=tmp_path / "out")
    assert res.path == tmp_path / "out" / "ACME-W1" and sorted(p.name for p in res.files) == ["ACME-D1-v1.md", "index.md"]
    assert res.masked == []
    res = export_md.export(svc, "run", world["run"], out_dir=tmp_path / "out")
    assert res.path.name == f"run-{world['run'][:8]}.md"
    assert export_md.export(svc, "questions", world["session"], out_dir=tmp_path / "out").path.name == "ACME-W1-questions.md"


def test_export_default_folder(svc, world):
    from assay import paths

    res = export_md.export(svc, "artifact", world["art"])
    assert res.path == paths.exports_dir() / "ACME-D1-v1.md" and res.path.exists()


KINDS = ("analysis", "grooming", "test_design", "review", "coverage", "pr_check", "handoff_spec", "execution_report",
         "exploration_report", "note")


def test_every_artifact_kind_exports_standalone(svc, world):
    """Spec acceptance 5: each document has front matter and a References section that names the target."""
    for kind in KINDS:
        art, _ = svc.save_artifact("ACME", session=world["session"], kind=kind, title=f"{kind} doc",
                                   body_md=f"Body of {kind}.", refs=[svc.parse_ref("ACME", f"test:{world['test']}@1")])
        [(name, text)] = export_md.render(svc, "artifact", art.key, now=NOW).items()
        assert name == f"{art.key}-v1.md"
        assert text.startswith("---\nproject: \"ACME\"\nkey: \"%s\"\nversion: 1\nsession: \"ACME-W1\"\nauthor: " % art.key)
        head, refs = text.split("## References")
        assert head.count("---") == 2
        assert f"| test | {world['test']} | 1 | Login works |" in refs


def test_front_matter_keys_in_order(svc, world):
    [(_, text)] = export_md.render(svc, "artifact", world["art"], now=NOW).items()
    keys = [line.split(":")[0] for line in text.split("---")[1].strip().splitlines()]
    assert keys == ["project", "key", "version", "session", "author", "exported_at", "assay_version"]
    assert 'exported_at: "2026-12-08T09:30:00Z"' in text and f'assay_version: "{export_md.__version__}"' in text


def test_export_masks_secret_forms_and_lists_them(svc, world, monkeypatch):
    """Review Focus 2: a secret plain in a run's actual text (reached through a reference excerpt), URL-encoded in a
    finding, and a Bearer token in the body are all masked, and each hit is named without its value."""
    secret = "S3cr&t value!"
    monkeypatch.setenv("ASSAY_SECRET_X_PASSWORD", secret)
    with svc.db.connect() as conn:  # the texts were written before the secret was known
        conn.execute("update run_steps set actual = %s where run_id = %s and step = 2",
                     (f"error mentions {secret}", world["run"]))
        conn.execute("""update artifact_versions set body_md = body_md || E'\\n\\nAuthorization: Bearer abc.def-123',
                        data = jsonb_set(data, '{findings,0,text}', to_jsonb(%s::text))""",
                     ("Leaks S3cr%26t%20value%21 in a URL",))
    res = export_md.export(svc, "artifact", world["art"])
    text = res.path.read_text()
    assert secret not in text and "S3cr%26t" not in text and "abc.def-123" not in text
    assert text.count("[redacted secret]") == 2 and "Bearer [redacted]" in text
    assert sorted(res.masked) == [f"ACME-D1-v1.md: secret value"] * 2 + ["ACME-D1-v1.md: token pattern"]
    assert all(secret not in m for m in res.masked)
    run_text = export_md.export(svc, "run", world["run"]).path.read_text()
    assert secret not in run_text and "error mentions [redacted secret]" in run_text


def test_links_only_with_base_url(svc, world):
    [(_, text)] = export_md.render(svc, "artifact", world["art"], now=NOW).items()
    assert "](http" not in text and f"[{world['test']} v1]" in text
    config.set_value("ui.base_url", "http://assay.example:8080/")
    [(_, linked)] = export_md.render(svc, "artifact", world["art"], now=NOW).items()
    assert f"[{world['test']} v1](http://assay.example:8080/#/p/ACME/tests/{world['test']})" in linked
    assert f"(http://assay.example:8080/#/runs/{world['run']}/step/2)" in linked
    config.set_value("ui.base_url", None)
    from assay.errors import Invalid

    with pytest.raises(Invalid):
        config.set_value("ui.base_url", "ftp://nope")


def test_page_html_never_exported(svc, world, tmp_path):
    out = tmp_path / "out"
    res = export_md.export(svc, "run", world["run"], out_dir=out, with_evidence=True)
    text = res.path.read_text()
    assert "saved page" not in text and "PAGE-HTML-MARKER" not in text
    assert "step 2: error" in text and "![step 2: error](assets/" in text
    names = [p.relative_to(out).parts[0] for p in res.files]
    assert sorted(set(names)) == ["assets", f"run-{world['run'][:8]}.md"]
    assert not any(p.suffix == ".html" for p in res.files) and all(
        b"PAGE-HTML-MARKER" not in p.read_bytes() for p in res.files)
    plain = export_md.export(svc, "run", world["run"], out_dir=tmp_path / "plain")
    assert len(plain.files) == 1 and "![" not in plain.path.read_text()


def test_cli_export(run_cli, svc, world, tmp_path):
    out = run_cli("export", "md", "artifact", world["art"], "--out", tmp_path / "o")
    assert out["path"] == str(tmp_path / "o" / "ACME-D1-v1.md") and out["files"] == [out["path"]] and out["masked"] == []
    again = run_cli("artifact", "export", world["art"], "--version", 1, "--out", tmp_path / "o2")
    assert Path(again["path"]).read_text() == Path(out["path"]).read_text().replace(
        re.search(r'exported_at: "(.*)"', Path(out["path"]).read_text()).group(1),
        re.search(r'exported_at: "(.*)"', Path(again["path"]).read_text()).group(1))
    run_cli("export", "md", "artifact", "ACME-D9", ok=False)


def test_ui_export_download_headers(ui, svc, world):
    srv, port = ui
    cookie = login(srv, port)
    resp, payload = get(port, f"/api/export/artifact/{world['art']}", cookie)
    assert resp.status == 200
    assert resp.getheader("Content-Type") == "text/markdown; charset=utf-8"
    assert resp.getheader("Content-Disposition") == 'attachment; filename="ACME-D1-v1.md"'
    assert payload.decode().startswith("---\nproject: \"ACME\"")
    resp, payload = get(port, f"/api/export/run/{world['run']}", cookie)
    assert resp.status == 200 and b"PAGE-HTML-MARKER" not in payload
    resp, payload = get(port, f"/api/export/session/{world['session']}", cookie)
    assert resp.getheader("Content-Type") == "application/zip"
    assert resp.getheader("Content-Disposition") == 'attachment; filename="ACME-W1.zip"'
    assert sorted(zipfile.ZipFile(io.BytesIO(payload)).namelist()) == ["ACME-W1/ACME-D1-v1.md", "ACME-W1/index.md"]
    resp, _ = get(port, f"/api/export/execution/{world['execution']}", cookie)
    assert resp.status == 200
    src = svc.add_source("ACME", "code", "Impact analysis ACME-12", "# report", "code-analysis:ACME-12")
    resp, payload = get(port, f"/api/export/source/{src.id}", cookie)
    assert resp.status == 200 and resp.getheader("Content-Type") == "text/markdown; charset=utf-8"
    assert resp.getheader("Content-Disposition").startswith('attachment; filename="code-analysis-ACME-12-')
    assert payload.decode().rstrip().endswith("# report")
    resp, _ = get(port, "/api/export/artifact/ACME-D9", cookie)
    assert resp.status == 404
    resp, _ = get(port, "/api/export/bogus/ACME-D1", cookie)
    assert resp.status == 400
    resp, _ = get(port, f"/api/export/artifact/{world['art']}", None)
    assert resp.status == 401


def test_secret_with_pipe_or_split_by_the_excerpt_cut_is_masked(svc, world, monkeypatch):
    """The excerpt is cut at 200 characters and its pipes escaped: the value is masked before either happens."""
    pipe, split = "pa|ss  w0rd", "S3cr3t-Value-ABCDEF"
    monkeypatch.setenv("ASSAY_SECRET_A_PASSWORD", pipe)
    monkeypatch.setenv("ASSAY_SECRET_B_PASSWORD", split)
    with svc.db.connect() as conn:
        conn.execute("update run_steps set actual = %s where run_id = %s and step = 2",
                     (f"{pipe} " + "x" * 158 + split + " tail", world["run"]))
    res = export_md.export(svc, "artifact", world["art"])
    text = res.path.read_text()
    for leaked in ("pa|ss", "pa\\|ss", "w0rd", "S3cr3t", "Value-ABC", "ABCDEF"):
        assert leaked not in text, leaked
    assert text.count("[redacted secret]") == 2
    assert res.masked == ["ACME-D1-v1.md: secret value"] * 2


def test_prose_basic_setup_is_not_a_token(svc, world):
    with svc.db.connect() as conn:
        conn.execute("update artifact_versions set body_md = body_md || %s",
                     ("\n\nBasic setup and Basic authentication are described. Bearer tokens are used.",))
    res = export_md.export(svc, "artifact", world["art"])
    assert "Basic setup and Basic authentication are described. Bearer tokens are used." in res.path.read_text()
    assert res.masked == []


def test_every_document_has_references_from_refs_all(svc, world):
    """Run, execution and session documents list what their own record refers to."""
    s = svc.get_session(world["session"])
    with svc.db.connect() as conn:
        pid = conn.execute("select id from projects where key = 'ACME'").fetchone()["id"]
        for kind, rid in (("run", world["run"]), ("session", s.id)):
            svc._insert_ref(conn, pid, RefTarget(kind, rid), "about", svc.parse_ref("ACME", "test:" + world["test"])[0])
    run_text = export_md.render(svc, "run", world["run"], now=NOW)[f"run-{world['run'][:8]}.md"]
    index = export_md.render(svc, "session", world["session"], now=NOW)[f"{world['session']}/index.md"]
    assert "| execution |" in run_text.split("## References")[1]
    assert f"| test | {world['test']} |" in index.split("## References")[1]


def test_export_masks_url_secret_parameters(svc, world):
    with svc.db.connect() as conn:
        conn.execute("update run_steps set actual = %s where run_id = %s and step = 2",
                     ("redirected to https://app.example/cb?token=abc123&page=2", world["run"]))
        conn.execute("update artifact_versions set body_md = body_md || E'\\n\\nSee https://x.example/p?api_key=zzz9'")
    art = export_md.export(svc, "artifact", world["art"])
    run = export_md.export(svc, "run", world["run"])
    for res in (art, run):
        text = res.path.read_text()
        assert "abc123" not in text and "zzz9" not in text
    assert "page=2" in run.path.read_text() and "token=%5Bredacted%5D" in run.path.read_text()
    assert any("token pattern" in m for m in art.masked + run.masked)


def test_export_run_void_and_data_note(svc, project):
    t = svc.approve_test(svc.draft_test("ACME", "Data", "", [Step("A", "ea")]).key, 1)
    run = svc.start_run(t.key, 1, "staging")
    svc.set_run_video(run.id, "unavailable", "no recorder")
    svc.record_step(run.id, 1, "data_issue", "", "no account", data_note="used user B instead of A: A is locked")
    svc.finish_run(run.id, "x", "data_issue")
    [(_, text)] = export_md.render(svc, "run", str(run.id), now=NOW).items()
    assert "- Verdict: Data issue" in text and "- Data used: used user B instead of A: A is locked" in text
    assert "- Video unavailable: no recorder" in text and "- Void:" not in text
    other = svc.start_run(t.key, 1, "staging")
    svc.set_run_video(other.id, "unavailable", "no recorder")
    svc.record_step(other.id, 1, "data_issue", "", "still none")
    svc.finish_run(other.id, "x", "data_issue")
    svc.void_run(run.id, "wrong data", replaced_by=other.id)
    [(_, text)] = export_md.render(svc, "run", str(run.id), now=NOW).items()
    assert "- Void: wrong data (replaced by " in text and str(other.id)[:8] in text


# ---- tests (Phase 3.1) ----

@pytest.fixture
def explored(svc):
    """An exploration session that made two tests (one approved, then revised) and knowledge, and a test made outside
    it (origin not recorded)."""
    svc.create_project("ACME", "Acme Notes", {"environments": {"staging": "https://staging.app.local"},
                                              "roles": {"member": {"description": "regular user"}}})
    e = svc.start_exploration("ACME", "staging", ["member"], goal="Learn sharing")
    run = svc.start_agent_run("ACME", "explorer", str(e.id), "survey", e.session, None)
    kb = svc.propose_knowledge("ACME", "domain_rule", "Sharing", "A list can be shared", [], agent_run_id=run.id)
    area = svc.propose_area("ACME", "Lists")
    t1 = svc.draft_test("ACME", "Share a list", "A list exists",
                        [Step("Open the list", "It shows", "rule"), Step("Press | share", "A link appears", "observed")],
                        knowledge_revision_ids=[kb.id], area_ref=area.key, agent_run_id=run.id,
                        story_ref="ACME-5")
    svc.approve_test(t1.key, 1, accept_observed=True)
    svc.revise_test(t1.key, 1, title="Share a list with a link", agent_run_id=run.id)
    t2 = svc.draft_test("ACME", "Unshare a list", "", [Step("Press unshare", "Link is dead", "observed")], agent_run_id=run.id)
    t3 = svc.draft_test("ACME", "Old test", "", [Step("Do it", "Done")])
    return {"session": e.session, "t1": t1.key, "t2": t2.key, "t3": t3.key, "area": area.key, "kb": kb}


def test_export_test_md(svc, explored):
    """A test exports at one pinned version (default: the latest approved), with its steps and knowledge as [KEY vN]."""
    [(name, text)] = export_md.render(svc, "test", explored["t1"], now=NOW).items()
    assert name == f"{explored['t1']}-v1.md"
    head = text.split("---")[1]
    assert 'key: "%s"' % explored["t1"] in head and "version: 1\n" in head
    assert 'session: "%s"' % explored["session"] in head and 'provenance: "recorded"' in head
    assert "# Share a list\n" in text and "Share a list with a link" not in text  # v1 is the approved one
    assert "| # | Action | Expected | Basis |" in text
    assert "| 1 | Open the list | It shows | rule |" in text
    assert "| 2 | Press \\| share | A link appears | observed |" in text
    assert "A list exists" in text
    assert re.search(r"Knowledge: \[knowledge-[0-9a-f]{8} v1\]", text)
    assert re.search(r"\| knowledge \| knowledge-[0-9a-f]{8} \| 1 \| Sharing \|", text)
    [(name, text)] = export_md.render(svc, "test", explored["t1"], 2, now=NOW).items()
    assert name == f"{explored['t1']}-v2.md" and "version: 2\n" in text and "# Share a list with a link" in text
    [(_, text)] = export_md.render(svc, "test", explored["t2"], now=NOW).items()
    assert "version: 1\n" in text and "version 1, draft" in text  # no approved version: the latest
    with pytest.raises(Exception):
        export_md.render(svc, "test", explored["t1"], 9, now=NOW)


def test_export_session_tests_md(svc, explored):
    files = export_md.render(svc, "tests", explored["session"], now=NOW)
    d = f"{explored['session']}/tests"
    assert sorted(files) == sorted([f"{d}/{explored['t1']}.md", f"{d}/{explored['t2']}.md", f"{d}/index.md"])
    index = files[f"{d}/index.md"]
    assert explored["t3"] not in index  # made outside the session
    assert f"[{explored['t1']} v1]" in index and f"[{explored['t2']} v1]" in index
    assert f"| {explored['t1']}.md |" in index
    assert 'session: "%s"' % explored["session"] in index.split("---")[1]


def test_export_project_tests_writes_files_and_index(svc, explored, tmp_path):
    res = export_md.export(svc, "tests", None, out_dir=tmp_path, project="ACME")
    assert res.path == tmp_path / "ACME" / "tests"
    assert sorted(p.name for p in res.files) == sorted(
        ["index.md", f"{explored['t1']}.md", f"{explored['t2']}.md", f"{explored['t3']}.md"])
    one = (res.path / f"{explored['t1']}.md").read_text()
    head = one.split("---")[1]
    assert 'origin_session: "%s"' % explored["session"] in head and 'provenance: "recorded"' in head
    assert [line.split(":")[0] for line in head.strip().splitlines()] == [
        "project", "key", "version", "session", "author", "exported_at", "assay_version", "origin_session",
        "provenance"]
    unknown = (res.path / f"{explored['t3']}.md").read_text().split("---")[1]
    assert "origin_session: null" in unknown and 'provenance: "unknown"' in unknown
    assert "origin not recorded" in (res.path / "index.md").read_text()
    with pytest.raises(Exception):
        export_md.export(svc, "tests", None, out_dir=tmp_path)  # no scope


def test_export_tests_by_area_and_cli(svc, explored, run_cli, tmp_path):
    files = export_md.render(svc, "tests", None, area=explored["area"], now=NOW)
    assert sorted(f.rsplit("/", 1)[1] for f in files) == sorted(["index.md", f"{explored['t1']}.md"])
    out = run_cli("export", "md", "tests", "--project", "ACME", "--out", tmp_path / "o")
    assert out["path"] == str(tmp_path / "o" / "ACME" / "tests") and len(out["files"]) == 4
    out = run_cli("export", "md", "tests", explored["session"], "--out", tmp_path / "s")
    assert out["path"] == str(tmp_path / "s" / explored["session"] / "tests") and len(out["files"]) == 3
    out = run_cli("export", "md", "test", explored["t1"], "--version", 2, "--out", tmp_path / "t")
    assert out["path"].endswith(f"{explored['t1']}-v2.md")


def test_export_route_new_kinds(ui, svc, explored):
    srv, port = ui
    cookie = login(srv, port)
    resp, payload = get(port, f"/api/export/test/{explored['t1']}", cookie)
    assert resp.status == 200 and resp.getheader("Content-Type") == "text/markdown; charset=utf-8"
    assert resp.getheader("Content-Disposition") == f'attachment; filename="{explored["t1"]}-v1.md"'
    resp, payload = get(port, f"/api/export/test/{explored['t1']}?v=2", cookie)
    assert resp.getheader("Content-Disposition") == f'attachment; filename="{explored["t1"]}-v2.md"'
    resp, payload = get(port, f"/api/export/tests/{explored['session']}", cookie)
    assert resp.getheader("Content-Type") == "application/zip"
    assert resp.getheader("Content-Disposition") == f'attachment; filename="{explored["session"]}.zip"'
    names = sorted(zipfile.ZipFile(io.BytesIO(payload)).namelist())
    assert names == sorted(f"{explored['session']}/tests/{n}" for n in
                           ("index.md", f"{explored['t1']}.md", f"{explored['t2']}.md"))
    assert get(port, "/api/export/test/ACME-T99", cookie)[0].status == 404


def test_export_code_report_as_its_own_file_and_in_the_session_zip(svc, project):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    src = svc.add_source("ACME", "code", "Impact analysis ACME-12", "# Technical analysis\n\nbody",
                         "code-analysis:ACME-12")
    [(name, text)] = export_md.render(svc, "source", str(src.id), now=NOW).items()
    assert re.fullmatch(r"code-analysis-ACME-12-\d{8}-\d{4}\.md", name)
    assert text.startswith("---\n") and "key: \"code-analysis:ACME-12\"" in text and "# Technical analysis\n\nbody" in text
    files = export_md.render(svc, "session", s.key, now=NOW)
    assert files[f"{s.key}/{name}"] == text
    assert "## Code analysis" in files[f"{s.key}/index.md"] and name in files[f"{s.key}/index.md"]


def test_session_export_of_a_hash_key_story_stays_inside_the_export_root(svc, project, tmp_path):
    s = svc.open_session("ACME", "o/r#12", "A", "analysis")
    svc.add_source("ACME", "code", "Impact analysis o/r#12", "# Technical analysis\n\nbody", "code-analysis:o/r#12")
    root = tmp_path / "out"
    res = export_md.export(svc, "session", s.key, out_dir=root)
    assert res.files
    for f in res.files:
        assert f.resolve().is_relative_to(root.resolve()) and "#" not in str(f.relative_to(root))
    assert "o/r#12" in (root / s.key / "index.md").read_text()
