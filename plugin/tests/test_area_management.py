"""Area management: retire, merge, and area suggestions."""
import pytest

from assay.errors import Conflict, Invalid
from assay.models import Citation, Step

BASE = "https://app.local"


@pytest.fixture
def proj(svc):
    return svc.create_project("ACME", "Acme", {"environments": {"staging": BASE + "/"}, "roles": {"member": {}}})


def mk(svc, name, parent=None):
    return svc.propose_area("ACME", name, parent=parent)


def draft(svc, title="Share list"):
    return svc.draft_test("ACME", title, "", [Step("Open", "Shows 1 person", "observed")], story_ref="ACME-1")


def keys(svc, test):
    return [a["key"] for a in svc.test_areas(test)]


def test_retire_refused_with_live_children(svc, proj):
    p, c = mk(svc, "Parent"), None
    c = mk(svc, "Child", parent=p.key)
    with pytest.raises(Invalid, match="child"):
        svc.retire_area(p.key, 1)
    svc.retire_area(c.key, 1)
    assert svc.retire_area(p.key, 1).status == "retired"


def test_retire_keeps_memberships(svc, proj):
    a = mk(svc, "Sharing")
    t = draft(svc)
    svc.add_test_areas(t.key, [a.key])
    r = svc.retire_area(a.key, 1)
    assert (r.status, r.version) == ("retired", 2)
    assert keys(svc, t.key) == [a.key]
    with pytest.raises(Conflict):
        svc.retire_area(a.key, 1)


def test_merge_moves_tests_knowledge_pages_children(svc, proj):
    src, dst = mk(svc, "Old"), mk(svc, "New")
    child = mk(svc, "Kid", parent=src.key)
    t = draft(svc)
    svc.add_test_areas(t.key, [src.key])
    s = svc.add_source("ACME", "observation", "Notebooks page", "Menu › Notebooks shows a New notebook button", BASE + "/n")
    k = svc.propose_knowledge("ACME", "page", "P", "b", [Citation(s.id, "New notebook")], area=src.key)
    e = svc.approve_exploration(svc.start_exploration("ACME", "staging", ["member"]).id)
    [f] = svc.add_frontier(e.id, "/n", "N", area=src.key)
    out = svc.merge_area(src.key, dst.key, 1)
    assert (out.status, out.merged_into) == ("retired", dst.key)
    assert keys(svc, t.key) == [dst.key]
    assert svc.list_knowledge("ACME", area=dst.key)[0].title == "P"
    assert svc.list_frontier("ACME", area=dst.key)[0].id == f.id
    assert svc.get_area(child.key).parent_key == dst.key
    assert k.item_id and svc.list_knowledge("ACME", area=src.key) == []


def test_merge_dedupes_tests_in_both(svc, proj):
    src, dst = mk(svc, "Old"), mk(svc, "New")
    t = draft(svc)
    svc.add_test_areas(t.key, [src.key, dst.key])
    svc.merge_area(src.key, dst.key, 1)
    assert keys(svc, t.key) == [dst.key]
    with svc.db.connect() as conn:
        ev = [(r["action"], r["key"]) for r in conn.execute(
            """select e.action, a.key from test_area_events e join areas a on a.id = e.area_id order by e.id""")]
    assert ev == [("added", src.key), ("added", dst.key), ("removed", src.key)]


def test_merge_into_self_descendant_retired_or_other_project_invalid(svc, proj):
    svc.create_project("OTHER", "Other", {})
    a = mk(svc, "A")
    kid = mk(svc, "Kid", parent=a.key)
    dead = mk(svc, "Dead")
    svc.retire_area(dead.key, 1)
    foreign = svc.propose_area("OTHER", "Foreign")
    for target in (a.key, kid.key, dead.key, foreign.key):
        with pytest.raises(Invalid):
            svc.merge_area(a.key, target, 1)
    assert svc.get_area(a.key).status == "proposed"
    with pytest.raises(Conflict):
        svc.merge_area(a.key, mk(svc, "B").key, 7)


def test_merge_keeps_frontier_claims(svc, proj):
    src, dst = mk(svc, "Old"), mk(svc, "New")
    e = svc.approve_exploration(svc.start_exploration("ACME", "staging", ["member"]).id)
    svc.add_frontier(e.id, "/n", "N", area=src.key)
    [claimed] = svc.claim_frontier(e.id)
    svc.merge_area(src.key, dst.key, 1)
    [after] = svc.list_frontier("ACME", area=dst.key)
    assert after.id == claimed.id and after.status == claimed.status
    with svc.db.connect() as conn:
        row = conn.execute("select claimed_by from frontier_entries where id = %s", (claimed.id,)).fetchone()
    assert row["claimed_by"] == e.id


def test_list_areas_tree_fields_and_retired(svc, proj):
    p = mk(svc, "P")
    c = mk(svc, "C", parent=p.key)
    t = draft(svc)
    svc.add_test_areas(t.key, [c.key])
    svc.retire_area(c.key, 1)
    live = svc.list_areas("ACME")
    assert [(a.key, a.parent_key, a.test_count) for a in live] == [(p.key, None, 0)]
    both = svc.list_areas("ACME", include_retired=True)
    assert [(a.key, a.parent_key, a.status, a.test_count) for a in both] == [
        (p.key, None, "proposed", 0), (c.key, p.key, "retired", 1)]
    assert [a.key for a in svc.list_areas("ACME", status="retired")] == [c.key]


def test_suggest_requires_reason_and_one_target(svc, proj):
    a = mk(svc, "Sharing")
    t = draft(svc)
    for kw in (dict(area=a.key, new_name=None, reason=""), dict(area=a.key, new_name=None, reason="  "),
               dict(area=None, new_name=None, reason="r"), dict(area=a.key, new_name="X", reason="r")):
        with pytest.raises(Invalid):
            svc.suggest_area(t.key, **kw)
    s = svc.suggest_area(t.key, a.key, None, "touches sharing")
    assert (s.status, s.area, s.test_key, s.reason) == ("open", a.key, t.key, "touches sharing")
    assert [x.id for x in svc.list_area_suggestions("ACME")] == [s.id]
    assert svc.list_area_suggestions("ACME", status="accepted") == []


def test_accept_adds_membership_and_twice_invalid(svc, proj):
    a = mk(svc, "Sharing")
    t = draft(svc)
    s = svc.suggest_area(t.key, a.key, None, "why")
    out = svc.accept_area_suggestion(s.id, note="ok")
    assert (out.status, out.decision_note) == ("accepted", "ok")
    assert keys(svc, t.key) == [a.key]
    with pytest.raises(Invalid):
        svc.accept_area_suggestion(s.id)
    with pytest.raises(Invalid):
        svc.dismiss_area_suggestion(s.id)


def test_accept_new_name_proposes_area(svc, proj):
    t = draft(svc)
    s = svc.suggest_area(t.key, None, "Billing", "why")
    svc.accept_area_suggestion(s.id)
    [key] = keys(svc, t.key)
    a = svc.get_area(key)
    assert (a.name, a.status) == ("Billing", "proposed")


def test_accept_after_merge_uses_target(svc, proj):
    src, mid, dst = mk(svc, "Old"), mk(svc, "Mid"), mk(svc, "New")
    t = draft(svc)
    s = svc.suggest_area(t.key, src.key, None, "why")
    svc.merge_area(src.key, mid.key, 1)
    svc.merge_area(mid.key, dst.key, 1)
    svc.accept_area_suggestion(s.id)
    assert keys(svc, t.key) == [dst.key]


def test_accept_into_retired_without_merge_invalid(svc, proj):
    a = mk(svc, "Gone")
    t = draft(svc)
    s = svc.suggest_area(t.key, a.key, None, "why")
    svc.retire_area(a.key, 1)
    with pytest.raises(Invalid, match="retired"):
        svc.accept_area_suggestion(s.id)
    assert svc.list_area_suggestions("ACME")[0].status == "open"


def test_dismiss_records_decision(svc, proj):
    a = mk(svc, "Sharing")
    t = draft(svc)
    s = svc.suggest_area(t.key, a.key, None, "why")
    out = svc.dismiss_area_suggestion(s.id, note="no")
    assert (out.status, out.decided_by, out.decision_note) == ("dismissed", svc.actor.name, "no")
    assert out.decided_at is not None and keys(svc, t.key) == []
    assert svc.list_area_suggestions("ACME") == []
    assert len(svc.list_area_suggestions("ACME", status="all")) == 1


def test_cli_area_management(run_cli, proj):
    run_cli("area", "propose", "Old", "--project", "ACME")
    run_cli("area", "propose", "New", "--project", "ACME")
    out = run_cli("area", "merge", "ACME-A1", "--into", "ACME-A2", "--base-version", "1")
    assert out["area"]["merged_into"] == "ACME-A2"
    assert run_cli("area", "list", "--project", "ACME")["areas"][0]["key"] == "ACME-A2"
    tree = run_cli("area", "list", "--project", "ACME", "--tree", "--include-retired")["areas"]
    assert [a["key"] for a in tree] == ["ACME-A1", "ACME-A2"] or [a["key"] for a in tree] == ["ACME-A2", "ACME-A1"]
    assert run_cli("area", "retire", "ACME-A2", "--base-version", "1")["area"]["status"] == "retired"
    assert run_cli("area", "suggestions", "--project", "ACME")["suggestions"] == []


def test_cli_suggest_accept(run_cli, svc, proj):
    t = draft(svc)
    run_cli("area", "propose", "Sharing", "--project", "ACME")
    sg = run_cli("area", "suggest", t.key, "ACME-A1", "--reason", "touches it")["suggestion"]
    run_cli("area", "suggest", t.key, "--new", "Billing", "--reason", "also billing")
    assert len(run_cli("area", "suggestions", "--project", "ACME")["suggestions"]) == 2
    assert run_cli("area", "accept", sg["id"])["suggestion"]["status"] == "accepted"
    run_cli("area", "suggest", t.key, "--reason", "none", ok=False)


def test_retired_area_keeps_its_policy_in_exploration(svc, proj):
    a = mk(svc, "Billing")
    svc.set_area_action_policy(a.key, 1, "submit_safe")
    svc.retire_area(a.key, 2)
    e = svc.approve_exploration(svc.start_exploration("ACME", "staging", ["member"]).id)
    assert svc.effective_action_policies(e.id) == {a.key: "submit_safe"}


def test_merged_area_uses_target_policy(svc, proj):
    src, dst = mk(svc, "Old"), mk(svc, "New")
    svc.set_area_action_policy(src.key, 1, "submit_safe")
    svc.merge_area(src.key, dst.key, 2)
    e = svc.approve_exploration(svc.start_exploration("ACME", "staging", ["member"]).id)
    assert svc.effective_action_policies(e.id) == {src.key: "look", dst.key: "look"}


def test_merge_rewrites_running_exploration_scope(svc, proj):
    src, dst = mk(svc, "Old"), mk(svc, "New")
    e = svc.approve_exploration(svc.start_exploration("ACME", "staging", ["member"], areas=[src.key, dst.key]).id)
    only = svc.approve_exploration(svc.start_exploration("ACME", "staging", ["member"], areas=[src.key]).id)
    svc.add_frontier(e.id, "/n", "N", area=src.key)
    svc.merge_area(src.key, dst.key, 1)
    assert svc.get_exploration(only.id).area_keys == [dst.key]
    assert svc.get_exploration(e.id).area_keys == [dst.key]
    assert [x.locator for x in svc.claim_frontier(only.id)] == [BASE + "/n"]


def test_writes_naming_a_merged_area_land_in_the_target(svc, proj):
    src, dst, gone = mk(svc, "Old"), mk(svc, "New"), mk(svc, "Gone")
    svc.merge_area(src.key, dst.key, 1)
    svc.retire_area(gone.key, 1)
    e = svc.approve_exploration(svc.start_exploration("ACME", "staging", ["member"]).id)
    [f] = svc.add_frontier(e.id, "/n", "N", area=src.key)
    assert svc.list_frontier("ACME", area=dst.key)[0].id == f.id
    s = svc.add_source("ACME", "observation", "P", "Menu › Notebooks shows a New notebook button", BASE + "/n")
    svc.propose_knowledge("ACME", "page", "P", "b", [Citation(s.id, "New notebook")], area=src.key)
    assert svc.list_knowledge("ACME", area=dst.key)[0].title == "P"
    t = draft(svc)
    svc.add_test_areas(t.key, [src.key])
    assert keys(svc, t.key) == [dst.key]
    with pytest.raises(Invalid, match="retired"):  # retired and not merged: no new tests filed there
        svc.add_test_areas(t.key, [gone.key])
    assert keys(svc, t.key) == [dst.key]


def test_duplicate_open_suggestion_returns_the_existing_one(svc, proj):
    a, b = mk(svc, "Sharing"), mk(svc, "Billing")
    t = draft(svc)
    s = svc.suggest_area(t.key, a.key, None, "first reason")
    assert svc.suggest_area(t.key, a.key, None, "second reason").id == s.id
    n = svc.suggest_area(t.key, None, "Checkout", "r")
    assert svc.suggest_area(t.key, None, " checkout ", "again").id == n.id
    assert svc.suggest_area(t.key, b.key, None, "r").id not in (s.id, n.id)
    assert len(svc.list_area_suggestions("ACME")) == 3
    svc.dismiss_area_suggestion(s.id)
    assert svc.suggest_area(t.key, a.key, None, "after dismissal").id != s.id


# ---- a retired area is history: no decisions, no new children, no new tests ----

@pytest.mark.parametrize("merged", [False, True])
def test_retired_area_refuses_confirm_policy_exclusions_rename_move(svc, proj, merged):
    a, b, c = mk(svc, "Old"), mk(svc, "Target"), mk(svc, "Elsewhere")
    gone = svc.merge_area(a.key, b.key, 1) if merged else svc.retire_area(a.key, 1)
    v = gone.version
    for call in (lambda: svc.confirm_area(a.key, v),
                 lambda: svc.set_area_action_policy(a.key, v, "all"),
                 lambda: svc.revise_area(a.key, v, exclusions=["/pay"]),
                 lambda: svc.revise_area(a.key, v, name="Renamed"),
                 lambda: svc.revise_area(a.key, v, parent=c.key)):
        with pytest.raises(Invalid, match="retired"):
            call()
    cur = svc.get_area(a.key)
    assert (cur.version, cur.status) == (v, "retired")
    assert cur.merged_into == (b.key if merged else None)


def test_retired_parent_refused_and_merged_parent_resolves(svc, proj):
    old, live, target = mk(svc, "Old"), mk(svc, "Live"), mk(svc, "Target")
    svc.retire_area(old.key, 1)
    with pytest.raises(Invalid, match="retired"):
        mk(svc, "Child", parent=old.key)
    with pytest.raises(Invalid, match="retired"):
        svc.revise_area(live.key, 1, parent=old.key)
    merged = mk(svc, "Merged")
    svc.merge_area(merged.key, target.key, 1)
    assert mk(svc, "Kid", parent=merged.key).parent_key == target.key
    assert svc.revise_area(live.key, 1, parent=merged.key).parent_key == target.key


def test_tests_not_filed_into_retired_areas(svc, proj):
    old, a, target = mk(svc, "Old"), mk(svc, "A"), mk(svc, "Target")
    merged = mk(svc, "Merged")
    t = draft(svc)
    svc.add_test_areas(t.key, [a.key])
    svc.retire_area(old.key, 1)
    svc.merge_area(merged.key, target.key, 1)
    with pytest.raises(Invalid, match="retired"):
        svc.add_test_areas(t.key, [old.key])
    with pytest.raises(Invalid, match="retired"):
        svc.move_test_area(t.key, a.key, old.key)
    assert keys(svc, t.key) == [a.key]
    assert svc.move_test_area(t.key, a.key, merged.key) == svc.test_areas(t.key)
    assert keys(svc, t.key) == [target.key]


def test_exclude_frontier_in_retired_area_leaves_area_alone(svc, proj):
    a = mk(svc, "Old")
    with svc.db.connect() as conn:
        eid = conn.execute("""insert into frontier_entries (project_id, area_id, environment, role, locator)
                              select a.project_id, a.id, 'staging', 'member', '/pay' from areas a where a.key = %s
                              returning id""", (a.key,)).fetchone()["id"]
    svc.retire_area(a.key, 1)
    assert svc.exclude_frontier(eid, "payments").status == "off_limits"
    assert svc.get_area(a.key).exclusions == []


def test_review_confirm_refuses_a_retired_area(svc, proj):
    a, b = mk(svc, "Old"), mk(svc, "Target")
    gone = svc.merge_area(a.key, b.key, 1)
    with pytest.raises(Invalid, match="retired"):
        svc.confirm_area_review(a.key, gone.version)
    assert svc.get_area(a.key).status == "retired"
