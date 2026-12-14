"""Full network capture: parse the drivers' files, assign requests to steps, redact secrets."""
import json
import shutil
from pathlib import Path

import pytest

from assay import network
from assay.models import Step

FIX = Path(__file__).parent / "fixtures" / "network"


@pytest.fixture
def raw(tmp_path):
    d = tmp_path / "net"
    shutil.copytree(FIX, d)
    return d


def test_parse_list_and_detail():
    rows = network.parse_list((FIX / "step-02.txt").read_text())
    assert rows == [(2, "POST", "http://127.0.0.1:8766/api/quote", 500, "Internal Server Error"),
                    (3, "GET", "http://127.0.0.1:8766/api/missing", 404, "Not Found")]
    d = network.parse_detail((FIX / "2.txt").read_text())
    assert d["general"]["duration"] == "5ms" and d["general"]["type"] == "fetch"
    assert d["request_headers"]["content-type"] == "application/json"
    assert d["response_headers"]["server"].startswith("BaseHTTP")


def test_build_assigns_steps_and_redacts(raw):
    data = network.build(raw)
    assert data["assay_network"] == 1 and data["count"] == 2 and data["failed"] == 2
    quote, missing = data["requests"]
    assert (quote["step"], missing["step"]) == (1, 2)
    assert quote["request_headers"]["authorization"] == "[redacted, 23 chars]"
    assert missing["request_headers"]["cookie"] == "[redacted, 22 chars]"
    assert json.loads(quote["request_body"]) == {"delivery": "express", "items": [{"id": 1, "qty": 2}],
                                                 "password": "[redacted, 7 chars]"}
    assert json.loads(quote["response_body"]) == {"fee": 5.9, "token": "[redacted, 11 chars]"}
    assert "secret-token-123" not in json.dumps(data) and "hunter2" not in json.dumps(data)


def test_redact_text_tokens_and_query():
    assert "eyJ" not in network.redact_text("auth=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl here")
    assert network.redact_text("Authorization: Bearer abc.def") == "Authorization: Bearer [redacted]"
    assert network.redact_url("https://a.test/cb?code=1&token=xyz&page=2") == "https://a.test/cb?code=1&token=%5Bredacted%5D&page=2"
    big = "x" * (network.BODY_LIMIT + 10)
    assert network.redact_body(big).endswith("[truncated 10 chars]")


def test_run_network_cli_attaches_and_deletes_raw(svc, run_cli, raw):
    svc.create_project("DEMO", "Demo", {})
    t = svc.draft_test("DEMO", "t", "", [Step("a", "b")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "local")
    out = run_cli("run", "network", str(run.id), "--dir", raw)
    assert out["requests"] == 2 and out["failed"] == 2 and not raw.exists()
    [ev] = svc.get_run(run.id).evidence
    assert ev.label == "network: 2 requests, 2 failed" and ev.media_type == "application/json"
    assert json.loads(Path(ev.path).read_text())["assay_network"] == 1
    assert ev.kind == "network"


def test_subagents_cannot_read_raw_network_files(qa_home):
    from assay import agent_bindings, hooks
    agent_bindings.write("x1", {"agent_run_id": "r-x1", "agent": "explorer", "item": "ACME-12", "mode": None,
                               "project": "ACME"})  # bound, as after `assay dispatch bind`
    policy = hooks.load_policy()
    who = {"agent_id": "x1", "agent_type": "assay:explorer"}
    raw = qa_home / "tmp" / "run-1" / "net" / "2.txt"
    decide = lambda p: hooks.pre_tool_use({**p, **who}, policy, lambda: None)
    assert not decide({"tool_name": "Read", "tool_input": {"file_path": str(raw)}}).allow
    assert not decide({"tool_name": "Grep", "tool_input": {"pattern": "auth", "path": str(raw.parent)}}).allow
    for cmd in (f"cat {raw}", f"grep -i authorization {raw.parent}/*.txt", f"jq . {raw.parent}/2.response",
                f"python3 -c 'print(open(\"{raw}\").read())'"):
        assert not decide({"tool_name": "Bash", "tool_input": {"command": cmd}}).allow, cmd
    for cmd in (f"playwright-cli -s=x request 2 --filename {raw}",
                f"playwright-cli -s=x response-body 2 --filename {raw.parent}/2.response",
                f"assay run network run-1 --dir {raw.parent}"):
        assert decide({"tool_name": "Bash", "tool_input": {"command": cmd}}).allow, cmd


def test_cli_session_fetches_details_itself(svc, run_cli, raw, tmp_path, monkeypatch):
    for f in list(raw.glob("[0-9]*.*")):
        f.unlink()  # only the step lists exist; Assay must fetch the rest
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "playwright-cli"
    fake.write_text(f"""#!/bin/sh
# playwright-cli -s=SESSION <command> <index> --filename <path>
cmd="$2"; idx="$3"; out="$5"
case "$cmd" in
  request) cp "{FIX}/$idx.txt" "$out" ;;
  request-body) [ -f "{FIX}/$idx.request" ] && cp "{FIX}/$idx.request" "$out" ;;
  response-body) [ -f "{FIX}/$idx.response" ] && cp "{FIX}/$idx.response" "$out" ;;
esac
exit 0
""")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:" + __import__("os").environ["PATH"])
    svc.create_project("DEMO", "Demo", {})
    t = svc.draft_test("DEMO", "t", "", [Step("a", "b")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "local")
    out = run_cli("run", "network", str(run.id), "--dir", raw, "--cli-session", "assay-member")
    assert out["requests"] == 2
    data = json.loads(Path(svc.get_run(run.id).evidence[0].path).read_text())
    assert data["requests"][0]["request_headers"]["authorization"].startswith("[redacted")


def test_list_parser_ignores_cli_markdown_wrapper():
    text = "### Result\n" + (FIX / "step-02.txt").read_text() + "\n### Ran Playwright code\n```js\n```\n"
    assert [r[0] for r in network.parse_list(text)] == [2, 3]


def test_list_indexes_only(svc, run_cli, raw):
    svc.create_project("DEMO", "Demo", {})
    t = svc.draft_test("DEMO", "t", "", [Step("a", "b")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "local")
    out = run_cli("run", "network", str(run.id), "--dir", raw, "--list-indexes")
    assert out == {"ok": True, "indexes": [2, 3]} and raw.exists()
    assert svc.get_run(run.id).evidence == []


def _lists(tmp_path, steps):
    d = tmp_path / "gap"
    d.mkdir()
    for n, idx in steps.items():
        (d / f"step-{n:02d}.txt").write_text(
            f"1. [GET] http://127.0.0.1/a{idx} => [200] OK\n".replace("1.", f"{idx}.", 1))
    return d


def test_gap_marks_requests_uncertain(tmp_path):
    d = _lists(tmp_path, {1: 6, 2: 7, 3: 8, 4: 9, 5: 10, 8: 11})
    data = network.build(d, total_steps=8)
    *before, second = data["requests"]
    assert [r["step"] for r in before] == [1, 2, 3, 4, 5] and not any(r.get("step_uncertain") for r in before)
    assert second["step"] == 8 and second["step_uncertain"] is True and second["possible_steps"] == [6, 7, 8]
    assert data["missing_steps"] == [6, 7]


def test_missing_trailing_steps_reported(tmp_path):
    d = _lists(tmp_path, {1: 10, 2: 11})
    data = network.build(d, total_steps=4)
    assert data["missing_steps"] == [3, 4]
    assert not any(r.get("step_uncertain") for r in data["requests"])
    assert network.build(d)["missing_steps"] == []


def test_label_names_missing_ranges():
    assert network.missing_label([6, 7]) == ", steps 6–7 not captured"
    assert network.missing_label([3]) == ", step 3 not captured"
    assert network.missing_label([1, 2, 4, 6, 7]) == ", steps 1–2, 4, 6–7 not captured"
    assert network.missing_label([]) == ""


def test_run_network_cli_label_names_gaps(svc, run_cli, tmp_path):
    svc.create_project("DEMO", "Demo", {})
    t = svc.draft_test("DEMO", "t", "", [Step("a", "b"), Step("c", "d"), Step("e", "f")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "local")
    d = _lists(tmp_path, {1: 10})
    run_cli("run", "network", str(run.id), "--dir", d)
    [ev] = svc.get_run(run.id).evidence
    assert ev.label == "network: 1 requests, 0 failed, steps 2–3 not captured"


# --- Playwright MCP: one capture file for the run (bodies caught as each response arrives) ---------------------------

def _entry(ts, method="GET", url="http://app.test/api/notes", status=200, **more):
    return {"ts": ts, "method": method, "url": url, "type": "fetch", "status": status, "status_text": "OK",
            "request_headers": {"accept": "*/*"}, "response_headers": {"content-type": "application/json"},
            "mime_type": "application/json", **more}


def test_capture_assigns_requests_to_steps_by_time_and_keeps_bodies():
    from datetime import datetime, timezone
    at = lambda s: datetime(2026, 1, 1, 0, 0, s, tzinfo=timezone.utc)
    ms = lambda s: int(at(s).timestamp() * 1000)
    entries = [_entry(ms(1), url="http://app.test/api/old"),  # before this run started: a browser reused from the last run
               _entry(ms(12), "POST", "http://app.test/api/login?token=abc123456789", request_body='{"email":"o@a.test","password":"demo"}',
                      response_body='{"ok":true,"token":"s3cr3t-value"}', response_body_size=34),
               _entry(ms(25), status=400, response_body='{"error":"A note needs a title"}', response_body_size=32),
               _entry(ms(40), url="http://app.test/logo", mime_type="image/png", response_body_size=9000)]  # after the last step
    data = network.build_capture(entries, [(1, at(20)), (2, at(30))], since=at(10), total_steps=2)
    assert data["count"] == 3 and data["failed"] == 1 and data["missing_steps"] == []
    login, refused, late = data["requests"]
    assert [r["step"] for r in data["requests"]] == [1, 2, 2] and [r["index"] for r in data["requests"]] == [1, 2, 3]
    assert "abc123456789" not in login["url"]
    assert json.loads(login["request_body"])["password"].startswith("[redacted") and "o@a.test" in login["request_body"]
    assert "s3cr3t-value" not in login["response_body"]
    assert refused["response_body"] == '{"error": "A note needs a title"}'
    assert late["response_body"] is None and late["response_size"] == 9000


def test_capture_trims_a_big_body_and_says_how_big_it_was():
    big = "x" * (network.BODY_LIMIT + 500)
    data = network.build_capture([_entry(5, response_body=big, response_body_size=len(big), mime_type="text/plain"),
                                  _entry(6, response_body='{"password": "demo", "rows": "' + "y" * 50,  # cut by the browser side
                                         response_body_size=5_000_000)], [], since=None, total_steps=1)
    first, second = data["requests"]
    assert first["response_body"].startswith("x" * 100) and len(first["response_body"]) < network.BODY_LIMIT + 100
    assert "[truncated 500 chars]" in first["response_body"] and first["response_size"] == len(big)
    assert '"demo"' not in second["response_body"] and "5000000" in second["response_body"]


def test_capture_file_becomes_network_evidence(svc, run_cli, tmp_path):
    svc.create_project("DEMO", "Demo", {})
    t = svc.draft_test("DEMO", "t", "", [Step("a", "b")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "local")
    folder = tmp_path / "net"
    out = run_cli("run", "network", str(run.id), "--dir", folder, "--scripts")
    assert sorted(Path(p).name for p in out["scripts"]) == ["net-flush.js", "net-start.js"]
    assert all(Path(p).parent == folder and Path(p).is_file() for p in out["scripts"]) and svc.get_run(run.id).evidence == []
    import time
    (folder / "capture.json").write_text(json.dumps([_entry(int(time.time() * 1000) + 1000, "POST", request_body='{"title":"x"}',
                                                             response_body='{"id":7}', response_body_size=8)]))
    out = run_cli("run", "network", str(run.id), "--dir", folder)
    assert out["requests"] == 1 and not folder.exists()
    ev = svc.get_run(run.id).evidence[0]
    assert ev.label == "network: 1 requests, 0 failed"
    assert json.loads(Path(ev.path).read_text())["requests"][0]["response_body"] == '{"id": 7}'


def test_gate_lets_a_helper_agent_run_only_assays_own_capture_scripts(qa_home, tmp_path):
    from assay import agent_bindings, hooks
    agent_bindings.write("x1", {"agent_run_id": "r-x1", "agent": "test-executor", "item": "ACME-12", "mode": None,
                               "project": "ACME"})
    policy = hooks.load_policy()
    who = {"agent_id": "x1", "agent_type": "assay:test-executor"}
    tool = "mcp__plugin_playwright_playwright__browser_run_code_unsafe"
    decide = lambda ti: hooks.pre_tool_use({"tool_name": tool, "tool_input": ti, "cwd": str(tmp_path), **who}, policy,
                                           lambda: None)
    shipped = network.capture_scripts()
    assert sorted(p.name for p in shipped) == ["net-flush.js", "net-start.js"]
    for src in shipped:
        copy = tmp_path / src.name
        shutil.copy(src, copy)
        assert decide({"filename": str(copy)}).allow, src.name
        assert decide({"filename": src.name}).allow  # relative to the session's folder
        assert not decide({"filename": str(copy), "code": "async (page) => page.goto('http://evil.test')"}).allow
    assert not decide({"code": shipped[0].read_text()}).allow  # by file only: pasted code is not compared
    other = tmp_path / "other.js"
    other.write_text("async (page) => { await page.goto('http://evil.test'); }")
    assert not decide({"filename": str(other)}).allow
    edited = tmp_path / "net-start.js"
    edited.write_text(shipped[1].read_text() + "\n// changed")
    assert not decide({"filename": str(edited)}).allow
    assert not decide({"filename": str(tmp_path / "missing.js")}).allow
