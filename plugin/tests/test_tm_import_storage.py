"""What an imported test is in storage: its origin and step basis, approval on import, a link that remembers what
the tool said, the snapshot source kind, and the project's sync configuration."""
import pytest

from assay.errors import Invalid
from assay.models import Step
from assay.tm import settings as tm_settings

TM = {"tool": "testrail", "server": "uarlouski-testrail-mcp-server", "project": "1"}


@pytest.fixture
def proj(svc):
    return svc.create_project("ACME", "Acme", {"environments": {"prod": "https://app.example.test"},
                                               "test_management": TM})


def _snapshot(svc):
    return svc.add_source("ACME", "tm_snapshot", "TestRail import", "C101 Pay with a saved card\nOpen the cart",
                          "testrail:1")


def _imported(svc, **kw):
    src = _snapshot(svc)
    steps = [Step("Open the cart", "The cart shows 1 item", "imported", f"{src.id}::C101")]
    return svc.draft_test("ACME", "Pay with a saved card", "", steps, origin="imported", **kw), src


def test_imported_origin_and_basis_are_accepted(svc, proj):
    t, _ = _imported(svc)
    with svc.db.connect() as conn:
        assert conn.execute("select origin from tests where key = %s", (t.key,)).fetchone()["origin"] == "imported"
    assert t.steps[0].basis == "imported" and t.status == "draft"
    svc.propose_area("ACME", "Checkout")
    in_area, _ = _imported(svc, areas=["ACME-A1"])
    with svc.db.connect() as conn:  # areas do not turn an imported test into an exploration test
        assert conn.execute("select origin from tests where key = %s", (in_area.key,)).fetchone()["origin"] == "imported"
    with pytest.raises(Invalid):
        svc.draft_test("ACME", "t", "", [Step("a", "b")], origin="tool")


def test_imported_step_needs_its_citation(svc, proj):
    with pytest.raises(Invalid, match="imported"):
        svc.draft_test("ACME", "t", "", [Step("a", "b", "imported")], origin="imported")


def test_approve_on_import_records_why_and_runs_like_a_story_test(svc, proj):
    t, _ = _imported(svc)
    done = svc.approve_test_on_import(t.key, 1, "testrail", "Ready")
    assert done.status == "approved"
    with svc.db.connect() as conn:
        note = conn.execute("select a.note from approvals a where a.subject_id = %s", (done.id,)).fetchone()["note"]
    assert note == 'approved on import: testrail status "Ready"'
    assert svc.start_run(t.key, 1, "prod").kind == "official"  # not held back like an exploration test


def test_imported_link_carries_what_the_tool_said(svc, proj):
    t, src = _imported(svc)
    link = svc.tm_link_imported("ACME", "testrail", t.key, "C101", version=1, status="Ready", folder="/Shop/Checkout",
                                url="https://x.invalid/cases/view/101", fingerprint="f" * 64,
                                snapshot_source_id=str(src.id))
    assert (link["origin"], link["tool_status"], link["tool_folder"], link["synced_version"]) == (
        "imported", "Ready", "/Shop/Checkout", 1)
    assert link["tool_url"].endswith("/101") and link["tool_fingerprint"] == "f" * 64 and link["synced_at"]
    assert link["versions"] == []  # nothing was published to the tool
    other = svc.draft_test("ACME", "Published one", "", [Step("a", "b")])
    published = svc.tm_link("ACME", "testrail", "test", other.key, "C7", version=1)
    assert (published["origin"], published["tool_status"], published["synced_at"]) == ("published", None, None)
    assert [x["tool_key"] for x in svc.tm_links("ACME", tool="testrail")] == ["C101", "C7"]
    again = svc.tm_link_imported("ACME", "testrail", t.key, "C101", version=1, status="Obsolete", folder="/Old",
                                 url=None, fingerprint="e" * 64, snapshot_source_id=str(src.id))
    assert again["id"] == link["id"] and again["tool_status"] == "Obsolete" and again["tool_url"] is None
    with pytest.raises(Invalid, match="already linked"):  # one tool key, one Assay test
        svc.tm_link_imported("ACME", "testrail", other.key, "C101", version=1, status=None, folder="/", url=None,
                             fingerprint="d" * 64, snapshot_source_id=str(src.id))
    assert svc.tm_link_by_tool_key("ACME", "testrail", "C101")["assay_key"] == t.key
    assert svc.tm_link_by_tool_key("ACME", "testrail", "C999") is None


def test_sync_settings_are_validated():
    ok = tm_settings.validate({**TM, "sync": {"direction": "from_tool", "source_of_truth": "ask", "enabled": False,
                                              "interval_hours": 4, "scopes": ["/Shop"], "no_status": "ready",
                                              "statuses": {"Ready": "ready", "Deprecated": "obsolete", "WIP": "skip"},
                                              "folders": {"/Shop": "ACME-A1", "/Sprint 12": None}}})
    assert ok["sync"]["statuses"]["Ready"] == "ready"
    for bad in ({"direction": "sideways"}, {"source_of_truth": "nobody"}, {"enabled": "yes"}, {"interval_hours": 0},
                {"statuses": {"Ready": "approved"}}, {"no_status": "skip"}, {"scopes": "all"}, {"folders": ["/a"]},
                {"folders": {"/a": 5}}, {"speed": "fast"}):
        with pytest.raises(Invalid):
            tm_settings.validate({**TM, "sync": bad})
    assert tm_settings.sync_config({"test_management": TM}) == {
        "enabled": False, "direction": "from_tool", "source_of_truth": "ask", "interval_hours": 4, "scopes": [],
        "statuses": {}, "folders": {}, "no_status": None, "configured": False}
    assert tm_settings.sync_config({"test_management": {**TM, "sync": {"direction": "both"}}})["configured"] is True


def test_sync_cli_show_and_set(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    for path, value in (("test_management.tool", "testrail"), ("test_management.server", TM["server"]),
                        ("test_management.project", "1")):
        version = run_cli("project", "show", "ACME")["project"]["settings_version"]
        run_cli("project", "set", "ACME", path, value, "--base-version", version)
    assert run_cli("tm", "sync-show", "--project", "ACME")["sync"]["configured"] is False
    run_cli("tm", "sync-set", "direction", "from_tool", "--project", "ACME")
    run_cli("tm", "sync-set", "enabled", "true", "--project", "ACME")
    run_cli("tm", "sync-set", "statuses", '{"Ready": "ready"}', "--project", "ACME")
    run_cli("tm", "sync-set", "statuses.Deprecated", "obsolete", "--project", "ACME")
    sync = run_cli("tm", "sync-show", "--project", "ACME")["sync"]
    assert (sync["configured"], sync["enabled"], sync["direction"]) == (True, True, "from_tool")
    assert sync["statuses"] == {"Ready": "ready", "Deprecated": "obsolete"}
    err = run_cli("tm", "sync-set", "direction", "sideways", "--project", "ACME", ok=False)["error"]
    assert err["code"] == "invalid"


def test_snapshots_and_imported_tests_are_written_only_by_the_importer(run_cli, svc, proj, tmp_path):
    f = tmp_path / "forged.json"
    f.write_text('{"tests": []}')
    err = run_cli("source", "add", "--kind", "tm_snapshot", "--title", "x", "--origin", "testrail:1",
                  "--content-file", f, "--project", "ACME", ok=False)["error"]
    assert err["code"] == "invalid" and "import" in err["message"]
    t = tmp_path / "t.json"
    t.write_text('{"title": "t", "origin": "imported", "steps": [{"action": "a", "expected": "b"}]}')
    err = run_cli("test", "draft", "--file", t, "--project", "ACME", ok=False)["error"]
    assert err["code"] == "invalid" and "import" in err["message"]
    doc = svc.add_source("ACME", "document", "A doc", "C101 is mentioned here", "file.md")
    with pytest.raises(Invalid, match="snapshot"):  # an imported step cites the tool's snapshot, nothing else
        svc.draft_test("ACME", "t", "", [Step("a", "b", "imported", f"{doc.id}::C101")], origin="imported")


def test_an_edited_imported_step_is_no_longer_the_tools_text(svc, proj):
    t, src = _imported(svc)
    same = svc.revise_test(t.key, 1, title="Pay with a saved card, renamed")
    assert same.steps[0].basis == "imported"  # the step's own text did not change
    changed = svc.revise_test(t.key, 2, steps=[Step("Open the cart page", "The cart shows 1 item", "imported",
                                                    same.steps[0].citation)])
    assert changed.steps[0].basis == "rule" and changed.steps[0].citation == same.steps[0].citation
