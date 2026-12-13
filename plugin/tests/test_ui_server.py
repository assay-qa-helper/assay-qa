"""The local web UI server: one-time login, Host/Origin/X-Assay checks, the JSON API, and `assay ui`."""
import http.client
import json
import os
import signal
import subprocess
import sys
import time

import pytest

from assay import paths
from assay.models import Step
from assay.ui.server import UIServer
from conftest import pass_step, pass_steps, start_video

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


@pytest.fixture
def ui(svc):
    srv = UIServer(lambda: svc)
    port = srv.start()
    yield srv, port
    srv.stop()


def call(port, method, path, body=None, *, host=None, cookie=None, origin=None, xassay=None, raw=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Host": host or f"127.0.0.1:{port}"}
    if cookie:
        headers["Cookie"] = cookie
    if origin:
        headers["Origin"] = origin
    if xassay:
        headers["X-Assay"] = xassay
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    if data is not None:
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=headers)
    resp = conn.getresponse()
    payload = resp.read()
    conn.close()
    return resp, payload


def js(payload):
    return json.loads(payload)


def login(srv, port, key=None):
    key = key or srv.new_login_key()
    resp, _ = call(port, "POST", "/login", {"key": key}, origin=f"http://127.0.0.1:{port}")
    assert resp.status == 204
    return resp.getheader("Set-Cookie").split(";", 1)[0]


def get(port, path, cookie, **kw):
    return call(port, "GET", path, cookie=cookie, **kw)


def post(port, path, body, cookie, **kw):
    kw.setdefault("origin", f"http://127.0.0.1:{port}")
    kw.setdefault("xassay", "1")
    return call(port, "POST", path, body, cookie=cookie, **kw)


def mk(svc, title="Owner shares", basis="rule", approve=True):
    t = svc.draft_test("ACME", title, "", [Step("Share", "Shared", basis=basis)], story_ref="ACME-1")
    return svc.approve_test(t.key, 1) if approve else t


def test_api_requires_cookie(ui, project):
    srv, port = ui
    resp, payload = get(port, "/api/projects", None)
    assert resp.status == 401 and js(payload)["ok"] is False
    resp, _ = get(port, "/api/projects", "assay_%d=forged" % port)
    assert resp.status == 401
    cookie = login(srv, port)
    resp, payload = get(port, "/api/projects", cookie)
    assert resp.status == 200 and [p["key"] for p in js(payload)["projects"]] == ["ACME"]


def test_login_cookie_flags(ui):
    srv, port = ui
    resp, _ = call(port, "POST", "/login", {"key": srv.new_login_key()}, origin=f"http://127.0.0.1:{port}")
    flags = [f.strip().lower() for f in resp.getheader("Set-Cookie").split(";")]
    assert "httponly" in flags and "samesite=strict" in flags and "path=/" in flags


def test_login_key_is_one_time(ui, project):
    srv, port = ui
    key = srv.new_login_key()
    login(srv, port, key)
    resp, payload = call(port, "POST", "/login", {"key": key}, origin=f"http://127.0.0.1:{port}")
    assert resp.status == 403 and resp.getheader("Set-Cookie") is None
    assert js(payload)["ok"] is False
    resp, _ = call(port, "POST", "/login", {"key": "made-up"}, origin=f"http://127.0.0.1:{port}")
    assert resp.status == 403
    resp, _ = call(port, "POST", "/login", {"key": srv.new_login_key()})  # no Origin: refused
    assert resp.status == 403


def test_login_page_reads_fragment(ui):
    _, port = ui
    resp, payload = call(port, "GET", "/login")
    assert resp.status == 200 and b"location.hash" in payload
    assert "script-src" in resp.getheader("Content-Security-Policy")


def test_wrong_host_refused(ui, project):
    srv, port = ui
    cookie = login(srv, port)
    resp, _ = get(port, "/api/projects", cookie, host=f"localhost:{port}")
    assert resp.status == 200
    for host in (f"evil.example:{port}", "127.0.0.1", f"127.0.0.1:{port + 1}", f"attacker.localhost:{port}"):
        resp, _ = get(port, "/api/projects", cookie, host=host)
        assert resp.status == 403, host
    resp, _ = call(port, "GET", "/", host=f"evil.example:{port}")
    assert resp.status == 403
    resp, _ = call(port, "POST", "/login", {"key": srv.new_login_key()}, host=f"evil.example:{port}",
                   origin=f"http://evil.example:{port}")
    assert resp.status == 403


def test_write_needs_origin_and_x_assay(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    body = {"name": "Smoke"}
    resp, _ = post(port, "/api/p/ACME/sets", body, cookie, origin=None)
    resp2, _ = call(port, "POST", "/api/p/ACME/sets", body, cookie=cookie, xassay="1")
    assert resp.status == resp2.status == 403
    resp, _ = post(port, "/api/p/ACME/sets", body, cookie, origin="http://evil.example")
    assert resp.status == 403
    resp, _ = post(port, "/api/p/ACME/sets", body, cookie, origin=f"http://localhost:{port}")  # Host is 127.0.0.1
    assert resp.status == 403
    resp, _ = post(port, "/api/p/ACME/sets", body, cookie, xassay="0")
    assert resp.status == 403
    resp, _ = call(port, "POST", "/api/p/ACME/sets", body, cookie=cookie, origin=f"http://127.0.0.1:{port}")
    assert resp.status == 403
    resp, _ = post(port, "/api/p/ACME/sets", body, None)
    assert resp.status == 401
    assert svc.list_sets("ACME") == []
    resp, payload = post(port, "/api/p/ACME/sets", body, cookie)
    assert resp.status == 200 and js(payload)["set"]["key"] == "ACME-S1"
    resp, _ = post(port, "/api/p/ACME/sets", None, cookie, raw=b"not json")
    assert resp.status == 400


def _approval_note(svc, key, version):
    with svc.db.connect() as conn:
        return conn.execute("""select a.note from approvals a join test_versions v on v.id = a.subject_id
                               join tests t on t.id = v.test_id where t.key = %s and v.version = %s""",
                            (key, version)).fetchone()["note"]


def test_approve_via_ui_records_note(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    plain = mk(svc, "Plain", approve=False)
    observed = mk(svc, "Observed", basis="observed", approve=False)
    resp, payload = post(port, f"/api/tests/{plain.key}/approve", {"version": 1}, cookie)
    assert resp.status == 200 and js(payload)["test"]["status"] == "approved"
    assert _approval_note(svc, plain.key, 1) == "via: ui"
    resp, payload = post(port, f"/api/tests/{observed.key}/approve", {"version": 1, "accept_observed": False}, cookie)
    assert resp.status == 403 and js(payload)["error"]["code"] == "not_approved"
    assert svc.get_test(observed.key).status == "draft"
    resp, _ = post(port, f"/api/tests/{observed.key}/approve", {"version": 1, "accept_observed": True}, cookie)
    assert resp.status == 200
    assert _approval_note(svc, observed.key, 1).startswith("via: ui")
    resp, payload = post(port, "/api/tests/ACME-T99/approve", {"version": 1}, cookie)
    assert resp.status == 404 and js(payload)["error"]["code"] == "not_found"
    resp, payload = post(port, f"/api/tests/{plain.key}/approve", {"version": "1"}, cookie)
    assert resp.status == 400


def test_cli_approval_note_unchanged(svc, project):
    t = mk(svc, "Cli", basis="observed", approve=False)
    svc.approve_test(t.key, 1, accept_observed=True)
    assert _approval_note(svc, t.key, 1) == "accept_observed"


def test_bulk_endpoint_all_matching(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    for title in ("Price list", "Price tag", "Cart"):
        mk(svc, title)
    svc.create_set("ACME", "Smoke")
    sel = {"filter": {"q": "price", "group": "none"}}
    resp, payload = post(port, "/api/p/ACME/bulk", {"action": "add_to_set", "selection": sel, "target": "ACME-S1"},
                         cookie)
    assert resp.status == 200 and js(payload)["applied"] == 2
    assert svc.get_set("ACME-S1").test_keys == ["ACME-T1", "ACME-T2"]
    resp, payload = post(port, "/api/p/ACME/bulk",
                         {"action": "add_to_set", "selection": {"keys": ["ACME-T3", "ACME-T404"]}, "target": "ACME-S1"},
                         cookie)
    assert resp.status == 404 and "ACME-T404" in js(payload)["error"]["message"]
    assert svc.get_set("ACME-S1").test_keys == ["ACME-T1", "ACME-T2"]
    resp, payload = get(port, "/api/p/ACME/tests?q=price&size=50&page=1&group=none", cookie)
    assert js(payload)["total"] == 2
    resp, _ = get(port, "/api/p/ACME/tests?size=75", cookie)
    assert resp.status == 400
    resp, payload = get(port, "/api/p/ACME/groups?group=set", cookie)
    assert [g["key"] for g in js(payload)["groups"]] == ["ACME-S1"]


def test_evidence_served_by_id_only(ui, svc, project, tmp_path):
    srv, port = ui
    cookie = login(srv, port)
    t = mk(svc)
    run = svc.start_run(t.key, 1, "local")
    f = tmp_path / "shot.png"
    f.write_bytes(PNG)
    ev = svc.add_evidence(run.id, f, "after share")
    resp, payload = get(port, f"/api/evidence/{ev.id}", cookie)
    assert resp.status == 200 and payload == PNG and resp.getheader("Content-Type") == "image/png"
    resp, _ = get(port, f"/api/evidence/{ev.id}", None)
    assert resp.status == 401
    resp, _ = get(port, "/api/evidence/00000000-0000-0000-0000-000000000000", cookie)
    assert resp.status == 404
    for bad in ("not-a-uuid", f"{ev.id}/../../secrets.yml", "..%2F..%2Fsecrets.yml", str(f)):
        resp, _ = get(port, f"/api/evidence/{bad}", cookie)
        assert resp.status in (400, 404), bad
    resp, payload = get(port, f"/api/runs/{run.id}", cookie)
    assert resp.status == 200 and js(payload)["run"]["evidence"][0]["label"] == "after share"


def _page_html_evidence(svc, tmp_path):
    t = mk(svc)
    run = svc.start_run(t.key, 1, "local")
    f = tmp_path / "page.html"
    f.write_text("<html><body><h1>Saved</h1><script>alert(1)</script></body></html>")
    return run, svc.add_evidence(run.id, f, "saved page")


def test_page_html_view_headers(ui, svc, project, tmp_path):
    srv, port = ui
    cookie = login(srv, port)
    _, ev = _page_html_evidence(svc, tmp_path)
    resp, payload = get(port, f"/api/evidence/{ev.id}/view", cookie)
    assert resp.status == 200
    assert resp.getheader("Content-Security-Policy") == (
        "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'")
    assert resp.getheader("Content-Type") == "text/html; charset=utf-8"
    assert resp.getheader("X-Content-Type-Options") == "nosniff"
    assert resp.getheader("Content-Disposition") is None and resp.getheader("Accept-Ranges") is None
    text = payload.decode()
    assert text.startswith("<p style=") and "Saved page HTML, redacted by Assay." in text.split("</p>")[0]
    assert "<h1>Saved</h1>" in text.split("</p>", 1)[1] and "alert(1)" not in text  # stored redacted
    resp, _ = get(port, f"/api/evidence/{ev.id}/view", None)
    assert resp.status == 401


def test_view_refuses_non_page_html(ui, svc, project, tmp_path):
    srv, port = ui
    cookie = login(srv, port)
    t = mk(svc)
    run = svc.start_run(t.key, 1, "local")
    shot = tmp_path / "shot.png"
    shot.write_bytes(PNG)
    log = tmp_path / "console.txt"
    log.write_text("log line")
    s = svc.add_evidence(run.id, shot, "shot")
    c = svc.add_evidence(run.id, log, "console", kind="console")
    for ev in (s, c):
        resp, payload = get(port, f"/api/evidence/{ev.id}/view", cookie)
        assert resp.status == 404 and b"not page HTML" in payload
    resp, _ = get(port, "/api/evidence/00000000-0000-0000-0000-000000000000/view", cookie)
    assert resp.status == 404


def test_legacy_null_kind_html_counts_as_page_html(ui, svc, project, tmp_path):
    srv, port = ui
    cookie = login(srv, port)
    _, ev = _page_html_evidence(svc, tmp_path)
    with svc.db.connect() as conn:
        conn.execute("update evidence set kind = null where id = %s", (ev.id,))
    resp, _ = get(port, f"/api/evidence/{ev.id}/view", cookie)
    assert resp.status == 200


def test_plain_route_still_downloads_page_html(ui, svc, project, tmp_path):
    srv, port = ui
    cookie = login(srv, port)
    _, ev = _page_html_evidence(svc, tmp_path)
    resp, _ = get(port, f"/api/evidence/{ev.id}", cookie)
    assert resp.status == 200 and resp.getheader("Content-Disposition") == "attachment"
    assert resp.getheader("Content-Security-Policy").startswith("sandbox")


def _evidence(svc, tmp_path, data=b"0123456789"):
    t = mk(svc)
    run = svc.start_run(t.key, 1, "local")
    f = tmp_path / "log.txt"
    f.write_bytes(data)
    return svc.add_evidence(run.id, f, "log").id


def _range(port, path, cookie, rng):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Host": f"127.0.0.1:{port}", "Cookie": cookie}
    if rng:
        headers["Range"] = rng
    conn.request("GET", path, headers=headers)
    resp = conn.getresponse()
    payload = resp.read()
    conn.close()
    return resp, payload


@pytest.mark.parametrize("rng,status,body,crange", [
    (None, 200, b"0123456789", None),
    ("bytes=2-5", 206, b"2345", "bytes 2-5/10"),
    ("bytes=7-", 206, b"789", "bytes 7-9/10"),
    ("bytes=-3", 206, b"789", "bytes 7-9/10"),
    ("bytes=5-99", 206, b"56789", "bytes 5-9/10"),
    ("bytes=10-", 416, b"", "bytes */10"),
    ("bytes=-0", 416, b"", "bytes */10"),
    ("bytes=5-2", 416, b"", "bytes */10"),
    ("bytes=0-1,4-5", 200, b"0123456789", None),
    ("items=0-1", 200, b"0123456789", None),
])
def test_evidence_byte_ranges(ui, svc, project, tmp_path, rng, status, body, crange):
    srv, port = ui
    cookie = login(srv, port)
    eid = _evidence(svc, tmp_path)
    resp, payload = _range(port, f"/api/evidence/{eid}", cookie, rng)
    assert resp.status == status
    if status != 416:
        assert payload == body
    assert resp.getheader("Content-Range") == crange
    assert resp.getheader("Accept-Ranges") == "bytes"
    assert resp.getheader("X-Content-Type-Options") == "nosniff"
    assert "sandbox" in resp.getheader("Content-Security-Policy")
    if status == 206:
        assert resp.getheader("Content-Length") == str(len(body))


def test_evidence_outside_store_refused(ui, svc, project, tmp_path):
    srv, port = ui
    cookie = login(srv, port)
    t = mk(svc)
    run = svc.start_run(t.key, 1, "local")
    f = tmp_path / "shot.png"
    f.write_bytes(PNG)
    ev = svc.add_evidence(run.id, f, "after share")
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"SECRET")
    with svc.db.connect() as conn:  # the stored path is never read for serving
        conn.execute("update evidence set path = %s where id = %s", (str(outside), ev.id))
    resp, body = get(port, f"/api/evidence/{ev.id}", cookie)
    assert resp.status == 200 and body != b"SECRET" and body == PNG


def test_agent_written_evidence_cannot_script_the_ui(ui, svc, project, tmp_path):
    srv, port = ui
    cookie = login(srv, port)
    t = mk(svc)
    run = svc.start_run(t.key, 1, "local")
    f = tmp_path / "page.html"
    f.write_text("<script>fetch('/api/tests/ACME-T1/approve', {method: 'POST'})</script>")
    ev = svc.add_evidence(run.id, f, "saved page")
    resp, _ = get(port, f"/api/evidence/{ev.id}", cookie)
    assert resp.status == 200
    assert resp.getheader("Content-Security-Policy").startswith("sandbox")
    assert resp.getheader("Content-Disposition") == "attachment"
    assert resp.getheader("X-Content-Type-Options") == "nosniff"


def test_static_only_from_package(ui):
    _, port = ui
    resp, payload = call(port, "GET", "/")
    assert resp.status == 200 and b"<html" in payload.lower()
    for bad in ("/static/../server.py", "/static/..%2Fserver.py", "/static/%2e%2e/server.py", "/static//etc/passwd",
                "/static/../../ui/server.py", "/static/", "/static/nope.js", "/server.py"):
        resp, _ = call(port, "GET", bad)
        assert resp.status == 404, bad
    resp, payload = call(port, "GET", "/static/index.html")
    assert resp.status == 200


def test_read_routes(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    t = mk(svc)
    svc.revise_test(t.key, 1, title="Owner shares twice")
    s = svc.create_set("ACME", "Smoke")
    svc.add_to_set(s.key, [t.key])
    p = svc.create_plan("ACME", "Release")
    svc.add_to_plan(p.key, [t.key])
    item = svc.propose_knowledge("ACME", "domain_rule", "Sharing", "Owners share", [])
    question = svc.open_question("ACME", "Who may share?")
    body = js(get(port, f"/api/tests/{t.key}", cookie)[1])
    assert body["test"]["version"] == 2
    assert body["versions"] == [{"version": 1, "status": "approved"}, {"version": 2, "status": "draft"}]
    assert body["sets"] == [s.key] and body["plans"] == [p.key]
    assert body["marks"] == {"obsolete": False, "needs_change": None}
    assert js(get(port, f"/api/tests/{t.key}/versions/1", cookie)[1])["test"]["title"] == "Owner shares"
    assert get(port, f"/api/tests/{t.key}/versions/9", cookie)[0].status == 404
    assert get(port, f"/api/tests/{t.key}/versions/x", cookie)[0].status == 404
    assert js(get(port, f"/api/tests/{t.key}/executions", cookie)[1])["executions"] == []
    assert js(get(port, "/api/p/ACME/summary", cookie)[1])["summary"]["tests"] == 1
    assert [x["key"] for x in js(get(port, "/api/p/ACME/sets", cookie)[1])["sets"]] == [s.key]
    assert js(get(port, f"/api/sets/{s.key}", cookie)[1])["set"]["test_keys"] == [t.key]
    assert [x["key"] for x in js(get(port, "/api/p/ACME/plans", cookie)[1])["plans"]] == [p.key]
    plan = js(get(port, f"/api/plans/{p.key}", cookie)[1])
    assert plan["plan"]["key"] == p.key and plan["standing"][0]["verdict"] == "not_run" and plan["history"] == []
    assert js(get(port, "/api/p/ACME/executions", cookie)[1])["executions"] == []
    assert get(port, "/api/executions/ACME-E9", cookie)[0].status == 404
    inbox = js(get(port, "/api/p/ACME/approvals", cookie)[1])
    assert [x["key"] for x in inbox["tests"]] == [t.key] and len(inbox["knowledge"]) == 1
    assert get(port, "/api/p/NOPE/summary", cookie)[0].status == 404
    assert get(port, "/api/nothing", cookie)[0].status == 404
    # knowledge and questions from the inbox
    resp, payload = post(port, f"/api/knowledge/{item.item_id}/confirm", {"base_version": 1}, cookie)
    assert resp.status == 200 and js(payload)["knowledge"]["status"] == "confirmed"
    resp, _ = post(port, f"/api/knowledge/{item.item_id}/dispute", {"base_version": 1}, cookie)
    assert resp.status == 409
    resp, payload = post(port, f"/api/questions/{question.id}/answer", {"resolution": "Owners only"}, cookie)
    assert resp.status == 200 and js(payload)["question"]["status"] == "resolved"


def test_write_routes(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    area = svc.propose_area("ACME", "Cart")
    t = svc.draft_test("ACME", "Add", "", [Step("a", "b")], story_ref="ACME-1", area_ref=area.key)
    svc.approve_test(t.key, 1)
    ok = lambda r: (r[0].status, js(r[1]))  # noqa: E731
    st, b = ok(post(port, f"/api/tests/{t.key}/mark", {"mark": "needs_change", "note": "wording"}, cookie))
    assert st == 200 and b["marks"]["needs_change"]["note"] == "wording"
    st, b = ok(post(port, f"/api/tests/{t.key}/mark", {"mark": "clear_needs_change"}, cookie))
    assert b["marks"]["needs_change"] is None
    assert ok(post(port, f"/api/tests/{t.key}/mark", {"mark": "obsolete"}, cookie))[1]["marks"]["obsolete"] is True
    assert ok(post(port, f"/api/tests/{t.key}/mark", {"mark": "restore"}, cookie))[1]["marks"]["obsolete"] is False
    assert ok(post(port, f"/api/tests/{t.key}/mark", {"mark": "approve"}, cookie))[0] == 400
    st, b = ok(post(port, "/api/p/ACME/sets/suggested", {"area_keys": [area.key]}, cookie))
    assert st == 200 and b["sets"][0]["test_keys"] == [t.key] and b["sets"][0]["name"] == "Cart"
    set_key = b["sets"][0]["key"]
    assert ok(post(port, f"/api/sets/{set_key}/rename", {"name": "Cart smoke"}, cookie))[1]["set"]["name"] == "Cart smoke"
    assert ok(post(port, f"/api/sets/{set_key}/archive", {}, cookie))[1]["set"]["archived"] is True
    st, b = ok(post(port, "/api/p/ACME/plans", {"name": "Release", "links": [{"key": "ACME-1", "kind": "story"}]},
                    cookie))
    assert st == 200 and b["plan"]["links"] == [{"key": "ACME-1", "kind": "story"}]
    plan_key = b["plan"]["key"]
    assert ok(post(port, f"/api/plans/{plan_key}/rename", {"name": "R2"}, cookie))[1]["plan"]["name"] == "R2"
    assert len(ok(post(port, f"/api/plans/{plan_key}/link", {"key": "ACME-2", "kind": "bug"}, cookie))[1]["plan"]["links"]) == 2
    assert len(ok(post(port, f"/api/plans/{plan_key}/unlink", {"key": "ACME-2"}, cookie))[1]["plan"]["links"]) == 1
    assert ok(post(port, "/api/p/ACME/sets/suggested", {"area_keys": "x"}, cookie))[0] == 400


def test_no_route_runs_tests(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    for path in ("/api/p/ACME/executions", "/api/executions/ACME-E1/rerun", "/api/runs", "/api/tests/ACME-T1/run"):
        assert post(port, path, {}, cookie)[0].status == 404, path
    assert call(port, "PUT", "/api/p/ACME/sets", {}, cookie=cookie)[0].status in (404, 405)


def test_no_control_routes_and_instance_grants_nothing(ui, svc):
    srv, port = ui
    for path in ("/control/login-key", "/control/stop"):
        assert call(port, "POST", path)[0].status == 404, path
    resp, payload = call(port, "GET", "/instance")
    assert resp.status == 200 and js(payload)["instance"] == srv.instance and len(srv.instance) == 32
    assert call(port, "GET", "/api/projects", cookie=f"assay_{port}={srv.instance}")[0].status == 401
    assert call(port, "GET", "/instance", host=f"evil.example:{port}")[0].status == 403


# ---- `assay ui` ----

@pytest.fixture
def opened(monkeypatch):
    import webbrowser

    urls = []
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: urls.append(url) or True)
    return urls


def _ui_json():
    return json.loads(paths.ui_state_file().read_text())


def _alive(pid):
    try:
        os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.fixture
def stop_ui():
    yield
    f = paths.ui_state_file()
    if f.exists():
        pid = json.loads(f.read_text())["pid"]
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def test_ui_command_prints_no_key(run_cli, project, opened, capsys, stop_ui):
    out = run_cli("ui", "--project", "ACME")
    st = _ui_json()
    assert out == {"ok": True, "url": f"http://127.0.0.1:{st['port']}/", "running": True}
    assert len(opened) == 1
    url = opened[0]
    assert url.startswith(f"http://127.0.0.1:{st['port']}/login?project=ACME#")
    key = url.split("#", 1)[1]
    assert len(key) >= 32
    assert key not in json.dumps(out)
    assert oct(paths.ui_state_file().stat().st_mode & 0o777) == "0o600"
    assert set(st) == {"port", "pid", "instance"}
    ps = subprocess.run(["ps", "-p", str(st["pid"]), "-o", "command="], capture_output=True, text=True).stdout
    assert "assay.ui.server" in ps and key not in ps  # never in the server's argv
    for f in paths.home().rglob("*"):
        if f.is_file() and f.stat().st_size < 10_000_000:
            assert key.encode() not in f.read_bytes(), f
    # the key works once, from the browser
    resp, _ = call(st["port"], "POST", "/login", {"key": key}, origin=f"http://127.0.0.1:{st['port']}")
    assert resp.status == 204
    cookie = resp.getheader("Set-Cookie").split(";", 1)[0]
    resp, payload = get(st["port"], "/api/projects", cookie)  # the detached server reaches the configured database
    assert resp.status == 200 and [p["key"] for p in js(payload)["projects"]] == ["ACME"]


def test_ui_without_a_browser_says_so_and_still_hides_the_key(run_cli, project, monkeypatch, stop_ui):
    import webbrowser

    urls = []
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: urls.append(url) or False)
    out = run_cli("ui")
    st = _ui_json()
    assert out == {"ok": True, "url": f"http://127.0.0.1:{st['port']}/", "running": True, "opened": False,
                   "hint": "No browser could be opened; run assay ui on a machine with a browser"}
    assert urls[0].split("#", 1)[1] not in json.dumps(out)


def test_second_ui_replaces_server_and_old_session_ends(run_cli, project, opened, stop_ui):
    run_cli("ui")
    first = _ui_json()
    old_key = opened[0].split("#", 1)[1]
    origin = f"http://127.0.0.1:{first['port']}"
    resp, _ = call(first["port"], "POST", "/login", {"key": old_key}, origin=origin)
    old_cookie = resp.getheader("Set-Cookie").split(";", 1)[0]
    run_cli("ui")
    second = _ui_json()
    assert second["pid"] != first["pid"] and second["instance"] != first["instance"]
    for _ in range(50):
        if not _alive(first["pid"]):
            break
        time.sleep(0.1)
    assert not _alive(first["pid"])
    assert len(opened) == 2 and opened[0] != opened[1]
    assert opened[1].startswith(f"http://127.0.0.1:{second['port']}/login#")
    resp, _ = get(second["port"], "/api/projects", old_cookie)
    assert resp.status == 401
    new_key = opened[1].split("#", 1)[1]
    resp, _ = call(second["port"], "POST", "/login", {"key": new_key}, origin=f"http://127.0.0.1:{second['port']}")
    assert resp.status == 204


def test_ui_never_signals_a_pid_that_is_not_its_server(run_cli, project, opened, stop_ui):
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        f = paths.ui_state_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"port": 1, "pid": other.pid, "instance": "x" * 32}))
        run_cli("ui")
        assert other.poll() is None  # a recycled pid is left alone
        assert _ui_json()["pid"] != other.pid
    finally:
        other.kill()
        other.wait()


def test_stale_ui_json_is_replaced(run_cli, project, opened, stop_ui):
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    f = paths.ui_state_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"port": 1, "pid": dead.pid, "instance": "old"}))
    run_cli("ui")
    st = _ui_json()
    assert st["pid"] != dead.pid and st["instance"] != "old" and st["port"] != 1
    assert _alive(st["pid"])
    assert opened[0].startswith(f"http://127.0.0.1:{st['port']}/login#")


def test_ui_stop(run_cli, project, opened):
    run_cli("ui")
    st = _ui_json()
    out = run_cli("ui", "--stop")
    assert out["ok"] is True and out["running"] is False
    assert not paths.ui_state_file().exists()
    for _ in range(50):
        if not _alive(st["pid"]):
            break
        time.sleep(0.1)
    assert not _alive(st["pid"])
    assert run_cli("ui", "--stop")["running"] is False  # nothing running: still fine


def test_session_expires_when_idle(ui, project, monkeypatch):
    from assay.ui import server as server_mod

    srv, port = ui
    cookie = login(srv, port)
    now = server_mod._now()
    monkeypatch.setattr(server_mod, "_now", lambda: now + server_mod.SESSION_IDLE_SECONDS - 60)
    assert get(port, "/api/projects", cookie)[0].status == 200  # use refreshes the session
    monkeypatch.setattr(server_mod, "_now", lambda: now + 2 * server_mod.SESSION_IDLE_SECONDS - 120)
    assert get(port, "/api/projects", cookie)[0].status == 200
    monkeypatch.setattr(server_mod, "_now", lambda: now + 4 * server_mod.SESSION_IDLE_SECONDS)
    assert get(port, "/api/projects", cookie)[0].status == 401
    monkeypatch.setattr(server_mod, "_now", lambda: now)
    assert get(port, "/api/projects", cookie)[0].status == 401  # an expired session is gone for good


def test_content_length_must_be_ascii_digits(ui, project):
    srv, port = ui
    cookie = login(srv, port)
    for bad in ("\u0661\u0662", "+5", "1e3", "999999999"):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.putrequest("POST", "/api/p/ACME/sets", skip_host=True)
        conn.putheader("Host", f"127.0.0.1:{port}")
        conn.putheader("Cookie", cookie)
        conn.putheader("Origin", f"http://127.0.0.1:{port}")
        conn.putheader("X-Assay", "1")
        conn.putheader("Content-Length", bad.encode("utf-8"))
        conn.endheaders()
        resp = conn.getresponse()
        assert resp.status in (400, 413), bad
        conn.close()


def test_evidence_media_type_is_sanitised(ui, svc, project, tmp_path):
    srv, port = ui
    cookie = login(srv, port)
    t = mk(svc)
    run = svc.start_run(t.key, 1, "local")
    f = tmp_path / "shot.png"
    f.write_bytes(PNG)
    ev = svc.add_evidence(run.id, f, "after share")
    with svc.db.connect() as conn:
        conn.execute("update evidence set media_type = %s where id = %s", ("text/html; x=\"y\"", ev.id))
    resp, _ = get(port, f"/api/evidence/{ev.id}", cookie)
    assert resp.status == 200 and resp.getheader("Content-Type") == "application/octet-stream"
    assert resp.getheader("Content-Disposition") == "attachment"


def test_ui_files_are_private(run_cli, project, opened, stop_ui):
    run_cli("ui")
    assert oct(paths.ui_state_file().stat().st_mode & 0o777) == "0o600"
    assert oct((paths.home() / "state" / "ui.log").stat().st_mode & 0o777) == "0o600"
    assert [p.name for p in paths.ui_state_file().parent.iterdir() if p.name.startswith(".ui")] == []


def test_ui_json_temp_never_follows_a_symlink(run_cli, project, opened, stop_ui, monkeypatch, tmp_path):
    from assay.cli import ui as ui_cli

    target = tmp_path / "victim"
    target.write_text("keep")
    monkeypatch.setattr(ui_cli.secrets, "token_hex", lambda n=8: "fixed")
    link = paths.ui_state_file().with_name(".ui.json.fixed.tmp")
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)
    with pytest.raises(OSError):
        ui_cli._write_state({"port": 1, "pid": 1, "instance": "c"})
    assert target.read_text() == "keep"


# ---- areas ----

def _area_world(svc):
    cart = svc.propose_area("ACME", "Cart")
    sell = svc.propose_area("ACME", "Sellers")
    t1, t2 = mk(svc, "Add item"), mk(svc, "List item")
    svc.add_test_areas(t1.key, [cart.key])
    svc.add_test_areas(t2.key, [cart.key, sell.key])
    return cart, sell, t1, t2


def test_area_read_routes(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    cart, sell, t1, t2 = _area_world(svc)
    mk(svc, "Loose")
    svc.retire_area(sell.key, sell.version)
    body = js(get(port, "/api/p/ACME/areas", cookie)[1])
    assert [(a["key"], a["name"], a["parent"], a["status"], a["policy"], a["tests"], a["version"])
            for a in body["areas"]] == [(cart.key, "Cart", None, "proposed", "look", 2, 1)]
    assert body["no_area"] == 1 and body["retired"] == 1
    body = js(get(port, "/api/p/ACME/areas?include_retired=true", cookie)[1])
    assert [a["key"] for a in body["areas"]] == [cart.key, sell.key]
    assert get(port, "/api/p/ACME/areas?include_retired=maybe", cookie)[0].status == 400
    assert get(port, "/api/p/NOPE/areas", cookie)[0].status == 404
    d = js(get(port, f"/api/areas/{cart.key}", cookie)[1])
    assert d["area"]["key"] == cart.key and d["tests"] == 2 and d["pages"] == [] and d["knowledge"] == []
    assert {"suggestions", "children"} <= set(d)
    assert get(port, "/api/areas/ACME-A99", cookie)[0].status == 404
    tests = js(get(port, f"/api/p/ACME/tests?group=area&group_key={sell.key}", cookie)[1])
    assert [i["key"] for i in tests["items"]] == [t2.key]
    assert [a["key"] for a in tests["items"][0]["areas"]] == [cart.key, sell.key]
    sub = svc.propose_area("ACME", "Cart totals", parent=cart.key)
    t3 = mk(svc, "Totals")
    svc.add_test_areas(t3.key, [sub.key])
    url = f"/api/p/ACME/tests?group=area&group_key={cart.key}"
    assert js(get(port, url, cookie)[1])["total"] == 2
    assert js(get(port, url + "&include_sub_areas=true", cookie)[1])["total"] == 3
    detail = js(get(port, f"/api/tests/{t2.key}", cookie)[1])
    assert [a["key"] for a in detail["areas"]] == [cart.key, sell.key]
    s = svc.suggest_area(t1.key, sub.key, None, "checks the total")
    sugs = js(get(port, "/api/p/ACME/area-suggestions", cookie)[1])["suggestions"]
    assert [(x["id"], x["test_key"], x["area"]) for x in sugs] == [(str(s.id), t1.key, sub.key)]
    assert js(get(port, "/api/p/ACME/area-suggestions?status=dismissed", cookie)[1])["suggestions"] == []
    inbox = js(get(port, "/api/p/ACME/approvals", cookie)[1])
    assert [a["key"] for a in inbox["areas"]] == [cart.key, sub.key] and len(inbox["area_suggestions"]) == 1


def test_area_write_routes(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    cart, sell, t1, t2 = _area_world(svc)
    ok = lambda r: (r[0].status, js(r[1]))  # noqa: E731
    st, b = ok(post(port, "/api/p/ACME/areas", {"name": "Checkout", "description": "Pay", "parent": cart.key}, cookie))
    assert st == 200 and b["area"]["name"] == "Checkout" and b["area"]["parent_key"] == cart.key
    # an area the person creates in the UI is their decision: confirmed at once, via: ui
    assert (b["area"]["status"], b["area"]["version"], b["area"]["note"]) == ("confirmed", 1, "via: ui")
    co = b["area"]["key"]
    assert ok(post(port, "/api/p/ACME/areas", {"name": " "}, cookie))[0] == 400
    st, b = ok(post(port, f"/api/areas/{co}/rename", {"name": "Checkout flow", "base_version": 1}, cookie))
    assert st == 200 and b["area"]["name"] == "Checkout flow" and b["area"]["description"] == "Pay"
    assert ok(post(port, f"/api/areas/{co}/rename", {"name": "X", "base_version": 1}, cookie))[0] == 409
    st, b = ok(post(port, f"/api/areas/{co}/move", {"parent": None, "base_version": 2}, cookie))
    assert st == 200 and b["area"]["parent_key"] is None
    st, b = ok(post(port, f"/api/areas/{co}/move", {"parent": sell.key, "base_version": 3}, cookie))
    assert b["area"]["parent_key"] == sell.key
    # an area cannot move under itself or below itself
    assert ok(post(port, f"/api/areas/{sell.key}/move", {"parent": co, "base_version": 1}, cookie))[0] == 400
    assert ok(post(port, f"/api/areas/{co}/move", {"parent": co, "base_version": 4}, cookie))[0] == 400
    st, b = ok(post(port, f"/api/areas/{co}/confirm", {"base_version": 4}, cookie))
    assert st == 200 and b["area"]["status"] == "confirmed"
    st, b = ok(post(port, f"/api/areas/{co}/policy", {"policy": "submit_safe", "base_version": 5}, cookie))
    assert st == 200 and b["area"]["action_policy"] == "submit_safe"
    assert ok(post(port, f"/api/areas/{co}/policy", {"policy": "everything", "base_version": 6}, cookie))[0] == 400
    st, b = ok(post(port, f"/api/areas/{co}/exclusions", {"exclusions": ["Never press Pay"], "base_version": 6},
                    cookie))
    assert st == 200 and b["area"]["exclusions"] == ["Never press Pay"]
    assert ok(post(port, f"/api/areas/{co}/exclusions", {"exclusions": "Pay", "base_version": 7}, cookie))[0] == 400
    # test membership: add and remove in one call, no new version
    st, b = ok(post(port, f"/api/tests/{t1.key}/areas", {"add": [sell.key], "remove": [cart.key]}, cookie))
    assert st == 200 and [a["key"] for a in b["areas"]] == [sell.key]
    assert svc.get_test(t1.key).version == 1
    st, _ = ok(post(port, f"/api/tests/{t1.key}/areas", {"add": [co], "remove": [cart.key]}, cookie))
    assert st == 400 and [a["key"] for a in svc.test_areas(t1.key)] == [sell.key]  # all or nothing
    assert ok(post(port, f"/api/tests/{t1.key}/areas", {}, cookie))[0] == 400
    assert ok(post(port, f"/api/tests/{t1.key}/areas", {"add": "x"}, cookie))[0] == 400
    # bulk through /bulk
    st, b = ok(post(port, "/api/p/ACME/bulk", {"action": "move_area", "selection": {"keys": [t2.key]},
                                                "target": {"from": cart.key, "to": co}}, cookie))
    assert st == 200 and b["applied"] == 1 and [a["key"] for a in svc.test_areas(t2.key)] == [sell.key, co]
    st, b = ok(post(port, "/api/p/ACME/bulk", {"action": "add_area", "selection": {"keys": [t1.key]},
                                                "target": cart.key}, cookie))
    assert st == 200 and b["applied"] == 1
    # merge and retire
    st, b = ok(post(port, f"/api/areas/{co}/merge", {"into": sell.key, "base_version": 7}, cookie))
    assert st == 200 and b["area"]["status"] == "retired" and b["area"]["merged_into"] == sell.key
    assert [a["key"] for a in svc.test_areas(t2.key)] == [sell.key]
    # a merged area is history: confirming it would revive it
    st, b = ok(post(port, f"/api/areas/{co}/confirm", {"base_version": 8}, cookie))
    assert st == 400 and "retired" in b["error"]["message"]
    assert svc.get_area(co).status == "retired"
    st, b = ok(post(port, f"/api/areas/{cart.key}/retire", {"base_version": 1}, cookie))
    assert st == 200 and b["area"]["status"] == "retired"
    assert ok(post(port, f"/api/areas/{cart.key}/retire", {"base_version": "2"}, cookie))[0] == 400
    # suggestions
    s1 = svc.suggest_area(t2.key, None, "Coupons", "applies a coupon")
    s2 = svc.suggest_area(t1.key, sell.key, None, "lists an item")
    st, b = ok(post(port, f"/api/area-suggestions/{s1.id}/accept", {}, cookie))
    assert st == 200 and b["suggestion"]["status"] == "accepted"
    assert [a["name"] for a in svc.test_areas(t2.key)] == ["Sellers", "Coupons"]
    st, b = ok(post(port, f"/api/area-suggestions/{s2.id}/dismiss", {}, cookie))
    assert st == 200 and b["suggestion"]["status"] == "dismissed"
    assert ok(post(port, f"/api/area-suggestions/{s2.id}/accept", {}, cookie))[0] == 400


def test_area_decisions_need_x_assay(ui, svc, project):
    """Every new area write goes through the write checks: without X-Assay it is refused and nothing changes."""
    srv, port = ui
    cookie = login(srv, port)
    cart, sell, t1, t2 = _area_world(svc)
    s = svc.suggest_area(t1.key, sell.key, None, "lists an item")
    writes = [("/api/p/ACME/areas", {"name": "Checkout"}),
              (f"/api/areas/{cart.key}/rename", {"name": "Basket", "base_version": 1}),
              (f"/api/areas/{cart.key}/move", {"parent": sell.key, "base_version": 1}),
              (f"/api/areas/{cart.key}/merge", {"into": sell.key, "base_version": 1}),
              (f"/api/areas/{cart.key}/retire", {"base_version": 1}),
              (f"/api/areas/{cart.key}/confirm", {"base_version": 1}),
              (f"/api/areas/{cart.key}/policy", {"policy": "all", "base_version": 1}),
              (f"/api/areas/{cart.key}/exclusions", {"exclusions": ["Pay"], "base_version": 1}),
              (f"/api/tests/{t1.key}/areas", {"add": [sell.key]}),
              (f"/api/area-suggestions/{s.id}/accept", {}),
              (f"/api/area-suggestions/{s.id}/dismiss", {}),
              ("/api/p/ACME/bulk", {"action": "add_area", "selection": {"keys": [t1.key]}, "target": sell.key})]
    for path, body in writes:
        resp, _ = call(port, "POST", path, body, cookie=cookie, origin=f"http://127.0.0.1:{port}")
        assert resp.status == 403, path
        resp, _ = post(port, path, body, cookie, origin="http://evil.example")
        assert resp.status == 403, path
        resp, _ = post(port, path, body, None)
        assert resp.status == 401, path
    assert [(a.key, a.version) for a in svc.list_areas("ACME")] == [(cart.key, 1), (sell.key, 1)]
    assert [a["key"] for a in svc.test_areas(t1.key)] == [cart.key]
    assert svc.list_area_suggestions("ACME")[0].status == "open"


def test_ui_area_decisions_record_via_ui(ui, svc, project):
    """Confirm, policy and exclusions record via: ui on the area revision; accept and dismiss on the suggestion."""
    srv, port = ui
    cookie = login(srv, port)
    cart, sell, t1, t2 = _area_world(svc)
    for path, body in ((f"/api/areas/{cart.key}/confirm", {"base_version": 1}),
                       (f"/api/areas/{cart.key}/policy", {"policy": "submit_safe", "base_version": 2}),
                       (f"/api/areas/{cart.key}/exclusions", {"exclusions": ["Pay"], "base_version": 3})):
        resp, payload = post(port, path, body, cookie)
        assert resp.status == 200 and js(payload)["area"]["note"] == "via: ui", path
    resp, payload = post(port, f"/api/areas/{sell.key}/rename", {"name": "Sellers page", "base_version": 1}, cookie)
    assert js(payload)["area"]["note"] is None  # organising is not a decision
    with svc.db.connect() as conn:
        notes = [r["note"] for r in conn.execute(
            """select r.note from area_revisions r join areas a on a.id = r.area_id where a.key = %s
               order by r.version""", (cart.key,))]
    assert notes == [None, "via: ui", "via: ui", "via: ui"]
    assert svc.confirm_area(sell.key, 2).note is None  # the CLI leaves it empty
    s1 = svc.suggest_area(t1.key, sell.key, None, "lists an item")
    s2 = svc.suggest_area(t1.key, None, "Coupons", "applies a coupon")
    assert js(post(port, f"/api/area-suggestions/{s1.id}/accept", {}, cookie)[1])["suggestion"]["decision_note"] == "via: ui"
    assert js(post(port, f"/api/area-suggestions/{s2.id}/dismiss", {}, cookie)[1])["suggestion"]["decision_note"] == "via: ui"
    assert {s.decision_note for s in svc.list_area_suggestions("ACME", "all")} == {"via: ui"}


def test_failed_start_reports_exit_code_and_log_tail(monkeypatch):
    """When the server process dies before announcing its port, the error says why (exit code, log tail)."""
    from assay.cli import ui as ui_cli
    from assay.errors import Unavailable

    real_popen = subprocess.Popen

    def broken(args, **kw):
        return real_popen([sys.executable, "-c",
                           "import sys; sys.stderr.write('boom: cannot bind\\n'); sys.exit(3)"], **kw)

    monkeypatch.setattr(ui_cli.subprocess, "Popen", broken)
    with pytest.raises(Unavailable) as e:
        ui_cli._spawn(0, "k" * 40)
    msg = str(e.value)
    assert "exit code 3" in msg and "boom: cannot bind" in msg and "k" * 40 not in msg


def test_server_start_skips_slow_hostname_lookup(monkeypatch):
    """HTTPServer.server_bind calls socket.getfqdn, which can take 30 s+ on some macOS hosts; the UI never needs it."""
    import socket

    def hang(*a, **k):
        raise AssertionError("getfqdn must not be called")

    monkeypatch.setattr(socket, "getfqdn", hang)
    srv = UIServer(lambda: None, 0)
    try:
        assert srv.start() > 0
    finally:
        srv.stop()


def test_ui_bug_link_routes(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    t = mk(svc)
    run = svc.start_run(t.key, 1, "local")
    pass_step(svc, run.id, 1, "the notebook was shared")
    svc.finish_run(run.id, "Shared", "pass")
    path = f"/api/runs/{run.id}/bugs"
    resp, payload = post(port, path, {"add": ["WEB-1", "https://x.atlassian.net/browse/WEB-2"], "step": 1,
                                      "note": "after login"}, cookie)
    body = js(payload)
    assert resp.status == 200 and [r["created"] for r in body["results"]] == [True, True]
    assert [(b["tracker_key"], b["step"], b["note"]) for b in body["linked_bugs"]] == [
        ("WEB-1", 1, "after login"), ("WEB-2", 1, "after login")]
    resp, payload = post(port, path, {"add": ["WEB-1", "nonsense"]}, cookie)
    assert resp.status == 400 and "nonsense" in js(payload)["error"]["message"]
    resp, _ = post(port, path, {"add": ["WEB-9"], "step": 9}, cookie)
    assert resp.status == 400
    resp, _ = post(port, path, {"add": []}, cookie)
    assert resp.status == 400
    resp, _ = call(port, "POST", path, {"add": ["WEB-3"]}, cookie=cookie)  # no X-Assay: refused
    assert resp.status in (400, 403)
    page = js(get(port, f"/api/runs/{run.id}", cookie)[1])
    assert [b["tracker_key"] for b in page["linked_bugs"]] == ["WEB-1", "WEB-2"]
    assert page["run"]["verdict"] == "pass"
    resp, payload = post(port, path + "/remove", {"bug": "WEB-1"}, cookie)
    assert resp.status == 200 and js(payload)["removed"] is True
    assert [b["tracker_key"] for b in js(payload)["linked_bugs"]] == ["WEB-2"]
    resp, _ = post(port, path + "/remove", {}, cookie)
    assert resp.status == 400


def _question_in_session(svc, db, text="Is zero allowed?"):
    s = svc.open_session("ACME", "ACME-7", "A", "analysis")
    qn = svc.open_question("ACME", text)
    with db.connect() as conn:
        conn.execute("update questions set session_id = %s where id = %s", (s.id, qn.id))
    return s, qn


def _sources(db):
    with db.connect() as conn:
        return conn.execute("select * from sources where kind = 'interview_answer'").fetchall()


def test_sessions_api_list_and_page(ui, svc, project, db):
    srv, port = ui
    cookie = login(srv, port)
    s, qn = _question_in_session(svc, db)
    done = svc.open_session("ACME", "ACME-8", "A", "analysis")
    svc.close_session(done.key)
    rows = js(get(port, "/api/p/ACME/sessions", cookie)[1])["sessions"]
    assert [r["key"] for r in rows] == [s.key]
    assert rows[0]["display_status"] == "Waiting" and rows[0]["waiting"]["open_questions"] == 1
    assert rows[0]["created_by"] == "tester" and rows[0]["last_activity"]
    assert {r["key"] for r in js(get(port, "/api/p/ACME/sessions?status=Done", cookie)[1])["sessions"]} == {done.key}
    assert get(port, "/api/p/ACME/sessions?status=Bogus", cookie)[0].status == 400
    page = js(get(port, f"/api/sessions/{s.key}", cookie)[1])
    assert [x["id"] for x in page["questions"]] == [str(qn.id)]


def test_answer_records_source_and_resolves(ui, svc, project, db):
    srv, port = ui
    cookie = login(srv, port)
    s, qn = _question_in_session(svc, db)
    resp, payload = post(port, f"/api/questions/{qn.id}/answer", {"resolution": "Zero is refused"}, cookie)
    assert resp.status == 200
    got = js(payload)["question"]
    assert got["status"] == "resolved" and got["resolution"] == "Zero is refused" and got["resolved_by"] == "tester"
    [src] = _sources(db)
    assert src["title"] == "Is zero allowed?" and src["content"] == "Q: Is zero allowed?\n\nA: Zero is refused"
    assert src["origin"].startswith("ui: tester, ") and src["session_id"] == s.id
    refs = js(get(port, f"/api/refs/question/{qn.id}", cookie)[1])
    assert [(r["rel"], r["to_kind"], r["to_id"]) for r in refs["from"]] == [("evidence", "source", str(src["id"]))]
    q2 = svc.open_question("ACME", "Another?")
    resp, _ = post(port, f"/api/questions/{q2.id}/answer", {"resolution": "No", "record": False}, cookie)
    assert resp.status == 200 and len(_sources(db)) == 1


def test_second_answer_conflicts_without_side_effects(ui, svc, project, db):
    srv, port = ui
    cookie = login(srv, port)
    _, qn = _question_in_session(svc, db)
    assert post(port, f"/api/questions/{qn.id}/answer", {"resolution": "First"}, cookie)[0].status == 200
    resp, payload = post(port, f"/api/questions/{qn.id}/answer", {"resolution": "Second"}, cookie)
    assert resp.status == 409 and "already resolved" in js(payload)["error"]["message"]
    assert len(_sources(db)) == 1
    assert svc.list_questions("ACME", "all")[0].resolution == "First"


def test_another_user_answers_from_ui(svc, project, db):
    from assay.service import Service

    _, qn = _question_in_session(svc, db)
    svc2 = Service.for_local_user(db, "other")
    srv = UIServer(lambda: svc2)
    port = srv.start()
    try:
        cookie = login(srv, port)
        resp, payload = post(port, f"/api/questions/{qn.id}/answer", {"resolution": "Yes"}, cookie)
        assert resp.status == 200 and js(payload)["question"]["resolved_by"] == "other"
        assert _sources(db)[0]["origin"].startswith("ui: other, ")
    finally:
        srv.stop()


def test_session_gate_artifact_close_cancel_writes(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    s = svc.open_session("ACME", "ACME-7", "A", "analysis")
    art, _ = svc.save_artifact("ACME", session=s.key, kind="analysis", title="Analysis", body_md="Body")
    resp, payload = post(port, f"/api/sessions/{s.key}/gates/analysis/approve", {"note": "looks right"}, cookie)
    assert resp.status == 200 and js(payload)["gate"]["note"] == "looks right"
    resp, _ = post(port, f"/api/sessions/{s.key}/gates/analysis/approve", {}, cookie)
    assert resp.status == 200 and svc.gate_status(s.key)["analysis"].note == "via: ui"
    resp, payload = post(port, f"/api/artifacts/{art.key}/approve", {"version": 1}, cookie)
    assert resp.status == 200 and js(payload)["artifact"]["approved_version"] == 1
    assert post(port, f"/api/artifacts/{art.key}/approve", {"version": 5}, cookie)[0].status == 404
    resp, payload = post(port, f"/api/sessions/{s.key}/close", {}, cookie)
    assert resp.status == 200 and js(payload)["session"]["display_status"] == "Done"
    assert post(port, f"/api/sessions/{s.key}/close", {}, cookie)[0].status == 400
    s2 = svc.open_session("ACME", "ACME-9", "A", "analysis")
    resp, payload = post(port, f"/api/sessions/{s2.key}/cancel", {}, cookie)
    assert resp.status == 200 and js(payload)["session"]["display_status"] == "Cancelled"


def test_session_writes_need_x_assay(ui, svc, project, db):
    srv, port = ui
    cookie = login(srv, port)
    s, qn = _question_in_session(svc, db)
    art, _ = svc.save_artifact("ACME", session=s.key, kind="analysis", title="Analysis", body_md="Body")
    for path, body in ((f"/api/sessions/{s.key}/close", {}), (f"/api/sessions/{s.key}/cancel", {}),
                       (f"/api/sessions/{s.key}/gates/analysis/approve", {}),
                       (f"/api/artifacts/{art.key}/approve", {"version": 1}),
                       (f"/api/questions/{qn.id}/answer", {"resolution": "x"})):
        resp, _ = call(port, "POST", path, body, cookie=cookie, origin=f"http://127.0.0.1:{port}")
        assert resp.status == 403, path
    assert svc.get_session(s.key).lifecycle == "open" and svc.gate_status(s.key) == {}
    assert svc.list_questions("ACME")[0].status == "open" and _sources(db) == []


def test_artifact_page_api_versions_and_summary_count(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    s = svc.open_session("ACME", "ACME-7", "A", "analysis")
    art, _ = svc.save_artifact("ACME", session=s.key, kind="review", title="Review", body_md="One",
                               data={"findings": [{"id": "F1", "text": "x"}]})
    svc.save_artifact("ACME", artifact=art.key, title="Review", body_md="Two")
    page = js(get(port, f"/api/artifacts/{art.key}", cookie)[1])
    assert page["version"]["version"] == 2 and page["version"]["body_md"] == "Two"
    assert [(h["version"], h["status"]) for h in page["history"]] == [(1, "draft"), (2, "draft")]
    assert page["artifact"]["session"] == s.key and page["refs"] == {"from": [], "to": []}
    assert js(get(port, f"/api/artifacts/{art.key}?v=1", cookie)[1])["version"]["body_md"] == "One"
    assert get(port, f"/api/artifacts/{art.key}?v=9", cookie)[0].status == 404
    assert js(get(port, "/api/p/ACME/summary", cookie)[1])["summary"]["sessions"] == 1
    svc.close_session(s.key)
    assert js(get(port, "/api/p/ACME/summary", cookie)[1])["summary"]["sessions"] == 0


# ---- approve from an execution or a trial round ----

def _staging(svc):
    p = svc.get_project("ACME")
    svc.update_project_settings("ACME", p.settings_version, {"environments": {"staging": "https://staging.app.local"}})


def _draft_execution(svc, *specs):
    """An execution of tests, each (title, how): "pass", "fail" or "void". Their versions are made drafts again (an
    execution pins approved versions; this is the state the approval has to cope with) and run."""
    _staging(svc)
    keys = [mk(svc, title).key for title, _ in specs]
    e = svc.start_execution("ACME", keys, "staging")["execution"]
    svc.approve_gate(e.key, "execution")
    for key, (_, how) in zip(keys, specs):
        r = svc.start_run(key, 1, "staging", execution=e.key)
        if how == "fail":
            svc.finish_run(r.id, "bad", "fail", ["x"])
        else:
            pass_steps(svc, r.id)
            svc.finish_run(r.id, "ok", "pass")
        if how == "void":
            svc.void_run(r.id, "wrong environment")
    with svc.db.connect() as conn:
        conn.execute("delete from approvals where subject_kind = 'test_version' and subject_id in (select v.id "
                     "from test_versions v join tests t on t.id = v.test_id where t.key = any(%s))", (keys,))
        conn.execute("update test_versions set status = 'draft' where test_id in "
                     "(select id from tests where key = any(%s))", (keys,))
    return e.key, keys


def _from_runs(port, cookie, source, keys, **kw):
    resp, payload = post(port, "/api/p/ACME/approve-from-runs", {"source": source, "tests": keys}, cookie, **kw)
    return resp.status, js(payload)


def test_approve_from_execution_approves_passed_drafts(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    source, (a, b) = _draft_execution(svc, ("Alpha", "pass"), ("Beta", "pass"))
    status, out = _from_runs(port, cookie, source, [a, b])
    assert status == 200
    assert out["approved"] == [{"test": a, "version": 1}, {"test": b, "version": 1}] and out["skipped"] == []
    assert svc.get_test(a).status == "approved" and svc.get_test(b).status == "approved"


def test_approve_skips_newer_version(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    source, (a, b) = _draft_execution(svc, ("Alpha", "pass"), ("Beta", "pass"))
    svc.revise_test(a, 1, title="Alpha, reworded")
    status, out = _from_runs(port, cookie, source, [a, b])
    assert out["skipped"] == [{"test": a, "reason": "a newer version exists (v2)"}]
    assert out["approved"] == [{"test": b, "version": 1}]
    assert svc.get_test(a, 1).status == "draft" and svc.get_test(a).status == "draft"


def test_approve_skips_failed_and_voided(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    source, (ok, bad, gone) = _draft_execution(svc, ("Alpha", "pass"), ("Beta", "fail"), ("Gamma", "void"))
    status, out = _from_runs(port, cookie, source, [ok, bad, gone, "ACME-T99"])
    assert out["approved"] == [{"test": ok, "version": 1}]
    assert out["skipped"] == [{"test": bad, "reason": "run did not pass"}, {"test": gone, "reason": "voided run"},
                              {"test": "ACME-T99", "reason": f"not part of {source}"}]
    assert svc.get_test(bad).status == "draft" and svc.get_test(gone).status == "draft"


def test_approve_skips_already_approved(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    source, (a, b) = _draft_execution(svc, ("Alpha", "pass"), ("Beta", "pass"))
    svc.approve_test(a, 1)
    status, out = _from_runs(port, cookie, source, [a, b])
    assert out["skipped"] == [{"test": a, "reason": "already approved"}]
    assert out["approved"] == [{"test": b, "version": 1}]
    status, again = _from_runs(port, cookie, source, [b])  # a second click approves nothing twice
    assert (again["approved"], again["skipped"]) == ([], [{"test": b, "reason": "already approved"}])


def test_approve_skips_observed_steps_with_their_message(ui, svc, project):
    srv, port = ui
    _staging(svc)
    cookie = login(srv, port)
    t = mk(svc, "Seen", basis="observed", approve=False)
    svc.skip_test_reviews([t.key])
    rnd = svc.start_trial_round("ACME", "staging", [t.key])["key"]
    r = svc.start_run(t.key, 1, "staging", kind="trial", trial_round=rnd)
    pass_steps(svc, r.id)
    svc.finish_run(r.id, "ok", "runnable")
    status, out = _from_runs(port, cookie, rnd, [t.key])
    assert out["approved"] == [] and "observed" in out["skipped"][0]["reason"]
    assert svc.get_test(t.key).status == "draft"


def test_approve_from_trial_round_runnable(ui, svc, project):
    srv, port = ui
    _staging(svc)
    cookie = login(srv, port)
    ok, mismatch, untried = (mk(svc, n, approve=False) for n in ("Alpha", "Beta", "Gamma"))
    svc.skip_test_reviews([ok.key, mismatch.key, untried.key])
    rnd = svc.start_trial_round("ACME", "staging", [ok.key, mismatch.key, untried.key])["key"]
    r = svc.start_run(ok.key, 1, "staging", kind="trial", trial_round=rnd)
    pass_steps(svc, r.id)
    svc.finish_run(r.id, "ok", "runnable")
    r = svc.start_run(mismatch.key, 1, "staging", kind="trial", trial_round=rnd)
    svc.finish_run(r.id, "other", "mismatch")
    status, out = _from_runs(port, cookie, rnd, [ok.key, mismatch.key, untried.key])
    assert status == 200 and out["approved"] == [{"test": ok.key, "version": 1}]
    assert out["skipped"] == [{"test": mismatch.key, "reason": "run did not pass"},
                              {"test": untried.key, "reason": "run did not pass"}]
    assert _approval_note(svc, ok.key, 1) == f"via: ui, from {rnd}"


def test_approve_note_names_source(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    source, (a,) = _draft_execution(svc, ("Alpha", "pass"))
    _from_runs(port, cookie, source, [a])
    assert _approval_note(svc, a, 1) == f"via: ui, from {source}"


def test_approve_from_runs_needs_x_assay(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    source, (a,) = _draft_execution(svc, ("Alpha", "pass"))
    body = {"source": source, "tests": [a]}
    resp, _ = call(port, "POST", "/api/p/ACME/approve-from-runs", body, cookie=cookie, origin=f"http://127.0.0.1:{port}")
    assert resp.status == 403
    assert _from_runs(port, cookie, source, [a], xassay="0")[0] == 403
    assert _from_runs(port, cookie, source, [a], origin="http://evil.example")[0] == 403
    assert svc.get_test(a).status == "draft"
    assert _from_runs(port, cookie, source, [])[0] == 400
    assert _from_runs(port, cookie, "ACME-E99", [a])[0] == 404


def _pending(svc, body="Owners and editors can share"):
    from assay.models import Citation
    src = svc.add_source("ACME", "observation", "Notes", "The owner can share notes", "https://app.local")
    rev = svc.propose_knowledge("ACME", "domain_rule", "Share rule", "Owners share", [Citation(src.id, "owner can share")])
    svc.revise_knowledge(rev.item_id, 1, status="confirmed")
    svc.revise_knowledge(rev.item_id, 2, body=body)
    return str(rev.item_id)


def test_accept_reject_routes_need_post_guard(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    iid = _pending(svc)
    path = f"/api/knowledge/{iid}/proposals/3/accept"
    resp, _ = call(port, "POST", path, {}, cookie=cookie, origin=f"http://127.0.0.1:{port}")
    assert resp.status == 403
    assert svc.knowledge_history(iid)[-1].decided_at is None
    resp, payload = post(port, path, {"note": "looks right"}, cookie)
    assert resp.status == 200 and js(payload)["knowledge"]["status"] == "confirmed"
    h = svc.knowledge_history(iid)
    assert h[2].decided_at and h[2].decision_note == "looks right" and h[3].body == "Owners and editors can share"
    iid2 = _pending(svc, "Another")
    rpath = f"/api/knowledge/{iid2}/proposals/3/reject"
    assert call(port, "POST", rpath, {"reason": "no"}, cookie=cookie, origin=f"http://127.0.0.1:{port}")[0].status == 403
    assert post(port, rpath, {}, cookie)[0].status == 400  # a reason is needed
    resp, _ = post(port, rpath, {"reason": "no"}, cookie)
    assert resp.status == 200
    last = svc.knowledge_history(iid2)[2]
    assert last.status == "disputed" and last.decision_note == "no"
    # the default note says it came from the UI
    iid3 = _pending(svc, "Third")
    post(port, f"/api/knowledge/{iid3}/proposals/3/accept", {}, cookie)
    assert svc.knowledge_history(iid3)[2].decision_note == "via: ui"


def test_planned_proposal_fields_and_routes(ui, svc, project):
    from assay.models import Citation
    from assay.ui import queries as q
    srv, port = ui
    cookie = login(srv, port)
    iid = _pending(svc)
    svc.reject_proposal(iid, 3, "replace")
    svc.revise_knowledge(iid, 2, body="Planned wording", planned_for="ACME-9", planned_when="flag x")
    p = q.knowledge_detail(svc, iid)["proposals"][0]
    assert (p["planned_for"], p["planned_when"], p["approved_planned"]) == ("ACME-9", "flag x", False)
    assert p["label"] == "Planned for ACME-9"
    path = f"/api/knowledge/{iid}/proposals/4"
    resp, payload = post(port, path + "/accept", {"planned": True}, cookie)
    assert resp.status == 200 and js(payload)["knowledge"]["status"] == "confirmed"
    p = q.knowledge_detail(svc, iid)["proposals"][0]
    assert p["approved_planned"] is True and p["label"] == "Approved, planned for ACME-9"
    assert q.knowledge_detail(svc, iid)["item"]["version"] == 2
    resp, _ = post(port, path + "/activate", {}, cookie)
    assert resp.status == 200
    d = q.knowledge_detail(svc, iid)
    assert d["item"]["body"] == "Planned wording" and d["proposals"] == []


def test_from_sessions_and_confirm_many_routes(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    svc.open_session("ACME", "ACME-1", "A", "analysis")
    iid = _pending(svc)
    svc.revise_knowledge(iid, 2, body="Session wording", session="ACME-W1")
    resp, payload = get(port, "/api/p/ACME/knowledge/from-sessions", cookie)
    assert resp.status == 200
    prop = js(payload)["sessions"][0]["proposals"]
    assert any(x["item_id"] == iid for x in prop)
    items = [{"item_id": x["item_id"], "version": x["version"]} for x in prop if x["item_id"] == iid][:1]
    path = "/api/p/ACME/knowledge/confirm-many"
    assert call(port, "POST", path, {"items": items}, cookie=cookie, origin=f"http://127.0.0.1:{port}")[0].status == 403
    assert post(port, path, {"items": []}, cookie)[0].status == 400
    resp, payload = post(port, path, {"items": items}, cookie)
    assert resp.status == 200 and js(payload)["confirmed"][0]["status"] == "confirmed"
    assert post(port, path, {"items": items}, cookie)[0].status == 409


def test_confirm_many_refuses_other_project(ui, svc, project):
    srv, port = ui
    cookie = login(srv, port)
    svc.create_project("OTHER", "Other", {})
    iid = _pending(svc)
    items = [{"item_id": iid, "version": 3}]
    resp, _ = post(port, "/api/p/OTHER/knowledge/confirm-many", {"items": items}, cookie)
    assert resp.status == 400
    assert svc.knowledge_history(iid)[-1].version == 3 and svc.knowledge_history(iid)[-1].decided_at is None


def test_api_db_status(ui, project):
    srv, port = ui
    cookie = login(srv, port)
    resp, payload = get(port, "/api/db", cookie)
    body = js(payload)
    assert resp.status == 200 and body["mode"] == "local" and body["size_bytes"] > 0
    assert "password" not in payload.decode().lower()


def _kb_marked(svc):
    svc.create_project("ACME", "Acme", {})
    a = svc.propose_knowledge("ACME", "domain_rule", "Price positive", "A price is positive", [])
    b = svc.propose_knowledge("ACME", "domain_rule", "Price above zero", "A price is above zero", [])
    return a, b, svc.add_pair_mark("ACME", "knowledge", a.item_id, b.item_id, "same rule")


def test_dismiss_route_requires_header(ui, svc):
    srv, port = ui
    _, _, mark = _kb_marked(svc)
    cookie = login(srv, port)
    for route in ("dismiss", "close"):
        resp, _ = post(port, f"/api/marks/{mark['id']}/{route}", {"note": "x"}, cookie, xassay="")
        assert resp.status == 403
        resp, _ = post(port, f"/api/marks/{mark['id']}/{route}", {"note": "x"}, cookie, origin="http://evil.invalid")
        assert resp.status == 403
    assert svc.show_pair_mark(mark["id"])["status"] == "open"
    resp, payload = get(port, f"/api/marks/{mark['id']}", cookie)
    assert resp.status == 200 and js(payload)["mark"]["status"] == "open"
    resp, _ = post(port, f"/api/marks/{mark['id']}/dismiss", {"note": ""}, cookie)
    assert resp.status == 400  # a decision needs its note
    resp, payload = post(port, f"/api/marks/{mark['id']}/dismiss", {"note": "different rules"}, cookie)
    assert resp.status == 200 and js(payload)["mark"]["status"] == "dismissed"
    resp, _ = post(port, f"/api/marks/{mark['id']}/close", {"note": "again"}, cookie)
    assert resp.status == 400  # no longer open


def test_retire_route_closes_marks(ui, svc):
    srv, port = ui
    a, b, mark = _kb_marked(svc)
    cookie = login(srv, port)
    resp, _ = post(port, f"/api/knowledge/{a.item_id}/retire", {"into": str(b.item_id), "note": "dup"}, cookie,
                   xassay="")
    assert resp.status == 403
    resp, payload = post(port, f"/api/knowledge/{a.item_id}/retire", {"into": str(b.item_id), "note": "dup"}, cookie)
    assert resp.status == 200
    body = js(payload)
    assert body["closed_marks"] == 1 and body["into"] == str(b.item_id)
    assert svc.show_pair_mark(mark["id"])["status"] == "closed"
    resp, payload = get(port, f"/api/knowledge/{a.item_id}", cookie)
    assert js(payload)["item"]["retired_into"] == str(b.item_id)


def test_projects_archived_toggle_route(ui, svc):
    srv, port = ui
    svc.create_project("ACME", "Acme", {})
    svc.create_project("OLD", "Old", {})
    svc.archive_project("OLD", "done")
    cookie = login(srv, port)
    assert [p["key"] for p in js(get(port, "/api/projects", cookie)[1])["projects"]] == ["ACME"]
    shown = js(get(port, "/api/projects?archived=1", cookie)[1])["projects"]
    assert [p["key"] for p in shown] == ["ACME", "OLD"]
    summary = js(get(port, "/api/p/OLD/summary", cookie)[1])["project"]
    assert summary["archived_at"] and summary["archive_note"] == "done"


def test_api_db_report(ui, project):
    srv, port = ui
    cookie = login(srv, port)
    resp, payload = get(port, "/api/db/report", cookie)
    body = js(payload)
    assert resp.status == 200 and [p["key"] for p in body["projects"]["here"]] == ["ACME"]
    assert body["projects"]["left"] == [] and body["suggestions"] == [] and body["active_project_missing"] is False


# --- Windows: no selectors on pipes, no os.fchmod before Python 3.13 -------------------------------------------------

def test_read_line_reads_first_line():
    from assay.cli import ui as ui_cli

    proc = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdout.write('4321 abc\\nrest'); sys.stdout.flush()"],
                            stdout=subprocess.PIPE)
    try:
        assert ui_cli._read_line(proc.stdout, 10) == b"4321 abc\n"
    finally:
        proc.wait()


def test_read_line_timeout_returns_partial():
    from assay.cli import ui as ui_cli

    proc = subprocess.Popen([sys.executable, "-c", "import sys, time; sys.stdout.write('12'); sys.stdout.flush(); "
                             "time.sleep(5)"], stdout=subprocess.PIPE)
    try:
        started = time.monotonic()
        assert ui_cli._read_line(proc.stdout, 0.5) == b"12"
        assert time.monotonic() - started < 3
    finally:
        proc.kill()
        proc.wait()


def test_spawn_does_not_use_selectors_or_require_fchmod():
    from pathlib import Path

    from assay.cli import ui as ui_cli

    src = Path(ui_cli.__file__).read_text(encoding="utf-8")
    assert "selectors" not in src
    assert 'hasattr(os, "fchmod")' in src
