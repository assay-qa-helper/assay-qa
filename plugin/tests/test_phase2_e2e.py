import html
import io
import stat

import pytest

from assay import cli, paths
from assay.models import Step

from conftest import PNG_1X1
from leakscan import find_in_db, find_in_files

VALUE = "S3cr&t value!"


@pytest.fixture
def approved(svc, project):
    src = svc.add_source("ACME", "document", "Spec", "Owners can share a notebook.", "user")
    k = svc.propose_knowledge("ACME", "domain_rule", "Owner shares", "b", [])
    t = svc.draft_test("ACME", "Owner shares", "", [
        Step("Open", "Opened", basis="rule", citation=f"{src.id}::Owners can share"),
        Step("Share", "Shared", basis="observed"),
        Step("Pay", "Paid", basis="observed")], knowledge_revision_ids=[k.id])
    return svc.approve_test(t.key, 1, accept_observed=True)


def test_failed_run_explains_itself_without_logs(run_cli, approved, tmp_path):
    run = run_cli("run", "start", approved.key, "--version", 1, "--env", "qa")["run"]
    _prove(run_cli, run["id"], tmp_path)
    run_cli("run", "step", run["id"], 1, "--status", "passed", "--actual", "ok")
    run_cli("run", "step", run["id"], 2, "--status", "assertion_failed", "--expected", "Shared",
            "--actual", "Share button missing", "--reason", "owner has no share control")
    run_cli("run", "step", run["id"], 3, "--status", "missing_prerequisite", "--credential", "paypal_test_account")
    run_cli("run", "finish", run["id"], "--verdict", "fail", "--actual-file", _file(tmp_path))
    shown = run_cli("run", "show", run["id"])["run"]
    s2, s3 = shown["steps"][1], shown["steps"][2]
    assert (s2["status"], s2["expected"], s2["actual"], s2["reason"]) == (
        "assertion_failed", "Shared", "Share button missing", "owner has no share control")
    assert s2["rule"] == {"basis": "observed"}
    assert s3["status"] == "missing_prerequisite" and s3["rule"] == {"basis": "observed"}
    assert s3["reason"] == "needs credential `paypal_test_account` on this machine"
    assert shown["failure_summary"] == ("2 of 3 steps failed: step 2 assertion failed, "
                                        "step 3 missing credential `paypal_test_account`")


def test_pass_with_non_passed_step_refused(run_cli, approved, tmp_path):
    run = run_cli("run", "start", approved.key, "--version", 1, "--env", "qa")["run"]
    _prove(run_cli, run["id"], tmp_path)
    run_cli("run", "step", run["id"], 1, "--status", "passed", "--actual", "the page opened")
    run_cli("run", "step", run["id"], 2, "--status", "assertion_failed", "--actual", "x", "--reason", "y")
    out = run_cli("run", "finish", run["id"], "--verdict", "pass", "--actual-file", _file(tmp_path), ok=False)
    assert "step 2 is assertion_failed" in out["error"]["message"]


def _prove(run_cli, run_id, tmp_path, n=1):
    run_cli("run", "video", run_id, "started")
    shot = tmp_path / f"step-{n}.png"
    shot.write_bytes(PNG_1X1)
    run_cli("run", "evidence", run_id, shot, "--label", f"step {n}", "--step", n, "--kind", "screenshot")


def _file(tmp_path, text="done"):
    f = tmp_path / "done.txt"
    f.write_text(text)
    return f


def test_no_secret_value_anywhere_after_secret_fill(svc, db, approved, project, tmp_path, monkeypatch, capsys):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "playwright-cli"
    fake.write_text('#!/bin/sh\necho "filled $@"\necho "filled $@" >&2\nexit 0\n')
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")

    from assay import config
    config.set_value("database_url", db.uri)
    config.set_value("user.name", "tester")
    captured: list[str] = []

    def run_cmd(*argv, ok=True):
        code = cli.main([str(a) for a in argv])
        cap = capsys.readouterr()
        captured.extend([cap.out, cap.err])
        assert (code == 0) == ok, cap.out
        import json
        return json.loads(cap.out)

    run_cmd("credential", "add", "paypal_test_account", "--type", "login", "--project", "ACME")
    monkeypatch.setattr("sys.stdin", io.StringIO(VALUE + "\n"))
    run_cmd("secret", "set", "paypal_test_account.password")

    s = svc.open_session("ACME", "ACME-1", "A", "execution")
    ar = svc.start_agent_run("ACME", "test-executor", approved.key, None, s.key, None)
    run = run_cmd("run", "start", approved.key, "--version", 1, "--env", "qa", "--agent-run", ar.id)["run"]
    rid = run["id"]
    run_cmd("run", "video", rid, "started")

    run_cmd("secret", "fill", "paypal_test_account", "--field", "password", "--target", "e12", "--session", "s1",
            "--project", "ACME")
    run_cmd("run", "step", rid, 2, "--status", "assertion_failed", "--expected", "Shared",
            "--actual", f"typed {VALUE} into the field", "--reason", f"wrong page after {VALUE}")

    page = tmp_path / "page.html"
    page.write_text(f'<html><body><input type="password" value="{html.escape(VALUE)}">'
                    f'<p>Hello {html.escape(VALUE)} and {VALUE}</p></body></html>')
    run_cmd("run", "evidence", rid, page, "--label", "page", "--step", 1, "--kind", "page_html")
    console = tmp_path / "console.txt"
    console.write_text(f"[log] login with {VALUE}\n[log] escaped {html.escape(VALUE)}\n")
    run_cmd("run", "evidence", rid, console, "--label", "console", "--step", 1, "--kind", "console")

    done = tmp_path / "done.txt"
    done.write_text(f"ended after typing {VALUE}")
    run_cmd("run", "finish", rid, "--verdict", "fail", "--actual-file", done,
            "--observation", f"the field showed {VALUE}")

    (paths.tmp_dir() / rid).mkdir(parents=True)
    late = paths.tmp_dir() / rid / "step-02.txt"
    late.write_text(f"late log {VALUE} / {html.escape(VALUE)}")
    attached = run_cmd("evidence", "attach", rid, late)
    assert "attached" in str(attached) or "evidence" in str(attached)
    shown = run_cmd("run", "show", rid)["run"]
    assert {e["kind"] for e in shown["evidence"]} >= {"page_html", "console"}

    for needle in (VALUE, html.escape(VALUE), html.escape(VALUE, quote=False)):
        with db.connect() as conn:
            assert find_in_db(conn, needle) == []
        assert find_in_files(paths.evidence_dir(), needle) == []
        assert not any(needle in text for text in captured)
    assert any("[redacted secret]" in text for text in captured)


def test_leak_scan_catches_a_planted_value(svc, db, project, tmp_path):
    planted = "planted-leak-value-9137"
    svc.add_source("ACME", "document", "Spec", f"contains {planted}", "user")
    with db.connect() as conn:
        assert any(col == "content" or col for _, col in find_in_db(conn, planted))
        assert find_in_db(conn, "never-present-value-0001") == []
        conn.execute("create table leak_probe (t text, v varchar(60), j jsonb, js json)")
        try:
            conn.execute("insert into leak_probe values (%s, %s, %s::jsonb, %s::json)",
                         ("a", "b", '{"k": ["x"]}', '{"k": "y"}'))
            conn.execute("update leak_probe set j = %s::jsonb", (f'{{"k": ["{planted}"]}}',))
            assert ("leak_probe", "j") in find_in_db(conn, planted)
            conn.execute("update leak_probe set js = %s::json, j = '{}'", (f'{{"k": "{planted}"}}',))
            assert ("leak_probe", "js") in find_in_db(conn, planted)
            conn.execute("update leak_probe set v = %s, js = '{}'", (planted,))
            assert ("leak_probe", "v") in find_in_db(conn, planted)
            conn.execute("update leak_probe set t = %s, v = ''", (planted,))
            assert ("leak_probe", "t") in find_in_db(conn, planted)
        finally:
            conn.execute("drop table leak_probe")
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "a" / "b" / "blob").write_text(f"x {planted} y")
    (tmp_path / "clean").write_text("nothing")
    assert find_in_files(tmp_path, planted) == [tmp_path / "a" / "b" / "blob"]
