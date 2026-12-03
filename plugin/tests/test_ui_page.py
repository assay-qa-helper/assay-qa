"""The UI page: static files ship in the package, load nothing remote, use real buttons, and every API call it makes
exists and answers against a seeded database. No browser runs here (agents are barred from the UI by design)."""
import hashlib
import http.client
import json
import re
import shutil
import subprocess
from importlib import resources
from pathlib import Path

import pytest

from assay.models import Step
from assay.ui import api
from assay.ui.server import UIServer

STATIC = resources.files("assay.ui").joinpath("static")
VENDOR = "vendor/htm-preact-standalone.mjs"


def _modules() -> dict[str, str]:
    """Every first-party page module (static/*.mjs), by name."""
    return {p.name: p.read_text() for p in STATIC.iterdir() if p.name.endswith(".mjs")}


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


def test_static_files_are_package_data():
    for name in ("index.html", "app.mjs", "style.css", VENDOR, "vendor/LICENSE-preact-htm.txt"):
        assert STATIC.joinpath(name).is_file(), name
    lic = STATIC.joinpath("vendor/LICENSE-preact-htm.txt").read_text()
    digest = hashlib.sha256(STATIC.joinpath(VENDOR).read_bytes()).hexdigest()
    assert digest in lic.splitlines()[0]
    assert "MIT" in lic and "Jason Miller" in lic


def test_index_loads_only_local_scripts():
    index = STATIC.joinpath("index.html").read_text()
    assert '<script type="module" src="/static/app.mjs"></script>' in index
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", index), "the page CSP forbids inline scripts"
    assert not re.search(r"\son[a-z]+\s*=", index), "no inline handlers"
    refs = re.findall(r"""\b(?:src|href)\s*=\s*["']([^"']+)""", index)
    assert refs
    for ref in refs:
        assert ref.startswith("/static/") and "http" not in ref, ref
    for name, text in _modules().items():
        assert "http://" not in text and "https://" not in text, name
        for spec in re.findall(r"""\b(?:import|from)\s*\(?\s*["']([^"']+)["']""", text):
            assert spec.startswith("./"), (name, spec)
            assert STATIC.joinpath(spec[2:]).is_file(), (name, spec)


def test_buttons_not_links():
    modules = _modules()
    for name, text in modules.items():
        assert not re.search(r"<a\b[^>]*class\s*=\s*[\"'{]?[^>]*\bbtn\b", text), name
    assert "<button" in modules["components.mjs"] and "<button" in modules["pages-tests.mjs"]


def test_modules_parse():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    for p in [*STATIC.iterdir(), STATIC.joinpath(VENDOR)]:
        if p.name.endswith(".mjs"):
            out = subprocess.run([node, "--check", str(p)], capture_output=True, text=True)
            assert out.returncode == 0, (p.name, out.stderr)


def _route_exists(method: str, path: str) -> bool:
    for pattern, _ in (api.GET_ROUTES if method == "GET" else api.POST_ROUTES):
        loose = pattern.replace(api.KEY, "([^/]+)").replace(api.ID, "([^/]+)").replace(r"(\d{1,9})", "([^/]+)")
        if re.fullmatch(loose, path):
            return True
    return False


def test_every_api_call_in_the_page_exists():
    calls = []
    for name, text in _modules().items():
        assert not re.search(r"\bfetch\(", text) or name == "api.mjs", f"{name}: call the API through api.mjs"
        for method, path in re.findall(r"\b(get|post|useFetch)\(\s*`(/api/[^`]*)`", text):
            method = "POST" if method == "post" else "GET"
            calls.append((name, method, re.sub(r"\$\{[^}]*\}", "X", path.split("?", 1)[0])))
    assert len(calls) >= 10
    for name, method, path in calls:
        assert _route_exists(method, path), (name, method, path)
    for name, text in _modules().items():  # every API path is a template literal in a call the scan above sees
        assert not re.search(r"""["']/api/""", text), name
        assert len(re.findall(r"`/api/", text)) == len(re.findall(r"\b(?:get|post|useFetch)\(\s*`/api/", text)), name


@pytest.fixture
def seeded(svc, tmp_path):
    svc.create_project("ACME", "Acme Shop", {"environments": {"staging": {"url": "https://staging.invalid"},
                                                              "local": {"url": "http://127.0.0.1:3000"}}})
    area = svc.propose_area("ACME", "Sellers")
    kb = svc.propose_knowledge("ACME", "domain_rule", "Prices", "A price is positive", [])
    t1 = svc.draft_test("ACME", "Price must be positive", "", [Step("Enter 0", "Refused"),
                                                               Step("Enter -5", "Refused", basis="observed")],
                        story_ref="ACME-41", knowledge_revision_ids=[kb.id], area_ref=area.key)
    svc.approve_test(t1.key, 1, accept_observed=True)
    svc.revise_test(t1.key, 1, title="Price must be above zero")
    t2 = svc.draft_test("ACME", "Cart total", "", [Step("Add", "Total shown")])
    s = svc.create_set("ACME", "Smoke")
    svc.add_to_set(s.key, [t1.key])
    p = svc.create_plan("ACME", "Release")
    svc.add_to_plan(p.key, [t1.key, t2.key])
    srv = UIServer(lambda: svc)
    port = srv.start()
    resp, _ = _call(port, "POST", "/login", {"key": srv.new_login_key()})
    cookie = resp.getheader("Set-Cookie").split(";", 1)[0]
    yield {"port": port, "cookie": cookie, "t1": t1.key, "t2": t2.key, "set": s.key, "plan": p.key,
           "area": area.key, "kb": kb, "tmp": str(tmp_path)}
    srv.stop()


def test_routes_render_against_seeded_db(seeded):
    port, cookie, t1 = seeded["port"], seeded["cookie"], seeded["t1"]

    def get(path):
        resp, payload = _call(port, "GET", path, cookie=cookie)
        assert resp.status == 200, (path, payload)
        body = json.loads(payload)
        assert body["ok"] is True
        return body

    resp, payload = _call(port, "GET", "/")
    assert resp.status == 200 and b"/static/app.mjs" in payload
    for name in ("app.mjs", "style.css", VENDOR):
        resp, _ = _call(port, "GET", "/static/" + name)
        assert resp.status == 200, name

    projects = get("/api/projects")
    assert projects["user"] == "tester"
    assert [(p["key"], p["name"], p["tests"]) for p in projects["projects"]] == [("ACME", "Acme Shop", 2)]
    assert {"open_executions", "approvals", "last_activity"} <= set(projects["projects"][0])

    summary = get("/api/p/ACME/summary")
    assert {"tests", "sets", "plans", "executions", "open_executions", "approvals"} <= set(summary["summary"])
    assert summary["project"] == {"key": "ACME", "name": "Acme Shop"}
    assert summary["environments"] == ["local", "staging"]

    tests = get("/api/p/ACME/tests?q=price&group=area&page=1&size=50")
    assert tests["total"] == 1 and {"total", "page", "size", "items"} <= set(tests)
    item = tests["items"][0]
    assert {"key", "title", "version", "status", "area", "sets", "plans", "marks", "last"} <= set(item)
    assert item["area"] == {"key": seeded["area"], "name": "Sellers"} and item["sets"] == [seeded["set"]]
    assert get(f"/api/p/ACME/tests?group=plan&group_key={seeded['plan']}&size=100")["total"] == 2

    groups = get("/api/p/ACME/groups?group=area&q=price")["groups"]
    assert {"key", "name", "count", "matches"} <= set(groups[0])
    assert get("/api/p/ACME/groups?group=set")["groups"][0]["key"] == seeded["set"]

    detail = get(f"/api/tests/{t1}")
    assert {"test", "versions", "sets", "plans", "marks", "area", "knowledge"} <= set(detail)
    assert detail["versions"] == [{"version": 1, "status": "approved"}, {"version": 2, "status": "draft"}]
    assert detail["area"] == {"key": seeded["area"], "name": "Sellers"}
    assert [s["basis"] for s in detail["test"]["steps"]] == ["rule", "observed"]
    assert [(k["title"], k["type"], k["status"]) for k in detail["knowledge"]] == [("Prices", "domain_rule",
                                                                                    "proposed")]
    assert get(f"/api/tests/{seeded['t2']}")["area"] is None

    assert get(f"/api/tests/{t1}/versions/1")["test"]["title"] == "Price must be positive"
    assert get(f"/api/tests/{t1}/executions")["executions"] == []
    assert [s["key"] for s in get("/api/p/ACME/sets")["sets"]] == [seeded["set"]]
    assert [p["key"] for p in get("/api/p/ACME/plans")["plans"]] == [seeded["plan"]]


def test_page_writes_answer(seeded):
    """The writes the test pages make: bulk add by keys and by filter, marks, approve with the observed confirm."""
    port, cookie, t1, t2 = seeded["port"], seeded["cookie"], seeded["t1"], seeded["t2"]

    def post(path, body):
        resp, payload = _call(port, "POST", path, body, cookie=cookie)
        return resp.status, json.loads(payload)

    status, body = post("/api/p/ACME/bulk", {"action": "add_to_set", "target": seeded["set"],
                                             "selection": {"filter": {"q": "cart", "group": "none"}}})
    assert status == 200 and body["keys"] == [t2]
    status, body = post(f"/api/tests/{t1}/mark", {"mark": "needs_change", "note": "new price rules"})
    assert status == 200 and body["marks"]["needs_change"]["note"] == "new price rules"
    status, _ = post(f"/api/tests/{t1}/approve", {"version": 2, "accept_observed": False})
    assert status == 403
    status, body = post(f"/api/tests/{t1}/approve", {"version": 2, "accept_observed": True})
    assert status == 200 and body["test"]["status"] == "approved"
    assert _call(port, "GET", "/api/projects")[0].status == 401  # no cookie: the page shows "Assay UI stopped or signed out"


def _render(seeded, steps, canned=None):
    """Render the page in node (fake DOM, no network); the canned API answers come from the real server here."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    port, cookie = seeded["port"], seeded["cookie"]
    fixtures = {"responses": dict(canned or {}), "steps": steps}
    harness = Path(__file__).parent / "ui_render" / "render.mjs"
    for _ in range(6):
        path = Path(seeded["tmp"]) / "fixtures.json"
        path.write_text(json.dumps(fixtures))
        out = subprocess.run([node, str(harness), str(STATIC), str(path)], capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr
        result = json.loads(out.stdout)
        missing = [c for c in dict.fromkeys(result["calls"]) if c not in fixtures["responses"]]
        if not missing:
            return result
        for call in missing:
            method, target = call.split(" ", 1)
            assert method == "GET", call  # these steps make no writes
            resp, payload = _call(port, "GET", target, cookie=cookie)
            assert resp.status == 200, (call, payload)
            fixtures["responses"][call] = json.loads(payload)
    raise AssertionError("the page kept asking for new API paths")


def test_pages_render_in_node(seeded):
    t1 = seeded["t1"]
    result = _render(seeded, [
        {"hash": "#/"},
        {"hash": "#/p/ACME/tests", "click": ["☐ ▾", "Select all 2 matching", "Area"]},
        {"hash": f"#/p/ACME/tests/{t1}", "click": ["Changes v1 → v2", "Executions 0", "Knowledge 1"]},
        {"hash": "#/p/ACME/sets"},
    ])
    home, tests, detail, sets = result["steps"]
    assert home["hash"] == "#/p/ACME/tests"  # one project: straight to its tests
    text = tests["text"]
    for want in ("Assay", "ACME · Acme Shop", "Tests 2", "Sets 1", "Plans 1", "Executions 0", "Approvals",
                 "tester · local", "Group by", "All tests", "Sellers", "No area", t1, "Price must be above zero",
                 "Smoke", "○ not run", "Rows 1–2 of 2", "Add to set ▾", "Add to plan ▾", "Mark obsolete",
                 "Mark needs change…", "Copy run command"):
        assert want in text, want
    assert "Select all 2 matching" in tests["clicked"][0], tests["clicked"][0]
    assert "All 2 matching selected" in tests["clicked"][1]
    d = detail["text"]
    for want in ("Price must be above zero", "v2 draft", "v1 approved", "Approve v2", "Add to set ▾", "Add to plan ▾",
                 "Mark obsolete", "Mark needs change…", "Copy run command", "Area: Sellers", "Sets: Smoke",
                 "Plans: Release", "Story: ACME-41", "observed only", "Enter -5"):
        assert want in d, want
    changes, execs, knowledge = detail["clicked"]
    assert "Compare" in changes and "Price must be positive" in changes
    assert "Not in any execution yet." in execs
    assert "A price is positive" in knowledge and "domain rule" in knowledge
    assert "not built yet" in sets["text"]


def test_page_writes_in_node(seeded):
    """Approve asks once about the observed step, then posts accept_observed; Copy run command offers the project's
    environments and copies the chat line. Writes get canned answers here; the server side is tested above."""
    t1 = seeded["t1"]
    result = _render(seeded, [
        {"hash": f"#/p/ACME/tests/{t1}", "click": ["Approve v2", "Approve anyway"]},
        {"click": ["Copy run command", "Copy"]},
        {"hash": "#/p/ACME/tests", "click": ["☐ ▾", "Select all 2 matching", "Add to plan ▾", "Add"]},
    ], canned={f"POST /api/tests/{t1}/approve": {"ok": True, "test": {}},
               "POST /api/p/ACME/bulk": {"ok": True, "applied": 2, "keys": [t1, seeded["t2"]]}})
    approve, copy, add = result["steps"]
    assert "Step 2 only describes what the app does today. Approve anyway?" in approve["clicked"][0]
    assert f"{t1} v2 approved" in approve["clicked"][1]
    headers = {"Content-Type": "application/json", "X-Assay": "1"}
    assert result["posts"] == [
        {"path": f"/api/tests/{t1}/approve", "body": {"version": 2, "accept_observed": True}, "headers": headers},
        {"path": "/api/p/ACME/bulk", "headers": headers,  # "all matching" sends the filter, not the keys
         "body": {"action": "add_to_plan", "target": seeded["plan"], "selection": {"filter": {"group": "area"}}}}]
    assert "Release" in add["clicked"][2] and "2 tests added to " + seeded["plan"] in add["clicked"][3]
    assert f"run tests {t1} on local" in copy["clicked"][0] and "Paste it into Claude Code" in copy["clicked"][0]
    assert "Copied." in copy["clicked"][1]


def _list_calls(result):
    return [c for c in result["calls"] if c.startswith("GET /api/p/ACME/tests?")]


def test_search_debounce_keeps_a_filter_chosen_meanwhile(seeded):
    """Typing, then choosing a Status within the 250 ms debounce: both apply. "All matching" does not come back
    when its filter is chosen again."""
    result = _render(seeded, [
        {"hash": "#/p/ACME/tests", "actions": [{"type": ["Search tests", "price"]}, {"choose": ["Status", "draft"]},
                                               {"wait": 400}]},
        {"actions": [{"choose": ["Status", ""]}, {"wait": 150}, {"click": "☐ ▾"}, {"wait": 100}, {"click": "Select all"},
                     {"wait": 100}, {"choose": ["Status", "approved"]}, {"wait": 150}, {"choose": ["Status", ""]},
                     {"wait": 150}]},
    ])
    first, second = result["steps"]
    calls = _list_calls(result)
    assert "GET /api/p/ACME/tests?group=area&q=price&status=draft&page=1&size=50" in calls
    assert calls.index("GET /api/p/ACME/tests?group=area&q=price&status=draft&page=1&size=50") > calls.index(
        "GET /api/p/ACME/tests?group=area&status=draft&page=1&size=50")
    assert "1 test match “price”" in first["after"]
    assert "All 1 matching selected" in second["acted"][5]
    assert "0 selected" in second["after"] and "matching selected" not in second["after"]


def test_page_is_clamped_when_the_last_page_empties(seeded):
    """After a removal empties the last page, the list moves to the new last page."""
    one = {"ok": True, "total": 51, "page": 1, "size": 50, "items": []}
    two = {"ok": True, "total": 50, "page": 2, "size": 50, "items": []}
    result = _render(seeded, [{"hash": "#/p/ACME/tests", "click": ["Next ›"], "actions": [{"wait": 200}]}], canned={
        "GET /api/p/ACME/tests?group=area&page=1&size=50": one,
        "GET /api/p/ACME/tests?group=area&page=2&size=50": two})
    calls = _list_calls(result)
    assert calls[-2:] == ["GET /api/p/ACME/tests?group=area&page=2&size=50",
                          "GET /api/p/ACME/tests?group=area&page=1&size=50"]
    assert "1 / 2" in result["steps"][0]["after"]


def test_detail_actions_wait_for_the_one_in_flight(seeded):
    """While a dialog is open (or its request runs) the detail's action buttons are disabled; closing it frees them."""
    t1 = seeded["t1"]
    result = _render(seeded, [
        {"hash": f"#/p/ACME/tests/{t1}", "actions": [{"click": "Mark obsolete"}, {"wait": 100}]},
        {"actions": [{"click": "Cancel"}, {"wait": 100}]},
    ])
    opened, closed = result["steps"]
    assert "It stays in history but is never run." in opened["after"]
    for label in ("Approve v2", "Add to set ▾", "Add to plan ▾", "Mark needs change…", "Copy run command"):
        assert label in opened["disabled"], (label, opened["disabled"])
        assert label not in closed["disabled"], label
    assert result["posts"] == []
