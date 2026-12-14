"""The test and execution pages show where an item was published (its test-management links)."""
from __future__ import annotations

from test_tm_results import world  # noqa: F401  (an execution with five tests)
from test_ui_server import get, js, login, ui  # noqa: F401


def test_test_and_execution_api_carry_tm_links(ui, svc, world):
    srv, port = ui
    cookie = login(srv, port)
    key = world["keys"]["pass"]
    svc.tm_link("ACME", "xray-cloud", "test", key, "QA-100", 3)
    svc.tm_link("ACME", "testrail", "test", key, "C55")
    svc.tm_link("ACME", "xray-cloud", "execution", world["exec"], "QA-900")
    body = js(get(port, f"/api/tests/{key}", cookie)[1])
    assert [(l["tool"], l["tool_key"], l["published_version"]) for l in body["tm_links"]] == [
        ("testrail", "C55", None), ("xray-cloud", "QA-100", 3)]
    body = js(get(port, f"/api/executions/{world['exec']}", cookie)[1])
    assert [(l["tool"], l["tool_key"]) for l in body["tm_links"]] == [("xray-cloud", "QA-900")]
    other = world["keys"]["fail"]
    assert js(get(port, f"/api/tests/{other}", cookie)[1])["tm_links"] == []


def test_pages_render_the_links():
    from pathlib import Path

    static = Path(__file__).resolve().parent.parent / "assay" / "ui" / "static"
    for page in ("pages-tests.mjs", "pages-executions.mjs"):
        text = (static / page).read_text()
        assert "tm_links" in text and "Published to" in text and "TmLink" in text, page


def test_test_api_carries_what_an_import_knows(ui, svc, world):
    srv, port = ui
    cookie = login(srv, port)
    key = world["keys"]["pass"]
    src = svc.add_source("ACME", "tm_snapshot", "snapshot", "C55", "testrail:1")
    svc.tm_link_imported("ACME", "testrail", key, "C55", version=1, status="Ready", folder="/Shop/Checkout",
                         url="https://tr.invalid/cases/view/55", fingerprint="f" * 64, snapshot_source_id=str(src.id))
    svc.tm_link("ACME", "xray-cloud", "test", key, "QA-100", 3)
    links = {l["tool"]: l for l in js(get(port, f"/api/tests/{key}", cookie)[1])["tm_links"]}
    tr = links["testrail"]
    assert (tr["origin"], tr["tool_status"], tr["tool_folder"], tr["tool_url"]) == (
        "imported", "Ready", "/Shop/Checkout", "https://tr.invalid/cases/view/55")
    assert tr["synced_at"] and tr["published_version"] is None
    x = links["xray-cloud"]
    assert (x["origin"], x["tool_url"], x["synced_at"], x["published_version"]) == ("published", None, None, 3)
    rows = js(get(port, "/api/p/ACME/tests?group=area", cookie)[1])["items"]
    by = {r["key"]: r["tool_keys"] for r in rows}
    assert by[key] == [{"tool": "testrail", "tool_key": "C55", "folder": "/Shop/Checkout"},
                       {"tool": "xray-cloud", "tool_key": "QA-100", "folder": None}]
    assert by[world["keys"]["fail"]] == []


def test_pages_say_imported_from_and_link_only_with_an_address():
    from pathlib import Path

    static = Path(__file__).resolve().parent.parent / "assay" / "ui" / "static"
    tests = (static / "pages-tests.mjs").read_text()
    for phrase in ("Imported from", "Published to", "TmLinkLine", "last synced", "not synced yet"):
        assert phrase in tests, phrase
    parts = (static / "components.mjs").read_text()
    assert "export function TmLink(" in parts and "tool_url" in parts and 'rel="noopener noreferrer"' in parts
    assert "TmLink" in (static / "pages-executions.mjs").read_text()
    assert "tool_keys" in (static / "testlist.mjs").read_text()


def test_an_imported_test_can_be_edited_in_the_ui(ui, svc, world):
    from test_ui_server import post

    from assay.models import Step

    srv, port = ui
    cookie = login(srv, port)
    src = svc.add_source("ACME", "tm_snapshot", "snapshot", "C77", "testrail:1")
    t = svc.draft_test("ACME", "Imported one", "", [Step("Open", "Shown", "imported", f"{src.id}::C77"),
                                                     Step("Pay", "Paid", "imported", f"{src.id}::C77")], origin="imported")
    steps = [{"action": "Open", "expected": "Shown", "basis": "imported", "citation": f"{src.id}::C77"},
             {"action": "Pay now", "expected": "Paid", "basis": "imported", "citation": f"{src.id}::C77"}]
    resp, body = post(port, f"/api/tests/{t.key}/edit", {"base_version": 1, "title": "Imported one, renamed",
                                                           "preconditions": "", "steps": steps, "draft": True}, cookie)
    assert resp.status == 200, body
    saved = svc.get_test(t.key)
    assert [s.basis for s in saved.steps] == ["imported", "rule"]  # the edited step is no longer the tool's text
    static = __import__("pathlib").Path(__file__).resolve().parent.parent / "assay" / "ui" / "static"
    page = (static / "pages-tests.mjs").read_text()
    assert '<option value="imported">' in page and "from the tool" in page
