import pytest

from assay.errors import Invalid, NotFound
from assay.models import Citation, Step
from assay.ui import queries as q


def mk(svc, project="ACME", title="Owner shares", area=None, action="Share", expected="Shared"):
    t = svc.draft_test(project, title, "", [Step(action, expected)], story_ref="ACME-1", area_ref=area)
    return svc.approve_test(t.key, 1)


@pytest.fixture
def project(svc):
    return svc.create_project("ACME", "Acme Notes", {"environments": {"staging": "https://staging.app.local"}})


@pytest.fixture
def world(svc, project):
    cart = svc.propose_area("ACME", "Cart")
    sell = svc.propose_area("ACME", "Sellers")
    t1 = mk(svc, title="Add item", area=cart.key, action="Open the price list")
    t2 = mk(svc, title="Remove item", area=cart.key)
    t3 = mk(svc, title="List item", area=sell.key, expected="Shows PRICE tag")
    t4 = mk(svc, title="Loose test")
    s = svc.create_set("ACME", "Smoke")
    svc.add_to_set(s.key, [t1.key, t3.key])
    p = svc.create_plan("ACME", "Release")
    svc.add_to_plan(p.key, [t2.key, t3.key])
    return {"cart": cart, "sell": sell, "t": [t1, t2, t3, t4], "set": s, "plan": p}


def keys(res):
    return [i["key"] for i in res["items"]]


def test_search_spans_areas_sets_plans(svc, world):
    res = q.search_tests(svc, "ACME", q="price")
    assert keys(res) == ["ACME-T1", "ACME-T3"]
    assert res["total"] == 2 and res["page"] == 1 and res["size"] == 50
    item = res["items"][1]
    assert item["title"] == "List item" and item["version"] == 1 and item["status"] == "approved"
    assert item["area"] == {"key": world["sell"].key, "name": "Sellers"}
    assert item["sets"] == ["ACME-S1"] and item["plans"] == ["ACME-P1"]
    assert item["marks"] == {"obsolete": False, "needs_change": None}
    assert item["last"] is None
    assert [i["area"] for i in q.search_tests(svc, "ACME")["items"]][3] is None
    assert keys(q.search_tests(svc, "ACME", q="LOOSE")) == ["ACME-T4"]


def test_group_counts_and_matches(svc, world):
    by = {g["key"]: g for g in q.group_counts(svc, "ACME", group="area", q="price")}
    assert (by[world["cart"].key]["count"], by[world["cart"].key]["matches"]) == (2, 1)
    assert by[world["cart"].key]["name"] == "Cart"
    assert (by[world["sell"].key]["count"], by[world["sell"].key]["matches"]) == (1, 1)
    sets = q.group_counts(svc, "ACME", group="set")
    assert [(g["key"], g["name"], g["count"]) for g in sets] == [("ACME-S1", "Smoke", 2)]
    plans = q.group_counts(svc, "ACME", group="plan", q="price")
    assert [(g["key"], g["count"], g["matches"]) for g in plans] == [("ACME-P1", 2, 1)]
    svc.archive_set("ACME-S1")
    assert q.group_counts(svc, "ACME", group="set") == []
    assert keys(q.search_tests(svc, "ACME", group="set", group_key="ACME-S1")) == ["ACME-T1", "ACME-T3"]  # named: still listed


def test_no_area_group(svc, world):
    groups = q.group_counts(svc, "ACME", group="area")
    assert groups[-1]["key"] == "none" and groups[-1]["name"] == "No area" and groups[-1]["count"] == 1
    assert keys(q.search_tests(svc, "ACME", group="area", group_key="none")) == ["ACME-T4"]
    assert keys(q.search_tests(svc, "ACME", group="area", group_key=world["cart"].key)) == ["ACME-T1", "ACME-T2"]
    assert keys(q.search_tests(svc, "ACME", group="set", group_key="ACME-S1")) == ["ACME-T1", "ACME-T3"]
    assert keys(q.search_tests(svc, "ACME", group="plan", group_key="ACME-P1")) == ["ACME-T2", "ACME-T3"]


def test_filters_status_marks_last(svc, world):
    svc.draft_test("ACME", "Fresh draft", "", [Step("a", "b")], story_ref="ACME-1")
    assert keys(q.search_tests(svc, "ACME", status="draft")) == ["ACME-T5"]
    svc.mark_obsolete("ACME-T2")
    svc.mark_needs_change("ACME-T3", "wording")
    assert keys(q.search_tests(svc, "ACME", marks="obsolete")) == ["ACME-T2"]
    assert keys(q.search_tests(svc, "ACME", marks="needs_change")) == ["ACME-T3"]
    e = svc.start_execution("ACME", ["ACME-T1", "ACME-T3"], "staging")["execution"]
    svc.approve_gate(e.key, "execution")
    r = svc.start_run("ACME-T1", 1, "staging", execution=e.key)
    svc.finish_run(r.id, "ok", "pass")
    r = svc.start_run("ACME-T3", 1, "staging", execution=e.key)
    svc.finish_run(r.id, "bad", "fail", ["x"])
    assert keys(q.search_tests(svc, "ACME", last="pass")) == ["ACME-T1"]
    assert keys(q.search_tests(svc, "ACME", last="fail")) == ["ACME-T3"]
    assert keys(q.search_tests(svc, "ACME", last="blocked")) == []
    assert keys(q.search_tests(svc, "ACME", last="not_run")) == ["ACME-T2", "ACME-T4", "ACME-T5"]
    one = q.search_tests(svc, "ACME", last="pass")["items"][0]
    assert one["last"] == {"verdict": "pass", "execution": e.key}
    with pytest.raises(Invalid):
        q.search_tests(svc, "ACME", last="maybe")
    with pytest.raises(Invalid):
        q.search_tests(svc, "ACME", group="color")


def test_paging_and_size_limits(svc, project):
    for i in range(120):
        mk(svc, title=f"Test {i}")
    assert q.PAGE_SIZES == (50, 100, 200)
    p3 = q.search_tests(svc, "ACME", page=3, size=50)
    assert p3["total"] == 120 and len(p3["items"]) == 20 and p3["items"][0]["key"] == "ACME-T101"
    assert len(q.search_tests(svc, "ACME", size=200)["items"]) == 120
    with pytest.raises(Invalid):
        q.search_tests(svc, "ACME", size=30)
    with pytest.raises(Invalid):
        q.search_tests(svc, "ACME", page=0)
    with pytest.raises(NotFound):
        q.search_tests(svc, "NOPE")


def test_resolve_selection_by_filter(svc, world):
    assert q.resolve_selection(svc, "ACME", {"keys": ["ACME-T3", "ACME-T1"]}) == ["ACME-T1", "ACME-T3"]
    assert q.resolve_selection(svc, "ACME", {"filter": {"q": "price"}}) == ["ACME-T1", "ACME-T3"]
    sel = {"filter": {"group": "area", "group_key": world["cart"].key}}
    assert q.resolve_selection(svc, "ACME", sel) == ["ACME-T1", "ACME-T2"]
    with pytest.raises(NotFound):
        q.resolve_selection(svc, "ACME", {"keys": ["ACME-T99"]})
    with pytest.raises(Invalid):
        q.resolve_selection(svc, "ACME", {})


def test_bulk_all_matching_is_atomic(svc, world):
    out = q.bulk(svc, "ACME", "add_to_set", {"filter": {"q": "item"}}, target="ACME-S1")
    assert out == {"applied": 3, "keys": ["ACME-T1", "ACME-T2", "ACME-T3"]}
    assert svc.get_set("ACME-S1").test_keys == ["ACME-T1", "ACME-T2", "ACME-T3"]
    # T4 is in no set: removing all four fails naming it, and nothing is removed
    with pytest.raises(Invalid, match="ACME-T4"):
        q.bulk(svc, "ACME", "remove_from_set", {"keys": ["ACME-T1", "ACME-T4"]}, target="ACME-S1")
    assert svc.get_set("ACME-S1").test_keys == ["ACME-T1", "ACME-T2", "ACME-T3"]
    # marks: a bad key in the selection changes nothing
    with pytest.raises(NotFound, match="ACME-T99"):
        q.bulk(svc, "ACME", "mark_obsolete", {"keys": ["ACME-T1", "ACME-T99"]})
    assert svc.test_marks("ACME-T1")["obsolete"] is False
    with pytest.raises(Invalid):
        q.bulk(svc, "ACME", "mark_needs_change", {"keys": ["ACME-T1"]}, note=" ")
    assert q.bulk(svc, "ACME", "mark_obsolete", {"keys": ["ACME-T1", "ACME-T2"]})["applied"] == 2
    assert svc.test_marks("ACME-T2")["obsolete"] is True
    q.bulk(svc, "ACME", "restore", {"keys": ["ACME-T2"]})
    assert svc.test_marks("ACME-T2")["obsolete"] is False
    q.bulk(svc, "ACME", "mark_needs_change", {"keys": ["ACME-T1", "ACME-T4"]}, note="reword")
    assert svc.test_marks("ACME-T4")["needs_change"]["note"] == "reword"
    q.bulk(svc, "ACME", "add_to_plan", {"keys": ["ACME-T1"]}, target="ACME-P1")
    assert svc.plan_tests("ACME-P1") == ["ACME-T2", "ACME-T3", "ACME-T1"]
    q.bulk(svc, "ACME", "remove_from_plan", {"keys": ["ACME-T1"]}, target="ACME-P1")
    assert svc.plan_tests("ACME-P1") == ["ACME-T2", "ACME-T3"]
    with pytest.raises(Invalid):
        q.bulk(svc, "ACME", "explode", {"keys": ["ACME-T1"]})
    with pytest.raises(Invalid):
        q.bulk(svc, "ACME", "add_to_set", {"keys": ["ACME-T1"]})


def test_sets_have_no_results_in_queries(svc, world):
    groups = q.group_counts(svc, "ACME", group="set")
    assert groups and all(set(g) == {"key", "name", "count", "matches"} for g in groups)


def test_project_summary_and_approvals(svc, world):
    src = svc.add_source("ACME", "document", "Spec", "Prices show in euros.", "spec.md")
    svc.propose_knowledge("ACME", "domain_rule", "Euros", "Prices are in euros", [Citation(str(src.id), "Prices show in euros.")])
    svc.open_question("ACME", "Which currency?")
    svc.draft_test("ACME", "Draft one", "", [Step("a", "b")], story_ref="ACME-1")
    svc.start_execution("ACME", ["ACME-T1"], "staging")
    s = q.project_summary(svc, "ACME")
    assert s == {"tests": 5, "sets": 1, "plans": 1, "executions": 1, "open_executions": 1, "approvals": 3}
    a = q.approvals(svc, "ACME")
    assert [t["key"] for t in a["tests"]] == ["ACME-T5"] and a["tests"][0]["version"] == 1
    assert [k["title"] for k in a["knowledge"]] == ["Euros"] and a["knowledge"][0]["status"] == "proposed"
    assert [x["text"] for x in a["questions"]] == ["Which currency?"]
    svc.archive_set("ACME-S1")
    assert q.project_summary(svc, "ACME")["sets"] == 0


def test_projects_overview_two_projects(svc, world):
    svc.create_project("OTHR", "Other", {})
    out = {p["key"]: p for p in q.projects_overview(svc)}
    assert set(out) == {"ACME", "OTHR"}
    assert out["ACME"]["name"] == "Acme Notes" and out["ACME"]["tests"] == 4
    assert out["OTHR"]["tests"] == 0 and out["OTHR"]["open_executions"] == 0 and out["OTHR"]["approvals"] == 0
    assert out["ACME"]["last_activity"] is not None


def test_bulk_filter_selection_is_atomic(svc, world):
    # the filter matches T1, T2, T3; T2 is not in the set, so nothing is removed and T2 is named
    with pytest.raises(Invalid, match="ACME-T2"):
        q.bulk(svc, "ACME", "remove_from_set", {"filter": {"q": "item"}}, target="ACME-S1")
    assert svc.get_set("ACME-S1").test_keys == ["ACME-T1", "ACME-T3"]
    with pytest.raises(Invalid, match="ACME-T1"):
        q.bulk(svc, "ACME", "remove_from_plan", {"filter": {"q": "item"}}, target="ACME-P1")
    assert svc.plan_tests("ACME-P1") == ["ACME-T2", "ACME-T3"]
    with pytest.raises(Invalid):
        q.bulk(svc, "ACME", "mark_needs_change", {"filter": {"q": "item"}}, note="")
    assert all(not svc.test_marks(k)["needs_change"] for k in ("ACME-T1", "ACME-T2", "ACME-T3"))
    assert q.bulk(svc, "ACME", "mark_obsolete", {"filter": {"q": "item"}})["applied"] == 3
    assert svc.test_marks("ACME-T3")["obsolete"] is True


@pytest.mark.parametrize("sel", [{}, None, [], {"keys": "ACME-T1"}, {"keys": [1]}, {"keys": None}, {"filter": "x"},
                                 {"filter": None}, {"keys": [], "filter": {}}, {"filter": {"q": 5}},
                                 {"filter": {"nope": 1}}])
def test_bad_selection_shapes_are_invalid(svc, world, sel):
    with pytest.raises(Invalid):
        q.resolve_selection(svc, "ACME", sel)
    with pytest.raises(Invalid):
        q.bulk(svc, "ACME", "mark_obsolete", sel)


def test_bool_page_and_size_rejected(svc, world):
    with pytest.raises(Invalid):
        q.search_tests(svc, "ACME", page=True)
    with pytest.raises(Invalid):
        q.search_tests(svc, "ACME", size=True)


def test_plan_group_lists_tests_in_plan_order(svc, world):
    t1, t2, t3, t4 = [t.key for t in world["t"]]
    plan = svc.create_plan("ACME", "Ordered")
    svc.add_to_plan(plan.key, [t4, t1, t3])
    assert keys(q.search_tests(svc, "ACME", group="plan", group_key=plan.key)) == [t4, t1, t3]
    assert keys(q.search_tests(svc, "ACME", group="none")) == [t1, t2, t3, t4]  # elsewhere: by seq


def test_archived_set_and_plan_still_list_their_tests_when_named(svc, world):
    t1, t2, t3, _ = [t.key for t in world["t"]]
    svc.archive_set(world["set"].key)
    svc.archive_plan(world["plan"].key)
    assert keys(q.search_tests(svc, "ACME", group="set", group_key=world["set"].key)) == [t1, t3]
    assert keys(q.search_tests(svc, "ACME", group="plan", group_key=world["plan"].key)) == [t2, t3]
    assert q.group_counts(svc, "ACME", group="set") == []
    assert q.group_counts(svc, "ACME", group="plan") == []
