import pytest

from conftest import pass_step, pass_steps, start_video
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
    assert item["areas"] == [{"key": world["sell"].key, "name": "Sellers", "status": world["sell"].status}]
    assert "area" not in item  # the page reads `areas`
    assert item["sets"] == ["ACME-S1"] and item["plans"] == ["ACME-P1"]
    assert item["marks"] == {"obsolete": False, "needs_change": None}
    assert item["last"] is None
    assert [i["areas"] for i in q.search_tests(svc, "ACME")["items"]][3] == []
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
    pass_steps(svc, r.id)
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
    # a draft test, a proposed knowledge item, an open question, and the two proposed areas
    assert s == {"tests": 5, "sets": 1, "plans": 1, "executions": 1, "open_executions": 1, "approvals": 5,
                 "knowledge": 1, "trial_rounds": 0, "bugs": 0, "sessions": 1}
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


# ---- areas as a map of the app ----

def area_keys(item):
    return [a["key"] for a in item["areas"]]


def test_search_items_list_all_areas(svc, world):
    cart, sell = world["cart"].key, world["sell"].key
    t1 = world["t"][0].key
    svc.add_test_areas(t1, [sell])
    res = q.search_tests(svc, "ACME")
    by = {i["key"]: i for i in res["items"]}
    assert by[t1]["areas"] == [{"key": cart, "name": "Cart", "status": "proposed"},
                               {"key": sell, "name": "Sellers", "status": "proposed"}]
    assert by["ACME-T4"]["areas"] == []
    # group="area" with a key matches any membership
    assert keys(q.search_tests(svc, "ACME", group="area", group_key=sell)) == [t1, "ACME-T3"]
    assert keys(q.search_tests(svc, "ACME", group="area", group_key="none")) == ["ACME-T4"]
    assert q.resolve_selection(svc, "ACME", {"filter": {"group": "area", "group_key": sell}}) == [t1, "ACME-T3"]


def test_group_counts_multi_area_and_total_once(svc, world):
    cart, sell = world["cart"].key, world["sell"].key
    t1 = world["t"][0].key
    svc.add_test_areas(t1, [sell])
    by = {g["key"]: g for g in q.group_counts(svc, "ACME", group="area")}
    assert by[cart]["count"] == 2 and by[sell]["count"] == 2 and by["none"]["count"] == 1
    assert sum(g["count"] for g in by.values()) == 5
    assert q.search_tests(svc, "ACME")["total"] == 4  # the Tests page total: distinct tests
    assert q.search_tests(svc, "ACME", group="none")["total"] == 4
    assert q.project_summary(svc, "ACME")["tests"] == 4


def test_include_sub_areas(svc, world):
    cart = world["cart"].key
    sub = svc.propose_area("ACME", "Cart totals", parent=cart)
    subsub = svc.propose_area("ACME", "Coupons", parent=sub.key)
    t4 = world["t"][3].key
    t5 = mk(svc, title="Coupon applies")
    svc.add_test_areas(t4, [sub.key])
    svc.add_test_areas(t5.key, [subsub.key])
    assert keys(q.search_tests(svc, "ACME", group="area", group_key=cart)) == ["ACME-T1", "ACME-T2"]
    assert keys(q.search_tests(svc, "ACME", group="area", group_key=cart, include_sub_areas=True)) == [
        "ACME-T1", "ACME-T2", t4, t5.key]
    assert keys(q.search_tests(svc, "ACME", group="area", group_key=sub.key, include_sub_areas=True)) == [t4, t5.key]
    sel = {"filter": {"group": "area", "group_key": cart, "include_sub_areas": True}}
    assert q.resolve_selection(svc, "ACME", sel) == ["ACME-T1", "ACME-T2", t4, t5.key]
    with pytest.raises(Invalid):
        q.resolve_selection(svc, "ACME", {"filter": {"group": "area", "group_key": cart, "include_sub_areas": "yes"}})


def test_retired_area_membership_still_listed(svc, world):
    sell = world["sell"]
    svc.retire_area(sell.key, sell.version)
    item = {i["key"]: i for i in q.search_tests(svc, "ACME")["items"]}["ACME-T3"]
    assert item["areas"] == [{"key": sell.key, "name": "Sellers", "status": "retired"}]
    assert keys(q.search_tests(svc, "ACME", group="area", group_key=sell.key)) == ["ACME-T3"]
    assert sell.key not in [a["key"] for a in q.area_tree(svc, "ACME")]
    assert sell.key in [a["key"] for a in q.area_tree(svc, "ACME", include_retired=True)]


def test_bulk_add_remove_move_area_atomic(svc, world):
    cart, sell = world["cart"].key, world["sell"].key
    t1, t2, t3, t4 = [t.key for t in world["t"]]
    before = {k: svc.get_test(k).version for k in (t1, t2, t3, t4)}
    out = q.bulk(svc, "ACME", "add_area", {"keys": [t1, t4]}, target=sell)
    assert out == {"applied": 2, "keys": [t1, t4]}
    assert [a["key"] for a in svc.test_areas(t1)] == [cart, sell] and [a["key"] for a in svc.test_areas(t4)] == [sell]
    # T2 is not in Sellers: removing from T1 and T2 fails naming T2, and nothing is removed
    # remove_area skips tests that are not direct members (so "Remove from this area" works with sub-areas on)
    out = q.bulk(svc, "ACME", "remove_area", {"keys": [t1, t2, t4]}, target=sell)
    assert out == {"applied": 2, "keys": [t1, t4], "skipped": [t2]}
    assert [a["key"] for a in svc.test_areas(t1)] == [cart] and svc.test_areas(t4) == []
    assert [a["key"] for a in svc.test_areas(t2)] == [cart]
    # move skips tests not directly in the source area, like remove: T3 is not in Cart
    out = q.bulk(svc, "ACME", "move_area", {"keys": [t1, t3]}, target={"from": cart, "to": sell})
    assert out == {"applied": 1, "keys": [t1], "skipped": [t3]}
    assert [a["key"] for a in svc.test_areas(t1)] == [sell]
    sel = {"filter": {"group": "area", "group_key": cart}}
    assert q.bulk(svc, "ACME", "move_area", sel, target={"from": cart, "to": sell})["keys"] == [t2]
    assert [a["key"] for a in svc.test_areas(t2)] == [sell]
    # organising is not changing: no new versions
    assert {k: svc.get_test(k).version for k in (t1, t2, t3, t4)} == before
    for bad in (None, sell, {"from": cart}, {"from": cart, "to": 5}):
        with pytest.raises(Invalid):
            q.bulk(svc, "ACME", "move_area", {"keys": [t1]}, target=bad)
    for action in ("add_area", "remove_area"):
        with pytest.raises(Invalid):
            q.bulk(svc, "ACME", action, {"keys": [t1]})
    with pytest.raises(Invalid):
        q.bulk(svc, "ACME", "add_area", {"keys": [t1]}, target="ACME-A99")


def test_area_tree_and_approvals_kinds(svc, world):
    cart, sell = world["cart"], world["sell"]
    sub = svc.propose_area("ACME", "Cart totals", parent=cart.key)
    svc.confirm_area(cart.key, cart.version)
    svc.add_test_areas(world["t"][0].key, [sell.key])
    tree = q.area_tree(svc, "ACME")
    assert [(a["key"], a["name"], a["parent"], a["status"], a["policy"], a["tests"]) for a in tree] == [
        (cart.key, "Cart", None, "confirmed", "look", 2),
        (sell.key, "Sellers", None, "proposed", "look", 2),
        (sub.key, "Cart totals", cart.key, "proposed", "look", 0)]
    # tests_subtree: distinct tests in the area and below it (T1 sits in Cart and Cart totals: counted once)
    deep = svc.propose_area("ACME", "Coupons", parent=sub.key)
    svc.add_test_areas(world["t"][0].key, [sub.key])
    svc.add_test_areas(world["t"][3].key, [deep.key])
    sub_tree = {a["key"]: a["tests_subtree"] for a in q.area_tree(svc, "ACME")}
    assert sub_tree == {cart.key: 3, sell.key: 2, sub.key: 2, deep.key: 1}
    assert all({"key", "name", "parent", "status", "policy", "tests"} <= set(a) for a in tree)
    with pytest.raises(NotFound):
        q.area_tree(svc, "NOPE")
    s1 = svc.suggest_area("ACME-T4", sell.key, None, "steps list an item")
    s2 = svc.suggest_area("ACME-T4", None, "Vouchers", "step 2 applies a coupon")  # a name no area has yet
    a = q.approvals(svc, "ACME")
    assert [x["key"] for x in a["areas"]] == [sell.key, sub.key, deep.key]
    assert a["areas"][1]["parent"] == cart.key and a["areas"][1]["version"] == 1
    sug = {x["id"]: x for x in a["area_suggestions"]}
    assert set(sug) == {str(s1.id), str(s2.id)}
    assert sug[str(s1.id)]["test_key"] == "ACME-T4" and sug[str(s1.id)]["area"] == sell.key
    assert sug[str(s1.id)]["area_name"] == "Sellers" and sug[str(s1.id)]["test_title"] == "Loose test"
    assert sug[str(s2.id)]["new_name"] == "Vouchers" and sug[str(s2.id)]["reason"] == "step 2 applies a coupon"
    assert q.project_summary(svc, "ACME")["approvals"] == 5  # three proposed areas, two open suggestions
    assert {p["key"]: p for p in q.projects_overview(svc)}["ACME"]["approvals"] == 5
    svc.dismiss_area_suggestion(s1.id)
    assert [x["id"] for x in q.approvals(svc, "ACME")["area_suggestions"]] == [str(s2.id)]


def test_area_detail_pages_and_knowledge(svc, world):
    cart = world["cart"]
    kb = svc.propose_knowledge("ACME", "domain_rule", "Cart limit", "At most 50 items", [], area=cart.key)
    svc.propose_knowledge("ACME", "domain_rule", "Elsewhere", "Not in cart", [])
    with svc.db.connect() as conn:
        conn.execute("""insert into frontier_entries (project_id, area_id, environment, role, locator, title)
                        select p.id, a.id, 'staging', 'buyer', '/cart', 'Cart page'
                        from projects p join areas a on a.project_id = p.id where a.key = %s""", (cart.key,))
    s = svc.suggest_area("ACME-T4", cart.key, None, "adds to cart")
    new = svc.suggest_area("ACME-T1", None, "Coupons", "applies a coupon")  # T1 is in Cart: shown inline too
    svc.suggest_area("ACME-T3", None, "Payments", "pays")  # T3 is not in Cart
    d = q.area_detail(svc, cart.key)
    assert d["area"]["key"] == cart.key and d["area"]["action_policy"] == "look" and d["area"]["exclusions"] == []
    assert d["tests"] == 2
    assert [(p["locator"], p["title"], p["environment"], p["role"], p["status"]) for p in d["pages"]] == [
        ("/cart", "Cart page", "staging", "buyer", "found")]
    assert [(k["item_id"], k["title"], k["status"]) for k in d["knowledge"]] == [(str(kb.item_id), "Cart limit", "proposed")]
    assert [(x["id"], x["test_key"]) for x in d["suggestions"]] == [(str(s.id), "ACME-T4"), (str(new.id), "ACME-T1")]
    with pytest.raises(NotFound):
        q.area_detail(svc, "ACME-A99")


@pytest.fixture
def kb(svc, world):
    """Cart with a sub-area Coupons; knowledge in Cart, in Coupons and in no area; a cited source; a test citing one."""
    cart = world["cart"]
    coupons = svc.create_area("ACME", "Coupons", parent=cart.key)
    doc = svc.add_source("ACME", "document", "Shop rules", "A cart holds at most 50 items.", "docs/rules.md")
    limit = svc.propose_knowledge("ACME", "domain_rule", "Cart limit", "At most 50 items",
                                  [Citation(str(doc.id), "A cart holds at most 50 items.")], area=cart.key)
    limit = svc.revise_knowledge(limit.item_id, 1, status="confirmed")
    code = svc.propose_knowledge("ACME", "flow", "Apply a coupon", "Enter the code, press Apply", [], area=coupons.key)
    loose = svc.propose_knowledge("ACME", "check", "Login works", "Each role can log in", [])
    t = svc.draft_test("ACME", "Cart refuses item 51", "", [Step("Add 51 items", "Refused")],
                       knowledge_revision_ids=[limit.id])
    return {**world, "coupons": coupons, "doc": doc, "limit": limit, "code": code, "loose": loose, "test": t}


def titles(res):
    return [k["title"] for k in res["knowledge"]]


def test_knowledge_list_filters_and_counts(svc, kb):
    cart, coupons = kb["cart"].key, kb["coupons"].key
    res = q.knowledge_list(svc, "ACME")
    assert titles(res) == ["Apply a coupon", "Cart limit", "Login works"]
    assert res["counts"] == {"total": 3, "no_area": 1, "proposed": 2, "confirmed": 1, "disputed": 0}
    limit = next(k for k in res["knowledge"] if k["title"] == "Cart limit")
    assert (limit["area_key"], limit["area_name"], limit["status"], limit["version"], limit["tests"]) == (
        cart, "Cart", "confirmed", 2, 1)
    assert titles(q.knowledge_list(svc, "ACME", q="coupon")) == ["Apply a coupon"]
    assert titles(q.knowledge_list(svc, "ACME", q="50 ITEMS")) == ["Cart limit"]  # the body counts, any case
    assert titles(q.knowledge_list(svc, "ACME", type="check")) == ["Login works"]
    assert titles(q.knowledge_list(svc, "ACME", status="confirmed")) == ["Cart limit"]
    assert titles(q.knowledge_list(svc, "ACME", area="none")) == ["Login works"]
    assert titles(q.knowledge_list(svc, "ACME", area=cart)) == ["Cart limit"]
    assert titles(q.knowledge_list(svc, "ACME", area=cart, include_sub_areas=True)) == ["Apply a coupon", "Cart limit"]
    assert titles(q.knowledge_list(svc, "ACME", area=coupons)) == ["Apply a coupon"]
    assert q.knowledge_list(svc, "ACME", q="nothing like this")["counts"]["total"] == 3  # counts are unfiltered
    for bad in ({"type": "nope"}, {"status": "approved"}):
        with pytest.raises(Invalid):
            q.knowledge_list(svc, "ACME", **bad)
    with pytest.raises(NotFound):
        q.knowledge_list(svc, "ACME", area="ACME-A99")
    with pytest.raises(NotFound):
        q.knowledge_list(svc, "NOPE")


def test_knowledge_detail(svc, kb):
    d = q.knowledge_detail(svc, kb["limit"].item_id)
    item = d["item"]
    assert (item["title"], item["status"], item["version"], item["area_key"], item["area_name"]) == (
        "Cart limit", "confirmed", 2, kb["cart"].key, "Cart")
    assert [(c["quote"], c["source_title"], c["source_kind"]) for c in item["citations"]] == [
        ("A cart holds at most 50 items.", "Shop rules", "document")]
    assert [(h["version"], h["status"]) for h in d["history"]] == [(1, "proposed"), (2, "confirmed")]
    assert d["tests"] == [{"key": kb["test"].key, "version": 1, "title": "Cart refuses item 51", "status": "draft",
                           "cites_version": 2}]
    assert q.knowledge_detail(svc, kb["loose"].item_id)["tests"] == []
    with pytest.raises(NotFound):
        q.knowledge_detail(svc, "00000000-0000-0000-0000-000000000000")


def test_area_detail_knowledge_includes_sub_areas_and_no_area_count(svc, kb):
    d = q.area_detail(svc, kb["cart"].key)
    assert [(k["title"], k["area_key"]) for k in d["knowledge"]] == [
        ("Apply a coupon", kb["coupons"].key), ("Cart limit", kb["cart"].key)]
    assert d["no_area_knowledge"] == 1
    assert [k["title"] for k in q.area_detail(svc, kb["coupons"].key)["knowledge"]] == ["Apply a coupon"]


def test_trial_runs_list_drafts_tried_outside_executions(svc, project):
    draft = svc.draft_test("ACME", "Coupon applies", "", [Step("Apply SAVE10", "10% off")])
    other = svc.draft_test("ACME", "Coupon expires", "", [Step("Apply OLD", "Refused")])
    first = svc.start_run(draft.key, 1, "staging", kind="trial")
    pass_steps(svc, first.id)
    svc.finish_run(first.id, "As expected", "runnable")
    second = svc.start_run(other.key, 1, "staging", kind="trial")
    svc.finish_run(second.id, "Accepted", "mismatch")
    official = mk(svc, title="Approved")
    svc.start_run(official.key, 1, "staging")  # official: not a trial
    d = q.trial_runs(svc, "ACME")
    assert d["total"] == 2
    assert [(r["test_key"], r["title"], r["test_version"], r["verdict"], r["evidence"]) for r in d["runs"]] == [
        (other.key, "Coupon expires", 1, "mismatch", 0), (draft.key, "Coupon applies", 1, "runnable", 1)]
    assert [r["test_key"] for r in q.trial_runs(svc, "ACME", draft.key)["runs"]] == [draft.key]
    assert q.trial_runs(svc, "ACME", limit=1)["total"] == 2 and len(q.trial_runs(svc, "ACME", limit=1)["runs"]) == 1
    with pytest.raises(NotFound):
        q.trial_runs(svc, "NOPE")


def test_trial_rounds_group_runs_by_environment_and_time(svc, project):
    a = svc.draft_test("ACME", "A", "", [Step("a", "b")])
    b = svc.draft_test("ACME", "B", "", [Step("a", "b")])
    runs = []
    for key, verdict in ((a.key, "mismatch"), (b.key, "runnable"), (a.key, "runnable")):  # A tried twice
        r = svc.start_run(key, 1, "staging", kind="trial")
        pass_steps(svc, r.id)
        runs.append(svc.finish_run(r.id, "seen", verdict))
    late = svc.start_run(b.key, 1, "staging", kind="trial")  # two hours later: a new round
    other = svc.start_run(a.key, 1, "staging", kind="trial")
    with svc.db.connect() as conn:
        conn.execute("update runs set created_at = created_at + interval '2 hours' where id = %s", (late.id,))
        conn.execute("""update runs set created_at = created_at + interval '2 hours 1 minute', environment = 'local'
                        where id = %s""", (other.id,))  # right after, on another environment: a new round
    rounds = q.trial_rounds(svc, "ACME")["rounds"]
    assert [(r["environment"], r["tests"], r["runs"]) for r in rounds] == [("local", 1, 1), ("staging", 1, 1),
                                                                         ("staging", 2, 3)]
    first = rounds[-1]
    assert first["id"] == str(runs[0].id)
    assert first["verdicts"] == {"runnable": 2, "mismatch": 0, "not_runnable": 0, "data_issue": 0,
                               "unfinished": 0}  # latest per test
    assert rounds[0]["verdicts"]["unfinished"] == 1
    d = q.trial_round(svc, "ACME", first["id"])
    assert [(r["test_key"], r["verdict"], r["tries"]) for r in d["runs"]] == [(a.key, "runnable", 2),
                                                                              (b.key, "runnable", 1)]
    assert q.project_summary(svc, "ACME")["trial_rounds"] == 3
    assert [r["goal"] for r in rounds] == [None, None, None]
    with svc.db.connect() as conn:  # an exploration with a goal on staging, just before the first round
        conn.execute("""insert into explorations (project_id, environment, roles, budget_minutes, budget_entries,
                                                  safety, started_by, goal, created_at)
                        select p.id, 'staging', '[]', 30, 50, '{}', u.id, 'explore and test the cart',
                               now() - interval '10 minutes' from projects p, users u where p.key = 'ACME' limit 1""")
    named = q.trial_rounds(svc, "ACME")["rounds"]
    assert [r["goal"] for r in named] == [None, "explore and test the cart", "explore and test the cart"]
    assert q.trial_round(svc, "ACME", first["id"])["round"]["goal"] == "explore and test the cart"
    with pytest.raises(NotFound):
        q.trial_round(svc, "ACME", str(runs[1].id))  # not the first run of a round


def test_real_rounds_keep_their_author_and_drafts_while_older_runs_are_grouped(svc, project, db):
    """Two testers on one environment minutes apart: each round keeps its own author and drafts (a draft not tried
    yet included); only runs without a round are grouped by time, and say so."""
    from assay.service import Service

    a = svc.draft_test("ACME", "A", "", [Step("a", "b")]).key
    b = svc.draft_test("ACME", "B", "", [Step("a", "b")]).key
    old = svc.start_run(a, 1, "staging", kind="trial")  # from before rounds: no round
    pass_steps(svc, old.id)
    svc.finish_run(old.id, "ok", "runnable")
    svc.skip_test_reviews([a, b])
    mine = svc.start_trial_round("ACME", "staging", [a, b], goal="cart")
    r1 = svc.start_run(a, 1, "staging", kind="trial", trial_round=mine["key"])
    svc.finish_run(r1.id, "seen", "mismatch")
    other = Service.for_local_user(db, "second-tester")
    other.skip_test_reviews([b])
    theirs = other.start_trial_round("ACME", "staging", [b], goal="sharing")
    _run = other.start_run(b, 1, "staging", kind="trial", trial_round=theirs["key"])
    pass_steps(other, _run.id)
    other.finish_run(_run.id, "ok", "runnable")
    rounds = {r["id"]: r for r in q.trial_rounds(svc, "ACME")["rounds"]}
    assert (rounds["ACME-R1"]["kind"], rounds["ACME-R1"]["author"], rounds["ACME-R1"]["goal"]) == (
        "round", "tester", "cart")
    assert rounds["ACME-R1"]["verdicts"] == {"runnable": 0, "mismatch": 1, "not_runnable": 0, "data_issue": 0,
                                             "unfinished": 0, "not_run": 1}
    assert (rounds["ACME-R2"]["author"], rounds["ACME-R2"]["tests"]) == ("second-tester", 1)
    grouped = [r for r in rounds.values() if r["kind"] == "grouped"]
    assert len(grouped) == 1 and grouped[0]["runs"] == 1  # only the old run is grouped by time
    d = q.trial_round(svc, "ACME", "ACME-R1")
    assert [(r["test_key"], r["verdict"], r["status"], r["tries"]) for r in d["runs"]] == [
        (a, "mismatch", "finished", 1), (b, None, "not_run", 0)]
    assert q.project_summary(svc, "ACME")["trial_rounds"] == 3


def test_run_page_payload(svc, project, tmp_path):
    import json

    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    t = svc.draft_test("ACME", "Two steps", "", [Step("a", "b"), Step("c", "d")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "local")

    def add(name, data, label, **kw):
        f = tmp_path / name
        f.write_bytes(data)
        return svc.add_evidence(run.id, f, label, **kw)

    add("a.png", png, "first", step=1, kind="screenshot")
    add("b.png", png + b"2", "second", step=2, kind="screenshot")
    reqs = [{"step": 1, "url": "/a"}, {"step": 1, "url": "/b"}, {"step": 2, "url": "/c"}]
    add("net.json", json.dumps({"assay_network": 1, "count": 3, "requests": reqs}).encode(), "net", kind="network")
    add("junk.json", b"not json", "junk", kind="network")
    add("page.html", b"<html><body>hi</body></html>", "page", kind="page_html")

    page = q.run_page(svc, run.id)
    assert page["project"] == "ACME" and page["test_title"] == "Two steps"
    assert page["version_steps"] == [{"step": 1, "action": "a", "expected": "b", "basis": "rule"},
                                     {"step": 2, "action": "c", "expected": "d", "basis": "rule"}]
    by = page["evidence_by_step"]
    assert sorted(by) == ["1", "2", "none"]
    assert [e["label"] for e in by["1"]] == ["first"]
    assert [e["label"] for e in by["2"]] == ["second"]
    assert sorted(e["label"] for e in by["none"]) == ["junk", "net", "page"]
    assert set(by["1"][0]) == {"id", "label", "kind", "media_type", "size_bytes", "attached_after_run"}
    assert page["requests_by_step"] == {"1": 2, "2": 1}
    assert page["linked_bugs"] == []

    def no_path(x):
        if isinstance(x, dict):
            assert "path" not in x
            [no_path(v) for v in x.values()]
        elif isinstance(x, list):
            [no_path(v) for v in x]
    no_path(page)
    assert len(page["run"]["evidence"]) == 5


def test_execution_step_counts(svc, project):
    from assay.ui import api

    t = svc.draft_test("ACME", "Two steps", "", [Step("a", "b"), Step("c", "d")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "local")
    pass_step(svc, run.id, 1, "ok")
    svc.record_step(run.id, 2, "assertion_failed", "bad", "why")
    out = api._execution(svc, run.execution_key)
    summary = out["run_summaries"][str(run.id)]
    assert summary["step_counts"] == {"passed": 1, "assertion_failed": 1}
    assert summary["failure_summary"] == "1 of 2 steps failed: step 2 assertion failed"


def _id(svc, table, key):
    with svc.db.connect() as conn:
        return conn.execute(f"select id from {table} where key = %s", (key,)).fetchone()["id"]


def test_ref_preview_kinds(svc, project, tmp_path):
    kb = svc.propose_knowledge("ACME", "domain_rule", "Prices", "A price is positive", [])
    svc.revise_knowledge(kb.item_id, 1, body="A price is positive and under 1000")
    p = q.ref_preview(svc, "knowledge", kb.item_id, 1)
    assert (p["body"], p["version"], p["current_version"], p["newer_exists"]) == (
        "A price is positive", 1, 2, True)
    assert q.ref_preview(svc, "knowledge", kb.item_id)["newer_exists"] is False

    t = svc.draft_test("ACME", "Two steps", "", [Step("a", "b"), Step("c", "d")])
    svc.approve_test(t.key, 1)
    tid = _id(svc, "tests", t.key)
    p = q.ref_preview(svc, "test", tid, 1, 2)
    assert (p["key"], p["version"], p["highlight"], len(p["steps"])) == (t.key, 1, 2, 2)

    run = svc.start_run(t.key, 1, "local")
    start_video(svc, run.id)
    shot = tmp_path / "s.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    ev = svc.add_evidence(run.id, shot, "shot", step=1, kind="screenshot")
    svc.record_step(run.id, 1, "passed", "ok")
    p = q.ref_preview(svc, "run", run.id, step=1)
    assert (p["test_key"], p["step"], p["status"], p["expected"], p["actual"], p["screenshot"], p["href"]) == (
        t.key, 1, "passed", "b", "ok", str(ev.id), f"#/runs/{run.id}/step/1")
    assert q.ref_preview(svc, "run", run.id, step=2)["screenshot"] is None
    p = q.ref_preview(svc, "evidence", ev.id)
    assert (p["kind"], p["title"], p["status"], p["id"]) == ("evidence", "shot", "image/png", str(ev.id))
    with svc.db.connect() as conn:
        assert q._labels(conn, "evidence", [ev.id]) == {ev.id: {"key": None, "title": "shot", "status": "image/png"}}

    svc.open_session("ACME", "ACME-1", "A", "analysis")
    a, _ = svc.save_artifact("ACME", session="ACME-1", kind="note", title="Doc",
                             body_md="# Doc\nintro\n## One\nfirst\n## Two\nsecond")
    p = q.ref_preview(svc, "artifact", a.id)
    assert (p["key"], p["version"], p["status"]) == (a.key, 1, "draft")
    assert "first" in p["excerpt"] and "second" not in p["excerpt"]

    question = svc.open_question("ACME", "Is SSO in scope?")
    p = q.ref_preview(svc, "question", question.id)
    assert (p["title"], p["status"], p["id"]) == ("Is SSO in scope?", "open", str(question.id))
    assert q.ref_preview(svc, "session", _id(svc, "sessions", "ACME-W1"))["key"] == "ACME-W1"

    missing = "00000000-0000-0000-0000-000000000000"
    for kind in ("knowledge", "test", "run", "artifact", "question", "bug", "nonsense"):
        with pytest.raises(NotFound):
            q.ref_preview(svc, kind, missing)
    with pytest.raises(NotFound):
        q.ref_preview(svc, "knowledge", kb.item_id, 9)


def test_refs_of_resolves_keys_in_batch(svc, project):
    from assay.models import RefTarget

    t1, t2 = mk(svc), mk(svc, title="Other")
    ids = {t1.key: _id(svc, "tests", t1.key), t2.key: _id(svc, "tests", t2.key)}
    question = svc.open_question("ACME", "Why?", refs=[(RefTarget("test", ids[t1.key], 1, 1), "about"),
                                                      (RefTarget("test", ids[t2.key]), "about")])
    out = q.refs_of(svc, "question", question.id)
    assert sorted((r["to_key"], r["title"]) for r in out["from"]) == [(t1.key, "Owner shares"), (t2.key, "Other")]
    assert out["to"] == []  # "from" are the rows leaving the record, "to" the rows pointing at it
    back = q.refs_of(svc, "test", ids[t1.key])
    assert back["from"] == []
    assert [(r["from_kind"], r["title"], r["from_key"]) for r in back["to"]] == [("question", "Why?", None)]


def test_session_page_lists_artifacts_questions_proposals(svc, project, db):
    s = svc.open_session("ACME", "ACME-7", "A", "analysis")
    art, _ = svc.save_artifact("ACME", session=s.key, kind="analysis", title="Analysis", body_md="Body")
    svc.approve_gate(s.key, "analysis", note="ok")
    qn = svc.open_question("ACME", "Is zero allowed?")
    src = svc.add_source("ACME", "document", "Spec", "text", "doc:1")
    from assay.models import RefTarget

    with db.connect() as conn:
        conn.execute("update questions set session_id = %s where id = %s", (s.id, qn.id))
        pid = conn.execute("select id from projects where key = 'ACME'").fetchone()["id"]
        svc._insert_ref(conn, pid, RefTarget("question", qn.id), "about", RefTarget("source", src.id))
        agent = conn.execute("select id from users limit 1").fetchone()["id"]
        conn.execute("""insert into agent_runs (project_id, session_id, agent, item, host, started_by, status)
                        values (%s,%s,'analyst','ACME-7','h',%s,'done')""", (pid, s.id, agent))
    kb = svc.propose_knowledge("ACME", "domain_rule", "Prices", "A price is positive", [])
    with db.connect() as conn:
        conn.execute("update knowledge_revisions set session_id = %s where id = %s", (s.id, kb.id))
    other = svc.propose_knowledge("ACME", "domain_rule", "Other", "Not from this session", [])
    page = q.session_page(svc, s.key)
    assert page["session"]["key"] == s.key and page["known_gates"] == ["analysis", "exploration", "execution",
                                                                        "tracker_write"]
    assert set(page["gates"]) == {"analysis"} and page["gates"]["analysis"]["approver"] == "tester"
    assert [(a["key"], a["kind"], a["latest_version"], a["status"], a["approved_version"]) for a in page["artifacts"]] \
        == [(art.key, "analysis", 1, "draft", None)]
    [question] = page["questions"]
    assert question["text"] == "Is zero allowed?" and question["status"] == "open"
    assert [(r["to_kind"], r["to_key"] if "to_key" in r else None, r["title"]) for r in question["refs"]] \
        == [("source", None, "Spec")]
    assert [(p["item_id"], p["title"], p["base_version"], p["status"]) for p in page["proposals"]] \
        == [(str(kb.item_id), "Prices", 1, "proposed")]
    assert other.item_id not in [p["item_id"] for p in page["proposals"]]
    kinds = [e["kind"] for e in page["timeline"]]
    assert sorted(kinds) == ["agent_run", "artifact", "gate"]
    assert [e["at"] for e in page["timeline"]] == sorted((e["at"] for e in page["timeline"]), reverse=True)
    svc.revise_knowledge(str(kb.item_id), 1, status="confirmed")
    assert q.session_page(svc, s.key)["proposals"] == []


def test_trial_round_ignores_void_runs_and_counts_data_issue(svc, project):
    a = svc.draft_test("ACME", "A", "", [Step("a", "b")]).key
    b = svc.draft_test("ACME", "B", "", [Step("a", "b")]).key
    c = svc.draft_test("ACME", "C", "", [Step("a", "b")]).key
    svc.skip_test_reviews([a, b, c])
    rnd = svc.start_trial_round("ACME", "staging", [a, b, c], goal="cart")
    ra = svc.start_run(a, 1, "staging", kind="trial", trial_round=rnd["key"])
    pass_steps(svc, ra.id)
    svc.finish_run(ra.id, "ok", "runnable")
    rb = svc.start_run(b, 1, "staging", kind="trial", trial_round=rnd["key"])
    start_video(svc, rb.id)
    svc.record_step(rb.id, 1, "data_issue", "", "no account with a coupon; searched all users")
    svc.finish_run(rb.id, "x", "data_issue")
    rc = svc.start_run(c, 1, "staging", kind="trial", trial_round=rnd["key"])
    svc.finish_run(rc.id, "bad", "mismatch")
    svc.void_run(rc.id, "wrong account")
    d = q.trial_round(svc, "ACME", rnd["key"])
    assert d["round"]["verdicts"] == {"runnable": 1, "mismatch": 0, "not_runnable": 0, "data_issue": 1,
                                      "unfinished": 0, "not_run": 1}
    # the item whose only run was voided shows not run; the void run is still listed, marked void
    assert [(r["test_key"], r["verdict"], r.get("voided", False)) for r in d["runs"]] == [
        (a, "runnable", False), (b, "data_issue", False), (c, None, False), (c, "mismatch", True)]
    assert d["runs"][2]["status"] == "not_run" and d["runs"][2]["tries"] == 0
    assert q.trial_runs(svc, "ACME")["total"] == 3  # listed, but never counted in the round
    with svc.db.connect() as conn:
        sums = q.run_summaries(svc, conn, [d["runs"][3]["id"]])
    assert list(sums.values())[0]["voided"] is True


def test_grouped_round_lists_void_run_but_counts_only_real(svc, project):
    a = svc.draft_test("ACME", "A", "", [Step("a", "b")]).key
    r1 = svc.start_run(a, 1, "staging", kind="trial")
    pass_steps(svc, r1.id)
    svc.finish_run(r1.id, "ok", "runnable")
    r2 = svc.start_run(a, 1, "staging", kind="trial")
    svc.finish_run(r2.id, "bad", "mismatch")
    svc.void_run(r2.id, "wrong data")
    [rnd] = q.trial_rounds(svc, "ACME")["rounds"]
    assert (rnd["tests"], rnd["runs"]) == (1, 1)
    assert rnd["verdicts"]["runnable"] == 1 and rnd["verdicts"]["mismatch"] == 0
    d = q.trial_round(svc, "ACME", rnd["id"])
    assert [(r["verdict"], r.get("voided", False), r["tries"]) for r in d["runs"]] == [
        ("runnable", False, 1), ("mismatch", True, 0)]


def test_run_page_void_banner(svc, project):
    t = mk(svc)
    first = svc.start_run(t.key, 1, "staging")
    pass_steps(svc, first.id)
    svc.finish_run(first.id, "ok", "pass")
    second = svc.start_run(t.key, 1, "staging")
    pass_steps(svc, second.id)
    svc.finish_run(second.id, "ok", "pass")
    svc.void_run(first.id, "wrong account", replaced_by=second.id)
    run = q.run_page(svc, first.id)["run"]
    assert (run["void_reason"], run["replaced_by"]) == ("wrong account", str(second.id)) and run["voided_at"]
    assert q.run_page(svc, second.id)["run"]["voided_at"] is None
    with svc.db.connect() as conn:
        sums = q.run_summaries(svc, conn, [first.id, second.id])
    assert (sums[str(first.id)]["voided"], sums[str(first.id)]["void_reason"]) == (True, "wrong account")
    assert sums[str(second.id)]["voided"] is False


def test_search_full_key(svc, project):
    for n in range(1, 4):
        mk(svc, title=f"Case {n}")
    assert keys(q.search_tests(svc, "ACME", q="ACME-T2")) == ["ACME-T2"]
    assert keys(q.search_tests(svc, "ACME", q="acme-t3")) == ["ACME-T3"]


def test_search_short_key(svc, project):
    for n in range(1, 4):
        mk(svc, title=f"Case {n}")
    assert keys(q.search_tests(svc, "ACME", q="T2")) == ["ACME-T2"]
    assert keys(q.search_tests(svc, "ACME", q=" t3 ")) == ["ACME-T3"]


def test_search_number_exact_first(svc, project):
    for n in range(1, 13):
        mk(svc, title="Share after 2 days" if n == 3 else f"Case {n}")
    # "2": the test numbered 2 comes first, then the other matches (T3's title, T12's key) in test order
    assert keys(q.search_tests(svc, "ACME", q="2")) == ["ACME-T2", "ACME-T3", "ACME-T12"]
    assert keys(q.search_tests(svc, "ACME", q="T12"))[0] == "ACME-T12"
    assert keys(q.search_tests(svc, "ACME", q="OTHER-T2")) == []  # another project's key names no test here


def test_story_session_page_lists_pr_checks(svc, project):
    story = svc.open_session("ACME", "ACME-12", "A", "analysis")
    pr = svc.open_session("ACME", "acme/web#7", "pr", "pr", subject_kind="pr")
    svc.save_artifact("ACME", session=pr.key, kind="pr_check", title="PR check acme/web#7", body_md="ok",
                      data={"verdict": "Needs QA or changes", "items": ["ACME-12"]})
    other = svc.open_session("ACME", "acme/web#8", "pr", "pr", subject_kind="pr")
    svc.save_artifact("ACME", session=other.key, kind="pr_check", title="PR check acme/web#8", body_md="ok")
    page = q.session_page(svc, story.key)
    assert [(c["session"], c["title"], c["verdict"], c["pr"]) for c in page["pr_checks"]] == [
        (pr.key, "PR check acme/web#7", "Needs QA or changes", "acme/web#7")]
    assert page["pr_checks"][0]["at"]
    assert "pr_checks" not in q.session_page(svc, pr.key)


def test_story_session_page_shows_code_reports(svc, project):
    story = svc.open_session("ACME", "ACME-12", "A", "analysis")
    svc.add_source("ACME", "code", "Impact forecast ACME-12", "# forecast", "code-forecast:ACME-12")
    svc.add_source("ACME", "code", "Impact analysis ACME-12", "# analysis", "code-analysis:ACME-12")
    svc.add_source("ACME", "code", "Impact analysis ACME-13", "# other", "code-analysis:ACME-13")
    page = q.session_page(svc, story.key)
    assert [(r["title"], r["content"]) for r in page["code_reports"]] == [
        ("Impact forecast ACME-12", "# forecast"), ("Impact analysis ACME-12", "# analysis")]
    assert page["code_reports"][0]["id"] and page["code_reports"][0]["created_at"]
    pr = svc.open_session("ACME", "acme/web#7", "pr", "pr", subject_kind="pr")
    assert "code_reports" not in q.session_page(svc, pr.key)


def test_source_page_links_a_code_report_back_to_its_story_session(svc, project):
    story = svc.open_session("ACME", "ACME-12", "A", "analysis")
    src = svc.add_source("ACME", "code", "Impact analysis ACME-12", "# analysis", "code-analysis:ACME-12")
    page = q.source_page(svc, str(src.id))
    assert (page["source"]["title"], page["source"]["content"], page["session"]) == (
        "Impact analysis ACME-12", "# analysis", story.key)
    doc = svc.add_source("ACME", "document", "Help", "text", "doc:help")
    assert q.source_page(svc, str(doc.id))["session"] is None


def test_key_number_beyond_integer_range_is_ignored():
    assert q._key_number("ACME", "T94") == 94
    assert q._key_number("ACME", "12345678901") is None


def test_trial_round_marks_mismatch_item(svc, project):
    a = svc.draft_test("ACME", "A", "", [Step("a", "b")]).key
    b = svc.draft_test("ACME", "B", "", [Step("a", "b")]).key
    svc.skip_test_reviews([a, b])
    rnd = svc.start_trial_round("ACME", "staging", [a, b], goal="marks")
    ra = svc.start_run(a, 1, "staging", kind="trial", trial_round=rnd["key"])
    svc.finish_run(ra.id, "button missing", "mismatch")
    rb = svc.start_run(b, 1, "staging", kind="trial", trial_round=rnd["key"])
    pass_steps(svc, rb.id)
    svc.finish_run(rb.id, "ok", "runnable")
    d = q.trial_round(svc, "ACME", rnd["key"])
    by = {r["test_key"]: r["summary"] for r in d["runs"]}
    assert by[a]["verdict"] == "mismatch" and by[a]["failure_summary"] == "mismatch: button missing"
    assert by[b]["failure_summary"] is None


def test_run_outcomes_of_an_execution_and_a_trial_round(svc, project):
    """What each test ran in a source: the pinned version and passed, failed (also not run) or voided."""
    a, b, c = (svc.approve_test(svc.draft_test("ACME", n, "", [Step("a", "b")]).key, 1).key for n in "ABC")
    e = svc.start_execution("ACME", [a, b, c], "staging")["execution"]
    svc.approve_gate(e.key, "execution")
    ra = svc.start_run(a, 1, "staging", execution=e.key)
    pass_steps(svc, ra.id)
    svc.finish_run(ra.id, "ok", "pass")
    rb = svc.start_run(b, 1, "staging", execution=e.key)
    svc.finish_run(rb.id, "bad", "fail", ["x"])
    rc = svc.start_run(c, 1, "staging", execution=e.key)
    pass_steps(svc, rc.id)
    svc.finish_run(rc.id, "ok", "pass")
    svc.void_run(rc.id, "wrong environment")
    assert q.run_outcomes(svc, "ACME", e.key) == {a: {"version": 1, "outcome": "passed"},
                                                  b: {"version": 1, "outcome": "failed"},
                                                  c: {"version": 1, "outcome": "voided"}}
    d = svc.draft_test("ACME", "D", "", [Step("a", "b")]).key
    svc.skip_test_reviews([d])
    rnd = svc.start_trial_round("ACME", "staging", [d])["key"]
    assert q.run_outcomes(svc, "ACME", rnd) == {d: {"version": 1, "outcome": "failed"}}
    r = svc.start_run(d, 1, "staging", kind="trial", trial_round=rnd)
    pass_steps(svc, r.id)
    svc.finish_run(r.id, "ok", "runnable")
    assert q.run_outcomes(svc, "ACME", rnd) == {d: {"version": 1, "outcome": "passed"}}
    with pytest.raises(NotFound):
        q.run_outcomes(svc, "ACME", "ACME-E99")


# ---- knowledge evolution: labels, proposals, traceability, From sessions ----

def _kb(svc, title="Share rule", confirmed=True, body="Owners can share"):
    src = svc.add_source("ACME", "observation", "Notes", "The owner can share notes", "https://app.local")
    rev = svc.propose_knowledge("ACME", "domain_rule", title, body, [Citation(src.id, "owner can share")])
    if confirmed:
        svc.revise_knowledge(rev.item_id, 1, status="confirmed")
    return str(rev.item_id)


def test_knowledge_detail_shows_pending_beside_current(svc, project):
    iid = _kb(svc)
    svc.revise_knowledge(iid, 2, body="Owners and editors can share")
    d = q.knowledge_detail(svc, iid)
    assert d["item"]["version"] == 2 and d["item"]["label"] == "Confirmed"
    assert len(d["proposals"]) == 1
    p = d["proposals"][0]
    assert (p["version"], p["based_on_version"], p["stale"]) == (3, 2, False)
    assert p["body"] == "Owners and editors can share" and p["author"] == "tester"
    assert {"title", "structured", "session_key", "agent", "created_at", "planned_for", "planned_when",
            "planned_removal", "approved_planned"} <= set(p)
    row = q.knowledge_list(svc, "ACME")["knowledge"][0]
    assert (row["label"], row["basis"], row["pending_count"]) == ("Confirmed", "observed", 1)
    svc.accept_proposal(iid, 3)
    assert q.knowledge_detail(svc, iid)["proposals"] == []
    assert q.knowledge_list(svc, "ACME")["knowledge"][0]["pending_count"] == 0


def test_knowledge_history_traceability(svc, project):
    svc.open_session("ACME", "ACME-1", "A", "analysis")
    iid = _kb(svc)
    svc.revise_knowledge(iid, 2, body="Accepted wording", session="ACME-W1")
    svc.revise_knowledge(iid, 2, body="Rejected wording", session="ACME-W1")
    svc.accept_proposal(iid, 3, note="ok")
    svc.reject_proposal(iid, 4, "not what the docs say")
    h = {e["version"]: e for e in q.knowledge_detail(svc, iid)["history"]}
    assert h[3]["pending"] and h[3]["decision"] == "accepted" and h[3]["decided_by"] == "tester"
    assert h[3]["decision_note"] == "ok" and h[3]["session_key"] == "ACME-W1" and h[3]["agent"] is None
    assert h[4]["decision"] == "rejected" and h[4]["decision_note"] == "not what the docs say"
    assert h[4]["label"] == "Disputed"
    assert h[5]["decision"] == "accepted" and h[5]["label"] == "Confirmed" and not h[5]["pending"]
    assert h[1]["decision"] is None and h[1]["basis"] == "observed"


def test_knowledge_from_sessions_groups_and_batch_confirm(svc, project):
    from assay.errors import Conflict
    svc.open_session("ACME", "ACME-1", "A", "analysis")
    svc.open_session("ACME", "ACME-2", "A", "analysis")
    a, b = _kb(svc, "Rule A"), _kb(svc, "Rule B", body="B body")
    svc.revise_knowledge(a, 2, body="A newer", session="ACME-W1")
    svc.revise_knowledge(b, 2, body="B newer", session="ACME-W2")
    fresh = _kb(svc, "Fresh", confirmed=False)  # a current proposed revision, never confirmed
    svc.open_session("ACME", "ACME-3", "A", "analysis")
    svc.revise_knowledge(fresh, 1, body="Fresh edited", session="ACME-W3")
    groups = q.knowledge_from_sessions(svc, "ACME")["sessions"]
    assert [g["key"] for g in groups][:2] == ["ACME-W3", "ACME-W2"] and len(groups) == 3
    first = groups[1]["proposals"][0]
    assert (first["item_id"], first["version"], first["pending"], first["based_on_version"], first["stale"]) == \
        (b, 3, True, 2, False)
    assert {"title", "type", "label", "author", "agent"} <= set(first)
    assert groups[0]["proposals"][0]["pending"] is False and groups[0]["subject"] == "ACME-3"
    # a stale entry refuses the whole batch and changes nothing
    svc.revise_knowledge(a, 2, body="A other", session="ACME-W1")
    with pytest.raises(Conflict, match="Rule A"):
        svc.confirm_many("ACME", [(b, 3), (a, 3), (a, 4)])
    assert svc.knowledge_history(b)[-1].version == 3 and svc.list_knowledge("ACME", status="confirmed")[0].version == 2
    svc.reject_proposal(a, 4, "dup")
    items = [(p["item_id"], p["version"]) for g in q.knowledge_from_sessions(svc, "ACME")["sessions"]
             for p in g["proposals"]]
    done = svc.confirm_many("ACME", items)
    assert len(done) == 3 and all(r.status == "confirmed" and not r.pending for r in done)
    assert q.knowledge_from_sessions(svc, "ACME")["sessions"] == []
    with pytest.raises(Conflict):
        svc.confirm_many("ACME", [(a, 3)])


def test_unresolved_label_from_open_about_question(svc, project):
    rev = svc.propose_knowledge("ACME", "domain_rule", "Maybe", "b", [], basis="inferred")
    iid = str(rev.item_id)
    assert q.knowledge_list(svc, "ACME")["knowledge"][0]["label"] == "Assumption"
    qu = svc.open_question("ACME", "Is it true?", knowledge_item_ids=[iid])
    assert q.knowledge_list(svc, "ACME")["knowledge"][0]["label"] == "Unresolved"
    assert q.knowledge_detail(svc, iid)["item"]["label"] == "Unresolved"
    svc.resolve_question(qu.id, "Yes")
    assert q.knowledge_list(svc, "ACME")["knowledge"][0]["label"] == "Assumption"


def test_knowledge_origins_list_derived_from(svc, project):
    iid = _kb(svc)
    src = svc.add_source("ACME", "document", "Doc", "More text", "https://app.local/doc")
    svc.revise_knowledge(iid, 2, body="x", derived_from=[f"source:{src.id}"])
    o = q.knowledge_detail(svc, iid)["origins"]
    assert [r["to_id"] for r in o["derived_from"]] == [str(src.id)] and o["derived_from"][0]["from_version"] == 3
    assert [(c["quote"], c["source_title"]) for c in o["citations"]] == [("owner can share", "Notes")]


def test_from_sessions_batchable_flag(svc, project):
    svc.open_session("ACME", "ACME-1", "A", "analysis")
    plain, planned = _kb(svc, "Plain"), _kb(svc, "Planned", body="P")
    svc.revise_knowledge(plain, 2, body="Plain newer", session="ACME-W1")
    svc.revise_knowledge(planned, 2, body="Planned newer", session="ACME-W1", planned_for="ACME-9")
    got = {p["title"]: p for p in q.knowledge_from_sessions(svc, "ACME")["sessions"][0]["proposals"]}
    assert got["Plain"]["batchable"] is True and got["Planned"]["batchable"] is False


def test_pending_proposals_count_in_approvals_and_overview(svc, project):
    iid = _kb(svc)  # confirmed v2: nothing waits
    assert q.approvals(svc, "ACME")["knowledge"] == [] and q.project_summary(svc, "ACME")["approvals"] == 0
    svc.revise_knowledge(iid, 2, body="Owners and editors can share")  # v3 pending beside the confirmed v2
    a = q.approvals(svc, "ACME")["knowledge"]
    assert [(k["item_id"], k["version"], k["pending"]) for k in a] == [(iid, 3, True)]
    assert q.project_summary(svc, "ACME")["approvals"] == 1
    assert {p["key"]: p for p in q.projects_overview(svc)}["ACME"]["approvals"] == 1
    svc.reject_proposal(iid, 3, "no")
    assert q.approvals(svc, "ACME")["knowledge"] == [] and q.project_summary(svc, "ACME")["approvals"] == 0


def test_from_sessions_lists_pending_proposals_without_a_session(svc, project):
    svc.open_session("ACME", "ACME-1", "A", "analysis")
    a, b = _kb(svc, "Rule A"), _kb(svc, "Rule B")
    svc.revise_knowledge(a, 2, body="A newer", session="ACME-W1")
    svc.revise_knowledge(b, 2, body="B newer")  # a UI draft edit / kb revise without --session
    _kb(svc, "Loose proposed", confirmed=False)  # a current proposed revision outside a session: Approvals has it
    groups = q.knowledge_from_sessions(svc, "ACME")["sessions"]
    assert [g["key"] for g in groups] == ["ACME-W1", None]
    loose = groups[1]
    assert loose["title"] == "No session" and loose["updated_at"]
    assert [(p["item_id"], p["version"], p["pending"], p["batchable"]) for p in loose["proposals"]] == [
        (b, 3, True, True)]
    assert "created_at" not in loose["proposals"][0]


def test_proposal_names_what_changed_besides_the_text(svc, project):
    iid = _kb(svc)
    doc = svc.add_source("ACME", "document", "Spec", "Editors may share notes too.", "spec.md")
    svc.revise_knowledge(iid, 2, citations=[Citation(doc.id, "Editors may share")])
    svc.revise_knowledge(iid, 2, body="Owners and editors can share")
    p3, p4 = q.knowledge_detail(svc, iid)["proposals"]
    assert p3["changed"] == ["citations", "basis"] and p4["changed"] == []


def test_knowledge_list_row_has_pending_count(svc, project):
    iid = _kb(svc)
    svc.revise_knowledge(iid, 2, body="one")
    svc.revise_knowledge(iid, 2, body="two")
    assert q.knowledge_list(svc, "ACME")["knowledge"][0]["pending_count"] == 2


# ---- session phases: the Now line, phase events in the timeline, who started a running agent ----

def _alex(db):
    from assay.service import Service

    return Service.for_local_user(db, "alex")


def _backdate(db, sid, who, **delta):
    with db.connect() as conn:
        conn.execute("""update session_events set created_at = now() - make_interval(hours => %s, mins => %s)
                        where session_id = %s and kind = 'phase'
                          and actor_id = (select id from users where name = %s)""",
                     (delta.get("hours", 0), delta.get("mins", 0), sid, who))


def test_session_now_line(svc, project, db):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    alex = _alex(db)
    svc.log_phase("ACME-12", "grooming", step="challenging the story", project="ACME")
    alex.log_phase("ACME-12", "exploration", project="ACME")
    _backdate(db, s.id, "tester", mins=12)
    page = q.session_page(svc, s.key)
    assert [n["who"] for n in page["now"]] == ["alex", "tester"]  # newest first
    assert page["now"][1]["phase"] == "grooming" and page["now"][1]["step"] == "challenging the story"
    assert not any(n["stale"] for n in page["now"])
    assert q.NOW_STALE_HOURS == 4
    _backdate(db, s.id, "tester", hours=5)
    now = {n["who"]: n for n in q.session_page(svc, s.key)["now"]}
    assert now["tester"]["stale"] is True and now["alex"]["stale"] is False


def test_now_running_agent_without_phase_and_once_with(svc, project, db):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    alex = _alex(db)
    r1 = alex.start_agent_run("ACME", "explorer", "ACME-12", "story", s.key, None)
    alex.start_agent_run("ACME", "analyst", "ACME-12", "story", s.key, None)
    alex.log_phase("ACME-12", "exploration", agent_run_id=str(r1.id), project="ACME")
    now = q.session_page(svc, s.key)["now"]
    by_agent = {n["agent"]: n for n in now}
    assert len(now) == 2
    assert by_agent["explorer"]["phase"] == "exploration"
    assert by_agent["analyst"]["phase"] == "running" and by_agent["analyst"]["who"] == "alex"


def test_running_agent_shows_starter(svc, project, db):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    _alex(db).start_agent_run("ACME", "explorer", "ACME-12", "story", s.key, None)
    assert svc.get_session(s.key).running_agents[0]["started_by"] == "alex"
    assert q.session_page(svc, s.key)["session"]["running_agents"][0]["started_by"] == "alex"


def test_timeline_has_phase_events(svc, project, db):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    alex = _alex(db)
    run = alex.start_agent_run("ACME", "explorer", "ACME-12", "story", s.key, None)
    svc.log_phase("ACME-12", "grooming", step="challenging the story", project="ACME")
    alex.log_phase("ACME-12", "exploration", agent_run_id=str(run.id), project="ACME")
    labels = [e["label"] for e in q.session_page(svc, s.key)["timeline"] if e["kind"] == "phase"]
    assert "tester: grooming (challenging the story)" in labels
    assert "alex's explorer: exploration" in labels


def test_sessions_list_now_is_batched(svc, project, db):
    from assay.ui import api

    s1 = svc.open_session("ACME", "ACME-12", "A", "analysis")
    s2 = svc.open_session("ACME", "ACME-13", "A", "analysis")
    svc.log_phase("ACME-12", "grooming", project="ACME")
    _alex(db).start_agent_run("ACME", "explorer", "ACME-13", "story", s2.key, None)
    rows = {r["key"]: r for r in api._sessions(svc, "ACME", {})["sessions"]}
    assert [n["phase"] for n in rows[s1.key]["now"]] == ["grooming"]
    assert [(n["who"], n["phase"]) for n in rows[s2.key]["now"]] == [("alex", "running")]


def test_now_done_entry_and_timeline_marks_done(svc, project, db):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    svc.log_phase("ACME-12", "test_design", done=True, project="ACME")
    (n,) = q.session_page(svc, s.key)["now"]
    assert n["done"] is True and n["phase"] == "test_design"
    labels = [e["label"] for e in q.session_page(svc, s.key)["timeline"] if e["kind"] == "phase"]
    assert labels == ["tester: test_design (done)"]


def test_now_finished_agent_run_leaves_now_but_stays_in_timeline(svc, project, db):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    alex = _alex(db)
    run = alex.start_agent_run("ACME", "explorer", "ACME-12", "story", s.key, None)
    alex.log_phase("ACME-12", "exploration", agent_run_id=str(run.id), project="ACME")
    svc.log_phase("ACME-12", "grooming", project="ACME")
    with db.connect() as conn:
        conn.execute("update agent_runs set status = 'done' where session_id = %s", (s.id,))
    page = q.session_page(svc, s.key)
    assert [n["who"] for n in page["now"]] == ["tester"]
    assert any(e["label"].startswith("alex's explorer") for e in page["timeline"])


def test_now_running_without_phase_stale_cutoff(svc, project, db):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    _alex(db).start_agent_run("ACME", "explorer", "ACME-12", "story", s.key, None)
    (n,) = q.session_page(svc, s.key)["now"]
    assert n["phase"] == "running" and n["stale"] is False
    with db.connect() as conn:
        conn.execute("update agent_runs set started_at = now() - interval '5 hours' where session_id = %s", (s.id,))
    (n,) = q.session_page(svc, s.key)["now"]
    assert n["phase"] == "running" and n["stale"] is True


def test_now_empty_for_closed_and_cancelled_sessions(svc, project, db):
    from assay.ui import api

    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    c = svc.open_session("ACME", "ACME-13", "A", "analysis")
    svc.log_phase("ACME-12", "grooming", project="ACME")
    svc.log_phase("ACME-13", "grooming", project="ACME")
    svc.close_session("ACME-12")
    svc.close_session("ACME-13", cancel=True)
    assert q.session_page(svc, s.key)["now"] == [] and q.session_page(svc, c.key)["now"] == []
    rows = api._sessions(svc, "ACME", {"status": ["Done,Cancelled"]})["sessions"]
    assert rows and all(r["now"] == [] for r in rows)


def test_sessions_now_query_count_is_constant(svc, project, db):
    class Counting:
        def __init__(self, conn):
            self.conn, self.n = conn, 0

        def execute(self, *a, **k):
            self.n += 1
            return self.conn.execute(*a, **k)

    for n in (1, 4):
        ids = [svc.open_session("ACME", f"ACME-{40 + i}", "A", "analysis", new=True).id for i in range(n)]
        with db.connect() as conn:
            c = Counting(conn)
            q.sessions_now(c, ids)
        assert c.n == 2


# ---- evidence on open questions (Phase 5, Task 5) ----

def _ev(conn, pid, label, run_id=None, step=None):
    return conn.execute(
        "insert into evidence (project_id, run_id, label, sha256, path, size_bytes, media_type, step, kind) "
        "values (%s,%s,%s,'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','p',1,'image/png',%s,'screenshot') returning id",
        (pid, run_id, label, step)).fetchone()["id"]


def test_question_evidence_dedup_and_project_scope(svc, project, db):
    from assay.models import RefTarget

    svc.create_project("OTHER", "Other", {})
    t = mk(svc)
    run = svc.start_run(t.key, 1, "staging")
    qn = svc.open_question("ACME", "Is it recorded?")
    src = svc.add_source("ACME", "observation", "Seen", "text", "obs:1")
    with db.connect() as conn:
        pid = conn.execute("select id from projects where key = 'ACME'").fetchone()["id"]
        oid = conn.execute("select id from projects where key = 'OTHER'").fetchone()["id"]
        e1 = _ev(conn, pid, "E1")
        e2 = _ev(conn, pid, "E2", run.id)
        e3 = _ev(conn, pid, "E3", run.id, 2)
        e4 = _ev(conn, pid, "E4")
        e5 = _ev(conn, oid, "E5")
        svc._insert_ref(conn, pid, RefTarget("question", qn.id), "evidence", RefTarget("evidence", e1))
        svc._insert_ref(conn, pid, RefTarget("question", qn.id), "about", RefTarget("run", run.id, step=2))
        svc._insert_ref(conn, pid, RefTarget("question", qn.id), "about", RefTarget("source", src.id))
        svc._insert_ref(conn, pid, RefTarget("source", src.id), "evidence", RefTarget("evidence", e4))
        conn.execute("""insert into refs (project_id, from_kind, from_id, rel, to_kind, to_id, created_by)
                        values (%s, 'question', %s, 'evidence', 'evidence', %s, %s)""",
                     (pid, qn.id, e5, svc.actor.id))  # forged: bypasses the service's project check
        got = q.question_evidence(conn, [qn.id])
    assert [(e["label"], e["via"], e["step"]) for e in got[str(qn.id)]] == \
        [("E1", "question", None), ("E3", "run", 2), ("E2", "run", None), ("E4", "source", None)]
    assert got[str(qn.id)][1]["run_id"] == str(run.id) and set(got[str(qn.id)][0]) == \
        {"id", "label", "media_type", "kind", "step", "run_id", "via"}
    with db.connect() as conn:
        svc._insert_ref(conn, pid, RefTarget("run", run.id), "evidence", RefTarget("evidence", e1))
        conn.execute("update evidence set run_id = %s where id = %s", (run.id, e1))  # E1 is also a run's evidence
        again = q.question_evidence(conn, [qn.id, "00000000-0000-0000-0000-000000000000"])
    assert [(e["label"], e["via"]) for e in again[str(qn.id)]] == \
        [("E1", "question"), ("E3", "run"), ("E2", "run"), ("E4", "source")]
    assert again["00000000-0000-0000-0000-000000000000"] == []


def test_approvals_and_session_carry_question_evidence(svc, project, db):
    from assay.models import RefTarget

    s = svc.open_session("ACME", "ACME-7", "A", "analysis")
    with_ev = svc.open_question("ACME", "Has proof?")
    bare = svc.open_question("ACME", "No proof?")
    with db.connect() as conn:
        pid = conn.execute("select id from projects where key = 'ACME'").fetchone()["id"]
        conn.execute("update questions set session_id = %s", (s.id,))
        e = _ev(conn, pid, "proof")
        svc._insert_ref(conn, pid, RefTarget("question", with_ev.id), "evidence", RefTarget("evidence", e))
    for qs in (q.approvals(svc, "ACME")["questions"], q.session_page(svc, s.key)["questions"]):
        by = {x["text"]: x["evidence"] for x in qs}
        assert [(x["label"], x["via"]) for x in by["Has proof?"]] == [("proof", "question")]
        assert by["No proof?"] == []


def test_run_page_flags_run_level_only(svc, project):
    from conftest import pass_step, start_video
    t = svc.draft_test("ACME", "Two steps lvl", "", [Step("a", "b"), Step("c", "d")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "local")
    start_video(svc, run.id)
    pass_step(svc, run.id, 1)
    pass_step(svc, run.id, 2)
    svc.finish_run(run.id, "x", "fail", ["console error: TypeError"])
    assert q.run_page(svc, run.id)["run_level_only"] is True
    run2 = svc.start_run(t.key, 1, "local")
    start_video(svc, run2.id)
    pass_step(svc, run2.id, 1)
    svc.record_step(run2.id, 2, "assertion_failed", "bad", reason="differs")
    svc.finish_run(run2.id, "x", "fail", ["console error: TypeError"])
    assert q.run_page(svc, run2.id)["run_level_only"] is False


def _kb_pair(svc):
    a = svc.propose_knowledge("ACME", "domain_rule", "Price positive", "A price is positive", [])
    b = svc.propose_knowledge("ACME", "domain_rule", "Price above zero", "A price is above zero", [])
    mark = svc.add_pair_mark("ACME", "knowledge", a.item_id, b.item_id, "same rule")
    return a, b, mark


def test_mark_view_payload(svc, world):
    a, b, mark = _kb_pair(svc)
    t1 = world["t"][0]
    svc.revise_test(t1.key, 1, title="Add item v2", knowledge_revision_ids=[a.id])
    view = q.pair_mark_view(svc, mark["id"])
    assert view["project"] == "ACME" and view["mark"]["id"] == mark["id"] and view["mark"]["status"] == "open"
    assert view["kind"] == "knowledge"
    by_id = {s["id"]: s for s in view["items"]}
    assert set(by_id) == {mark["a"], mark["b"]}
    side = by_id[str(a.item_id)]
    assert (side["title"], side["body"], side["status"]) == ("Price positive", "A price is positive", "proposed")
    assert {"type", "area_key", "area_name", "version", "retired_at", "tests"} <= set(side)
    assert [t["key"] for t in side["tests"]] == [t1.key]
    assert by_id[str(b.item_id)]["tests"] == []
    detail = q.knowledge_detail(svc, str(a.item_id))
    assert [m["id"] for m in detail["item"]["open_marks"]] == [mark["id"]]
    listed = q.knowledge_list(svc, "ACME")["knowledge"]
    assert {k["item_id"]: k["open_marks"] for k in listed} == {str(a.item_id): 1, str(b.item_id): 1}


def test_mark_view_of_tests(svc, world):
    t1, t2 = world["t"][0], world["t"][1]
    mark = svc.add_pair_mark("ACME", "test", t1.key, t2.key, "look alike")
    view = q.pair_mark_view(svc, mark["id"])
    assert view["kind"] == "test"
    assert sorted(s["key"] for s in view["items"]) == [t1.key, t2.key]
    assert all(s["steps"] and "title" in s and "areas" in s for s in view["items"])
    assert [m["id"] for m in svc.get_test(t1.key).open_marks] == [mark["id"]]


def test_mark_view_unknown_id(svc, project):
    with pytest.raises(NotFound):
        q.pair_mark_view(svc, "00000000-0000-0000-0000-000000000000")


def test_projects_archived_toggle(svc, world):
    svc.create_project("OLD", "Old Shop", {})
    svc.archive_project("OLD", "shipped and done")
    assert [p["key"] for p in q.projects_overview(svc)] == ["ACME"]
    shown = q.projects_overview(svc, include_archived=True)
    assert [(p["key"], p["archived"]) for p in shown] == [("ACME", False), ("OLD", True)]
    assert shown[1]["archive_note"] == "shipped and done"


def test_trial_round_page_carries_review_states(svc, project):
    a = svc.draft_test("ACME", "A", "", [Step("a", "b")]).key
    b = svc.draft_test("ACME", "B", "", [Step("a", "b")]).key
    run = svc.start_agent_run("ACME", "test-reviewer", "ACME", None, None, None)
    svc.record_test_reviews([a], str(run.id))
    svc.finish_agent_run(run.id, "done")
    svc.skip_test_reviews([b])
    rnd = svc.start_trial_round("ACME", "staging", [a, b], goal="reviews")
    d = q.trial_round(svc, "ACME", rnd["key"])
    assert d["round"]["reviews"] == {a: "reviewed", b: "skipped"}
    assert {r["test_key"]: r["review"] for r in d["runs"]} == {a: "reviewed", b: "skipped"}
    with svc.db.connect() as conn:  # a round from before the review records
        conn.execute("delete from test_reviews")
    d = q.trial_round(svc, "ACME", rnd["key"])
    assert d["round"]["reviews"] == {a: "unknown", b: "unknown"}
    assert {r["review"] for r in d["runs"]} == {"unknown"}


def _anomaly(svc, category, title, url, message, **kw):
    return svc.record_anomaly("ACME", category, title, "what happened", url, message, **kw)["anomaly"]["key"]


def test_area_overview_counts_open_anomalies(svc, project):
    a = svc.propose_area("ACME", "Orders").key
    b = svc.propose_area("ACME", "Cart").key
    _anomaly(svc, "error", "Console error", "/orders", "TypeError", area=a)
    gone = _anomaly(svc, "other", "Odd total", "/orders", "12 vs 13", area=a)
    svc.dismiss_anomaly(gone, "rounding")
    by = {x["key"]: x["anomalies_open"] for x in q.area_overview(svc, "ACME")["areas"]}
    assert by == {a: 1, b: 0}


def test_area_detail_lists_anomalies_open_first_by_category_most_seen_first(svc, project):
    a = svc.propose_area("ACME", "Orders").key
    slow = _anomaly(svc, "slow", "Orders is slow", "/orders", "page load", area=a,
                    numbers={"duration_ms": 6000, "threshold_ms": 3000})
    err = _anomaly(svc, "error", "Console error", "/orders", "TypeError", area=a)
    sec = _anomaly(svc, "security", "Token in URL", "/cb", "token in url", area=a)
    old = _anomaly(svc, "error", "Old one", "/old", "x", area=a)
    svc.dismiss_anomaly(old, "fixed since")
    rows = q.area_detail(svc, a)["anomalies"]
    assert [r["key"] for r in rows] == [err, slow, sec, old]  # open: error, slow, security, other; then the decided
    assert rows[-1]["status"] == "dismissed" and rows[-1]["decision_note"] == "fixed since"


def test_anomaly_page_carries_evidence_and_seen_before(svc, project, tmp_path):
    from conftest import PNG_1X1

    shot = tmp_path / "shot.png"
    shot.write_bytes(PNG_1X1)
    ev = str(svc.add_loose_evidence("ACME", shot, "the console").id)
    first = _anomaly(svc, "error", "Console error", "/orders/1", "TypeError")
    svc.dismiss_anomaly(first, "third-party widget")
    again = _anomaly(svc, "error", "Console error", "/orders/2", "TypeError", evidence_ids=[ev])
    d = q.anomaly_detail(svc, again)
    assert d["anomaly"]["seen_before"] == first and d["anomaly"]["seen_before_note"] == "third-party widget"
    assert [(x["id"], x["label"]) for x in d["evidence"]] == [(ev, "the console")]
    assert [x["key"] for x in q.anomalies(svc, "ACME")["anomalies"]] == [again]
    assert [x["key"] for x in q.anomalies(svc, "ACME", status="all")["anomalies"]] == [again, first]  # open first


def test_trial_round_page_says_which_drafts_were_approved_since(svc, project):
    """A draft approved after its trial run shows as approved on the round's page: the tried version, or a later one."""
    a = svc.draft_test("ACME", "A", "", [Step("a", "b")]).key
    b = svc.draft_test("ACME", "B", "", [Step("a", "b")]).key
    c = svc.draft_test("ACME", "C", "", [Step("a", "b")]).key
    svc.skip_test_reviews([a, b, c])
    rnd = svc.start_trial_round("ACME", "staging", [a, b, c], goal="approvals")
    rows = lambda: {r["test_key"]: r["approved_version"] for r in q.trial_round(svc, "ACME", rnd["key"])["runs"]}
    assert rows() == {a: None, b: None, c: None}
    svc.approve_test(a, 1)
    svc.revise_test(b, 1, title="B fixed")
    svc.approve_test(b, 2)
    assert rows() == {a: 1, b: 2, c: None}
