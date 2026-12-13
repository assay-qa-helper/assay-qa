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
        assert "tm_links" in text and "Published to" in text, page
