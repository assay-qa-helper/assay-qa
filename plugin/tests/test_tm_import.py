"""Importing tests from the test-management tool: a plan that changes nothing, and applying an approved plan — tests
arrive linked, as approved, draft or obsolete by the status mapping, in the areas the folder mapping gives, word for
word, never twice."""
import json
import sys
from pathlib import Path

import pytest

from assay.errors import Invalid
from assay.models import Step
from assay.tm import importer
from assay.tm.readers import Scope, ToolTest, fingerprint

FAKE = Path(__file__).parent / "fake_mcp_server.py"
FIXTURE = Path(__file__).parent / "tm_fixtures" / "testrail.json"
TM = {"tool": "testrail", "server": "uarlouski-testrail-mcp-server", "project": "1",
      "sync": {"direction": "from_tool"}}  # sync is configured: nothing is imported before that


@pytest.fixture
def proj(svc):
    return svc.create_project("ACME", "Acme", {"environments": {"prod": "https://app.example.test"},
                                               "test_management": TM})


def tool_test(n, status="Ready", folder="/Shop/Checkout", **kw):
    base = dict(key=f"C{n}", title=f"Case {n}", preconditions="A cart with one item.",
                steps=[{"action": f"Do {n}", "data": "", "expected": f"Done {n}"}], status=status, folder=folder,
                labels=[], story_refs=[], kind="manual", url=f"https://tr.invalid/cases/view/{n}", updated_at=None,
                raw={"id": n})
    return ToolTest(**{**base, **kw})


def decide(plan, statuses=None, folders=None):
    """What the skill writes into the plan after the user's answers."""
    for name, group in (statuses or {}).items():
        plan["statuses"][name]["group"] = group
    for path, area in (folders or {}).items():
        plan["folders"][path].update(area=area, decided=True)
    return plan


def ready_plan(svc, tests, statuses=None, folders=None):
    plan = importer.build_plan(svc, "ACME", Scope(), tests)
    names = {t.status or importer.NO_STATUS for t in tests if t.kind == "manual"}
    default = {n: "ready" for n in names}
    top = {f: None for f in plan["folders"]}
    return decide(plan, {**default, **(statuses or {})}, {**top, **(folders or {})})


def counts(svc):
    with svc.db.connect() as conn:
        return {t: conn.execute(f"select count(*) as n from {t}").fetchone()["n"]
                for t in ("tests", "test_versions", "tm_links", "approvals", "areas", "sources")}


# ---- the plan ----

def test_plan_counts_statuses_and_folders(svc, proj):
    tests = [tool_test(1), tool_test(2, "In Review"), tool_test(3, "Deprecated", "/Shop"), tool_test(4, None, "/Old")]
    svc.create_area("ACME", "Checkout")
    plan = importer.build_plan(svc, "ACME", Scope(("/Shop",)), tests)
    assert plan["counts"] == {"create": 4, "link": 0, "linked": 0, "skip": 0}
    assert {k: (v["count"], v["group"]) for k, v in plan["statuses"].items()} == {
        "Ready": (1, None), "In Review": (1, None), "Deprecated": (1, None), importer.NO_STATUS: (1, None)}
    f = plan["folders"]
    assert (f["/Shop/Checkout"]["count"], f["/Shop/Checkout"]["match"], f["/Shop/Checkout"]["decided"]) == (
        2, "ACME-A1", False)
    assert f["/Shop"]["match"] is None and set(f) == {"/Shop", "/Shop/Checkout", "/Old"}
    assert plan["unmapped_statuses"] == sorted(plan["statuses"]) and plan["undecided_folders"] == sorted(f)
    item = plan["items"][0]
    assert (item["tool_key"], item["action"], item["fingerprint"]) == ("C1", "create", fingerprint(tests[0]))
    assert plan["version"] == 1 and plan["tool"] == "testrail" and plan["snapshots"]


def test_plan_uses_the_saved_mappings(svc, proj):
    p = svc.get_project("ACME")
    svc.create_area("ACME", "Shop")
    svc.update_project_settings("ACME", p.settings_version, {**p.settings, "test_management": {**TM, "sync": {
        "direction": "from_tool", "statuses": {"Ready": "ready"}, "folders": {"/Shop": "ACME-A1"},
        "no_status": "needs_work"}}})
    plan = importer.build_plan(svc, "ACME", Scope(), [tool_test(1), tool_test(2, None), tool_test(3, "New")])
    assert plan["statuses"]["Ready"]["group"] == "ready" and plan["statuses"][importer.NO_STATUS]["group"] == "needs_work"
    assert plan["unmapped_statuses"] == ["New"]
    assert plan["folders"]["/Shop/Checkout"] == {"count": 3, "area": "ACME-A1", "decided": True, "match": None,
                                                 "inherited_from": "/Shop"}
    assert plan["undecided_folders"] == []


def test_plan_marks_linked_skipped_and_new(svc, proj):
    tests = [tool_test(1), tool_test(2, kind="automated", steps=[]), tool_test(3, kind="unknown", steps=[]),
             tool_test(4)]
    importer.apply_plan(svc, ready_plan(svc, [tests[0]]))
    plan = importer.build_plan(svc, "ACME", Scope(), tests)
    by = {i["tool_key"]: (i["action"], i["reason"]) for i in plan["items"]}
    assert by["C1"][0] == "linked" and by["C4"] == ("create", None)
    assert by["C2"] == ("skip", "automated test") and by["C3"] == ("skip", "no steps")
    assert plan["counts"] == {"create": 1, "link": 0, "linked": 1, "skip": 2}


def test_match_candidates_by_title_or_steps(svc, proj):
    same_title = svc.draft_test("ACME", "  case 1 ", "", [Step("Something else", "Else")]).key
    same_steps = svc.draft_test("ACME", "Another name", "", [Step("Do 2", "Done 2")]).key
    svc.draft_test("ACME", "Unrelated", "", [Step("x", "y")])
    plan = importer.build_plan(svc, "ACME", Scope(), [tool_test(1), tool_test(2), tool_test(3)])
    by = {i["tool_key"]: i for i in plan["items"]}
    assert by["C1"]["candidates"] == [same_title] and by["C2"]["candidates"] == [same_steps]
    assert by["C3"]["candidates"] == [] and all(i["action"] == "create" for i in plan["items"])  # never linked by itself


def test_match_skips_tests_already_linked(svc, proj):
    taken = svc.draft_test("ACME", "Case 1", "", [Step("a", "b")]).key
    svc.tm_link("ACME", "testrail", "test", taken, "C900", version=1)
    plan = importer.build_plan(svc, "ACME", Scope(), [tool_test(1)])
    assert plan["items"][0]["candidates"] == [] and plan["items"][0]["action"] == "create"


def test_plan_changes_nothing_but_the_snapshot(svc, proj):
    before = counts(svc)
    plan = importer.build_plan(svc, "ACME", Scope(), [tool_test(n) for n in range(1, 121)])
    after = counts(svc)
    assert {**after, "sources": 0} == {**before, "sources": 0}
    assert after["sources"] - before["sources"] == len(plan["snapshots"]) == 3  # 50 tests a snapshot
    assert svc.get_source(plan["snapshots"][0]).kind == "tm_snapshot"


# ---- applying ----

def test_tests_arrive_by_their_status(svc, proj):
    tests = [tool_test(1, "Ready"), tool_test(2, "In Review"), tool_test(3, "Deprecated"), tool_test(4, "WIP"),
             tool_test(5, None)]
    plan = ready_plan(svc, tests, {"In Review": "needs_work", "Deprecated": "obsolete", "WIP": "skip",
                                   importer.NO_STATUS: "needs_work"})
    out = importer.apply_plan(svc, plan)
    assert {k: out[k] for k in ("created", "approved", "drafts", "obsolete", "skipped", "linked", "already")} == {
        "created": 4, "approved": 1, "drafts": 2, "obsolete": 1, "skipped": 1, "linked": 0, "already": 0}
    link = svc.tm_link_by_tool_key("ACME", "testrail", "C1")
    t = svc.get_test(link["assay_key"])
    assert (t.status, link["origin"], link["tool_status"], link["synced_version"]) == ("approved", "imported", "Ready", 1)
    assert link["tool_fingerprint"] == fingerprint(tests[0]) and link["tool_url"].endswith("/1")
    with svc.db.connect() as conn:
        note = conn.execute("select note from approvals where subject_id = %s", (t.id,)).fetchone()["note"]
    assert note == 'approved on import: testrail status "Ready"'
    assert svc.get_test(svc.tm_link_by_tool_key("ACME", "testrail", "C2")["assay_key"]).status == "draft"
    gone = svc.get_test(svc.tm_link_by_tool_key("ACME", "testrail", "C3")["assay_key"])
    assert gone.marks["obsolete"] is True and gone.status == "draft"
    assert svc.tm_link_by_tool_key("ACME", "testrail", "C4") is None
    assert svc.start_run(t.key, 1, "prod").kind == "official"


def test_steps_are_the_tools_text_with_data_as_a_second_paragraph(svc, proj):
    weird = "Press **Pay** <b>now</b>\r\n  twice "
    tests = [tool_test(1, steps=[{"action": weird, "data": "card: 4111", "expected": "Paid"},
                                 {"action": "Look", "data": "", "expected": ""},
                                 {"action": "", "data": "", "expected": "A receipt"}],
                       preconditions="One  \r\ncart")]
    importer.apply_plan(svc, ready_plan(svc, tests))
    t = svc.get_test(svc.tm_link_by_tool_key("ACME", "testrail", "C1")["assay_key"])
    assert (t.title, t.preconditions) == ("Case 1", "One  \r\ncart")
    assert [(s.action, s.expected, s.basis) for s in t.steps] == [
        (weird + "\n\nData: card: 4111", "Paid", "imported"),
        ("Look", importer.NO_EXPECTED, "imported"), (importer.NO_ACTION, "A receipt", "imported")]
    assert all(s.citation.endswith("::C1") for s in t.steps)


def test_areas_follow_the_folder_mapping_and_create(svc, proj):
    svc.create_area("ACME", "Shop")
    tests = [tool_test(1, folder="/Shop"), tool_test(2, folder="/Shop/Checkout"), tool_test(3, folder="/Shop/Checkout/Refunds"),
             tool_test(4, folder="/Sprint 12")]
    plan = ready_plan(svc, tests, folders={"/Shop": "ACME-A1", "/Shop/Checkout": "create", "/Sprint 12": None})
    plan["folders"]["/Shop/Checkout/Refunds"].update(decided=False, area=None)  # inherits from /Shop/Checkout
    out = importer.apply_plan(svc, plan)
    areas = {a.name: a for a in svc.list_areas("ACME")}
    assert out["areas_created"] == [areas["Checkout"].key] and areas["Checkout"].parent_key == "ACME-A1"
    assert areas["Checkout"].status == "confirmed"
    in_area = lambda n: svc.get_test(svc.tm_link_by_tool_key("ACME", "testrail", f"C{n}")["assay_key"]).areas  # noqa: E731
    assert (in_area(1), in_area(2), in_area(3), in_area(4)) == (["ACME-A1"], [areas["Checkout"].key],
                                                               [areas["Checkout"].key], [])
    assert svc.tm_link_by_tool_key("ACME", "testrail", "C3")["tool_folder"] == "/Shop/Checkout/Refunds"


def test_story_reference_from_the_tool(svc, proj):
    importer.apply_plan(svc, ready_plan(svc, [tool_test(1, story_refs=["SHOP-12", "SHOP-15"]), tool_test(2)]))
    assert svc.get_test(svc.tm_link_by_tool_key("ACME", "testrail", "C1")["assay_key"]).story_ref == "SHOP-12"
    assert svc.get_test(svc.tm_link_by_tool_key("ACME", "testrail", "C2")["assay_key"]).story_ref is None


def test_link_to_an_existing_test_makes_no_version_and_no_approval(svc, proj):
    mine = svc.draft_test("ACME", "Case 1", "", [Step("Do 1, my words", "Done")]).key
    plan = ready_plan(svc, [tool_test(1)])
    plan["items"][0].update(action="link", link_to=mine)
    before = counts(svc)
    out = importer.apply_plan(svc, plan)
    after = counts(svc)
    assert (out["linked"], out["created"]) == (1, 0)
    assert after["test_versions"] == before["test_versions"] and after["approvals"] == before["approvals"]
    link = svc.tm_link_by_tool_key("ACME", "testrail", "C1")
    assert (link["assay_key"], link["origin"]) == (mine, "imported") and svc.get_test(mine).status == "draft"


def test_import_twice_creates_nothing_new(svc, proj):
    tests = [tool_test(n) for n in range(1, 8)]
    importer.apply_plan(svc, ready_plan(svc, tests))
    before = counts(svc)
    again = importer.build_plan(svc, "ACME", Scope(), tests)
    assert again["counts"] == {"create": 0, "link": 0, "linked": 7, "skip": 0}
    out = importer.apply_plan(svc, again)
    assert (out["created"], out["already"]) == (0, 7)
    after = counts(svc)
    assert {**after, "sources": 0} == {**before, "sources": 0}


def test_interrupted_import_resumes(svc, proj, monkeypatch):
    tests = [tool_test(n) for n in range(1, 12)]
    plan = ready_plan(svc, tests)
    real, calls = svc.tm_link_imported, {"n": 0}

    def flaky(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 6:
            raise RuntimeError("connection lost")
        return real(*a, **kw)

    monkeypatch.setattr(svc, "tm_link_imported", flaky)
    with pytest.raises(RuntimeError):
        importer.apply_plan(svc, plan, batch=4)
    monkeypatch.setattr(svc, "tm_link_imported", real)
    out = importer.apply_plan(svc, plan, batch=4)
    assert out["created"] + out["already"] == 11 and out["batches"] == 3
    c = counts(svc)
    assert (c["tests"], c["tm_links"]) == (11, 11)  # the test drafted just before the failure was not drafted twice


def test_apply_refuses_unmapped_statuses_and_undecided_folders(svc, proj):
    plan = importer.build_plan(svc, "ACME", Scope(), [tool_test(1), tool_test(2, "New", "/Other")])
    before = counts(svc)
    with pytest.raises(Invalid) as e:
        importer.apply_plan(svc, plan)
    assert e.value.code == "unmapped_statuses" and "New" in e.value.message
    decide(plan, {"Ready": "ready", "New": "ready"})
    with pytest.raises(Invalid) as e:
        importer.apply_plan(svc, plan)
    assert e.value.code == "undecided_folders" and "/Other" in e.value.message
    assert counts(svc) == before
    with pytest.raises(Invalid):
        importer.apply_plan(svc, decide(dict(plan), {"New": "approved"}))


def test_apply_refuses_a_plan_that_does_not_match_its_snapshot(svc, proj):
    plan = ready_plan(svc, [tool_test(1)])
    before = counts(svc)
    for change in (lambda p: p["items"].append({**p["items"][0], "tool_key": "C999"}),
                   lambda p: p["items"][0].update(fingerprint="0" * 64),
                   lambda p: p["items"][0].update(snapshot="00000000-0000-0000-0000-000000000000"),
                   lambda p: p.update(project="OTHER")):
        tampered = json.loads(json.dumps(plan))
        change(tampered)
        with pytest.raises(Invalid) as e:
            importer.apply_plan(svc, tampered)
        assert e.value.code == "plan_does_not_match_snapshot"
    assert counts(svc) == before


def test_link_to_must_be_free_and_in_the_project(svc, proj):
    svc.create_project("BETA", "Beta", {})
    foreign = svc.draft_test("BETA", "Case 1", "", [Step("a", "b")]).key
    taken = svc.draft_test("ACME", "Case 1", "", [Step("a", "b")]).key
    svc.tm_link("ACME", "testrail", "test", taken, "C900", version=1)
    for target in (foreign, taken, "ACME-T999"):
        plan = ready_plan(svc, [tool_test(1)])
        plan["items"][0].update(action="link", link_to=target)
        with pytest.raises(Invalid):
            importer.apply_plan(svc, plan)
    assert svc.tm_link_by_tool_key("ACME", "testrail", "C1") is None


def test_mappings_are_saved_for_next_time(svc, proj):
    svc.create_area("ACME", "Shop")
    plan = ready_plan(svc, [tool_test(1, folder="/Shop"), tool_test(2, "Deprecated", "/Old")],
                      {"Deprecated": "obsolete"}, {"/Shop": "ACME-A1", "/Old": None})
    plan["scope"] = ["/Shop", "/Old"]
    importer.apply_plan(svc, plan)
    sync = svc.get_project("ACME").settings["test_management"]["sync"]
    assert sync["statuses"] == {"Ready": "ready", "Deprecated": "obsolete"}
    assert sync["folders"] == {"/Shop": "ACME-A1", "/Old": None} and sync["scopes"] == ["/Old", "/Shop"]
    assert sync["direction"] == "from_tool"


def test_a_project_that_only_publishes_refuses_an_import(svc, proj):
    p = svc.get_project("ACME")
    svc.update_project_settings("ACME", p.settings_version, {**p.settings, "test_management": {
        **TM, "sync": {"direction": "to_tool"}}})
    with pytest.raises(Invalid, match="only publishes"):
        importer.build_plan(svc, "ACME", Scope(), [tool_test(1)])


def test_three_thousand_tests_import_in_batches(svc, proj):
    tests = [tool_test(n, folder=f"/F{n % 7}") for n in range(1, 3001)]
    out = importer.apply_plan(svc, ready_plan(svc, tests))
    assert (out["created"], out["approved"], out["batches"]) == (3000, 3000, 60)
    assert counts(svc)["tm_links"] == 3000


# ---- from the whole-branch review ----

def test_nothing_is_imported_before_sync_is_configured(svc):
    svc.create_project("ACME", "Acme", {"test_management": {k: v for k, v in TM.items() if k != "sync"}})
    plan = ready_plan(svc, [tool_test(1)])  # a plan is harmless
    with pytest.raises(Invalid) as e:
        importer.apply_plan(svc, plan)
    assert e.value.code == "sync_not_configured" and "assay tm sync-set" in e.value.message
    assert counts(svc)["tests"] == 0


def test_a_plan_with_one_tool_key_twice_or_two_links_to_one_test_is_refused(svc, proj):
    plan = ready_plan(svc, [tool_test(1), tool_test(2)])
    twice = json.loads(json.dumps(plan))
    twice["items"].append(dict(twice["items"][0]))
    before = counts(svc)
    with pytest.raises(Invalid) as e:
        importer.apply_plan(svc, twice)
    assert e.value.code == "plan_does_not_match_snapshot" and "C1" in e.value.message
    mine = svc.draft_test("ACME", "Mine", "", [Step("a", "b")]).key
    both = json.loads(json.dumps(plan))
    for item in both["items"]:
        item.update(action="link", link_to=mine)
    with pytest.raises(Invalid, match="more than one"):
        importer.apply_plan(svc, both)
    assert {**counts(svc), "tests": 0, "test_versions": 0} == {**before, "tests": 0, "test_versions": 0}
    assert svc.tm_links("ACME", tool="testrail") == []


def test_a_link_does_not_claim_the_texts_are_in_sync(svc, proj):
    mine = svc.draft_test("ACME", "Case 1", "", [Step("My own words", "Done")]).key
    plan = ready_plan(svc, [tool_test(1)])
    plan["items"][0].update(action="link", link_to=mine)
    importer.apply_plan(svc, plan)
    link = svc.tm_link_by_tool_key("ACME", "testrail", "C1")
    assert link["synced_version"] is None and link["tool_fingerprint"] == plan["items"][0]["fingerprint"]
    created = ready_plan(svc, [tool_test(2)])
    importer.apply_plan(svc, created)
    assert svc.tm_link_by_tool_key("ACME", "testrail", "C2")["synced_version"] == 1


def test_an_interruption_between_link_and_approval_is_finished_on_the_next_run(svc, proj, monkeypatch):
    tests = [tool_test(1), tool_test(2), tool_test(3, "Deprecated")]
    plan = ready_plan(svc, tests, {"Deprecated": "obsolete"})
    real, calls = svc.approve_test_on_import, {"n": 0}

    def flaky(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("connection lost")
        return real(*a, **kw)

    monkeypatch.setattr(svc, "approve_test_on_import", flaky)
    with pytest.raises(RuntimeError):
        importer.apply_plan(svc, plan)
    monkeypatch.setattr(svc, "approve_test_on_import", real)
    out = importer.apply_plan(svc, ready_plan(svc, tests, {"Deprecated": "obsolete"}))  # a rebuilt plan
    status = lambda n: svc.get_test(svc.tm_link_by_tool_key("ACME", "testrail", f"C{n}")["assay_key"])  # noqa: E731
    assert (status(1).status, status(2).status) == ("approved", "approved") and status(3).marks["obsolete"] is True
    assert counts(svc)["tests"] == 3 and out["created"] + out["already"] == 3


def test_a_rebuilt_plan_does_not_draft_an_unlinked_test_again(svc, proj, monkeypatch):
    tests = [tool_test(1), tool_test(2)]
    real, calls = svc.tm_link_imported, {"n": 0}

    def flaky(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("connection lost")
        return real(*a, **kw)

    monkeypatch.setattr(svc, "tm_link_imported", flaky)
    with pytest.raises(RuntimeError):
        importer.apply_plan(svc, ready_plan(svc, tests))
    monkeypatch.setattr(svc, "tm_link_imported", real)
    changed = [tool_test(1), tool_test(2, title="Case 2, renamed in the tool since")]  # a new snapshot is written
    importer.apply_plan(svc, ready_plan(svc, changed))
    assert counts(svc)["tests"] == 2 and len(svc.tm_links("ACME", tool="testrail")) == 2


def test_story_reference_is_only_a_tracker_key(svc, proj):
    importer.apply_plan(svc, ready_plan(svc, [
        tool_test(1, story_refs=["see the wiki", "SHOP-12"]), tool_test(2, story_refs=["https://x.invalid/doc"]),
        tool_test(3, story_refs=["42"])]))
    ref = lambda n: svc.get_test(svc.tm_link_by_tool_key("ACME", "testrail", f"C{n}")["assay_key"]).story_ref  # noqa: E731
    assert (ref(1), ref(2), ref(3)) == ("SHOP-12", None, None)


def test_unsafe_addresses_and_nul_characters_do_not_get_in(svc, proj):
    tests = [tool_test(1, url="javascript:alert(1)", title="Pay\x00 now",
                       steps=[{"action": "Do\x00 it", "data": "", "expected": "Done\x00"}], preconditions="A\x00B"),
             tool_test(2, url="https://tr.invalid/cases/view/2")]
    importer.apply_plan(svc, ready_plan(svc, tests))
    link = svc.tm_link_by_tool_key("ACME", "testrail", "C1")
    t = svc.get_test(link["assay_key"])
    assert link["tool_url"] is None and (t.title, t.preconditions, t.steps[0].action) == ("Pay now", "AB", "Do it")
    assert svc.tm_link_by_tool_key("ACME", "testrail", "C2")["tool_url"] == "https://tr.invalid/cases/view/2"


def test_importing_everything_remembers_that_the_scope_is_everything(svc, proj):
    plan = ready_plan(svc, [tool_test(1)])
    assert plan["scope"] is None
    importer.apply_plan(svc, plan)
    assert svc.get_project("ACME").settings["test_management"]["sync"]["scopes"] == ["/"]


def test_snapshots_stay_out_of_knowledge_search_and_do_not_pile_up(svc, proj):
    tests = [tool_test(n, title=f"Checkout walkthrough {n}") for n in range(1, 61)]
    first = importer.build_plan(svc, "ACME", Scope(), tests)
    before = counts(svc)["sources"]
    again = importer.build_plan(svc, "ACME", Scope(), tests)
    assert counts(svc)["sources"] == before and again["snapshots"] == first["snapshots"]  # the same answers: reused
    assert svc.search("ACME", "walkthrough") == []


# ---- the command, both ways ----

@pytest.fixture
def home(tmp_path, monkeypatch):
    h, work = tmp_path / "home", tmp_path / "work"
    h.mkdir()
    work.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: h))
    monkeypatch.chdir(work)
    (h / ".claude.json").write_text(json.dumps({"mcpServers": {"testrail-mcp-server": {
        "command": sys.executable, "args": [str(FAKE), str(FIXTURE)]}}}))
    return h


def _cli_project(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    for path, value in (("test_management.tool", "testrail"), ("test_management.server", TM["server"]),
                        ("test_management.project", "1")):
        version = run_cli("project", "show", "ACME")["project"]["settings_version"]
        run_cli("project", "set", "ACME", path, value, "--base-version", version)
    run_cli("tm", "sync-set", "direction", "from_tool", "--project", "ACME")


def test_cli_plan_and_apply_directly(run_cli, home, tmp_path):
    _cli_project(run_cli)
    out = run_cli("tm", "import", "--plan", "--out", tmp_path / "plan.json", "--folder", "/Shop", "--project", "ACME")
    assert out["way"] == "direct" and out["counts"] == {"create": 3, "link": 0, "linked": 0, "skip": 1}
    assert out["unmapped_statuses"] == [importer.NO_STATUS] and out["undecided_folders"] == ["/Shop", "/Shop/Checkout",
                                                                                           "/Shop/Checkout/Refunds"]
    err = run_cli("tm", "import", "--apply", tmp_path / "plan.json", ok=False)["error"]
    assert err["code"] == "unmapped_statuses"
    plan = json.loads((tmp_path / "plan.json").read_text())
    decide(plan, {importer.NO_STATUS: "needs_work"}, {f: None for f in plan["folders"]})
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    done = run_cli("tm", "import", "--apply", tmp_path / "plan.json")
    assert (done["created"], done["drafts"], done["skipped"]) == (3, 3, 1)
    links = run_cli("tm", "links", "--project", "ACME")["links"]
    assert sorted(x["tool_key"] for x in links) == ["C101", "C102", "C105"]
    assert run_cli("tm", "sync-show", "--project", "ACME")["sync"]["no_status"] == "needs_work"


def test_cli_plan_from_saved_answers_asks_for_what_is_missing(run_cli, home, tmp_path):
    _cli_project(run_cli)
    answers = json.loads(FIXTURE.read_text())["answers"]
    folder = tmp_path / "answers"
    for _ in range(8):
        out = run_cli("tm", "import", "--plan", "--out", tmp_path / "plan.json", "--all", "--from-answers", folder,
                      "--project", "ACME")
        if "need" not in out:
            break
        assert out["way"] == "carried" and out["answers_dir"] == str(folder)
        for call in out["need"]:
            text = next(x["text"] for x in answers[call["tool"]]
                        if all(call["arguments"].get(k) == v for k, v in x["when"].items()))
            (folder / call["file"]).write_text(text)
    assert out["counts"] == {"create": 3, "link": 0, "linked": 0, "skip": 2}
    direct = run_cli("tm", "import", "--plan", "--out", tmp_path / "direct.json", "--all", "--project", "ACME")
    a, b = (json.loads((tmp_path / n).read_text())["items"] for n in ("plan.json", "direct.json"))
    assert [(i["tool_key"], i["fingerprint"], i["action"]) for i in a] == [(i["tool_key"], i["fingerprint"], i["action"])
                                                                         for i in b]
