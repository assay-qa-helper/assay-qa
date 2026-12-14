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

from conftest import pass_step, pass_steps, start_video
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
        loose = (pattern.replace(api.KEY, "([^/]+)").replace(api.ID, "([^/]+)").replace(r"(\d{1,9})", "([^/]+)").replace(r"(\d+)", "([^/]+)")
                 .replace("([a-z][a-z0-9_]*)", "([^/]+)"))  # a gate name
        if re.fullmatch(loose, path):
            return True
    return False


def test_every_api_call_in_the_page_exists():
    calls = []
    for name, text in _modules().items():
        assert not re.search(r"\bfetch\(", text) or name == "api.mjs", f"{name}: call the API through api.mjs"
        for method, path in re.findall(r"\b(get|post|useFetch|getText|fileUrl)\(\s*`(/api/[^`]*)`", text):
            method = "POST" if method == "post" else "GET"
            calls.append((name, method, re.sub(r"\$\{[^}]*\}", "X", path.split("?", 1)[0])))
    assert len(calls) >= 30
    assert {(m, p) for _, m, p in calls} >= {("GET", "/api/evidence/X"), ("GET", "/api/runs/X"),
                                              ("GET", "/api/p/X/sets/suggested"), ("POST", "/api/questions/X/answer")}
    assert {(m, p) for _, m, p in calls} >= {  # the Areas tab, area chips and the area approvals
        ("GET", "/api/p/X/areas"), ("GET", "/api/areas/X"), ("POST", "/api/p/X/areas"),
        *(("POST", f"/api/areas/X/{verb}") for verb in ("rename", "move", "merge", "retire", "confirm", "policy",
                                                         "exclusions")),
        ("POST", "/api/tests/X/areas"), ("POST", "/api/area-suggestions/X/accept"),
        ("POST", "/api/area-suggestions/X/dismiss")}
    for name, method, path in calls:
        assert _route_exists(method, path), (name, method, path)
    for name, text in _modules().items():  # every API path is a template literal in a call the scan above sees
        assert not re.search(r"""["']/api/""", text), name
        assert len(re.findall(r"`/api/", text)) == len(
            re.findall(r"\b(?:get|post|useFetch|getText|fileUrl)\(\s*`/api/", text)), name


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
    assert summary["project"] == {"key": "ACME", "name": "Acme Shop", "archived_at": None, "archive_note": None}
    assert summary["environments"] == ["local", "staging"]

    tests = get("/api/p/ACME/tests?q=price&group=area&page=1&size=50")
    assert tests["total"] == 1 and {"total", "page", "size", "items"} <= set(tests)
    item = tests["items"][0]
    assert {"key", "title", "version", "status", "areas", "sets", "plans", "marks", "last"} <= set(item)
    assert "area" not in item  # the page reads `areas`
    assert item["areas"] == [{"key": seeded["area"], "name": "Sellers", "status": "proposed"}]
    assert item["sets"] == [seeded["set"]]
    assert get(f"/api/p/ACME/tests?group=plan&group_key={seeded['plan']}&size=100")["total"] == 2

    groups = get("/api/p/ACME/groups?group=area&q=price")["groups"]
    assert {"key", "name", "count", "matches"} <= set(groups[0])
    assert get("/api/p/ACME/groups?group=set")["groups"][0]["key"] == seeded["set"]

    detail = get(f"/api/tests/{t1}")
    assert {"test", "versions", "sets", "plans", "marks", "areas", "knowledge"} <= set(detail)
    assert "area" not in detail
    assert detail["versions"] == [{"version": 1, "status": "approved"}, {"version": 2, "status": "draft"}]
    assert detail["areas"] == [{"key": seeded["area"], "name": "Sellers", "status": "proposed"}]
    assert [s["basis"] for s in detail["test"]["steps"]] == ["rule", "observed"]
    assert [(k["title"], k["type"], k["status"]) for k in detail["knowledge"]] == [("Prices", "domain_rule",
                                                                                    "proposed")]
    assert get(f"/api/tests/{seeded['t2']}")["areas"] == []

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


def _render(seeded, steps, canned=None, storage_throws=False, storage=None):
    """Render the page in node (fake DOM, no network); the canned API answers come from the real server here."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    port, cookie = seeded["port"], seeded["cookie"]
    fixtures = {"responses": dict(canned or {}), "steps": steps, "storage_throws": storage_throws, "storage": storage or {}}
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
            evidence = target.startswith("/api/evidence/")  # a file, not JSON-wrapped: kept as text
            fixtures["responses"][call] = payload.decode() if evidence else json.loads(payload)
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
                 "tester", "DB: local", "Group by", "All tests", "Sellers", "No area", t1, "Price must be above zero",
                 "Smoke", "○ not run", "Rows 1–2 of 2", "Add to set ▾", "Add to plan ▾", "Mark obsolete",
                 "Mark needs change…", "Copy run command"):
        assert want in text, want
    assert "Select all 2 matching" in tests["clicked"][0], tests["clicked"][0]
    assert "All 2 matching selected" in tests["clicked"][1]
    d = detail["text"]
    for want in ("Price must be above zero", "v2 draft", "v1 approved", "Approve v2", "Add to set ▾", "Add to plan ▾",
                 "Mark obsolete", "Mark needs change…", "Copy run command", "Areas: Sellers", "Sets: Smoke",
                 "Plans: Release", "Story: ACME-41", "observed only", "Enter -5"):
        assert want in d, want
    changes, execs, knowledge = detail["clicked"]
    assert "Compare" in changes and "Price must be positive" in changes
    assert "Not in any execution yet." in execs
    assert "A price is positive" in knowledge and "domain rule" in knowledge
    assert "Smoke" in sets["text"] and "New set" in sets["text"]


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


def test_picked_tests_do_not_carry_over_to_another_group_or_filter(seeded):
    """Ticked tests belong to the filter they were ticked in: changing the group or a filter clears them."""
    t1 = seeded["t1"]
    result = _render(seeded, [
        {"hash": "#/p/ACME/tests", "actions": [{"check": f"Select {t1}"}, {"wait": 100}, {"click": "Set"},
                                               {"wait": 150}]},
        {"actions": [{"check": f"Select {t1}"}, {"wait": 100}, {"choose": ["Status", "approved"]}, {"wait": 150}]},
    ])
    first, second = result["steps"]
    assert "1 selected" in first["acted"][1]
    assert "0 selected" in first["after"]
    assert "Mark obsolete" in first["disabled"] and "Copy run command" in first["disabled"]
    assert "1 selected" in second["acted"][1]
    assert "0 selected" in second["after"]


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


# ---- Task 6: sets, plans, executions with evidence, approvals ----

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
                    "0000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")
NETWORK = {"assay_network": 1, "requests": [
    {"method": "POST", "url": "https://staging.invalid/api/price?id=7", "status": 500, "step": 2, "duration": "40ms",
     "request_headers": {"content-type": "application/json"}, "request_body": "{\"price\": 0}",
     "response_headers": {}, "response_body": "{\"error\": \"boom\"}"},
    {"method": "GET", "url": "https://staging.invalid/listing", "status": 200, "step": 1}]}


@pytest.fixture
def full(seeded, svc):
    """The seeded project plus: a third (approved) test in the plan, an open question, a plan round E1 where T1 fails
    with a screenshot, console and network evidence, T1 v2 approved, and the rerun E2 where T1 v2 passes."""
    tmp = Path(seeded["tmp"])
    t1, plan = seeded["t1"], seeded["plan"]
    t3 = svc.draft_test("ACME", "Login works", "", [Step("Log in", "Home shown")])
    svc.approve_test(t3.key, 1)
    svc.add_to_plan(plan, [t3.key])
    question = svc.open_question("ACME", "Can a seller set price 0 for giveaways?")
    e1 = svc.start_execution("ACME", [plan], "staging")["execution"]
    svc.approve_gate(e1.key, "execution")
    run = svc.start_run(t1, 1, "staging", execution=e1.key)
    (tmp / "step1.png").write_bytes(PNG)
    (tmp / "console.txt").write_text("Error: price rejected by server\n")
    (tmp / "network.json").write_text(json.dumps(NETWORK))
    shot = svc.add_evidence(run.id, tmp / "step1.png", "step 1: the edit form")
    console = svc.add_evidence(run.id, tmp / "console.txt", "console errors")
    svc.add_evidence(run.id, tmp / "network.json", "network")
    svc.finish_run(run.id, "Price 0 was saved", "fail", ["price 0 saved without a message"])
    ok = svc.start_run(t3.key, 1, "staging", execution=e1.key, method="manual")
    pass_steps(svc, ok.id)
    svc.finish_run(ok.id, "Home shown", "pass")
    svc.finish_execution(e1.key)
    svc.approve_test(t1, 2, accept_observed=True)
    e2 = svc.rerun_execution(e1.key)["execution"]
    svc.approve_gate(e2.key, "execution")
    rerun = svc.start_run(t1, 2, "staging", execution=e2.key, method="manual")
    pass_steps(svc, rerun.id)
    svc.finish_run(rerun.id, "Refused", "pass")
    svc.finish_execution(e2.key)
    return {**seeded, "t3": t3.key, "question": str(question.id), "e1": e1.key, "e2": e2.key, "run": str(run.id),
            "rerun": str(rerun.id), "shot": str(shot.id), "console": str(console.id)}


def _getter(seeded):
    def get(path):
        resp, payload = _call(seeded["port"], "GET", path, cookie=seeded["cookie"])
        assert resp.status == 200, (path, payload)
        body = json.loads(payload)
        assert body["ok"] is True
        return body
    return get


def test_routes_render_against_seeded_db_part2(full):
    get = _getter(full)
    t1, t2, t3, plan, s = full["t1"], full["t2"], full["t3"], full["plan"], full["set"]

    sets = get("/api/p/ACME/sets")["sets"]
    assert [(x["key"], x["name"], x["test_keys"], x["description"]) for x in sets] == [(s, "Smoke", [t1], "")]
    assert get(f"/api/sets/{s}")["set"]["test_keys"] == [t1]
    suggested = get("/api/p/ACME/sets/suggested")["suggestions"]
    assert [(x["area_key"], x["name"], x["test_keys"]) for x in suggested] == [(full["area"], "Sellers", [t1])]

    plans = get("/api/p/ACME/plans")["plans"]
    assert [x["key"] for x in plans] == [plan]
    detail = get(f"/api/plans/{plan}")
    assert {"plan", "tests", "standing", "history"} <= set(detail)
    assert detail["tests"] == [t1, t2, t3]
    assert detail["standing"] == [{"test_key": t1, "verdict": "pass", "execution": full["e1"]},
                                  {"test_key": t2, "verdict": "not_run", "execution": None},
                                  {"test_key": t3, "verdict": "pass", "execution": full["e1"]}]
    [round_] = detail["history"]
    assert round_["execution"] == full["e1"] and round_["reruns"] == [full["e2"]]
    assert [(i["test_key"], i["first_verdict"], i["final_verdict"]) for i in round_["items"]] == [
        (t1, "fail", "pass"), (t3, "pass", "pass")]

    execs = get("/api/p/ACME/executions")["executions"]
    assert [(e["key"], e["parent_key"]) for e in execs] == [(full["e2"], full["e1"]), (full["e1"], None)]
    ex = get(f"/api/executions/{full['e1']}")
    assert {"execution", "reruns", "evidence", "titles"} <= set(ex)
    assert ex["titles"] == {t1: "Price must be above zero", t3: "Login works"}
    assert ex["execution"]["sub_keys"] == [full["e2"]] and ex["execution"]["plan_keys"] == [plan]
    items = {i["test_key"]: i for i in ex["execution"]["items"]}
    assert (items[t1]["first_verdict"], items[t1]["final_verdict"], items[t1]["version"]) == ("fail", "pass", 1)
    [sub] = ex["reruns"]
    assert sub["key"] == full["e2"] and sub["items"][0]["version_changed"] == {"from": 1, "to": 2}
    assert sub["items"][0]["run_ids"] == [full["rerun"]]
    evidence = ex["evidence"][full["run"]]
    assert [(e["label"], e["media_type"]) for e in evidence] == [
        ("step 1: the edit form", "image/png"), ("console errors", "text/plain"), ("network", "application/json")]
    assert all("path" not in e for e in evidence)
    assert ex["evidence"].get(full["rerun"], []) == []
    assert get(f"/api/executions/{full['e2']}")["execution"]["parent_key"] == full["e1"]

    run = get(f"/api/runs/{full['run']}")["run"]
    assert (run["test_key"], run["test_version"], run["verdict"]) == (t1, 1, "fail")
    assert run["observations"] == ["price 0 saved without a message"] and len(run["evidence"]) == 3
    resp, payload = _call(full["port"], "GET", f"/api/evidence/{full['shot']}", cookie=full["cookie"])
    assert resp.status == 200 and resp.getheader("Content-Type") == "image/png" and payload == PNG
    resp, payload = _call(full["port"], "GET", f"/api/evidence/{full['console']}", cookie=full["cookie"])
    assert resp.status == 200 and payload.startswith(b"Error: price rejected")

    approvals = get("/api/p/ACME/approvals")
    assert [(x["key"], x["version"]) for x in approvals["tests"]] == [(t2, 1)]
    assert [(k["title"], k["status"], k["version"]) for k in approvals["knowledge"]] == [("Prices", "proposed", 1)]
    assert [(q["id"], q["text"]) for q in approvals["questions"]] == [
        (full["question"], "Can a seller set price 0 for giveaways?")]


def _keys_anywhere(value) -> set:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys_anywhere(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys_anywhere(v)}
    return set()


def test_set_endpoints_have_no_verdicts(full):
    """Sets show no results anywhere: none of the answers a set page reads carries a verdict."""
    get = _getter(full)
    s = full["set"]
    for path in ("/api/p/ACME/sets", f"/api/sets/{s}", "/api/p/ACME/sets/suggested", "/api/p/ACME/groups?group=set"):
        keys = _keys_anywhere(get(path))
        assert not keys & {"verdict", "last", "standing", "first_verdict", "final_verdict"}, (path, keys)


def test_task6_pages_render_in_node(full):
    """Sets (no results), a set with its picker, plans with where it stands and rounds, executions with the first
    pass against final, a rerun's version change and the run view with its evidence, and the approvals inbox."""
    t1, t2, t3, s, plan, e1, e2 = (full[k] for k in ("t1", "t2", "t3", "set", "plan", "e1", "e2"))
    result = _render(full, [
        {"hash": "#/p/ACME/sets", "click": ["Suggest sets from areas (1)"]},
        {"hash": f"#/p/ACME/sets/{s}", "click": ["Add tests…"]},
        {"hash": "#/p/ACME/plans"},
        {"hash": f"#/p/ACME/plans/{plan}", "click": ["Rounds 1"]},
        {"hash": "#/p/ACME/executions"},
        {"hash": f"#/p/ACME/executions/{e1}", "click": ["Details"]},
        {"hash": f"#/runs/{full['run']}", "actions": [{"wait": 300}]},
        {"hash": "#/p/ACME/approvals", "click": ["Questions 1"]},
    ])
    sets, set_page, plans, plan_page, execs, ex, run_page, approvals = result["steps"]

    for want in ("Sets", "New set", "Suggest sets from areas (1)", s, "Smoke", "Tests", "Description"):
        assert want in sets["text"], want
    assert "Sellers" in sets["clicked"][0] and "Create 1 set" in sets["clicked"][0]
    for want in ("Smoke", "1 test", "Rename", "Add tests…", "Add to plan ▾", "Copy run command", "Archive", t1,
                 "Remove from set", "Rows 1–1 of 1"):
        assert want in set_page["text"], want
    for page in (sets, set_page):  # sets show no results anywhere
        for word in ("Last result", "Latest round", "not run", "● pass", "● fail"):
            assert word not in page["text"], word
    picker = set_page["clicked"][0]
    assert "Add tests to Smoke" in picker and "Add to Smoke" in picker and t2 in picker and t3 in picker

    assert plan in plans["text"] and "Release" in plans["text"]
    p = plan_page["text"]
    for want in ("Release", "Add tests…", "Add a set's tests ▾", "Link story or bug…", "Copy run command",
                 "Where it stands", "2 pass · 1 not run", "Tests 3", "Rounds 1", "Latest round", "● pass",
                 "○ not run", e1, "Remove from plan"):
        assert want in p, want
    rounds = plan_page["clicked"][0]
    assert "First pass" in rounds and "1 pass · 1 fail" in rounds and e2 in rounds

    x = execs["text"]
    assert e1 in x and e2 in x and f"rerun of {e1}" in x and "staging" in x and "finished" in x
    d = ex["text"]
    for want in ("First pass: 1 pass · 1 fail", "Final: 2 pass", f"Reruns: {e2}", "Copy rerun command",
                 "Copy run command", "Price must be above zero", f"v1 → v2 in {e2}", f"pass · {e2}",
                 "📷 1 · console 1 · network 1", "Login works", f"From plan {plan}"):
        assert want in d, want
    [opened] = ex["clicked"]
    for want in (f"{e1} · run 1", f"{e2} · run 1", "failed with 1 observation(s)", "2 not run", "Open run ↗"):
        assert want in opened, want
    run = run_page["after"]
    for want in ("Actual: Price 0 was saved", "price 0 saved without a message", "Enter 0", "step 1: the edit form",
                 "console errors", "Error: price rejected by server", "Failed requests (1)", "500", "/api/price?id=7",
                 "secrets redacted"):
        assert want in run, want

    a = approvals["text"]
    for want in ("All 4", "Tests 1", "Knowledge 1", "Questions 1", "Areas 1", t2, "Cart total", "Prices", "A price is positive",
                 "Can a seller set price 0 for giveaways?", "Review", "Approve", "Dispute", "Confirm", "Answer…",
                 "Execution approvals stay in the chat"):
        assert want in a, want
    assert "Can a seller" in approvals["clicked"][0] and "Cart total" not in approvals["clicked"][0]
    evidence_calls = [c for c in result["calls"] if c.startswith("GET /api/evidence/")]
    assert len(evidence_calls) >= 2  # console and network read as text; the screenshot is an <img>, not a fetch


def test_task6_page_writes_in_node(full):
    """Each write the new pages make, with its exact body; the server side of each route is tested above."""
    s, plan, e1, area, kb, q = (full[k] for k in ("set", "plan", "e1", "area", "kb", "question"))
    bulk_ok = {"ok": True, "applied": 1, "keys": [full["t1"]]}
    result = _render(full, [
        {"hash": "#/p/ACME/approvals", "click": ["Approve", "Confirm", "Answer…"],
         "actions": [{"type": ["Answer the question", "No, the minimum is 1"]}, {"wait": 50}, {"click": "Save answer"},
                     {"wait": 150}]},
        {"hash": f"#/p/ACME/plans/{plan}", "click": ["Add a set's tests ▾", "Copy tests in"]},
        {"actions": [{"click": "Link story or bug…"}, {"wait": 100}, {"type": ["Tracker key", "ACME-58"]}, {"wait": 50},
                     {"choose": ["Kind", "bug"]}, {"wait": 50}, {"click": "Link"}, {"wait": 150}]},
        {"hash": f"#/p/ACME/sets/{s}", "click": ["Add to plan ▾", "Add"]},
        {"hash": "#/p/ACME/sets", "click": ["Suggest sets from areas (1)", "Create 1 set"]},
        {"hash": f"#/p/ACME/executions/{e1}", "click": ["Copy rerun command", "Copy"]},
        {"click": ["Close", "Copy run command"]},
    ], canned={f"POST /api/tests/{full['t2']}/approve": {"ok": True, "test": {}},
               f"POST /api/knowledge/{kb.item_id}/confirm": {"ok": True, "knowledge": {}},
               f"POST /api/questions/{q}/answer": {"ok": True, "question": {}},
               "POST /api/p/ACME/bulk": bulk_ok,
               f"POST /api/plans/{plan}/link": {"ok": True, "plan": {}},
               "POST /api/p/ACME/sets/suggested": {"ok": True, "sets": [{"key": "ACME-S2", "name": "Sellers"}]}})
    approvals, add_set, link, set_to_plan, suggest, rerun, run = result["steps"]
    headers = {"Content-Type": "application/json", "X-Assay": "1"}
    by_set = {"filter": {"group": "set", "group_key": s}}
    assert result["posts"] == [
        {"path": f"/api/tests/{full['t2']}/approve", "body": {"version": 1, "accept_observed": False}, "headers": headers},
        {"path": f"/api/knowledge/{kb.item_id}/confirm", "body": {"base_version": 1}, "headers": headers},
        {"path": f"/api/questions/{q}/answer", "body": {"resolution": "No, the minimum is 1"}, "headers": headers},
        {"path": "/api/p/ACME/bulk", "body": {"action": "add_to_plan", "target": plan, "selection": by_set},
         "headers": headers},
        {"path": f"/api/plans/{plan}/link", "body": {"key": "ACME-58", "kind": "bug"}, "headers": headers},
        {"path": "/api/p/ACME/bulk", "body": {"action": "add_to_plan", "target": plan, "selection": by_set},
         "headers": headers},
        {"path": "/api/p/ACME/sets/suggested", "body": {"area_keys": [area]}, "headers": headers}]
    assert "Answer saved" in approvals["after"]
    assert f"copied into {plan}" in add_set["clicked"][1]
    assert "Smoke" in add_set["clicked"][0]
    assert f"rerun the failures of {e1}" in rerun["clicked"][0] and "Copied." in rerun["clicked"][1]
    assert f"run plan {plan} on staging" in run["clicked"][1]


def test_ui_approvals_record_via_ui(full, svc):
    """Confirming or disputing knowledge and answering a question from the UI are approvals: each records via: ui."""
    kb, q = full["kb"], full["question"]
    other = svc.propose_knowledge("ACME", "domain_rule", "Currency", "Prices show a currency", [])

    def post(path, body):
        resp, payload = _call(full["port"], "POST", path, body, cookie=full["cookie"])
        assert resp.status == 200, payload
        return json.loads(payload)

    assert post(f"/api/knowledge/{kb.item_id}/confirm", {"base_version": 1})["knowledge"]["note"] == "via: ui"
    assert post(f"/api/knowledge/{other.item_id}/dispute", {"base_version": 1})["knowledge"]["note"] == "via: ui"
    answered = post(f"/api/questions/{q}/answer", {"resolution": "No, the minimum is 1"})["question"]
    assert answered["note"] == "via: ui" and answered["resolution"] == "No, the minimum is 1"
    assert [r.note for r in svc.knowledge_history(kb.item_id)] == [None, "via: ui"]


def test_rerun_picker_copies_the_chosen_tests(full):
    """Rerun…: the round's tests with checkboxes (failed and blocked ticked to start); copies the chat line for a rerun
    of the chosen tests in the chosen environment. Nothing runs from the UI."""
    t1, t3, e1, e2 = full["t1"], full["t3"], full["e1"], full["e2"]
    result = _render(full, [
        {"hash": f"#/p/ACME/executions/{e1}", "actions": [
            {"click": "Rerun…"}, {"wait": 100}, {"check": f"Rerun {t3}"}, {"wait": 50}, {"choose": ["Environment", "local"]},
            {"wait": 50}, {"click": "Copy"}, {"wait": 100}]},
        {"hash": f"#/p/ACME/executions/{e2}"},
    ])
    picker, rerun_page = result["steps"]
    opened = picker["acted"][1]
    assert "Rerun tests of " + e1 in opened and t1 in opened and t3 in opened
    assert f"rerun {t3} from {e1} on local" in picker["after"] and "Copied." in picker["after"]
    assert result["posts"] == []
    # A rerun's own page: its version change reads from the round's version, and nothing is left to rerun.
    assert f"v1 → v2 in {e2}" in rerun_page["text"]
    assert "Copy rerun command" in rerun_page["disabled"]


def test_plan_marks_tests_added_since_the_latest_round(full, svc):
    t4 = svc.draft_test("ACME", "Coupon on sale item", "", [Step("Apply", "Refused")])
    svc.add_to_plan(full["plan"], [t4.key])
    result = _render(full, [{"hash": f"#/p/ACME/plans/{full['plan']}"}])
    text = result["steps"][0]["text"]
    assert "○ not run (added since)" in text
    assert text.count("(added since)") == 1  # T2 was in the plan but skipped in the round (draft only)


# ---- Task 5 (areas): the Areas tab, area chips, area approvals ----

HEADERS = {"Content-Type": "application/json", "X-Assay": "1"}


@pytest.fixture
def mapped(seeded, svc):
    """The seeded project mapped into areas: Sellers (proposed, holds T1), Checkout (confirmed, an exclusion, holds T2)
    with the sub-areas Payment (safe submits, holds T2) and Delivery address, the retired Old wizard, T3 in no area,
    and two open suggestions: T2 + a new area Coupons, and T3 + Checkout."""
    t2 = seeded["t2"]
    checkout = svc.create_area("ACME", "Checkout", "From the order summary until the order is placed.")
    payment = svc.create_area("ACME", "Payment", "", parent=checkout.key)
    svc.set_area_action_policy(payment.key, payment.version, "submit_safe")
    delivery = svc.create_area("ACME", "Delivery address", "", parent=checkout.key)
    old = svc.create_area("ACME", "Old wizard")
    svc.retire_area(old.key, old.version)
    checkout = svc.revise_area(checkout.key, checkout.version, exclusions=["Place order on production"])
    svc.add_test_areas(t2, [checkout.key, payment.key])
    t3 = svc.draft_test("ACME", "Login works", "", [Step("Log in", "Home shown")])
    coupon = svc.suggest_area(t2, None, "Coupons", "steps apply a coupon code")
    pays = svc.suggest_area(t3.key, checkout.key, None, "the user pays at the end")
    return {**seeded, "sellers": seeded["area"], "checkout": checkout.key, "checkout_v": checkout.version,
            "payment": payment.key, "delivery": delivery.key, "old": old.key, "t3": t3.key,
            "coupon": str(coupon.id), "pays": str(pays.id)}


def test_areas_page_renders_tree_and_detail(mapped):
    m = mapped
    checkout, t2, t3 = m["checkout"], m["t2"], m["t3"]
    result = _render(m, [
        {"hash": f"#/p/ACME/areas/{checkout}", "click": ["Show retired (1)"]},
        {"actions": [{"check": "Include sub-areas"}, {"wait": 200}]},
        {"hash": f"#/p/ACME/areas/{m['payment']}"},
        {"hash": "#/p/ACME/areas/none"},
        {"hash": f"#/p/ACME/areas/{checkout}", "click": ["Pages 0", "Knowledge 0"]},
    ])
    area, sub, payment, none, tabs = result["steps"]
    text = area["text"]
    for want in ("Tests 3", "Areas", "Sets 1", "New area", "Sellers", "proposed", "Checkout", "Payment", "safe submits",
                 "Delivery address", "No area · 1 test", "Show retired (1)", f"{checkout} · confirmed",
                 "From the order summary until the order is placed.", "Rename", "Move under…", "Merge into…", "Retire",
                 "Exploration safety here", "Never:", "Place order on production", "Edit exclusions…", "Tests 1",
                 "Pages 0", "Knowledge 0", "Include sub-areas", "Add area…", "Move to area…", "Remove from this area",
                 "Add to set ▾", t2, "Cart total", "+ Coupons? (suggested by reviewer)", "Accept",
                 "Suggested for this area", t3, "the user pays at the end", "Dismiss"):
        assert want in text, want
    assert "Old wizard" not in text
    assert "Retire" in area["disabled"] and "move or merge its sub-areas first" in text
    shown = area["clicked"][0]
    assert "Old wizard" in shown and "retired" in shown and "Hide retired" in shown
    assert (f"GET /api/p/ACME/tests?group=area&group_key={checkout}&include_sub_areas=true&page=1&size=50"
            in result["calls"])
    assert "Retire" not in payment["disabled"] and f"{m['payment']} · confirmed" in payment["text"]
    n = none["text"]
    assert "No area" in n and t3 in n and "Login works" in n and "Add area…" in n
    assert "Remove from this area" not in n and "Rename" not in n
    pages, knowledge = tabs["clicked"]
    assert "No pages explored in this area yet." in pages
    assert "No knowledge in this area yet." in knowledge
    assert result["posts"] == []


def test_area_chips_add_remove_post_bodies(mapped):
    """The Tests list shows each test's area chips; the test detail adds an area with "+ Area" (live areas it is not
    in) and removes one with its ×, at once: no version, no approval."""
    m = mapped
    t2 = m["t2"]
    result = _render(m, [
        {"hash": "#/p/ACME/tests"},
        {"hash": f"#/p/ACME/tests/{t2}", "click": ["+ Area", "Add"]},
        {"click": ["×"]},
    ], canned={f"POST /api/tests/{t2}/areas": {"ok": True, "areas": []}})
    tests, detail, removed = result["steps"]
    assert "Areas" in tests["text"] and "Checkout" in tests["text"] and "Payment" in tests["text"]
    assert "Areas: Checkout" in detail["text"] and "Payment" in detail["text"] and "+ Area" in detail["text"]
    picker = detail["clicked"][0]
    assert m["sellers"] in picker and m["delivery"] in picker
    for gone in (m["checkout"], m["payment"], m["old"]):  # its own areas and retired ones are not offered
        assert gone not in picker, gone
    assert f"{t2} added to Sellers" in detail["clicked"][1]
    assert f"{t2} removed from Checkout" in removed["clicked"][0]
    assert result["posts"] == [
        {"path": f"/api/tests/{t2}/areas", "body": {"add": [m["sellers"]]}, "headers": HEADERS},
        {"path": f"/api/tests/{t2}/areas", "body": {"remove": [m["checkout"]]}, "headers": HEADERS}]


def test_bulk_move_area_body(mapped):
    m = mapped
    checkout, t2 = m["checkout"], m["t2"]
    pick = [{"check": f"Select {t2}"}, {"wait": 100}]
    result = _render(m, [
        {"hash": f"#/p/ACME/areas/{checkout}",
         "actions": [*pick, {"click": "Move to area…"}, {"wait": 100}, {"click": "Move"}, {"wait": 150}]},
        {"actions": [*pick, {"click": "Add area…"}, {"wait": 100}, {"click": "Add"}, {"wait": 150}]},
        {"actions": [*pick, {"click": "Remove from this area"}, {"wait": 150}]},
    ], canned={"POST /api/p/ACME/bulk": {"ok": True, "applied": 1, "keys": [t2], "skipped": []}})
    move, add, remove = result["steps"]
    picker = move["acted"][3]
    assert "Move 1 test from Checkout to" in picker and m["sellers"] in picker and m["payment"] in picker
    assert m["old"] not in picker
    assert "1 test moved from Checkout to Sellers" in move["after"]
    assert "1 test added to Sellers" in add["after"]
    assert "1 test removed from Checkout" in remove["after"]
    sel = {"keys": [t2]}
    assert result["posts"] == [
        {"path": "/api/p/ACME/bulk", "headers": HEADERS,
         "body": {"action": "move_area", "selection": sel, "target": {"from": checkout, "to": m["sellers"]}}},
        {"path": "/api/p/ACME/bulk", "headers": HEADERS,
         "body": {"action": "add_area", "selection": sel, "target": m["sellers"]}},
        {"path": "/api/p/ACME/bulk", "headers": HEADERS,
         "body": {"action": "remove_area", "selection": sel, "target": checkout}}]


def test_merge_dialog_excludes_self_and_descendants(mapped):
    """Move under… and Merge into… offer live areas only, never the area itself or one below it."""
    m = mapped
    checkout, sellers = m["checkout"], m["sellers"]
    area_ok = {"ok": True, "area": {"key": checkout, "name": "Checkout", "status": "proposed"}}
    result = _render(m, [
        {"hash": f"#/p/ACME/areas/{checkout}", "click": ["Move under…", "Move"]},
        {"click": ["Merge into…", "Merge", "Merge"]},
        {"hash": f"#/p/ACME/areas/{m['payment']}", "click": ["Merge into…"]},
    ], canned={f"POST /api/areas/{checkout}/move": area_ok, f"POST /api/areas/{checkout}/merge": area_ok})
    move, merge, payment = result["steps"]
    for dialog, page in ((move["clicked"][0], move["text"]), (merge["clicked"][0], merge["text"])):
        assert sellers in dialog
        for gone in (m["payment"], m["delivery"], m["old"]):
            assert gone not in dialog, gone
        assert dialog.count(checkout) == page.count(checkout)  # not offered itself
    assert "Move Checkout under…" in move["clicked"][0]
    assert "Merge Checkout into…" in merge["clicked"][0]
    assert "is retired" in merge["clicked"][1]  # the confirm says what merging does
    offered = payment["clicked"][0]
    assert sellers in offered and checkout in offered and m["delivery"] in offered and m["old"] not in offered
    assert offered.count(m["payment"]) == payment["text"].count(m["payment"])
    assert result["posts"] == [
        {"path": f"/api/areas/{checkout}/move", "body": {"parent": sellers, "base_version": m["checkout_v"]},
         "headers": HEADERS},
        {"path": f"/api/areas/{checkout}/merge", "body": {"into": sellers, "base_version": m["checkout_v"]},
         "headers": HEADERS}]


def test_area_management_post_bodies(mapped):
    """Safety policy (a looser one asks first), exclusions, rename, retire and New area, each with its exact body."""
    m = mapped
    delivery, checkout = m["delivery"], m["checkout"]
    area_ok = {"ok": True, "area": {"key": delivery, "name": "Delivery", "status": "confirmed"}}
    result = _render(m, [
        {"hash": f"#/p/ACME/areas/{delivery}", "actions": [
            {"choose": ["Exploration safety", "submit_safe"]}, {"wait": 100}, {"click": "Change policy"}, {"wait": 150},
            {"click": "Edit exclusions…"}, {"wait": 100}, {"type": ["Exclusions", "Delete address\n\n  Place order  "]},
            {"wait": 50}, {"click": "Save exclusions"}, {"wait": 150},
            {"click": "Rename"}, {"wait": 100}, {"type": ["Name", "Delivery"]}, {"wait": 50}, {"click": "Save"},
            {"wait": 150}, {"click": "Retire"}, {"wait": 100}, {"click": "Retire area"}, {"wait": 150}]},
        {"hash": f"#/p/ACME/areas/{checkout}", "actions": [
            {"click": "New area"}, {"wait": 100}, {"type": ["Name", "Coupons"]}, {"choose": ["Parent", checkout]},
            {"wait": 50}, {"click": "Create area"}, {"wait": 150}]},
    ], canned={f"POST /api/areas/{delivery}/policy": area_ok, f"POST /api/areas/{delivery}/exclusions": area_ok,
               f"POST /api/areas/{delivery}/rename": area_ok, f"POST /api/areas/{delivery}/retire": area_ok,
               "POST /api/p/ACME/areas": {"ok": True, "area": {"key": "ACME-A9", "name": "Coupons"}}})
    manage, new = result["steps"]
    assert "may then submit forms" in manage["acted"][1] and "Change policy" in manage["acted"][1]
    assert "One per line" in manage["acted"][5]
    assert "Coupons created" in new["after"] and new["hash"] == "#/p/ACME/areas/ACME-A9"
    assert result["posts"] == [
        {"path": f"/api/areas/{delivery}/policy", "body": {"policy": "submit_safe", "base_version": 1},
         "headers": HEADERS},
        {"path": f"/api/areas/{delivery}/exclusions",
         "body": {"exclusions": ["Delete address", "Place order"], "base_version": 1}, "headers": HEADERS},
        {"path": f"/api/areas/{delivery}/rename", "body": {"name": "Delivery", "description": "", "base_version": 1},
         "headers": HEADERS},
        {"path": f"/api/areas/{delivery}/retire", "body": {"base_version": 1}, "headers": HEADERS},
        {"path": "/api/p/ACME/areas", "body": {"name": "Coupons", "description": "", "parent": checkout},
         "headers": HEADERS}]


def test_approvals_area_kinds(mapped):
    """A proposed area (Rename…, Merge into…, Confirm) and each open area suggestion (Dismiss, Accept)."""
    m = mapped
    sellers, t2, t3 = m["sellers"], m["t2"], m["t3"]
    result = _render(m, [
        {"hash": "#/p/ACME/approvals", "click": ["Areas 3", "Confirm", "Accept", "Dismiss"]},
        {"click": ["Merge into…", "Merge", "Merge"]},
    ], canned={f"POST /api/areas/{sellers}/confirm": {"ok": True, "area": {}},
               f"POST /api/areas/{sellers}/merge": {"ok": True, "area": {}},
               f"POST /api/area-suggestions/{m['coupon']}/accept": {"ok": True, "suggestion": {}},
               f"POST /api/area-suggestions/{m['coupon']}/dismiss": {"ok": True, "suggestion": {}}})
    inbox, merge = result["steps"]
    text = inbox["text"]
    for want in ("All 7", "Areas 3", "area", "Sellers", "proposed by tester", "Rename…", "Merge into…", "Confirm",
                 "area suggestion", f"{t2} + Coupons", "(new area)", "“steps apply a coupon code”", f"{t3} + Checkout",
                 "“the user pays at the end”", "Dismiss", "Accept"):
        assert want in text, want
    areas_only = inbox["clicked"][0]
    assert "Cart total" not in areas_only.split("everything waiting")[1].split("Sellers")[0]  # no test rows first
    assert "Sellers confirmed" in inbox["clicked"][1]
    picker = merge["clicked"][0]
    assert "Merge Sellers into…" in picker and m["checkout"] in picker and m["old"] not in picker
    assert result["posts"] == [
        {"path": f"/api/areas/{sellers}/confirm", "body": {"base_version": 1}, "headers": HEADERS},
        {"path": f"/api/area-suggestions/{m['coupon']}/accept", "body": {}, "headers": HEADERS},
        {"path": f"/api/area-suggestions/{m['coupon']}/dismiss", "body": {}, "headers": HEADERS},
        {"path": f"/api/areas/{sellers}/merge", "body": {"into": m["checkout"], "base_version": 1}, "headers": HEADERS}]


def test_test_detail_lists_area_changes(mapped):
    """The test detail shows each membership change (who added or removed which area); the API carries them."""
    m = mapped
    t2 = m["t2"]
    resp, payload = _call(m["port"], "GET", f"/api/tests/{t2}", cookie=m["cookie"])
    changes = json.loads(payload)["area_changes"]
    assert [(c["action"], c["area"], c["area_name"], c["by"]) for c in changes] == [
        ("added", m["checkout"], "Checkout", "tester"), ("added", m["payment"], "Payment", "tester")]
    assert all(c["at"] for c in changes)
    result = _render(m, [{"hash": f"#/p/ACME/tests/{t2}"}])
    text = result["steps"][0]["text"]
    assert "Area changes" in text and "tester added Checkout" in text and "tester added Payment" in text


def _versions_with_area_refs(m, key, refs):
    out = {}
    for n, ref in enumerate(refs, 1):
        resp, payload = _call(m["port"], "GET", f"/api/tests/{key}/versions/{n}", cookie=m["cookie"])
        body = json.loads(payload)
        body["test"]["area_ref"] = ref
        out[f"GET /api/tests/{key}/versions/{n}"] = body
    return out


def test_changes_show_area_only_between_versions_before_memberships(seeded):
    """The old single area shows in Changes only when both versions predate memberships (the newer one still has
    an area_ref); a newer version with none moved its areas to memberships and shows no Area row."""
    t1 = seeded["t1"]
    moved = _render(seeded, [{"hash": f"#/p/ACME/tests/{t1}", "click": ["Changes v1 → v2"]}],
                    canned=_versions_with_area_refs(seeded, t1, ["ACME-A77", None]))
    text = moved["steps"][0]["clicked"][0]
    assert "Compare" in text and "ACME-A77" not in text
    both = _render(seeded, [{"hash": f"#/p/ACME/tests/{t1}", "click": ["Changes v1 → v2"]}],
                   canned=_versions_with_area_refs(seeded, t1, ["ACME-A77", "ACME-A78"]))
    text = both["steps"][0]["clicked"][0]
    assert "Area" in text and "ACME-A77" in text and "ACME-A78" in text


def test_area_dialogs_name_paths_realistic_exclusions_and_merge_outcome(mapped, svc):
    """New area's parent options carry the area path; the exclusions example fits a test environment; the merge
    confirm says what the target's policy and exclusions become (stricter policy, both lists); a bulk move names
    the tests it skipped."""
    m = mapped
    sellers, checkout, t2 = m["sellers"], m["checkout"], m["t2"]
    svc.set_area_action_policy(checkout, m["checkout_v"], "submit_safe")
    svc.revise_area(sellers, svc.get_area(sellers).version, exclusions=["/admin"])
    result = _render(m, [
        {"hash": f"#/p/ACME/areas/{checkout}", "actions": [{"click": "New area"}, {"wait": 100}]},
        {"hash": f"#/p/ACME/areas/{m['delivery']}", "actions": [{"click": "Edit exclusions…"}, {"wait": 100}]},
        {"hash": f"#/p/ACME/areas/{sellers}", "click": ["Merge into…", "Merge"]},
        {"hash": f"#/p/ACME/areas/{checkout}", "actions": [
            {"check": f"Select {t2}"}, {"wait": 100}, {"click": "Move to area…"}, {"wait": 100}, {"click": "Move"},
            {"wait": 150}]},
    ], canned={"POST /api/p/ACME/bulk": {"ok": True, "applied": 0, "keys": [], "skipped": [t2]}})
    new, excl, merge, move = result["steps"]
    assert "Checkout › Payment" in new["acted"][1] and "Checkout › Delivery address" in new["acted"][1]
    dialog = excl["acted"][1]
    assert "One per line" in dialog and "production" not in dialog.split("Exclusions in")[1]
    assert "Delete account" in dialog and "/admin" in dialog
    confirm = merge["clicked"][1]
    assert "Merge Sellers into Checkout" in confirm
    assert "Checkout will then explore with Look only" in confirm
    assert "“Place order on production” · “/admin”" in confirm
    assert "1 test not directly in Checkout left as it was" in move["after"]


def test_knowledge_page_list_detail_and_decisions(mapped):
    """The Knowledge tab lists every item (here the seeded "Prices", in no area, proposed); an item shows its text,
    sources, citing tests and revisions, and records Confirm and Set area… as the user's decisions. An area's
    Knowledge tab points to the items in no area."""
    m = mapped
    item = str(m["kb"].item_id)
    result = _render(m, [
        {"hash": "#/p/ACME/knowledge"},
        {"hash": "#/p/ACME/knowledge/in/none"},
        {"hash": f"#/p/ACME/knowledge/{item}", "click": ["Confirm"]},
        {"click": ["Set area…", "Save"]},
        {"hash": f"#/p/ACME/areas/{m['sellers']}", "click": ["Knowledge 0"]},
    ], canned={f"POST /api/knowledge/{item}/confirm": {"ok": True, "knowledge": {}},
               f"POST /api/knowledge/{item}/area": {"ok": True, "knowledge": {}}})
    listing, none, detail, area_set, area = result["steps"]
    for want in ("Knowledge", "1 item · 0 confirmed · 1 proposed · 0 disputed · 1 in no area", "Prices",
                 "domain rule", "no area", "Assumption v1", "Type", "Status", "Area"):
        assert want in listing["text"], want
    assert "Prices" in none["text"]
    assert "GET /api/p/ACME/knowledge?area=none" in result["calls"]
    for want in ("Prices", "A price is positive", "Area: no area", "Confirm", "Dispute", "Set area…", "Sources",
                 "It cites no source.", "Tests that cite it", m["t1"], "Revisions", "v1"):
        assert want in detail["text"], want
    assert "“Prices” confirmed" in detail["clicked"][0]
    assert "Sellers" in area_set["clicked"][0]  # the area picker
    assert "is now in" in area_set["clicked"][1]
    assert "1 knowledge item in this project is in no area: show them." in area["clicked"][0]
    confirm, set_area = result["posts"]
    assert confirm == {"path": f"/api/knowledge/{item}/confirm", "body": {"base_version": 1}, "headers": HEADERS}
    assert set_area["path"] == f"/api/knowledge/{item}/area" and set_area["body"]["base_version"] == 1
    assert set_area["body"]["area"] in {m["sellers"], m["checkout"], m["payment"], m["delivery"]}


def test_knowledge_area_change_keeps_status_and_records_ui(seeded, svc):
    port, cookie, item = seeded["port"], seeded["cookie"], str(seeded["kb"].item_id)
    resp, _ = _call(port, "POST", f"/api/knowledge/{item}/confirm", {"base_version": 1}, cookie)
    assert resp.status == 200
    resp, payload = _call(port, "POST", f"/api/knowledge/{item}/area", {"base_version": 2, "area": seeded["area"]},
                          cookie)
    k = json.loads(payload)["knowledge"]
    assert resp.status == 200 and (k["version"], k["status"], k["area_key"], k["note"]) == (
        3, "confirmed", seeded["area"], "via: ui")
    resp, payload = _call(port, "POST", f"/api/knowledge/{item}/area", {"base_version": 3, "area": None}, cookie)
    assert resp.status == 200 and json.loads(payload)["knowledge"]["area_key"] is None
    resp, _ = _call(port, "POST", f"/api/knowledge/{item}/area", {"base_version": 3, "area": None}, cookie)
    assert resp.status == 409  # a stale version is a conflict, never an overwrite
    resp, _ = _call(port, "POST", f"/api/knowledge/{item}/area", {"base_version": 4, "area": 5}, cookie)
    assert resp.status == 400


def test_trial_rounds_on_executions_page_and_test_detail(seeded, svc):
    """Drafts tried before approval form trial rounds under Executions (not executions; the tab counts them); a round
    lists its tests with their latest trial verdict, and "Show" opens the run with its evidence. A test lists its own
    trial runs."""
    t2 = seeded["t2"]
    run = svc.start_run(t2, 1, "staging", kind="trial")
    svc.finish_run(run.id, "The total ignores the coupon", "mismatch")
    result = _render(seeded, [
        {"hash": "#/p/ACME/executions"},
        {"hash": f"#/p/ACME/executions/trial/{run.id}", "click": ["Details"]},
        {"hash": f"#/p/ACME/tests/{t2}", "click": ["Trial runs 1"]},
    ])
    page, round_, detail = result["steps"]
    for want in ("Executions 0 · 1 trial", "No executions yet.", "Trial rounds", "Trial ·", "staging", "1 mismatch",
                 "runnable — the draft ran as written"):
        assert want in page["text"], want
    for want in ("Trial round", "1 mismatch", "1 test", t2, "Cart total", "v1", "mismatch", "Open run ↗", "differs"):
        assert want in round_["text"], want
    assert "1 not run" in round_["clicked"][0]
    assert "mismatch" in detail["clicked"][0] and "Open run ↗" in detail["clicked"][0]
    assert result["posts"] == []


def test_edit_knowledge_and_test_in_the_page(seeded):
    """Edit… opens the user's own editor: Save posts the new wording (the server confirms or approves it as theirs),
    Save as draft posts draft: true. A test edit can rewrite and add steps."""
    item, t2 = str(seeded["kb"].item_id), seeded["t2"]
    result = _render(seeded, [
        {"hash": f"#/p/ACME/knowledge/{item}", "click": ["Edit…"]},
        {"actions": [{"type": ["Title", "Prices are positive"]}, {"type": ["Text", "A price is above zero."]}]},
        {"click": ["Save"]},
        {"hash": f"#/p/ACME/tests/{t2}", "click": ["Edit…"]},
        {"actions": [{"type": ["Action 1", "Add two items"]}, {"wait": 50}, {"click": "+ Add step"}, {"wait": 50},
                     {"type": ["Action 2", "Open the cart"]}, {"wait": 50},
                     {"type": ["Expected 2", "The total is the sum"]}, {"wait": 50}]},
        {"click": ["Save as draft"]},
    ], canned={f"POST /api/knowledge/{item}/edit": {"ok": True, "knowledge": {}},
               f"POST /api/tests/{t2}/edit": {"ok": True, "test": {"version": 2}}})
    kopen, _, ksave, topen, tedit, tsave = result["steps"]
    assert "Edit “Prices”" in kopen["clicked"][0] and "Save as draft" in kopen["clicked"][0]
    assert "“Prices are positive” saved and confirmed" in ksave["clicked"][0]
    assert f"Edit {t2} (v1)" in topen["clicked"][0] and "+ Add step" in topen["clicked"][0]
    assert f"{t2} v2 saved as a draft" in tsave["clicked"][0]
    kpost, tpost = result["posts"]
    assert kpost == {"path": f"/api/knowledge/{item}/edit", "headers": HEADERS, "body": {
        "base_version": 1, "title": "Prices are positive", "body": "A price is above zero.", "draft": False}}
    assert tpost["path"] == f"/api/tests/{t2}/edit"
    assert tpost["body"] == {"base_version": 1, "title": "Cart total", "preconditions": "", "draft": True,
                             "accept_observed": False, "steps": [
                                 {"action": "Add two items", "expected": "Total shown", "basis": "rule",
                                  "citation": None},
                                 {"action": "Open the cart", "expected": "The total is the sum", "basis": "rule",
                                  "citation": None}]}


def test_edits_through_the_api_are_the_users_decision(seeded, svc):
    port, cookie, item, t1, t2 = seeded["port"], seeded["cookie"], str(seeded["kb"].item_id), seeded["t1"], seeded["t2"]

    def post(path, body):
        resp, payload = _call(port, "POST", path, body, cookie)
        return resp.status, json.loads(payload)

    status, body = post(f"/api/knowledge/{item}/edit", {"base_version": 1, "title": "Prices", "body": "Above zero"})
    k = body["knowledge"]
    assert status == 200 and (k["version"], k["status"], k["body"], k["note"]) == (2, "confirmed", "Above zero", "via: ui")
    status, body = post(f"/api/knowledge/{item}/edit", {"base_version": 2, "title": "Prices", "body": "x",
                                                        "draft": True})
    # a draft edit of a confirmed rule is a pending proposal: the current revision stays v2
    assert status == 200 and body["knowledge"]["status"] == "proposed" and body["knowledge"]["pending"] is True
    assert body["knowledge"]["version"] == 3
    assert [(k.version, k.body) for k in svc.list_knowledge("ACME")] == [(2, "Above zero")]
    assert [p.version for p in svc.open_proposals(item)] == [3]
    # the user's own confirmed edit still applies to the current revision (v2) and leaves the proposal stale
    status, body = post(f"/api/knowledge/{item}/edit", {"base_version": 2, "title": "P", "body": "y"})
    assert status == 200 and body["knowledge"]["version"] == 4 and body["knowledge"]["status"] == "confirmed"
    assert post(f"/api/knowledge/{item}/edit", {"base_version": 2, "title": "P", "body": "z"})[0] == 409

    steps = [{"action": "Add an item", "expected": "Total shown"}]
    status, body = post(f"/api/tests/{t2}/edit", {"base_version": 1, "title": "Cart total", "steps": steps})
    assert status == 200 and (body["test"]["version"], body["test"]["status"]) == (2, "approved")
    status, body = post(f"/api/tests/{t2}/edit", {"base_version": 2, "title": "Cart total", "steps": steps,
                                                  "draft": True})
    assert status == 200 and (body["test"]["version"], body["test"]["status"]) == (3, "draft")
    assert svc.get_test(t2, 2).status == "approved"  # the approved version never changes
    observed = [{"action": "Enter -5", "expected": "Refused", "basis": "observed"}]
    status, _ = post(f"/api/tests/{t1}/edit", {"base_version": 2, "title": "Price", "steps": observed})
    assert status == 403 and svc.get_test(t1).version == 2  # refused before any version is written
    status, body = post(f"/api/tests/{t1}/edit", {"base_version": 2, "title": "Price", "steps": observed,
                                                  "accept_observed": True})
    assert status == 200 and (body["test"]["version"], body["test"]["status"]) == (3, "approved")
    for bad in ({"steps": []}, {"steps": [{"action": "a"}]}, {"steps": [{"action": "a", "expected": "b", "x": 1}]},
                {"steps": [{"action": "a", "expected": "b", "basis": "guess"}]}):
        assert post(f"/api/tests/{t2}/edit", {"base_version": 3, "title": "T", **bad})[0] == 400, bad
    assert post(f"/api/tests/{t2}/edit", {"base_version": 1, "title": "T", "steps": steps})[0] == 409



def test_bugs_in_the_page_and_its_decisions(seeded, svc):
    """A bug draft from a trial run shows on the Bugs tab, in Approvals, next to its run in the trial round and on its
    test; its page edits, links and dismisses it, and copies "file bug KEY" for Claude Code. A filed bug links to the
    tracker issue."""
    t2 = seeded["t2"]
    run = svc.start_run(t2, 1, "staging", kind="trial")
    svc.finish_run(run.id, "The total ignores the coupon", "mismatch")
    draft = svc.draft_bug("ACME", "Total ignores the coupon", "Steps: apply SAVE10", run_ids=[str(run.id)])
    filed = svc.record_filed_bug("ACME", "SHOP-7", "Old bug", "https://yt.example.test/issue/SHOP-7",
                                 test_keys=[seeded["t1"]])
    result = _render(seeded, [
        {"hash": "#/p/ACME/bugs"},
        {"hash": f"#/p/ACME/bugs/{draft.key}", "click": ["File in tracker…"]},
        {"click": ["Edit…"]},
        {"actions": [{"type": ["Summary", "Coupon is ignored in the total"]}, {"wait": 50}]},
        {"click": ["Save"]},
        {"click": ["Link to issue…"]},
        {"actions": [{"type": ["Link ACME-B1 to a tracker issue", "SHOP-9"]}, {"wait": 50}]},
        {"click": ["Link"]},
        {"hash": "#/p/ACME/approvals", "click": ["Bugs 1"]},
        {"hash": f"#/p/ACME/executions/trial/{run.id}"},
        {"hash": f"#/p/ACME/tests/{seeded['t1']}", "click": ["Bugs 1"]},
    ], canned={f"POST /api/bugs/{draft.key}/edit": {"ok": True, "bug": {}},
               f"POST /api/bugs/{draft.key}/link": {"ok": True, "bug": {}}})
    listing, detail, _, _, saved, _, _, linked, approvals, round_, test = result["steps"]
    for want in ("Bugs 2", draft.key, "Total ignores the coupon", "draft", filed.key, "SHOP-7 ↗", t2):
        assert want in listing["text"], want
    for want in ("Steps: apply SAVE10", "Found by", t2, "trial", "mismatch", "Dismiss"):
        assert want in detail["text"], want
    assert "file bug ACME-B1" not in detail["text"]  # the chat line shows in the copy dialog
    assert "Paste it into Claude Code" in detail["clicked"][0]
    assert f"{draft.key} saved" in saved["clicked"][0]
    assert f"{draft.key} linked to SHOP-9" in linked["clicked"][0]
    assert "bug draft" in approvals["clicked"][0] and draft.key in approvals["clicked"][0]
    assert f"{draft.key} · draft" in round_["text"]
    assert "SHOP-7 ↗" in test["clicked"][0]
    assert [p["path"] for p in result["posts"]] == [f"/api/bugs/{draft.key}/edit", f"/api/bugs/{draft.key}/link"]
    assert result["posts"][0]["body"] == {"summary": "Coupon is ignored in the total",
                                          "description": "Steps: apply SAVE10"}
    assert result["posts"][1]["body"] == {"tracker_key": "SHOP-9"}


def test_bug_writes_through_the_api(seeded, svc):
    port, cookie = seeded["port"], seeded["cookie"]
    svc.update_project_settings("ACME", svc.get_project("ACME").settings_version, {
        **svc.get_project("ACME").settings, "tracker": {"type": "jira", "base_url": "https://acme.atlassian.net"}})
    a = svc.draft_bug("ACME", "One")
    b = svc.draft_bug("ACME", "Two")

    def post(path, body):
        resp, payload = _call(port, "POST", path, body, cookie)
        return resp.status, json.loads(payload)

    status, body = post(f"/api/bugs/{a.key}/link", {"tracker_key": " ACME-501 "})
    assert status == 200 and (body["bug"]["status"], body["bug"]["tracker_key"], body["bug"]["tracker_url"],
                              body["bug"]["note"]) == ("filed", "ACME-501", "https://acme.atlassian.net/browse/ACME-501",
                                                       "via: ui")
    assert post(f"/api/bugs/{a.key}/edit", {"summary": "late"})[0] == 409  # filed: its text lives in the tracker
    status, body = post(f"/api/bugs/{b.key}/dismiss", {})
    assert status == 200 and (body["bug"]["status"], body["bug"]["note"]) == ("dismissed", "via: ui")
    assert post(f"/api/bugs/{b.key}/link", {"tracker_key": ""})[0] == 400


def test_execution_rows_link_their_bugs(full, svc):
    """An execution names the bugs its runs found: the tracker issue once filed, the draft until then."""
    filed = svc.record_filed_bug("ACME", "SHOP-7", "Price check refuses 0", "https://yt.example.test/issue/SHOP-7",
                                 run_ids=[full["run"]])
    result = _render(full, [{"hash": f"#/p/ACME/executions/{full['e1']}"}])
    text = result["steps"][0]["text"]
    assert "Bugs" in text and "SHOP-7 ↗" in text and filed.key not in text  # either the link or the draft, not both
    draft = svc.draft_bug("ACME", "Another", run_ids=[full["run"]])
    text = _render(full, [{"hash": f"#/p/ACME/executions/{full['e1']}"}])["steps"][0]["text"]
    assert "SHOP-7 ↗" in text and f"{draft.key} · draft" in text


def test_a_real_trial_round_shows_its_author_and_untried_drafts(seeded, svc):
    t2 = seeded["t2"]
    t3 = svc.draft_test("ACME", "Checkout total", "", [Step("Pay", "Total shown")]).key
    svc.skip_test_reviews([t2, t3])
    rnd = svc.start_trial_round("ACME", "staging", [t2, t3], goal="test the cart")
    _run = svc.start_run(t2, 1, "staging", kind="trial", trial_round=rnd["key"])
    pass_steps(svc, _run.id)
    svc.finish_run(_run.id, "fine", "runnable")
    result = _render(seeded, [
        {"hash": "#/p/ACME/executions"},
        {"hash": f"#/p/ACME/executions/trial/{rnd['key']}"},
    ])
    page, round_ = result["steps"]
    for want in ("test the cart", f"{rnd['key']} · trial round · started by tester", "1 runnable", "1 not run yet"):
        assert want in page["text"], want
    for want in ("test the cart", "open", t2, "runnable", t3, "Checkout total", "not run"):
        assert want in round_["text"], want


def test_ref_chip_renders_and_expands(seeded, svc):
    """A knowledge item lists the tests that cite it as "Referenced by" chips; ▸ expands a chip's preview in place
    (the test's steps). A test lists the knowledge it verifies under "Evidence", and ▸ shows that text."""
    item = str(seeded["kb"].item_id)
    svc.open_question("ACME", "Is zero a price?", knowledge_item_ids=[item])
    result = _render(seeded, [
        {"hash": f"#/p/ACME/knowledge/{item}", "click": ["▸", "▸"]},
        {"hash": f"#/p/ACME/tests/{seeded['t1']}", "click": ["▸"]},
    ])
    kb, test = result["steps"]
    for want in ("Referenced by", seeded["t1"], "Is zero a price?"):
        assert want in kb["text"], want
    assert "Enter 0" in kb["clicked"][1] and "Refused" in kb["clicked"][1]
    assert "question · Is zero a price? · open" in kb["clicked"][1]
    for want in ("Evidence", "Prices"):
        assert want in test["text"], want
    assert "A price is positive" in test["clicked"][0]
    assert any(c.startswith(f"GET /api/refs/preview/test/") for c in result["calls"])


def test_every_run_link_opens_in_a_new_tab():
    """Run pages open beside the page that links to them, so the reader keeps their place."""
    found = 0
    for name, text in _modules().items():
        for m in re.finditer(r"""<a\b[^>]*href=(?:\$\{)?[`"']?[^>]*#/runs/[^>]*>""", text):
            found += 1
            assert 'target="_blank"' in m.group(0) and 'rel="noopener"' in m.group(0), (name, m.group(0))
    assert found >= 1, "no run link found: the pattern matches nothing"


@pytest.fixture
def failed_run(seeded, svc, tmp_path):
    """A 3-step official run: step 1 passed, step 2 an assertion failure with page HTML and two requests, step 3 a
    missing credential."""
    t = svc.draft_test("ACME", "Checkout flow", "", [Step("Open the cart", "E-one"), Step("Pay", "Total shown"),
                                                      Step("Confirm", "E-three")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "staging")
    pass_step(svc, run.id, 1, "fine")
    svc.record_step(run.id, 2, "assertion_failed", "Total was 0", reason="the total ignores the coupon")
    svc.record_step(run.id, 3, "missing_prerequisite", credential_alias="paypal_test_account")
    reqs = [{"step": 2, "method": "GET", "url": "https://x.test/a", "status": 200},
            {"step": 2, "method": "POST", "url": "https://x.test/b", "status": 500}]
    (tmp_path / "page.html").write_text("<html><body>hi</body></html>")
    (tmp_path / "net.json").write_text(json.dumps({"assay_network": 1, "count": 2, "requests": reqs}))
    svc.add_evidence(run.id, tmp_path / "page.html", "page at step 2", step=2, kind="page_html")
    svc.add_evidence(run.id, tmp_path / "net.json", "network", kind="network")
    svc.finish_run(run.id, "Total was 0", "fail", ["total ignores coupon"])
    return {**seeded, "run": str(run.id)}


def test_run_page_renders_failures_first(failed_run):
    result = _render(failed_run, [{"hash": f"#/runs/{failed_run['run']}", "click": ["Export .md"]}])
    text = result["steps"][0]["text"]
    for want in ("2 of 3 steps failed: step 2 assertion failed, step 3 missing credential `paypal_test_account`",
                 "Checkout flow", "v1", "staging", "tester", "fail",
                 "Step 2", "Expected", "Total shown", "Actual", "Total was 0", "the total ignores the coupon",
                 "missing credential paypal_test_account", "Page HTML ↗", "Requests (2)", "Linked bugs",
                 "Export .md"):
        assert want in text, want
    assert "E-one" not in text  # passed: collapsed
    assert "Export .md" not in result["steps"][0]["disabled"]
    assert "Export .md" in result["steps"][0]["buttons"]  # an action is a button, not a link
    assert not [a for a in result["steps"][0]["anchors"] if a["text"] == "Export .md"]
    assert result["downloads"] == [{"href": f"/api/export/run/{failed_run['run']}", "download": ""}]  # click: a download
    page_html = [a for a in result["steps"][0]["anchors"] if a["text"] == "Page HTML ↗"]
    assert [(a["target"], a["rel"]) for a in page_html] == [("_blank", "noopener")]
    assert page_html[0]["href"].endswith("/view") and page_html[0]["href"].startswith("/api/evidence/")


@pytest.fixture
def shot_run(seeded, svc, tmp_path):
    """A 3-step run with one screenshot per step (1 passed, 2 failed, 3 blocked) and one loose screenshot."""
    t = svc.draft_test("ACME", "Shots", "", [Step("Open", "E-one"), Step("Pay", "Total shown"), Step("Confirm", "E-three")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "staging")
    start_video(svc, run.id)
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 20
    for label, step in (("loose-shot", None), ("shot-3", 3), ("shot-1", 1), ("shot-2", 2)):
        (tmp_path / f"{label}.png").write_bytes(png)
        svc.add_evidence(run.id, tmp_path / f"{label}.png", label, step=step)
    svc.record_step(run.id, 1, "passed", "fine")
    svc.record_step(run.id, 2, "assertion_failed", "Total was 0", reason="coupon ignored")
    svc.record_step(run.id, 3, "blocked", "stuck", reason="stuck on login")
    svc.finish_run(run.id, "Total was 0", "fail", ["x"])
    return {**seeded, "run": str(run.id)}


def test_carousel_steps_through_screenshots(shot_run):
    run = shot_run["run"]
    result = _render(shot_run, [{"hash": f"#/runs/{run}", "click": ["▸ Step 1", "▸ Step 3"], "actions": [
        {"click": "shot-1"}, {"wait": 80}, {"key": "ArrowRight"}, {"key": "ArrowRight"}, {"key": "ArrowRight"},
        {"key": "ArrowRight"}, {"key": "ArrowLeft"}, {"swipe": -100}, {"swipe": 100}, {"swipe": 10}, {"key": "Escape"}]}])
    acted, dots = result["steps"][0]["acted"], result["steps"][0]["dots"]
    assert "Step 1 of 3" in acted[1] and "E-one" in acted[1] and "passed" in acted[1]
    assert "Step 2 of 3" in acted[2] and "Total shown" in acted[2] and "Total was 0" in acted[2]
    assert "Step 3 of 3" in acted[3] and "stuck" in acted[3]
    assert "Step 3 of 3" not in acted[4] and "loose-shot" in acted[4]  # the loose image comes last, with no step
    assert "Step 3 of 3" not in acted[5]  # → at the end stays
    assert "Step 3 of 3" in acted[6]  # ← steps back
    assert "Step 3 of 3" not in acted[7] and "Step 3 of 3" in acted[8] and "Step 3 of 3" in acted[9]  # swipes; 10 px is none
    assert [d.split()[1:] for d in dots[1]] == [["ok", "on"], ["bad"], ["warn"], ["muted"]]
    assert [d.split()[1:] for d in dots[3]] == [["ok"], ["bad"], ["warn", "on"], ["muted"]]
    assert "Step 1 of 3" not in acted[-1] and dots[-1] == []  # Esc closed it


def test_carousel_swipe_steps_and_view_screenshots_opens_at_the_step(shot_run):
    run = shot_run["run"]
    result = _render(shot_run, [{"hash": f"#/runs/{run}/step/2", "actions": [
        {"click": "View screenshots"}, {"wait": 80}, {"swipe": -100}, {"swipe": 10}, {"swipe": 100}]}])
    acted = result["steps"][0]["acted"]
    assert "Step 2 of 3" in acted[1] and "Step 3 of 3" in acted[2]  # opened at step 2; a left swipe goes on
    assert "Step 3 of 3" in acted[3]  # 10 px is no swipe
    assert "Step 2 of 3" in acted[4]


def test_run_page_marks_unrecorded_steps_and_scrolls_to_a_step(seeded, svc):
    t = svc.draft_test("ACME", "Two steps", "", [Step("A", "ea"), Step("B", "eb")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "staging")
    pass_step(svc, run.id, 1, "ok")
    svc.finish_run(run.id, "partial", "blocked", ["stopped early"])
    result = _render(seeded, [{"hash": f"#/runs/{run.id}/step/2"}])
    step = result["steps"][0]
    assert "not run" in step["text"] and "eb" in step["text"]  # the step asked for is expanded
    assert result["scrolled"] == ["step-2"]


def test_run_page_links_bugs_in_node(failed_run):
    run = failed_run["run"]
    linked = [{"key": "ACME-B1", "tracker_key": "SHOP-1", "tracker_url": None, "summary": "Coupon ignored",
               "status": "filed", "step": 2, "note": "seen twice", "manual": True}]
    canned = {f"POST /api/runs/{run}/bugs/remove": {"ok": True, "removed": True, "linked_bugs": []},
              f"POST /api/runs/{run}/bugs": {"ok": True, "linked_bugs": linked, "results": [
        {"input": "SHOP-1", "bug": "ACME-B1", "created": True, "already_linked": False},
        {"input": "SHOP-2", "bug": "ACME-B2", "created": False,
         "already_linked": True}]}}
    result = _render(failed_run, [{"hash": f"#/runs/{run}", "click": ["Link bugs…"], "actions": [
        {"type": ["Bugs to link", "SHOP-1\nSHOP-2"]}, {"type": ["Step", "2"]}, {"type": ["Note", "seen twice"]}, {"wait": 50},
        {"click": "Link"}, {"wait": 150}, {"click": "Remove"}, {"wait": 150}]}], canned=canned)
    assert result["posts"][0]["body"] == {"add": ["SHOP-1", "SHOP-2"], "step": 2, "note": "seen twice"}
    assert result["posts"][1]["path"] == f"/api/runs/{run}/bugs/remove"
    assert result["posts"][1]["body"] == {"bug": "ACME-B1"}
    linked_text, after = result["steps"][0]["acted"][-3], result["steps"][0]["after"]
    assert "SHOP-1 —created" in linked_text and "SHOP-2 —already linked" in linked_text
    assert "(ACME-B1)" in linked_text and "(ACME-B2)" in linked_text and "[object" not in linked_text
    assert "Coupon ignored" in linked_text and "Remove" in linked_text  # the new bug is listed after Link
    assert "Coupon ignored" not in after and "No bugs linked to this run." in after  # and gone after Remove


def test_execution_rows_open_run_in_new_tab(full):
    result = _render(full, [{"hash": f"#/p/ACME/executions/{full['e1']}", "click": ["Details", "Details"]}])
    step = result["steps"][0]
    assert "1 passed" in step["clicked"][1] and "Open run ↗" in step["clicked"][1]
    links = [a for a in step["anchors"] if a["text"] == "Open run ↗"]
    assert links and all((a["target"], a["rel"]) == ("_blank", "noopener") and a["href"].startswith("#/runs/")
                         for a in links)


def test_run_page_rule_items_are_pinned_to_the_cited_revision(seeded, svc):
    run = svc.start_run(seeded["t1"], 1, "staging")
    pass_steps(svc, run.id)
    svc.finish_run(run.id, "fine", "pass")
    step = _getter(seeded)(f"/api/runs/{run.id}")["run"]["steps"][0]
    assert step["rule"]["basis"] == "rule" and step["rule"]["items"] == [
        {"item_id": str(seeded["kb"].item_id), "version": 1}]
    result = _render(seeded, [{"hash": f"#/runs/{run.id}", "click": ["▸ Step 1", "▸"]}])
    assert "Rule v1" in result["steps"][0]["clicked"][0]
    assert any(c.startswith(f"GET /api/refs/preview/knowledge/{seeded['kb'].item_id}?v=1") for c in result["calls"])


# ---- sessions and artifacts ----

@pytest.fixture
def session_world(shot_run, svc):
    """A session with an analysis artifact, one open question about a rule, a test step and a failed run step, and one
    knowledge proposal."""
    from assay.models import RefTarget

    w = shot_run
    s = svc.open_session("ACME", "ACME-7", "A", "analysis")
    art, _ = svc.save_artifact("ACME", session=s.key, kind="analysis", title="Analysis", body_md="Body")
    t1_id = svc.parse_ref("ACME", f"test:{w['t1']}")[0].id
    q = svc.open_question("ACME", "Is zero a price?", refs=[
        (RefTarget("knowledge", w["kb"].item_id), "evidence"), (RefTarget("test", t1_id, 1, 1), "evidence"),
        (RefTarget("run", svc._uuid(w["run"]), None, 2), "evidence")])
    prop = svc.propose_knowledge("ACME", "domain_rule", "Zero is free", "A price of zero is a gift", [])
    with svc.db.connect() as conn:
        conn.execute("update questions set session_id = %s where id = %s", (s.id, q.id))
        conn.execute("update knowledge_revisions set session_id = %s where id = %s", (s.id, prop.id))
    return {**w, "session": s.key, "artifact": art.key, "question": str(q.id), "item": str(prop.item_id)}


def test_sessions_tab_and_page_render(session_world):
    w = session_world
    result = _render(w, [
        {"hash": "#/p/ACME/sessions"},
        {"hash": f"#/p/ACME/sessions/{w['session']}"},
        {"hash": "#/p/ACME/sessions", "click": ["Done"]},
    ])
    listing, page, filtered = result["steps"]
    for want in ("Sessions 1", w["session"], "ACME-7", "Waiting", "1 question · 1 proposal", "Ongoing", "Running",
                 "Done", "Cancelled", "Anyone"):
        assert want in listing["text"], want
    assert f"#/p/ACME/sessions/{w['session']}" in [a["href"] for a in listing["anchors"]]
    for want in ("Timeline", "Analysis", "Is zero a price?", "Zero is free", "A price of zero is a gift", "Gates",
                 "analysis", "not approved", "Artifacts", w["artifact"], "v1 · draft"):
        assert want in page["text"], want
    for button in ("Answer", "Confirm", "Reject", "Edit and confirm", "Approve", "Export .md", "Export session .md",
                   "Export questions .md", "Close session", "Cancel session"):
        assert button in page["buttons"], button
    assert any("status=Ongoing%2CWaiting%2CRunning%2CDone" in c for c in result["calls"])  # the Done chip adds it
    assert "Done" in filtered["after"]


def test_code_report_listed_on_session_and_opens_its_own_page(session_world, svc):
    w = session_world
    src = svc.add_source("ACME", "code", "Impact analysis ACME-7", "# Technical analysis\n\nThe flag gates it.",
                         "code-analysis:ACME-7")
    result = _render(w, [{"hash": f"#/p/ACME/sessions/{w['session']}"}, {"hash": f"#/p/ACME/sources/{src.id}"}])
    page, report = result["steps"]
    assert "Code analysis" in page["text"] and "Impact analysis ACME-7" in page["text"]
    assert f"#/p/ACME/sources/{src.id}" in [a["href"] for a in page["anchors"]]
    for want in ("Impact analysis ACME-7", "Technical analysis", "The flag gates it.", w["session"]):
        assert want in report["text"], want
    assert "Export .md" in report["buttons"]
    assert f"#/p/ACME/sessions/{w['session']}" in [a["href"] for a in report["anchors"]]


def test_question_from_failed_step_shows_everything_inline(session_world):
    w = session_world
    result = _render(w, [{"hash": f"#/p/ACME/sessions/{w['session']}", "click": ["▸", "▸", "▸"]}])
    step = result["steps"][0]
    shown = step["clicked"][-1]
    assert "A price is positive" in shown                       # the rule
    assert "Enter 0" in shown and "Refused" in shown            # the test step
    assert "Total shown" in shown and "Total was 0" in shown    # the failed run step: expected and actual
    assert "Evidence" in shown and not any("CLICK FAILED" in c for c in step["clicked"])
    shots = [src for src in step["images"] if src.startswith("/api/evidence/")]
    assert shots and len(shots) == len(set(shots))              # the run's evidence strip, no image shown twice
    assert len(shots) == 4                                      # the run's four screenshots, once each (strip first)
    assert all(a["target"] == "_blank" and a["rel"] == "noopener" for a in step["anchors"]
               if (a["href"] or "").startswith("#/runs/"))


def test_session_writes_in_node(session_world):
    w = session_world
    key, item = w["session"], w["item"]
    ok = {"ok": True}
    canned = {f"POST /api/questions/{w['question']}/answer": {**ok, "question": {}},
              f"POST /api/knowledge/{item}/confirm": {**ok, "knowledge": {}},
              f"POST /api/knowledge/{item}/dispute": {**ok, "knowledge": {}},
              f"POST /api/sessions/{key}/gates/analysis/approve": {**ok, "gate": {}},
              f"POST /api/sessions/{key}/close": {**ok, "session": {}}}
    result = _render(w, [{"hash": f"#/p/ACME/sessions/{key}", "actions": [
        {"click": "Answer"}, {"wait": 50}, {"type": ["Answer", "Zero is refused"]}, {"wait": 50}, {"click": "Save answer"}, {"wait": 100},
        {"click": "Answer"}, {"wait": 50}, {"type": ["Answer", "Not sure"]}, {"check": "Record as an interview answer"}, {"wait": 50},
        {"click": "Save answer"}, {"wait": 100},
        {"click": "Confirm"}, {"wait": 100}, {"click": "Reject"}, {"wait": 100},
        {"click": "Approve"}, {"wait": 100},
        {"click": "Close session"}, {"wait": 50}, {"click": "Yes, close it"}, {"wait": 100}]}], canned=canned)
    failed = [(i, a[:60], a[-200:]) for i, a in enumerate(result["steps"][0]["acted"]) if "ACTION FAILED" in a]
    assert not failed, failed
    assert [(p["path"], p["body"]) for p in result["posts"]] == [
        (f"/api/questions/{w['question']}/answer", {"resolution": "Zero is refused", "record": True}),
        (f"/api/questions/{w['question']}/answer", {"resolution": "Not sure", "record": False}),
        (f"/api/knowledge/{item}/confirm", {"base_version": 1}),
        (f"/api/knowledge/{item}/dispute", {"base_version": 1}),
        (f"/api/sessions/{key}/gates/analysis/approve", {}),
        (f"/api/sessions/{key}/close", {})]
    assert all(p["headers"].get("X-Assay") == "1" for p in result["posts"])


def test_answer_conflict_refreshes_the_page_and_keeps_the_error(session_world):
    w = session_world
    key, q = w["session"], w["question"]
    conflict = {"__status": 409, "body": {"ok": False, "error": {"code": "conflict", "message": "already answered"}}}
    result = _render(w, [{"hash": f"#/p/ACME/sessions/{key}", "actions": [
        {"click": "Answer"}, {"wait": 50}, {"type": ["Answer", "Zero is refused"]}, {"wait": 50},
        {"click": "Save answer"}, {"wait": 300}]}], canned={f"POST /api/questions/{q}/answer": conflict})
    page = [c for c in result["calls"] if c.startswith("GET ") and f"/sessions/{key}" in c]
    assert len(page) >= 2, result["calls"]  # the page was fetched again after the refused write
    assert "already answered" in result["steps"][0]["acted"][-1] or "already answered" in result["steps"][0]["after"]


def test_session_buttons_hidden_once_closed(session_world, svc):
    svc.close_session(session_world["session"])
    result = _render(session_world, [{"hash": f"#/p/ACME/sessions/{session_world['session']}"}])
    buttons = result["steps"][0]["buttons"]
    assert "Close session" not in buttons and "Cancel session" not in buttons and "Approve" not in buttons
    assert "Export session .md" in buttons and "Done" in result["steps"][0]["text"]


def test_artifact_page_renders_markdown_safely(seeded, svc, tmp_path):
    s = svc.open_session("ACME", "ACME-9", "A", "analysis")
    body = ("# Summary\n\nSee [the spec](https://example.invalid/spec) and **this** `code`.\n\n"
            "<script>alert(1)</script>\n\n| Case | Result |\n| --- | --- |\n| zero | refused |\n| -5 | refused |\n\n"
            "- one\n- two\n")
    data = {"findings": [{"id": "F1", "text": "Zero is accepted", "severity": "high", "refs": [f"test:{seeded['t1']}"]}]}
    art, _ = svc.save_artifact("ACME", session=s.key, kind="review", title="Review", body_md=body, data=data)
    f = tmp_path / "comment.md"
    f.write_text(body)
    svc.record_post(art.key, 1, f, "acme/shop#12")
    bare, _ = svc.save_artifact("ACME", session=s.key, kind="pr_check", title="PR check", body_md="Plain",
                                data={"posting": "not_recorded"})
    result = _render(seeded, [{"hash": f"#/p/ACME/artifacts/{art.key}"}, {"hash": f"#/p/ACME/artifacts/{bare.key}"}])
    page, other = result["steps"]
    assert "<script>alert(1)</script>" in page["text"]  # shown as text
    assert page["tags"].get("script", 0) == 0
    assert page["tags"]["tr"] == 3 and page["tags"]["th"] == 2 and page["tags"]["td"] == 4  # a head row and two rows
    assert page["tags"]["li"] == 3  # two list items and the one post
    for want in ("Review", "v1 · draft", "posted to acme/shop#12 by tester on", "Summary", "the spec", "zero", "refused",
                 "Findings", "Zero is accepted", "severity: high", "Evidence", seeded["t1"], "Approve v1", "Export .md"):
        assert want in page["text"], want
    assert "https://example.invalid/spec" not in page["text"]  # the address is the title, not text
    assert "draft (posting not recorded)" in other["text"]


def test_artifact_page_approve_and_version_select_in_node(seeded, svc):
    s = svc.open_session("ACME", "ACME-9", "A", "analysis")
    art, _ = svc.save_artifact("ACME", session=s.key, kind="review", title="Review", body_md="First")
    svc.save_artifact("ACME", artifact=art.key, title="Review", body_md="Second")
    canned = {f"POST /api/artifacts/{art.key}/approve": {"ok": True, "artifact": {}}}
    result = _render(seeded, [{"hash": f"#/p/ACME/artifacts/{art.key}", "actions": [
        {"choose": ["Version", "1"]}, {"wait": 150}, {"click": "Approve v1"}, {"wait": 50}, {"click": "Approve"},
        {"wait": 100}, {"click": "Export .md"}]}], canned=canned)
    step = result["steps"][0]
    assert "Second" in step["text"] and "Approve v2" in step["text"]
    assert "First" in step["acted"][1] and "Approve v1" in step["acted"][1]
    assert [(p["path"], p["body"]) for p in result["posts"]] == [(f"/api/artifacts/{art.key}/approve", {"version": 1})]
    assert result["downloads"] == [{"href": f"/api/export/artifact/{art.key}?v=1", "download": ""}]


def test_run_page_marks_uncertain_request_step(seeded, svc, tmp_path):
    t = svc.draft_test("ACME", "Gap flow", "", [Step("One", "E1"), Step("Two", "E2")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "staging")
    svc.set_run_video(run.id, "started")
    svc.record_step(run.id, 1, "assertion_failed", "bad", reason="why")
    svc.record_step(run.id, 2, "assertion_failed", "bad", reason="why")
    reqs = [{"step": 2, "step_uncertain": True, "possible_steps": [1, 2], "method": "GET",
             "url": "https://x.test/a", "status": 200}]
    (tmp_path / "net.json").write_text(json.dumps({"assay_network": 1, "count": 1, "requests": reqs}))
    svc.add_evidence(run.id, tmp_path / "net.json", "network", kind="network")
    svc.finish_run(run.id, "bad", "fail", ["x"])
    result = _render({**seeded}, [{"hash": f"#/runs/{run.id}", "click": ["Requests (1)"]}])
    assert "step 1–2?" in result["steps"][0]["text"]


def test_execution_page_strikes_void_run(seeded, svc):
    t = svc.draft_test("ACME", "Strike", "", [Step("A", "ea")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "staging")
    pass_steps(svc, run.id)
    svc.finish_run(run.id, "ok", "pass")
    svc.void_run(run.id, "ran on the wrong account")
    result = _render(seeded, [{"hash": f"#/p/ACME/executions/{svc.get_run(run.id).execution_key}",
                               "click": ["Details"]}])
    text = result["steps"][0]["clicked"][0]
    assert "void" in text and "ran on the wrong account" in text and "not run" in result["steps"][0]["text"]
    page = _render(seeded, [{"hash": f"#/runs/{run.id}"}])["steps"][0]["text"]
    assert "Void: ran on the wrong account" in page


def test_data_issue_pill_and_note(seeded, svc):
    t = svc.draft_test("ACME", "Data", "", [Step("A", "ea")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "staging")
    start_video(svc, run.id)
    svc.record_step(run.id, 1, "data_issue", "", "no unlocked account found", data_note="used user B instead of A: A is locked")
    svc.finish_run(run.id, "x", "data_issue")
    ex = svc.get_run(run.id).execution_key
    detail = _render(seeded, [{"hash": f"#/p/ACME/executions/{ex}", "click": ["Details"]}])["steps"][0]
    assert "Data issue" in detail["text"] and "Data issue" in detail["clicked"][0]
    page = _render(seeded, [{"hash": f"#/runs/{run.id}"}])["steps"][0]["text"]
    assert "Data issue" in page and "Data used: used user B instead of A: A is locked" in page



# ---- exploration sessions and where a test came from ----

@pytest.fixture
def explored_world(seeded, svc):
    """The seeded project plus an exploration that made a test, two knowledge items and a question, with a trial round
    holding one passed and one failed run. The seeded t1 reads as inferred from it; t2 keeps no origin."""
    proj = svc.get_project("ACME")
    svc.update_project_settings("ACME", proj.settings_version,
                                {**proj.settings, "roles": {"member": {"description": "regular user"}}})
    e = svc.start_exploration("ACME", "staging", ["member"], goal="Learn sharing")
    agent = svc.start_agent_run("ACME", "explorer", str(e.id), "survey", e.session, None)
    made = svc.draft_test("ACME", "Share a list", "", [Step("Open", "Shown", "observed")], agent_run_id=agent.id)
    svc.propose_knowledge("ACME", "domain_rule", "Sharing rule", "A list can be shared", [], agent_run_id=agent.id)
    svc.propose_knowledge("ACME", "flow", "Share flow", "Open, press share", [], agent_run_id=agent.id)
    svc.open_question("ACME", "Who may share?", agent_run_id=agent.id)
    svc.skip_test_reviews([made.key])
    rnd = svc.start_trial_round("ACME", "staging", [made.key], exploration_id=str(e.id))
    for verdict in ("runnable", "mismatch"):
        run = svc.start_run(made.key, 1, "staging", kind="trial", trial_round=rnd["key"])
        pass_steps(svc, run.id)
        svc.finish_run(run.id, "tried", verdict)
    with svc.db.connect() as conn:
        conn.execute("update test_versions set session_id = (select id from sessions where key = %s), "
                     "provenance = 'inferred' where version = 1 and test_id = (select id from tests where key = %s)",
                     (e.session, seeded["t1"]))
    return {**seeded, "session": e.session, "made": made.key, "round": rnd["key"]}


def test_exploration_session_page_render(explored_world):
    w = explored_world
    result = _render(w, [{"hash": f"#/p/ACME/sessions/{w['session']}"}])
    page = result["steps"][0]
    for want in ("Exploration", "Learn sharing", "staging", "member", "budget used", "Tests created", w["made"],
                 "Share a list", "v1 · draft", "Knowledge", "Sharing rule", "domain rule", "Share flow", "flow",
                 "Questions", "Who may share?", "Price must be above zero", "Trial rounds", w["round"], "1 mismatch", "Runs"):  # the round's latest try, as its page counts
        assert want in page["text"], want
    assert page["buttons"].count("Export .md") == 2 and "Export tests .md" in page["buttons"]  # a row per test (made and inferred) and all
    hrefs = [a["href"] for a in page["anchors"]]
    assert f"#/p/ACME/tests/{w['made']}" in hrefs and f"#/p/ACME/executions/trial/{w['round']}" in hrefs
    assert sum(h.startswith("#/runs/") for h in hrefs) == 2


def test_exploration_session_knowledge_filtered_by_type(explored_world):
    w = explored_world
    result = _render(w, [{"hash": f"#/p/ACME/sessions/{w['session']}", "actions": [{"choose": ["Type", "flow"]}, {"wait": 100}]}])
    after = result["steps"][0]["acted"][-1]
    assert "Share flowflow" in after and "Sharing ruledomain rule" not in after  # the section; proposals list both


def test_test_page_shows_origin(explored_world):
    w = explored_world
    result = _render(w, [{"hash": f"#/p/ACME/tests/{w['made']}"}, {"hash": f"#/p/ACME/tests/{w['t1']}"},
                         {"hash": f"#/p/ACME/tests/{w['t2']}"}])
    recorded, inferred, unknown = (s["text"] for s in result["steps"])
    assert f"From {w['session']} (recorded)" in recorded
    assert f"probably from {w['session']} (by time)" in inferred and "From " not in inferred
    assert "origin not recorded" in unknown and "From " not in unknown and "probably" not in unknown


def test_area_knowledge_type_filter(mapped, svc):
    """The area page's Knowledge tab filters by type (every type offered, None shown for a type without items)."""
    m = mapped
    svc.propose_knowledge("ACME", "domain_rule", "Coupon limit", "One coupon per order", [], area=m["checkout"])
    svc.propose_knowledge("ACME", "flow", "Pay by card", "Card, then confirm", [], area=m["checkout"])
    result = _render(m, [
        {"hash": f"#/p/ACME/areas/{m['checkout']}", "click": ["Knowledge 2"]},
        {"actions": [{"choose": ["Type", "flow"]}, {"wait": 100}]},
        {"actions": [{"choose": ["Type", "role"]}, {"wait": 100}]},
        {"actions": [{"choose": ["Type", ""]}, {"wait": 100}]},
    ])
    first, flow, role, everything = result["steps"]
    opened = first["clicked"][0]
    assert "Coupon limit" in opened and "Pay by card" in opened and "Type" in opened
    assert "Pay by card" in flow["after"] and "Coupon limit" not in flow["after"]
    assert "No knowledge of this type here." in role["after"] and "Pay by card" not in role["after"]
    assert "Coupon limit" in everything["after"] and "Pay by card" in everything["after"]


def test_story_session_page_renders_pr_checks_and_reopened(session_world, svc):
    w = session_world
    svc.close_session(w["session"])
    svc.open_session("ACME", "ACME-7", "A", "analysis")  # reopens it
    pr = svc.open_session("ACME", "acme/web#7", "pr", "pr", subject_kind="pr")
    svc.save_artifact("ACME", session=pr.key, kind="pr_check", title="PR check acme/web#7", body_md="ok",
                      data={"verdict": "Ready with concerns", "items": ["ACME-7"]})
    result = _render(w, [{"hash": f"#/p/ACME/sessions/{w['session']}"}])
    page = result["steps"][0]
    for want in ("PR checks", pr.key, "PR check acme/web#7", "Ready with concerns", "reopened by"):
        assert want in page["text"], want
    assert f"#/p/ACME/sessions/{pr.key}" in [a["href"] for a in page["anchors"]]


def test_execution_row_links_to_run_in_one_click(full):
    result = _render(full, [{"hash": f"#/p/ACME/executions/{full['e1']}"}])
    links = [a for a in result["steps"][0]["anchors"] if a["text"] == "Open run ↗"]
    assert links and all((a["target"], a["rel"]) == ("_blank", "noopener") and a["href"].startswith("#/runs/")
                         for a in links)


def test_execution_page_filter_passed_and_approve_selected(seeded, svc):
    """An execution page filters to Passed (ticking them), Approve selected posts the ticked tests with the execution
    key and lists what was approved and what was skipped, with the reason; the trial round page does the same."""
    keys = []
    for title in ("Alpha", "Beta", "Gamma"):
        keys.append(svc.draft_test("ACME", title, "", [Step("Do", "Done")]).key)
        svc.approve_test(keys[-1], 1)
    e = svc.start_execution("ACME", keys, "staging")["execution"]
    svc.approve_gate(e.key, "execution")
    for key, verdict in zip(keys, ("pass", "fail", "pass")):
        run = svc.start_run(key, 1, "staging", execution=e.key, method="manual")
        if verdict == "pass":
            pass_steps(svc, run.id)
            svc.finish_run(run.id, "ok", "pass")
        else:
            svc.finish_run(run.id, "bad", "fail", ["x"])
    drafty = svc.draft_test("ACME", "Delta", "", [Step("Do", "Done")]).key
    svc.skip_test_reviews([drafty])
    rnd = svc.start_trial_round("ACME", "staging", [drafty])["key"]
    trial = svc.start_run(drafty, 1, "staging", kind="trial", trial_round=rnd)
    pass_steps(svc, trial.id)
    svc.finish_run(trial.id, "ok", "runnable")
    done = {"ok": True, "approved": [{"test": keys[0], "version": 1}],
            "skipped": [{"test": keys[2], "reason": "already approved"}]}
    result = _render(seeded, [
        {"hash": f"#/p/ACME/executions/{e.key}", "click": ["Passed"]},
        {"click": ["Approve selected"]},
        {"hash": f"#/p/ACME/executions/{e.key}", "click": ["Not passed"]},
        {"hash": f"#/p/ACME/executions/trial/{rnd}", "click": ["Passed", "Approve selected"]},
    ], canned={"POST /api/p/ACME/approve-from-runs": done})
    passed, after, failed, trial_page = result["steps"]
    assert "Approve selected (2)" in passed["clicked"][0]
    assert keys[0] in passed["clicked"][0] and keys[2] in passed["clicked"][0] and "Beta" not in passed["clicked"][0]
    for want in ("Approved 1", f"{keys[0]} v1", "Skipped 1", f"{keys[2]}: already approved"):
        assert want in after["clicked"][0], want
    assert "Beta" in failed["clicked"][0] and "Alpha" not in failed["clicked"][0]
    assert "Approve selected (1)" in trial_page["clicked"][0] and "Delta" in trial_page["clicked"][0]
    assert result["posts"][0]["path"] == "/api/p/ACME/approve-from-runs"
    assert result["posts"][0]["body"] == {"source": e.key, "tests": [keys[0], keys[2]]}
    assert result["posts"][1]["body"] == {"source": rnd, "tests": [drafty]}


HINT = "Executions run approved versions; drafts are approved from trial rounds."


def test_execution_page_hints_where_drafts_are_approved_not_trial_page(seeded, svc):
    key = svc.draft_test("ACME", "Alpha", "", [Step("Do", "Done")]).key
    svc.approve_test(key, 1)
    e = svc.start_execution("ACME", [key], "staging")["execution"]
    drafty = svc.draft_test("ACME", "Delta", "", [Step("Do", "Done")]).key
    svc.skip_test_reviews([drafty])
    rnd = svc.start_trial_round("ACME", "staging", [drafty])["key"]
    result = _render(seeded, [{"hash": f"#/p/ACME/executions/{e.key}"}, {"hash": f"#/p/ACME/executions/trial/{rnd}"}])
    execution, trial = result["steps"]
    assert HINT in execution["text"] and HINT not in trial["text"]


def test_test_page_marks_a_voided_trial_run_void_without_details(seeded, svc):
    t = svc.draft_test("ACME", "Coupon expires", "", [Step("A", "ea")])
    run = svc.start_run(t.key, 1, "staging", kind="trial")
    pass_steps(svc, run.id)
    svc.finish_run(run.id, "ok", "runnable")
    svc.void_run(run.id, "wrong account")
    page = _render(seeded, [{"hash": f"#/p/ACME/tests/{t.key}", "click": ["Trial runs 1"]}])["steps"][0]["clicked"][0]
    assert "void" in page.lower() and "Details" in page  # marked in the main row, Details closed


def test_execution_row_opens_latest_non_void_run(seeded, svc):
    key = svc.draft_test("ACME", "Alpha", "", [Step("Do", "Done")]).key
    svc.approve_test(key, 1)
    e = svc.start_execution("ACME", [key], "staging")["execution"]
    svc.approve_gate(e.key, "execution")
    first = svc.start_run(key, 1, "staging", execution=e.key, method="manual")
    svc.finish_run(first.id, "bad", "fail", ["x"])
    second = svc.start_run(key, 1, "staging", execution=e.key, method="manual")
    svc.finish_run(second.id, "bad", "fail", ["y"])
    svc.void_run(second.id, "wrong account")
    page = _render(seeded, [{"hash": f"#/p/ACME/executions/{e.key}"}])["steps"][0]
    links = [a for a in page["anchors"] if a["text"] == "Open run ↗" and a["class"] == "runlink"]
    assert [a["href"] for a in links] == [f"#/runs/{first.id}"]


def test_test_page_executions_tab_run_link_has_runlink_class(full):
    page = _render(full, [{"hash": f"#/p/ACME/tests/{full['t1']}", "click": ["Executions"]}])["steps"][0]
    links = [a for a in page["anchors"] if a["text"] == "Open run ↗"]
    assert links and all(a["class"] == "runlink" for a in links)


# ---- knowledge evolution: proposals waiting beside a confirmed rule ----

@pytest.fixture
def evolving(seeded, svc):
    """"Prices" confirmed at v2, with v3 waiting beside it: a proposal from an analysis session (changed body)."""
    kb = seeded["kb"]
    svc.revise_knowledge(kb.item_id, 1, status="confirmed")
    sess = svc.open_session("ACME", "ACME-7", "A", "analysis")
    svc.revise_knowledge(kb.item_id, 2, body="A price is positive and below 10000", session=sess.key)
    return {**seeded, "item": str(kb.item_id), "session": sess.key}


def _get(world, path):
    resp, payload = _call(world["port"], "GET", path, cookie=world["cookie"])
    assert resp.status == 200, (path, payload)
    return json.loads(payload)


def test_knowledge_evolution_accept_from_page(evolving, svc):
    w = evolving
    item, path = w["item"], f"/api/knowledge/{w['item']}"
    before = _get(w, path)
    svc.accept_proposal(item, 3, note="looks right")  # what the canned POST stands for
    after = _get(w, path)
    result = _render(w, [
        {"hash": f"#/p/ACME/knowledge/{item}"},
        {"actions": [{"type": ["Note for accepting v3", "looks right"]}, {"wait": 100}, {"click": "Accept"}, {"wait": 200}]},
    ], canned={f"GET {path}": {"__before": before, "__after": after},
               f"POST {path}/proposals/3/accept": {"ok": True, "knowledge": {}}})
    shown, accepted = result["steps"]
    for want in (f"Proposed change from {w['session']}", "A price is positive and below 10000", "A price is positive",
                 "Accept", "Reject", "Assumption"):
        assert want in shown["text"], want
    # the history row of the proposed v3 shows its label and that it waits (its status "proposed" is not shown as text)
    history = shown["text"].split("Revisions and decisions", 1)[1]
    assert "v3Assumption" in history and "waiting for a decision" in history
    assert result["posts"] == [{"path": f"{path}/proposals/3/accept", "body": {"note": "looks right"},
                                "headers": HEADERS}]
    text = accepted["after"]
    assert "Proposed change from" not in text
    assert "A price is positive and below 10000" in text
    assert "accepted by" in text and "looks right" in text
    assert "Where did this come from" in text


def test_knowledge_evolution_reject_needs_reason(evolving):
    w = evolving
    item, path = w["item"], f"/api/knowledge/{w['item']}"
    result = _render(w, [
        {"hash": f"#/p/ACME/knowledge/{item}"},
        {"actions": [{"type": ["Reason for rejecting v3", "not what the spec says"]}, {"wait": 100}]},
        {"actions": [{"click": "Reject"}, {"wait": 200}]},
    ], canned={f"POST {path}/proposals/3/reject": {"ok": True, "knowledge": {}}})
    empty, typed, rejected = result["steps"]
    assert "Reject" in empty["disabled"]
    assert "Reject" not in typed["disabled"]
    assert result["posts"] == [{"path": f"{path}/proposals/3/reject", "body": {"reason": "not what the spec says"},
                                "headers": HEADERS}]


def test_knowledge_evolution_from_sessions_batch(evolving, svc):
    w = evolving
    item = w["item"]
    other = svc.propose_knowledge("ACME", "domain_rule", "Delivery fee", "Fee is 5", [])
    svc.revise_knowledge(other.item_id, 1, status="confirmed")
    svc.revise_knowledge(other.item_id, 2, body="Fee is 7 after the flag", session=w["session"],
                         planned_for="ACME-12", planned_when="flag new_fees")
    result = _render(w, [
        {"hash": "#/p/ACME/knowledge/from-sessions"},
        {"actions": [{"check": "Select Prices v3"}, {"wait": 100}, {"click": "Confirm selected"}, {"wait": 200}]},
    ], canned={"POST /api/p/ACME/knowledge/confirm-many": {"ok": True, "confirmed": []}})
    listing, batch = result["steps"]
    for want in (w["session"], "Prices", "Delivery fee", "Planned for ACME-12", "Confirm selected"):
        assert want in listing["text"], want
    assert "Confirm selected" in listing["disabled"]  # nothing ticked yet
    assert any(a["href"] == f"#/p/ACME/knowledge/{other.item_id}" for a in listing["anchors"])
    assert result["calls"].count("GET /api/p/ACME/knowledge/from-sessions") >= 1
    assert result["posts"] == [{"path": "/api/p/ACME/knowledge/confirm-many",
                                "body": {"items": [{"item_id": item, "version": 3}]}, "headers": HEADERS}]


def test_knowledge_evolution_note_dismissed_once(evolving):
    w = evolving
    result = _render(w, [
        {"hash": "#/p/ACME/knowledge"},
        {"actions": [{"click": "Got it"}, {"wait": 100}]},
        {"hash": "#/p/ACME/tests"},
        {"hash": "#/p/ACME/knowledge"},
    ])
    first, dismissed, away, again = result["steps"]
    note = ("Current now means the latest confirmed revision. Changes proposed to a confirmed rule wait beside it "
            "until accepted.")
    assert note in first["text"]
    assert note not in dismissed["after"]
    assert note not in again["text"] and "Prices" in again["text"]


def test_knowledge_evolution_planned_approve_then_activate(evolving, svc):
    w = evolving
    item, path = w["item"], f"/api/knowledge/{w['item']}"
    svc.reject_proposal(item, 3, "superseded by the planned change")
    planned = svc.revise_knowledge(item, 2, body="A price is positive, free items allowed", planned_for="ACME-12",
                                   planned_when="flag free_items", session=w["session"])
    before = _get(w, path)
    svc.accept_proposal(item, planned.version, planned=True)
    after = _get(w, path)
    result = _render(w, [
        {"hash": f"#/p/ACME/knowledge/{item}"},
        {"actions": [{"click": "Approve as planned"}, {"wait": 200}]},
        {"actions": [{"click": "Activate (shipped)"}, {"wait": 200}]},
    ], canned={f"GET {path}": {"__before": before, "__after": after},
               f"POST {path}/proposals/{planned.version}/accept": {"ok": True, "knowledge": {}},
               f"POST {path}/proposals/{planned.version}/activate": {"ok": True, "knowledge": {}}})
    shown, approved, activated = result["steps"]
    assert "Planned for ACME-12 (flag free_items)" in shown["text"]
    assert "Approve as planned" in shown["buttons"] and "Reject" in shown["buttons"]
    assert "Activate (shipped)" not in shown["buttons"] and "Accept" not in shown["buttons"]
    assert "Activate (shipped)" in approved["buttons"]
    assert "Approved, planned for ACME-12" in approved["after"]
    n = planned.version
    assert [p["path"] for p in result["posts"]] == [f"{path}/proposals/{n}/accept", f"{path}/proposals/{n}/activate"]
    assert result["posts"][0]["body"] == {"planned": True}


def test_knowledge_evolution_confirm_selected_with_nothing_picked_posts_nothing(evolving):
    w = evolving
    result = _render(w, [
        {"hash": "#/p/ACME/knowledge/from-sessions"},
        {"actions": [{"click": "Confirm selected"}, {"wait": 200}]},
    ], canned={"POST /api/p/ACME/knowledge/confirm-many": {"ok": True, "confirmed": []}})
    assert "Confirm selected" in result["steps"][0]["disabled"]
    assert result["posts"] == []


def test_knowledge_evolution_batch_drops_picks_that_stopped_being_batchable(evolving, svc):
    w = evolving
    other = svc.propose_knowledge("ACME", "domain_rule", "Delivery fee", "Fee is 5", [])
    svc.revise_knowledge(other.item_id, 1, status="confirmed")
    svc.revise_knowledge(other.item_id, 2, body="Fee is 7", session=w["session"])
    path = "/api/p/ACME/knowledge/from-sessions"
    before = _get(w, path)
    after = json.loads(json.dumps(before))
    for s in after["sessions"]:  # meanwhile Prices v3 went stale
        for p in s["proposals"]:
            if p["title"] == "Prices":
                p["stale"], p["batchable"] = True, False
    refused = {"__status": 409, "body": {"ok": False, "error": {"code": "conflict", "message": "Prices v3 is stale"}}}
    result = _render(w, [
        {"hash": "#/p/ACME/knowledge/from-sessions"},
        {"actions": [{"check": "Select Prices v3"}, {"wait": 100}, {"click": "Confirm selected"}, {"wait": 200}]},
        {"actions": [{"check": "Select Delivery fee v3"}, {"wait": 100}, {"click": "Confirm selected"}, {"wait": 200}]},
    ], canned={f"GET {path}": {"__before": before, "__after": after},
               "POST /api/p/ACME/knowledge/confirm-many": refused})
    first, second = result["steps"][1], result["steps"][2]
    assert "Prices v3 is stale" in first["after"]  # the server's own message, not a generic one
    posts = [p["body"]["items"] for p in result["posts"]]
    assert [{"item_id": w["item"], "version": 3}] in posts[:1]
    assert posts[1] == [{"item_id": str(other.item_id), "version": 3}]  # the stale pick is not sent again


def test_knowledge_evolution_page_renders_when_storage_throws(evolving):
    result = _render(evolving, [{"hash": "#/p/ACME/knowledge"}], storage_throws=True)
    text = result["steps"][0]["text"]
    assert "Prices" in text and "Current now means the latest confirmed revision." in text


def test_knowledge_evolution_pending_visible_outside_the_item_page(evolving, svc):
    from assay.models import Citation

    w = evolving
    other = svc.propose_knowledge("ACME", "domain_rule", "Delivery fee", "Fee is 5", [])
    svc.revise_knowledge(other.item_id, 1, status="confirmed")
    svc.revise_knowledge(other.item_id, 2, body="Fee is 7")  # outside any session
    doc = svc.add_source("ACME", "document", "Spec", "Prices are positive numbers.", "spec.md")
    svc.revise_knowledge(w["item"], 2, citations=[Citation(doc.id, "Prices are positive")], session=w["session"])
    result = _render(w, [{"hash": "#/p/ACME/knowledge"}, {"hash": "#/p/ACME/knowledge/from-sessions"},
                         {"hash": "#/p/ACME/approvals"}, {"hash": f"#/p/ACME/knowledge/{w['item']}"}])
    listing, sessions, approvals, detail = (s["text"] for s in result["steps"])
    assert "2 proposals waiting" in listing and "1 proposal waiting" in listing
    assert "No session" in sessions and "Delivery fee" in sessions
    assert "proposed change beside the current rule" in approvals and "Review" in approvals
    assert "Also changes its citations, basis" in detail


def test_knowledge_page_shows_each_cited_source_once(seeded, svc):
    """Citations live under Sources (with their quotes). Evidence leaves them out, so revisions that keep citing the
    same document do not repeat it there, and "Where did this come from" names each cited source once."""
    from assay.models import Citation

    doc = svc.add_source("ACME", "document", "Floating spec", "Trial days are free. No fee. Auto-switch.", "spec.md")
    cites = [Citation(doc.id, "Trial days are free"), Citation(doc.id, "No fee"), Citation(doc.id, "Auto-switch")]
    k = svc.propose_knowledge("ACME", "domain_rule", "Floating trial", "No fee in trial", cites)
    svc.revise_knowledge(k.item_id, 1, body="No fee in trial, then switch")
    svc.revise_knowledge(k.item_id, 2, body="No floating fee in trial, then switch")
    text = _render(seeded, [{"hash": f"#/p/ACME/knowledge/{k.item_id}"}])["steps"][0]["text"]
    evidence = text.split("Evidence", 1)[1].split("Referenced by", 1)[0]
    assert "Floating spec" not in evidence and "Nothing linked as evidence." in evidence
    origin = text.split("Where did this come from", 1)[1].split("Revisions and decisions", 1)[0]
    assert origin.count("quoted from Floating spec") == 1
    assert all(q in text.split("Sources", 1)[1] for q in ("Trial days are free", "No fee", "Auto-switch"))


def test_session_phases_now_line_rendered(session_world, svc):
    from assay.service import Service

    w = session_world
    alex = Service.for_local_user(svc.db, "alex")
    svc.log_phase("ACME-7", "grooming", step="challenging the story", project="ACME")
    alex.log_phase("ACME-7", "exploration", project="ACME")
    Service.for_local_user(svc.db, "sam").log_phase("ACME-7", "test_design", done=True, project="ACME")
    alex.start_agent_run("ACME", "explorer", "ACME-7", "story", w["session"], None)
    with svc.db.connect() as conn:
        conn.execute("""update session_events set created_at = now() - interval '5 hours'
                        where kind = 'phase' and actor_id = (select id from users where name = 'tester')""")
    result = _render(w, [{"hash": f"#/p/ACME/sessions/{w['session']}"}, {"hash": "#/p/ACME/sessions"}])
    page, listing = result["steps"]
    for want in ("Now", "tester: last seen 5 h ago (grooming)", "alex: exploration", "grooming (challenging the story)"):
        assert want in page["text"], want
    assert "started by alex" in page["text"]
    assert "sam: finished test design, just now" in page["text"] or "sam: finished test design," in page["text"]
    assert "alex: exploration" in listing["text"] and "last seen 5 h ago (grooming)" in listing["text"]


def _approvals_with_evidence(full, items):
    body = _getter(full)("/api/p/ACME/approvals")
    body["questions"][0]["evidence"] = items
    return {"GET /api/p/ACME/approvals": body}


def _ev(i, **kw):
    return {"id": f"0000000{i}-0000-0000-0000-000000000000", "label": f"shot-{i}", "media_type": "image/png",
            "kind": "screenshot", "step": None, "run_id": None, "via": "question", **kw}


def test_question_evidence_strip(full):
    """8 screenshots on a question: 6 thumbnails and "+2 more"; a thumbnail opens the viewer, "+2 more" the rest."""
    canned = _approvals_with_evidence(full, [_ev(i, step=i if i == 2 else None) for i in range(1, 9)])
    result = _render(full, [
        {"hash": "#/p/ACME/approvals", "click": ["Questions 1"]},
        {"actions": [{"click": "shot-1"}, {"wait": 80}, {"key": "ArrowRight"}, {"key": "Escape"}, {"click": "+2 more"},
                     {"wait": 80}]},
    ], canned)
    first, second = result["steps"]
    assert len(first["images"]) == 6 and "+2 more" in first["buttons"]
    assert "Evidence 1 of 8" in second["acted"][1] and "Evidence 2 of 8" in second["acted"][2]
    assert "Evidence 2 of 8" not in second["acted"][3]  # Esc closed it
    assert len(second["images"]) == 8 and "+2 more" not in second["buttons"]


def test_question_evidence_chips_and_page_html_view(full):
    canned = _approvals_with_evidence(full, [
        _ev(1, kind="page_html", media_type="text/html", label="checkout page"),
        _ev(2, kind="console", media_type="text/plain", label="console errors"),
    ])
    result = _render(full, [{"hash": "#/p/ACME/approvals", "click": ["Questions 1"]}], canned)
    anchors = {a["text"]: a for a in result["steps"][0]["anchors"] if a["class"] == "chip"}
    page, other = anchors["Page HTML: checkout page"], anchors["console: console errors"]
    assert page["href"].endswith("/api/evidence/00000001-0000-0000-0000-000000000000/view")
    assert other["href"].endswith("/api/evidence/00000002-0000-0000-0000-000000000000")
    assert page["target"] == "_blank" and result["steps"][0]["images"] == []


def test_db_badge(seeded):
    remote = {"ok": True, "mode": "remote", "url": "assay@db.example.com:5432/assay", "server_version": "16.2",
              "schema_version": 27, "latest_schema": 27, "projects": 1, "size_bytes": 5242880, "blob_bytes": 0}
    result = _render(seeded, [{"hash": "#/"}], {"GET /api/db": remote})
    assert "DB: remote · db.example.com" in result["steps"][0]["text"]
    assert "assay@" not in result["steps"][0]["text"]
    local = _render(seeded, [{"hash": "#/"}], {"GET /api/db": {**remote, "mode": "local", "url": ""}})
    assert "DB: local" in local["steps"][0]["text"]
    down = _render(seeded, [{"hash": "#/"}], {"GET /api/db": {"__status": 500, "body": {"ok": False, "error": {
        "code": "unavailable", "message": "no database"}}}})
    assert "DB: unavailable" in down["steps"][0]["text"]


def test_mark_page_renders(seeded, svc):
    """Badges on the Knowledge list, the item page and the test page; the mark page shows both items side by side
    with Dismiss, Close and the two retire buttons, all sending the note."""
    kb = seeded["kb"]
    other = svc.propose_knowledge("ACME", "domain_rule", "Prices above zero", "A price is above zero", [])
    mark = svc.add_pair_mark("ACME", "knowledge", kb.item_id, other.item_id, "same rule")
    t_mark = svc.add_pair_mark("ACME", "test", seeded["t1"], seeded["t2"], "look alike")
    mid, a, b = mark["id"], mark["a"], mark["b"]
    result = _render(seeded, [
        {"hash": "#/p/ACME/knowledge"},
        {"hash": f"#/p/ACME/knowledge/{kb.item_id}"},
        {"hash": f"#/p/ACME/tests/{seeded['t1']}"},
        {"hash": f"#/p/ACME/marks/{mid}",
         "actions": [{"type": ["Note", "same thing"]}, {"wait": 50}, {"click": "Retire A into B"}, {"wait": 150},
                     {"click": "Dismiss"}, {"wait": 150}]},
        {"hash": f"#/p/ACME/marks/{t_mark['id']}"},
    ], canned={f"POST /api/knowledge/{a}/retire": {"ok": True, "item": a, "into": b, "closed_marks": 1},
               f"POST /api/marks/{mid}/dismiss": {"ok": True, "mark": {}}})
    listing, item, test, page, test_page = result["steps"]
    assert "1 open mark" in listing["text"]
    assert "possible duplicate" in item["text"] and "Prices above zero" in item["text"]
    assert "possible duplicate" in test["text"]
    for want in ("Possible duplicate", "same rule", "Prices", "Prices above zero", "A price is positive",
                 "A price is above zero", "Dismiss", "Close", "Retire A into B", "Retire B into A", "Note"):
        assert want in page["text"], want
    assert "Retire A into B" not in test_page["text"] and "Dismiss" in test_page["text"]
    assert result["posts"][0]["path"] == f"/api/knowledge/{a}/retire"
    assert result["posts"][0]["body"] == {"into": b, "note": "same thing"}
    assert result["posts"][1]["path"] == f"/api/marks/{mid}/dismiss"
    assert result["posts"][1]["body"] == {"note": "same thing"}


def test_archived_project_is_read_only_and_picker_toggle(seeded, svc):
    svc.create_project("OLD", "Old Shop", {})
    svc.archive_project("OLD", "shipped and done")
    result = _render(seeded, [
        {"hash": "#/", "click": ["Show archived"]},
        {"hash": "#/p/OLD/tests"},
    ])
    home, old = result["steps"]
    assert "Show archived" in home["text"]
    assert "GET /api/projects?archived=1" in result["calls"]
    assert "archived" in old["text"].lower() and "shipped and done" in old["text"]


def test_old_keys_redirect_to_the_project_the_record_lives_in(seeded, svc):
    """An old key (renumbered or folded by an import) answers {redirect, project}; the pages of tests, areas, sets and
    plans follow it, whatever project the old key's prefix names."""
    from tests.test_registry import _row

    svc.create_project("SHOP", "Shop", {})  # the project the old keys came from (its sibling calls still answer)
    with svc.db.connect() as conn:
        pid = conn.execute("select id from projects where key = 'ACME'").fetchone()["id"]
        for kind, old, new in (("test", "SHOP-T9", seeded["t1"]), ("area", "SHOP-A9", seeded["area"]),
                               ("test_set", "SHOP-S9", seeded["set"]), ("test_plan", "SHOP-P9", seeded["plan"])):
            _row(conn, "key_aliases", project_id=pid, kind=kind, old_key=old, new_key=new)
    for path, old, want in (("tests", "SHOP-T9", seeded["t1"]), ("areas", "SHOP-A9", seeded["area"]),
                            ("sets", "SHOP-S9", seeded["set"]), ("plans", "SHOP-P9", seeded["plan"])):
        result = _render(seeded, [{"hash": f"#/p/SHOP/{path}/{old}"}])
        assert result["steps"][0]["hash"] == f"#/p/ACME/{path}/{want}"


def test_db_switch_summary_shows_once_when_the_address_changed(seeded):
    db = {"ok": True, "mode": "remote", "url": "assay@db.example.com:5432/assay", "server_version": "16.2",
          "schema_version": 35, "latest_schema": 35, "projects": 1, "size_bytes": 1, "blob_bytes": 0, "imported": []}
    report = {"ok": True, "active_project_missing": True, "suggestions": ["assay import --from previous --map ZED=new --dry-run"],
              "projects": {"here": [{"key": "ACME", "name": "Acme", "tests": 2, "knowledge": 1, "archived": False,
                                     "archive_note": None}],
                           "left": [{"key": "ZED", "name": "Zed", "tests": 0, "knowledge": 3, "archived": False,
                                     "archive_note": None}]}}
    canned = {"GET /api/db": db, "GET /api/db/report": report}
    steps = [{"hash": "#/"}]
    changed = _render(seeded, steps, canned, storage={"assay.lastDb": "me@localhost:5432/old"})
    text = changed["steps"][0]["text"]
    for want in ("The database changed", "assay@db.example.com:5432/assay", "Projects here", "ACME · Acme",
                 "Projects in the database you left", "ZED · Zed", "assay import --from previous --map ZED=new --dry-run",
                 "assay project use KEY"):
        assert want in text, want
    same = _render(seeded, steps, canned, storage={"assay.lastDb": "assay@db.example.com:5432/assay"})
    assert "The database changed" not in same["steps"][0]["text"]
    first = _render(seeded, steps, canned)  # nothing remembered yet: remembered silently, nothing shown
    assert "The database changed" not in first["steps"][0]["text"]
    blocked = _render(seeded, steps, canned, storage_throws=True)  # storage blocked: no banner, no crash
    assert "The database changed" not in blocked["steps"][0]["text"]


def test_import_preview_artifact_shows_categories_as_tables(seeded):
    data = {"tables": {"tests": {"create": 2, "already_present": 1}, "knowledge_items": {"create": 1, "mark": 2}},
            "conflicts": [{"summary": "session ACME-1 changed on both sides", "decision": None}],
            "renumbered": [{"kind": "test", "old_key": "ACME-T1", "new_key": "ACME-T7"}],
            "omitted": [{"summary": "one revision left out"}]}
    art = {"ok": True, "artifact": {"key": "ACME-D9", "kind": "import_preview", "project": "ACME", "session": None,
                                    "approved_version": None, "latest_version": 1},
           "version": {"version": 1, "title": "Import preview: ACME into ACME", "status": "draft", "author": "tester",
                       "created_at": "2026-12-10T10:00:00+00:00", "posts": [], "body_md": "# Import preview", "data": data},
           "history": [{"version": 1, "status": "draft", "title": "T", "author": "tester",
                        "created_at": "2026-12-10T10:00:00+00:00"}],
           "refs": {"from": [], "to": []}}
    text = _render(seeded, [{"hash": "#/p/ACME/artifacts/ACME-D9"}], {"GET /api/artifacts/ACME-D9?": art})["steps"][0]["text"]
    for want in ("Rows by table", "knowledge_items", "already present", "Renumbered keys", "ACME-T1 → ACME-T7",
                 "session ACME-1 changed on both sides", "needs a decision", "one revision left out"):
        assert want in text, want


def test_test_page_shows_and_keeps_step_apps(seeded, svc):
    from assay.models import Step
    svc.update_project_settings("ACME", svc.get_project("ACME").settings_version, {
        **(svc.get_project("ACME").settings or {}), "apps": {"web": {"kind": "web"}, "client": {"kind": "desktop"}}})
    t = svc.draft_test("ACME", "Cross-app share", "", [Step("Create notebook", "Created", app="client"),
                                                       Step("Open shared", "Listed", app="web")], story_ref="ACME-1")
    result = _render(seeded, [
        {"hash": f"#/p/ACME/tests/{t.key}", "click": ["Edit…"]},
        {"actions": [{"type": ["Action 1", "Create a notebook"]}, {"wait": 50}]},
        {"click": ["Save as draft"]},
    ], canned={f"POST /api/tests/{t.key}/edit": {"ok": True, "test": {"version": 2}}})
    assert "[client] Create notebook" in result["steps"][0]["text"]
    steps = result["posts"][0]["body"]["steps"]
    assert [s.get("app") for s in steps] == ["client", "web"]


def test_trial_round_page_shows_each_drafts_review_state(seeded, svc):
    a = svc.draft_test("ACME", "Reviewed one", "", [Step("Do", "Done")]).key
    b = svc.draft_test("ACME", "Skipped one", "", [Step("Do", "Done")]).key
    run = svc.start_agent_run("ACME", "test-reviewer", "ACME", None, None, None)
    svc.record_test_reviews([a], str(run.id))
    svc.finish_agent_run(run.id, "done")
    svc.skip_test_reviews([b])
    rnd = svc.start_trial_round("ACME", "staging", [a, b])["key"]
    (page,) = _render(seeded, [{"hash": f"#/p/ACME/executions/trial/{rnd}"}])["steps"]
    assert "review skipped for 1" in page["text"]
    assert page["text"].count("review skipped") == 2 and "reviewed" in page["text"]
    assert "review: unknown" not in page["text"]
    with svc.db.connect() as conn:  # a round from before the review records
        conn.execute("delete from test_reviews")
    (page,) = _render(seeded, [{"hash": f"#/p/ACME/executions/trial/{rnd}"}])["steps"]
    assert page["text"].count("review: unknown") == 2 and "review skipped" not in page["text"]


def test_anomaly_routes_exist_and_are_read_only():
    assert _route_exists("GET", "/api/p/ACME/anomalies") and _route_exists("GET", "/api/anomalies/ACME-N1")
    assert not any("anomal" in pattern for pattern, _ in api.POST_ROUTES)  # decisions are made in the session


def test_area_page_has_an_anomalies_tab_and_the_tree_counts_them(seeded, svc):
    svc.record_anomaly("ACME", "slow", "Sellers page is slow", "Took 6 s twice.", "/sellers", "page load",
                       area="ACME-A1", numbers={"duration_ms": 6000, "threshold_ms": 3000}, repeated=True)
    svc.record_anomaly("ACME", "error", "Console error", "", "/sellers", "TypeError", area="ACME-A1")
    (page,) = _render(seeded, [{"hash": "#/p/ACME/areas/ACME-A1", "click": ["Anomalies 2"]}])["steps"]
    assert "Anomalies 2" in page["text"] and "⚠ 2" in page["text"]  # the tab and the tree's mark
    text = page["clicked"][0]
    assert "Sellers page is slow" in text and "6000 ms (limit 3000 ms)" in text and "happened again on repeat" in text
    assert text.index("Console error") < text.index("Sellers page is slow")  # errors first


def test_anomaly_page_shows_status_numbers_and_copy_phrases(seeded, svc):
    key = svc.record_anomaly("ACME", "security", "Token in URL", "A bearer token appears in the URL.", "/cb",
                             "token in url", role="member", environment="staging",
                             repro="Log in and look at the address bar")["anomaly"]["key"]
    (page,) = _render(seeded, [{"hash": f"#/p/ACME/anomalies/{key}"}])["steps"]
    text = page["text"]
    for phrase in ("Token in URL", "security", "open", "A bearer token appears in the URL.",
                   "Log in and look at the address bar", f"file a bug for {key}", f"dismiss {key}"):
        assert phrase in text, phrase
    svc.dismiss_anomaly(key, "test tenant only")
    (page,) = _render(seeded, [{"hash": f"#/p/ACME/anomalies/{key}"}])["steps"]
    assert "dismissed" in page["text"] and "test tenant only" in page["text"]
    assert f"dismiss {key}" not in page["text"]
