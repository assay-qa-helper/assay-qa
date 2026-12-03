"""Areas, final review: exclusions enforced and shown, goal-mode drafts keep the exploration gate, scoped claims,
merges that never loosen safety, membership history, and the small gaps."""
import json

import pytest

from assay import report
from assay.errors import Invalid, NotApproved
from assay.models import Step
from assay.ui import queries as q

BASE = "https://app.local"


@pytest.fixture
def proj(svc):
    return svc.create_project("ACME", "Acme", {
        "environments": {"staging": BASE + "/", "prod": "https://app.example.test"},
        "roles": {"member": {}}})


def mk(svc, name, parent=None):
    return svc.propose_area("ACME", name, parent=parent)


def active(svc, **kw):
    return svc.approve_exploration(svc.start_exploration("ACME", "staging", ["member"], **kw).id)


def status_of(svc, area_key):
    return {e.locator: (e.status, e.reason) for e in svc.list_frontier("ACME", area=area_key)}


# ---- 1. exclusions ----

def test_exclusion_paths_are_relative_to_the_environment(svc, proj):
    a = mk(svc, "Checkout")
    a = svc.revise_area(a.key, 1, exclusions=["/checkout/pay", "Place order"])
    e = active(svc)
    [pay] = svc.add_frontier(e.id, "/checkout/pay?step=2", "Pay", area=a.key)
    [sub] = svc.add_frontier(e.id, BASE + "/checkout/pay/card", "Card", area=a.key)
    [ok] = svc.add_frontier(e.id, "/checkout/payment-options", "Options", area=a.key)
    [named] = svc.add_frontier(e.id, "Place order", "Place order dialog", area=a.key)
    assert (pay.status, pay.reason) == ("off_limits", "excluded in its area (/checkout/pay)")
    assert sub.status == "off_limits" and ok.status == "found"
    assert (named.status, named.reason) == ("off_limits", "excluded in its area (Place order)")
    [free] = svc.add_frontier(e.id, "/checkout/pay/other", "Pay elsewhere")  # no area: its exclusions do not apply
    assert free.status == "found"


def test_saving_exclusions_marks_existing_entries_off_limits(svc, proj):
    a, b = mk(svc, "Account"), mk(svc, "Admin")
    e = active(svc)
    [done] = svc.add_frontier(e.id, "/account/delete/confirm", "Confirm", area=a.key)
    assert [x.id for x in svc.claim_frontier(e.id)] == [done.id]
    svc.mark_explored(done.id, e.id)
    svc.add_frontier(e.id, "/account/delete", "Delete", area=a.key)
    svc.add_frontier(e.id, "/account/profile", "Profile", area=a.key)
    svc.add_frontier(e.id, "/admin", "Admin", area=b.key)
    svc.revise_area(a.key, 1, exclusions=["/account/delete", "Delete account"])
    st = status_of(svc, a.key)
    assert st[BASE + "/account/delete"] == ("off_limits", "excluded in its area (/account/delete)")
    assert st[BASE + "/account/delete/confirm"][0] == "off_limits"  # an explored place is never visited again
    assert st[BASE + "/account/profile"] == ("found", None)
    assert status_of(svc, b.key)[BASE + "/admin"] == ("found", None)  # another area's entries are untouched
    assert sorted(x.locator for x in svc.claim_frontier(e.id, limit=10)) == [BASE + "/account/profile",
                                                                             BASE + "/admin"]


def test_explore_status_shows_exclusions_merged_answer_with_target(svc, proj, run_cli):
    a, b, c = mk(svc, "Account"), mk(svc, "Old account"), mk(svc, "Plain")
    svc.revise_area(a.key, 1, exclusions=["/admin", "Delete account"])
    e = active(svc)
    svc.merge_area(b.key, a.key, 1)
    out = run_cli("explore", "status", str(e.id))
    want = {"places": [BASE + "/admin"], "actions": ["Delete account"], "as_written": ["/admin", "Delete account"]}
    assert out["area_exclusions"][a.key] == want
    assert out["area_exclusions"][b.key] == want  # a merged area answers with its target's exclusions
    assert out["area_exclusions"][c.key] == {"places": [], "actions": [], "as_written": []}
    assert set(out["area_action_policies"]) == set(out["area_exclusions"])


# ---- 2. goal-mode drafts keep origin exploration ----

def test_draft_origin_exploration_without_areas_is_gated(svc, proj, run_cli, tmp_path):
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"title": "Goal test", "areas": [], "origin": "exploration",
                             "steps": [{"action": "Open", "expected": "Shown", "basis": "observed"}]}))
    key = run_cli("test", "draft", "--file", f, "--project", "ACME")["test"]["key"]
    with svc.db.connect() as conn:
        assert conn.execute("select origin from tests where key = %s", (key,)).fetchone()["origin"] == "exploration"
    svc.approve_test(key, 1, accept_observed=True)
    with pytest.raises(NotApproved, match="not open to exploration"):
        svc.start_run(key, 1, "prod")
    # the citation rule of a test without a story applies too
    f.write_text(json.dumps({"title": "Uncited", "origin": "exploration",
                             "steps": [{"action": "Open", "expected": "Shown", "basis": "rule"}]}))
    assert "cite" in run_cli("test", "draft", "--file", f, "--project", "ACME", ok=False)["error"]["message"]


def test_draft_origin_story_or_other_is_invalid(svc, proj, run_cli, tmp_path):
    f = tmp_path / "t.json"
    for bad in ("story", "", 1):
        f.write_text(json.dumps({"title": "T", "origin": bad,
                                 "steps": [{"action": "Open", "expected": "Shown", "basis": "observed"}]}))
        assert "origin" in run_cli("test", "draft", "--file", f, "--project", "ACME", ok=False)["error"]["message"]
    with pytest.raises(Invalid, match="origin"):
        svc.draft_test("ACME", "T", "", [Step("Open", "Shown", "observed")], origin="story")


# ---- 3. claims scoped to areas ----

def test_claim_only_in_named_areas_and_their_sub_areas(svc, proj, run_cli):
    cart, pay, other = mk(svc, "Cart"), None, mk(svc, "Profile")
    pay = mk(svc, "Payment", parent=cart.key)
    old = mk(svc, "Old cart")
    e = active(svc)
    svc.add_frontier(e.id, "/profile", "Profile", area=other.key)
    svc.add_frontier(e.id, "/cart", "Cart", area=cart.key)
    svc.add_frontier(e.id, "/cart/pay", "Pay", area=pay.key)
    svc.add_frontier(e.id, "/old", "Old", area=old.key)
    svc.add_frontier(e.id, "/none", "No area")
    svc.merge_area(old.key, cart.key, 1)
    got = svc.claim_frontier(e.id, limit=10, areas=[old.key])  # a merged key resolves to its target
    assert sorted(x.locator for x in got) == [BASE + "/cart", BASE + "/cart/pay", BASE + "/old"]
    out = run_cli("frontier", "claim", str(e.id), "--limit", "10", "--area", other.key)["entries"]
    assert [x["locator"] for x in out] == [BASE + "/profile"]
    assert [x.locator for x in svc.claim_frontier(e.id, limit=10)] == [BASE + "/none"]  # then unscoped
    with pytest.raises(Invalid):
        svc.claim_frontier(e.id, areas=["ACME-A99"])


# ---- 4. merge never loosens safety ----

def test_merge_unions_exclusions_and_takes_stricter_policy(svc, proj):
    src, dst = mk(svc, "Old"), mk(svc, "New")
    svc.revise_area(src.key, 1, exclusions=["/admin", "Delete account"])
    svc.set_area_action_policy(src.key, 2, "look")
    dst = svc.revise_area(dst.key, 1, exclusions=["Delete account", "Send invite"])
    svc.set_area_action_policy(dst.key, 2, "submit_safe")
    e = active(svc)
    [x] = svc.add_frontier(e.id, "/admin/users", "Users", area=dst.key)
    assert x.status == "found"
    svc.merge_area(src.key, dst.key, svc.get_area(src.key).version)
    out = svc.get_area(dst.key)
    assert out.exclusions == ["Delete account", "Send invite", "/admin"]
    assert out.action_policy == "look"
    assert status_of(svc, dst.key)[BASE + "/admin/users"][0] == "off_limits"


def test_merge_keeps_target_policy_when_stricter(svc, proj):
    src, dst = mk(svc, "Old"), mk(svc, "New")
    svc.set_area_action_policy(src.key, 1, "all")
    svc.merge_area(src.key, dst.key, 2)
    assert svc.get_area(dst.key).action_policy == "look"


# ---- 5. membership history shown ----

def test_membership_events_in_history_and_areas(svc, proj, run_cli):
    a, b = mk(svc, "Cart"), mk(svc, "Checkout")
    t = svc.draft_test("ACME", "T", "", [Step("Open", "Shown", "observed")], story_ref="ACME-1")
    svc.add_test_areas(t.key, [a.key, b.key])
    svc.remove_test_areas(t.key, [a.key])
    want = [("added", a.key, "Cart", "tester"), ("added", b.key, "Checkout", "tester"),
            ("removed", a.key, "Cart", "tester")]
    for out in (run_cli("test", "history", t.key), run_cli("test", "areas", t.key)):
        ev = out["area_changes"]
        assert [(x["action"], x["area"], x["area_name"], x["by"]) for x in ev] == want
        assert all(x["at"] for x in ev)
    assert [x["key"] for x in run_cli("test", "areas", t.key)["areas"]] == [b.key]


# ---- 6. revising keeps a confirmed area confirmed ----

def test_rename_or_move_keeps_confirmed(svc, proj, run_cli):
    a, p = mk(svc, "Cart"), mk(svc, "Shop")
    svc.confirm_area(a.key, 1)
    assert svc.revise_area(a.key, 2, name="Basket").status == "confirmed"
    assert svc.revise_area(a.key, 3, parent=p.key).status == "confirmed"
    out = run_cli("area", "revise", a.key, "--base-version", 4, "--description", "the basket")["area"]
    assert out["status"] == "confirmed"
    assert mk(svc, "Other").status == "proposed"


# ---- 8. small gaps ----

def test_explore_start_area_resolves_merged_refuses_retired(svc, proj):
    old, new, gone = mk(svc, "Old"), mk(svc, "New"), mk(svc, "Gone")
    svc.merge_area(old.key, new.key, 1)
    svc.retire_area(gone.key, 1)
    e = svc.start_exploration("ACME", "staging", ["member"], areas=[old.key])
    assert e.area_keys == [new.key]
    with pytest.raises(Invalid, match="retired"):
        svc.start_exploration("ACME", "staging", ["member"], areas=[gone.key])


def test_frontier_add_refuses_retired_area(svc, proj):
    gone = mk(svc, "Gone")
    svc.retire_area(gone.key, 1)
    e = active(svc)
    with pytest.raises(Invalid, match="retired"):
        svc.add_frontier(e.id, "/x", "X", area=gone.key)
    assert svc.list_frontier("ACME") == []


def test_merge_moves_sets_and_report_follows(svc, proj):
    old, new = mk(svc, "Old"), mk(svc, "New")
    s = svc.create_set("ACME", "Smoke", area=old.key)
    t = svc.draft_test("ACME", "Merged test", "", [Step("Open", "Shown", "observed")], story_ref="ACME-1",
                       areas=[old.key])
    svc.merge_area(old.key, new.key, 1)
    assert svc.get_set(s.key).area_key == new.key
    page = report.build(svc, "area", old.key).read_text(encoding="utf-8")
    assert f"New ({new.key})" in page and t.key in page


# ---- 9. bulk move skips tests not directly in the area ----

def test_bulk_move_area_skips_non_members(svc, proj):
    a, b = mk(svc, "Cart"), mk(svc, "Checkout")
    t1 = svc.draft_test("ACME", "One", "", [Step("Open", "Shown", "observed")], story_ref="ACME-1", areas=[a.key])
    t2 = svc.draft_test("ACME", "Two", "", [Step("Open", "Shown", "observed")], story_ref="ACME-1")
    out = q.bulk(svc, "ACME", "move_area", {"keys": [t1.key, t2.key]}, target={"from": a.key, "to": b.key})
    assert out == {"applied": 1, "keys": [t1.key], "skipped": [t2.key]}
    assert [x["key"] for x in svc.test_areas(t1.key)] == [b.key] and svc.test_areas(t2.key) == []
