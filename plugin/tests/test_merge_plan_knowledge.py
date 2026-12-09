"""Bundle import, plan part 3: knowledge chains of items the target already has (fast-forward or diverged), and
possible duplicates between what the import creates and what the target has (incoming x target only)."""
from __future__ import annotations

from psycopg.types.json import Jsonb

from assay.bundle.backup import backup
from assay.bundle.restore import restore
from tests.test_merge_plan import _insert, _mk, _no_leftover_schemas, _plan, svc_b  # noqa: F401 (fixtures)


def _file(svc, tmp_path, keys, name):
    out = tmp_path / name
    backup(svc, out, keys, False)
    return out


def _item(svc, pid, title, body, type="check", area_id=None):
    item = _insert(svc, "knowledge_items", project_id=pid, type=type, area_id=area_id)
    rev = _rev(svc, item["id"], 1, title, body)
    return str(item["id"]), rev


def _rev(svc, item_id, version, title, body, supersedes=None, status="confirmed", pending=False):
    return str(_insert(svc, "knowledge_revisions", item_id=item_id, version=version, title=title, body=body,
                       status=status, pending=pending, supersedes=supersedes, author_id=svc.actor.id)["id"])


def _test(svc, pid, key, seq, title, steps):
    t = _insert(svc, "tests", project_id=pid, key=key, seq=seq, origin="story")
    _insert(svc, "test_versions", test_id=t["id"], version=1, title=title, status="approved", author_id=svc.actor.id,
            steps=Jsonb([{"action": a, "expected": e} for a, e in steps]))
    return str(t["id"])


def _rows(plan, table, action=None):
    return [r for r in plan.rows if r.table == table and (action is None or r.action == action)]


def _marks(plan, kind):
    return {frozenset((r.detail["a"], r.detail["b"])): r for r in plan.rows
            if r.action == "mark" and r.detail["subject_kind"] == kind}


# ---- knowledge chains ----------------------------------------------------------------------------------------------


def _shared_item(db, svc, svc_b, tmp_path):
    """ACME on the source with one rule (v1), restored into the target: both sides now hold item + v1."""
    src = _mk(svc_b, "ACME")
    item, r1 = _item(svc_b, src, "Coupons stack", "Two coupons can be combined on one order.")
    restore(svc, _file(svc_b, tmp_path, ["ACME"], "first.assay"))
    return item, r1


def test_fast_forward_appends_as_is(db, svc, svc_b, tmp_path):
    item, r1 = _shared_item(db, svc, svc_b, tmp_path)
    r2 = _rev(svc_b, item, 2, "Coupons stack", "At most two coupons per order.", supersedes=r1)
    r3 = _rev(svc_b, item, 3, "Coupons stack", "At most two coupons per order, never on sale items.", supersedes=r2)
    plan, staged = _plan(db, _file(svc_b, tmp_path, ["ACME"], "second.assay"), {"ACME": "ACME"})

    revs = {r.id: r for r in _rows(plan, "knowledge_revisions")}
    assert revs[r1].action == "already_present"
    assert revs[r2].action == "append" and revs[r3].action == "append"
    assert not revs[r2].detail.get("as_pending") and not revs[r3].detail.get("as_pending")
    assert _rows(plan, "knowledge_items")[0].action == "already_present"
    # appended as they are: versions, supersedes and status unchanged in staging
    by_id = {str(r["id"]): r for r in staged["knowledge_revisions"]}
    assert (by_id[r2]["version"], str(by_id[r2]["supersedes"]), by_id[r2]["pending"]) == (2, r1, False)
    assert (by_id[r3]["version"], str(by_id[r3]["supersedes"]), by_id[r3]["status"]) == (3, r2, "confirmed")


def test_diverged_head_becomes_pending_and_intermediates_omitted(db, svc, svc_b, tmp_path):
    item, r1 = _shared_item(db, svc, svc_b, tmp_path)
    t2 = _rev(svc, item, 2, "Coupons stack", "Target: one coupon per order.", supersedes=r1)  # the target moved
    s2 = _rev(svc_b, item, 2, "Coupons stack", "Source: two coupons per order.", supersedes=r1)
    s3 = _rev(svc_b, item, 3, "Coupons stack v3", "Source: three coupons per order.", supersedes=s2)
    src_pid = str(_insert(svc_b, "sources", project_id=_pid_of(svc_b, "ACME"), origin="doc", kind="document",
                          content="coupon doc", author_id=svc_b.actor.id)["id"])
    _insert(svc_b, "citations", revision_id=s2, source_id=src_pid, quote="two coupons")
    plan, staged = _plan(db, _file(svc_b, tmp_path, ["ACME"], "second.assay"), {"ACME": "ACME"})

    revs = {r.id: r for r in _rows(plan, "knowledge_revisions")}
    head = revs[s3]
    assert head.action == "append"
    assert head.detail["as_pending"] is True
    assert head.detail["version"] == 3 and head.detail["supersedes"] == t2
    assert [(s["id"], s["title"]) for s in head.detail["skipped"]] == [(s2, "Coupons stack")]
    assert revs[s2].action == "omitted" and revs[s2].detail["reason"] == "diverged_chain"
    # the head is staged as a pending proposal after the target's highest version, based on the target's current
    by_id = {str(r["id"]): r for r in staged["knowledge_revisions"]}
    h = by_id[s3]
    assert (h["version"], str(h["supersedes"]), h["status"], h["pending"]) == (3, t2, "proposed", True)
    assert h["decided_by"] is None and h["decided_at"] is None
    # the intermediate's citation does not come in either
    cit = [r for r in _rows(plan, "citations") if r.id.startswith(s2)]
    assert cit and {r.action for r in cit} == {"omitted"}
    assert {r.detail["reason"] for r in cit} == {"diverged_chain"}


def test_diverged_when_target_head_is_a_pending_proposal(db, svc, svc_b, tmp_path):
    """A target that only added a pending proposal still moved: the incoming confirmed v2 must not become current."""
    item, r1 = _shared_item(db, svc, svc_b, tmp_path)
    _rev(svc, item, 2, "Coupons stack", "Target proposal.", supersedes=r1, status="proposed", pending=True)
    s2 = _rev(svc_b, item, 2, "Coupons stack", "Source decided.", supersedes=r1)
    plan, staged = _plan(db, _file(svc_b, tmp_path, ["ACME"], "second.assay"), {"ACME": "ACME"})
    head = {r.id: r for r in _rows(plan, "knowledge_revisions")}[s2]
    assert head.action == "append" and head.detail["as_pending"] is True
    assert head.detail["version"] == 3 and head.detail["supersedes"] == r1 and head.detail["skipped"] == []


def test_new_revisions_of_a_retired_target_item_are_omitted(db, svc, svc_b, tmp_path):
    item, r1 = _shared_item(db, svc, svc_b, tmp_path)
    with db.connect() as conn:
        conn.execute("update knowledge_items set retired_at = now(), retire_note = 'gone' where id = %s", (item,))
        conn.commit()
    s2 = _rev(svc_b, item, 2, "Coupons stack", "Source v2.", supersedes=r1)
    plan, _ = _plan(db, _file(svc_b, tmp_path, ["ACME"], "second.assay"), {"ACME": "ACME"})
    row = {r.id: r for r in _rows(plan, "knowledge_revisions")}[s2]
    assert row.action == "omitted" and row.detail["reason"] == "item_retired"


def test_rejected_on_target_accepted_on_source_arrives_pending(db, svc, svc_b, tmp_path):
    """Both sides hold the same pending proposal v2; the target rejects it, the source accepts it (a confirmed v3).
    v2 is a lifecycle conflict, so the target's head is not identical: the chain diverged and v3 must not become
    current."""
    src = _mk(svc_b, "ACME")
    item, r1 = _item(svc_b, src, "Coupons stack", "Two coupons can be combined on one order.")
    p2 = _rev(svc_b, item, 2, "Coupons stack", "Three coupons.", supersedes=r1, status="proposed", pending=True)
    restore(svc, _file(svc_b, tmp_path, ["ACME"], "first.assay"))
    with db.connect() as conn:
        conn.execute("update knowledge_revisions set decided_by = %s, decided_at = now(), decision_note = 'no' "
                     "where id = %s", (svc.actor.id, p2))
        conn.commit()
    with svc_b.db.connect() as conn:
        conn.execute("update knowledge_revisions set decided_by = %s, decided_at = now(), decision_note = 'yes' "
                     "where id = %s", (svc_b.actor.id, p2))
        conn.commit()
    s3 = _rev(svc_b, item, 3, "Coupons stack", "Three coupons.", supersedes=r1)
    plan, staged = _plan(db, _file(svc_b, tmp_path, ["ACME"], "second.assay"), {"ACME": "ACME"})
    revs = {r.id: r for r in _rows(plan, "knowledge_revisions")}
    assert revs[p2].action == "conflict"
    assert revs[s3].action == "append" and revs[s3].detail["as_pending"] is True
    assert revs[s3].detail["version"] == 3 and revs[s3].detail["supersedes"] == r1
    h = {str(r["id"]): r for r in staged["knowledge_revisions"]}[s3]
    assert (h["status"], h["pending"]) == ("proposed", True)


def test_same_version_different_ids_is_diverged(db, svc, svc_b, tmp_path):
    item, r1 = _shared_item(db, svc, svc_b, tmp_path)
    t2 = _rev(svc, item, 2, "Coupons stack", "Target v2.", supersedes=r1)
    s2 = _rev(svc_b, item, 2, "Coupons stack", "Source v2.", supersedes=r1)
    plan, _ = _plan(db, _file(svc_b, tmp_path, ["ACME"], "second.assay"), {"ACME": "ACME"})
    head = {r.id: r for r in _rows(plan, "knowledge_revisions")}[s2]
    assert head.action == "append" and head.detail["as_pending"] is True
    assert (head.detail["version"], head.detail["supersedes"], head.detail["skipped"]) == (3, t2, [])


def test_bundle_older_than_target_is_a_no_op(db, svc, svc_b, tmp_path):
    src = _mk(svc_b, "ACME")
    item, r1 = _item(svc_b, src, "Coupons stack", "Two coupons can be combined on one order.")
    file = _file(svc_b, tmp_path, ["ACME"], "first.assay")
    restore(svc, file)
    _rev(svc, item, 2, "Coupons stack", "Target moved on.", supersedes=r1)
    plan, _ = _plan(db, file, {"ACME": "ACME"})
    assert {r.action for r in _rows(plan, "knowledge_revisions")} == {"already_present"}
    assert not [r for r in plan.rows if r.action in ("append", "create", "omitted", "mark")]


def _question(svc, pid, rev):
    return str(_insert(svc, "questions", project_id=pid, text="how many coupons?", status="resolved",
                       resolved_revision_id=rev, author_id=svc.actor.id)["id"])


def test_question_resolved_by_retired_items_revision_is_unlinked(db, svc, svc_b, tmp_path):
    item, r1 = _shared_item(db, svc, svc_b, tmp_path)
    with db.connect() as conn:
        conn.execute("update knowledge_items set retired_at = now(), retire_note = 'gone' where id = %s", (item,))
        conn.commit()
    s2 = _rev(svc_b, item, 2, "Coupons stack", "Source v2.", supersedes=r1)
    q = _question(svc_b, _pid_of(svc_b, "ACME"), s2)
    plan, staged = _plan(db, _file(svc_b, tmp_path, ["ACME"], "second.assay"), {"ACME": "ACME"})
    assert {str(r["id"]): r for r in staged["questions"]}[q]["resolved_revision_id"] is None
    row = {r.id: r for r in _rows(plan, "questions")}[q]
    assert row.action == "create" and row.detail["unresolved_link"] == f"{s2} (item retired)"


def test_diverged_intermediate_links_follow_the_head(db, svc, svc_b, tmp_path):
    """A question resolved by, and test versions linked to, an omitted intermediate point at the incoming head."""
    item, r1 = _shared_item(db, svc, svc_b, tmp_path)
    _rev(svc, item, 2, "Coupons stack", "Target: one coupon.", supersedes=r1)
    s2 = _rev(svc_b, item, 2, "Coupons stack", "Source: two coupons.", supersedes=r1)
    s3 = _rev(svc_b, item, 3, "Coupons stack", "Source: three coupons.", supersedes=s2)
    pid = _pid_of(svc_b, "ACME")
    q = _question(svc_b, pid, s2)
    t = _test(svc_b, pid, "ACME-T9", 9, "Coupons", [("apply two coupons", "both applied")])
    t2 = _test(svc_b, pid, "ACME-T10", 10, "Coupons again", [("apply", "applied")])
    with svc_b.db.connect() as conn:
        tv = str(conn.execute("select id from test_versions where test_id = %s", (t,)).fetchone()["id"])
        tv2 = str(conn.execute("select id from test_versions where test_id = %s", (t2,)).fetchone()["id"])
    _insert(svc_b, "test_version_knowledge", test_version_id=tv, knowledge_revision_id=s2)
    _insert(svc_b, "test_version_knowledge", test_version_id=tv2, knowledge_revision_id=s2)  # links both: dedupe
    _insert(svc_b, "test_version_knowledge", test_version_id=tv2, knowledge_revision_id=s3)
    plan, staged = _plan(db, _file(svc_b, tmp_path, ["ACME"], "second.assay"), {"ACME": "ACME"})

    question = {str(r["id"]): r for r in staged["questions"]}[q]
    assert str(question["resolved_revision_id"]) == s3
    qrow = {r.id: r for r in _rows(plan, "questions")}[q]
    assert qrow.detail["resolved_revision_repointed"] == {"from": s2, "to": s3}
    tvk = {r.id: r for r in _rows(plan, "test_version_knowledge")}
    moved = tvk[f"{tv}:{s2}"]
    assert moved.action == "create" and moved.target_id == f"{tv}:{s3}"
    dup = tvk[f"{tv2}:{s2}"]
    assert dup.action == "already_present" and dup.target_id == f"{tv2}:{s3}"
    assert tvk[f"{tv2}:{s3}"].action == "create"
    links = sorted((str(r["test_version_id"]), str(r["knowledge_revision_id"])) for r in staged["test_version_knowledge"])
    assert links == sorted([(tv, s3), (tv2, s3)])  # one staged row per identity
    assert not [r for r in plan.rows if r.action == "omitted" and r.table == "test_version_knowledge"]


def _pid_of(svc, key):
    with svc.db.connect() as conn:
        return conn.execute("select id from projects where key = %s", (key,)).fetchone()["id"]


# ---- duplicate candidates ------------------------------------------------------------------------------------------


def test_reworded_rule_marked_possible_duplicate(db, svc, svc_b, tmp_path):
    tgt = _mk(svc, "ACME")
    t_item, _r = _item(svc, tgt, "Checkout email", "checkout requires a verified email address before payment")
    _item(svc, tgt, "Shipping", "orders ship within two working days")
    src = _mk(svc_b, "SHOP")
    a, _ = _item(svc_b, src, "Checkout email", "before payment checkout requires the verified email address")
    b, _ = _item(svc_b, src, "Checkout email", "before payment checkout requires the verified email address")
    _item(svc_b, src, "Returns", "returns are accepted for thirty days after delivery")
    plan, _ = _plan(db, _file(svc_b, tmp_path, ["SHOP"], "shop.assay"), {"SHOP": "ACME"})

    marks = _marks(plan, "knowledge")
    # incoming x target only: a~t and b~t, never a~b (both incoming)
    assert set(marks) == {frozenset((a, t_item)), frozenset((b, t_item))}
    m = marks[frozenset((a, t_item))]
    assert m.table == "pair_marks" and m.detail["a"] < m.detail["b"]
    assert m.detail["score"] >= 0.6 and m.detail["method"] in ("lexeme", "trgm")
    assert m.detail["incoming"] == a
    # nothing written: the mark is only planned
    with db.connect() as conn:
        assert conn.execute("select count(*) n from pair_marks").fetchone()["n"] == 0


def test_test_duplicate_marked(db, svc, svc_b, tmp_path):
    tgt = _mk(svc, "ACME")
    t = _test(svc, tgt, "ACME-T1", 1, "Pay with saved card",
              [("open checkout", "saved cards listed"), ("pay with the saved card", "order confirmed")])
    _test(svc, tgt, "ACME-T2", 2, "Track parcel", [("open tracking page", "status shown")])
    src = _mk(svc_b, "SHOP")
    s = _test(svc_b, src, "SHOP-T1", 1, "Pay with a saved card",
              [("open checkout", "saved cards listed"), ("pay with the saved card", "order confirmed")])
    plan, _ = _plan(db, _file(svc_b, tmp_path, ["SHOP"], "shop.assay"), {"SHOP": "ACME"})
    marks = _marks(plan, "test")
    assert set(marks) == {frozenset((s, t))}
    assert marks[frozenset((s, t))].detail["score"] >= 0.7


def test_existing_dismissed_pair_not_planned(db, svc, svc_b, tmp_path):
    src = _mk(svc_b, "ACME")
    y, _ = _item(svc_b, src, "Checkout email", "checkout requires a verified email address before payment")
    restore(svc, _file(svc_b, tmp_path, ["ACME"], "first.assay"))
    # on the source, a reworded rule was added and the pair dismissed by a person
    x, _ = _item(svc_b, src, "Checkout email", "before payment checkout requires the verified email address")
    z, _ = _item(svc_b, src, "Checkout mail", "before payment, checkout requires a verified email address")
    lo, hi = sorted((x, y))
    _insert(svc_b, "pair_marks", project_id=src, subject_kind="knowledge", a_id=lo, b_id=hi,
            label="possible_duplicate", origin="kb_check", status="dismissed", created_by=svc_b.actor.id)
    # and z is linked to y as a known duplicate
    _insert(svc_b, "refs", project_id=src, rel="duplicates", from_kind="knowledge", from_id=z, to_kind="knowledge",
            to_id=y, created_by=svc_b.actor.id)
    plan, _ = _plan(db, _file(svc_b, tmp_path, ["ACME"], "second.assay"), {"ACME": "ACME"})
    assert {r.action for r in _rows(plan, "knowledge_items") if r.id in (x, z)} == {"create"}
    assert _marks(plan, "knowledge") == {}


def test_retired_target_item_not_marked(db, svc, svc_b, tmp_path):
    tgt = _mk(svc, "ACME")
    t_item, _ = _item(svc, tgt, "Checkout email", "checkout requires a verified email address before payment")
    with db.connect() as conn:
        conn.execute("update knowledge_items set retired_at = now() where id = %s", (t_item,))
        conn.commit()
    src = _mk(svc_b, "SHOP")
    _item(svc_b, src, "Checkout email", "before payment checkout requires the verified email address")
    plan, _ = _plan(db, _file(svc_b, tmp_path, ["SHOP"], "shop.assay"), {"SHOP": "ACME"})
    assert _marks(plan, "knowledge") == {}
