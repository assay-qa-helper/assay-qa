"""Phase 3 acceptance (spec section 12): sessions, artifacts, questions, previews, exports and run bugs, end to end
through the CLI and the HTTP server."""
import http.client
import json
import re
from pathlib import Path

import pytest

from assay import config
from assay.models import Step
from assay.ui.server import UIServer

STATIC = Path(__file__).resolve().parent.parent / "assay" / "ui" / "static"
PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x00\x05\xfe\x02\xfe\xa7\x9a\xa0\xa0\x00\x00\x00\x00IEND\xaeB`\x82")


def _call(port, method, path, body=None, cookie=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Host": f"127.0.0.1:{port}"}
    if cookie:
        headers["Cookie"] = cookie
    if method == "POST":
        headers.update({"Origin": f"http://127.0.0.1:{port}", "X-Assay": "1", "Content-Type": "application/json"})
    conn.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=headers)
    resp = conn.getresponse()
    payload = resp.read()
    conn.close()
    return resp, payload


@pytest.fixture
def ui(svc):
    srv = UIServer(lambda: svc)
    port = srv.start()
    resp, _ = _call(port, "POST", "/login", {"key": srv.new_login_key()})
    cookie = resp.getheader("Set-Cookie").split(";", 1)[0]

    def get(path):
        r, payload = _call(port, "GET", path, cookie=cookie)
        assert r.status == 200, (path, payload)
        return json.loads(payload)

    yield get
    srv.stop()


@pytest.fixture
def failed(svc, project, tmp_path):
    """A test with a rule step, a failed run of it with a screenshot on step 2."""
    src = svc.add_source("ACME", "document", "Spec", "A price is positive.", "user")
    k = svc.propose_knowledge("ACME", "domain_rule", "Prices", "A price is positive", [])
    t = svc.draft_test("ACME", "Price must be positive", "", [
        Step("Open the form", "Form shown", basis="observed"),
        Step("Enter 0", "Refused", basis="rule", citation=f"{src.id}::A price is positive")],
        knowledge_revision_ids=[k.id])
    svc.approve_test(t.key, 1, accept_observed=True)
    run = svc.start_run(t.key, 1, "staging")
    svc.record_step(run.id, 1, "passed", "ok")
    svc.record_step(run.id, 2, "assertion_failed", "0 was accepted", reason="zero price accepted")
    shot = tmp_path / "s.png"
    shot.write_bytes(PNG)
    ev = svc.add_evidence(run.id, shot, "step 2", step=2, kind="screenshot")
    svc.finish_run(run.id, "0 was accepted", "fail", ["zero accepted"])
    return {"test": t.key, "run": str(run.id), "shot": str(ev.id)}


def _open_question(run_cli, failed):
    return run_cli("question", "open", "Is zero a valid price?", "--project", "ACME",
                   "--ref", f"test:{failed['test']}#2", "--ref", f"run:{failed['run']}#2:evidence")["question"]


def _in_session(svc, session_id, question_id):
    with svc.db.connect() as conn:
        conn.execute("update questions set session_id = %s where id = %s", (session_id, question_id))


def test_session_lists_artifacts_questions_proposals(run_cli, svc, ui, failed, tmp_path):
    s = run_cli("session", "init", "ACME-7", "--project", "ACME", "--flow", "A", "--mode", "analysis")["session"]
    body = tmp_path / "a.md"
    body.write_text("# Analysis\n\nZero prices are accepted.")
    art = run_cli("artifact", "save", "--project", "ACME", "--session", s["key"], "--kind", "analysis",
                  "--title", "Price analysis", "--file", body, "--data", '{"findings": []}',
                  "--ref", f"test:{failed['test']}@1")["artifact"]
    q = _open_question(run_cli, failed)
    _in_session(svc, s["id"], q["id"])
    ar = svc.start_agent_run("ACME", "feature-analyst", "ACME-7", None, s["key"], None)
    kb_body = tmp_path / "kb.md"
    kb_body.write_text("A price is never zero.")
    rev = run_cli("kb", "propose", "--project", "ACME", "--type", "domain_rule", "--title", "No zero price",
                  "--body-file", kb_body, "--agent-run", ar.id)["revision"]
    page = ui(f"/api/sessions/{s['key']}")
    assert page["session"]["key"] == s["key"]
    assert [a["key"] for a in page["artifacts"]] == [art["key"]]
    assert [x["id"] for x in page["questions"]] == [q["id"]]
    assert [p["item_id"] for p in page["proposals"]] == [rev["item_id"]]


def test_question_from_failed_rule_step_previews_inline(run_cli, svc, ui, failed):
    q = _open_question(run_cli, failed)
    sess = svc.open_session("ACME", "ACME-8", "A", "analysis")
    _in_session(svc, sess.id, q["id"])
    [question] = ui(f"/api/sessions/{sess.key}")["questions"]
    assert {(r["to_kind"], r["to_step"]) for r in question["refs"]} == {("test", 2), ("run", 2)}
    seen = {}
    for r in question["refs"]:
        params = [f"v={r['to_version']}"] if r["to_version"] else []
        params += [f"step={r['to_step']}"] if r["to_step"] else []
        seen[r["to_kind"]] = ui(f"/api/refs/preview/{r['to_kind']}/{r['to_id']}?" + "&".join(params))["preview"]
    assert seen["test"]["key"] == failed["test"] and seen["test"]["highlight"] == 2
    assert seen["test"]["steps"][1]["action"] == "Enter 0"
    run = seen["run"]
    assert (run["status"], run["expected"], run["actual"]) == ("assertion_failed", "Refused", "0 was accepted")
    assert run["screenshot"] == failed["shot"] and run["href"] == f"#/runs/{failed['run']}/step/2"


def test_other_user_answers_on_same_db(run_cli, svc, failed):
    q = _open_question(run_cli, failed)
    assert q["author"] == "tester"
    config.set_value("user.name", "second-tester")
    out = run_cli("question", "resolve", q["id"], "--resolution", "Zero is not a price")["question"]
    assert (out["status"], out["resolved_by"], out["author"]) == ("resolved", "second-tester", "tester")
    config.set_value("user.name", "tester")
    assert run_cli("question", "list", "--project", "ACME")["questions"] == []


def test_run_links_open_in_new_tab():
    found = 0
    for p in STATIC.iterdir():
        if not p.name.endswith(".mjs"):
            continue
        for m in re.finditer(r"""<a\b[^>]*href=(?:\$\{)?[`"']?[^>]*#/runs/[^>]*>""", p.read_text()):
            found += 1
            assert 'target="_blank"' in m.group(0) and 'rel="noopener"' in m.group(0), (p.name, m.group(0))
    assert found >= 1


def test_every_artifact_exports_standalone(run_cli, failed, tmp_path):
    s = run_cli("session", "init", "ACME-9", "--project", "ACME", "--flow", "A", "--mode", "analysis")["session"]
    keys = []
    kinds = ("analysis", "grooming", "test_design", "review", "coverage", "pr_check", "handoff_spec",
             "execution_report", "exploration_report", "note")
    for i, kind in enumerate(kinds):
        f = tmp_path / f"{kind}.md"
        f.write_text(f"# {kind}\n\nSee the failed run.")
        keys.append(run_cli("artifact", "save", "--project", "ACME", "--session", s["key"], "--kind", kind,
                            "--title", f"Doc {i}", "--file", f, "--ref", f"test:{failed['test']}@1",
                            "--ref", f"run:{failed['run']}#2:evidence")["artifact"]["key"])
    assert len(set(keys)) == len(kinds)
    for key in keys:
        out = run_cli("export", "md", "artifact", key, "--out", tmp_path / "out")
        text = Path(out["path"]).read_text()
        assert text.startswith("---\n") and f'key: "{key}"' in text and "## References" in text, key
        assert failed["test"] in text
        assert out["masked"] == []


def test_pass_with_linked_bugs_stays_pass(run_cli, svc, project):
    t = svc.draft_test("ACME", "Cart", "", [Step("Add", "Shown")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "staging")
    svc.record_step(run.id, 1, "passed", "ok")
    svc.finish_run(run.id, "fine", "pass", [])
    run_cli("run", "bugs", str(run.id), "add", "WEB-1")
    run_cli("run", "bugs", str(run.id), "add", "WEB-2", "--step", "1", "--note", "seen on the side")
    assert run_cli("run", "show", str(run.id))["run"]["verdict"] == "pass"
    assert [b["tracker_key"] for b in run_cli("run", "bugs", str(run.id), "list")["bugs"]] == ["WEB-1", "WEB-2"]
