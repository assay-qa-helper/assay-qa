"""Knowledge retire: a retired item leaves current knowledge and takes no new revision; its history stays."""
from __future__ import annotations

import pytest

from assay.errors import Invalid

RULE = "A notebook title may not be longer than 80 characters and may not be empty when saving a notebook"


def _item(svc, title, body=RULE, project="ACME"):
    r = svc.propose_knowledge(project, "domain_rule", title, body, [])
    return svc.revise_knowledge(r.item_id, 1, status="confirmed")


def _current_ids(db):
    with db.connect() as conn:
        return {str(r["item_id"]) for r in conn.execute("select item_id from knowledge_current")}


def test_retired_item_leaves_current(svc, db, project):
    a = _item(svc, "Notebook title length")
    b = _item(svc, "Notebook title length", RULE + " today")
    assert svc.kb_check("ACME")["duplicates"]
    out = svc.retire_knowledge(a.item_id, str(b.item_id), "same rule")
    assert out == {"item": str(a.item_id), "into": str(b.item_id), "closed_marks": 1}  # kb_check marked the pair
    assert str(a.item_id) not in _current_ids(db)
    assert [r.item_id for r in svc.list_knowledge("ACME")] == [b.item_id]
    assert svc.kb_check("ACME")["duplicates"] == []
    with db.connect() as conn:
        assert conn.execute("select retired_at, retired_into from knowledge_items where id = %s",
                            (a.item_id,)).fetchone()["retired_into"] == b.item_id


def test_retired_item_refuses_revise_and_propose_to(svc, db, project):
    a = _item(svc, "Notebook title length")
    svc.retire_knowledge(a.item_id, None, "obsolete")
    with pytest.raises(Invalid, match="retired"):
        svc.revise_knowledge(a.item_id, a.version, body="changed")
    with pytest.raises(Invalid, match="retired"):
        svc.revise_knowledge(a.item_id, a.version, body="plan", planned_for="ACME-1")
    with pytest.raises(Invalid, match="retired"):
        svc.accept_proposal(a.item_id, 2)


def test_retire_into_retired_refused(svc, project):
    a, b, c = (_item(svc, f"Rule {n}", f"Body number {n}") for n in "abc")
    svc.retire_knowledge(b.item_id, None, "gone")
    with pytest.raises(Invalid, match="retired"):
        svc.retire_knowledge(a.item_id, str(b.item_id), "merge")
    with pytest.raises(Invalid, match="already retired"):
        svc.retire_knowledge(b.item_id, str(c.item_id), "again")


def test_retire_into_other_project_refused(svc, project):
    svc.create_project("OTHR", "Other", {})
    a = _item(svc, "Rule a", "Body a")
    o = _item(svc, "Rule o", "Body o", project="OTHR")
    with pytest.raises(Invalid, match="another project"):
        svc.retire_knowledge(a.item_id, str(o.item_id), "merge")


def test_retire_into_self_refused(svc, project):
    a = _item(svc, "Rule a", "Body a")
    with pytest.raises(Invalid, match="itself"):
        svc.retire_knowledge(a.item_id, str(a.item_id), "merge")


def test_history_still_readable(svc, project):
    a = _item(svc, "Rule a", "Body a")
    svc.retire_knowledge(a.item_id, None, "gone")
    history = svc.knowledge_history(a.item_id)
    assert [h.version for h in history] == [1, 2]
    assert all(h.retired_at is not None for h in history)


def test_kb_check_outdated_cites_retired(svc, project):
    a = _item(svc, "Rule a", "Body a")
    b = _item(svc, "Rule b", "Body b")
    t = svc.draft_test("ACME", "Title rule", "", [{"action": "Save", "expected": "Error", "basis": "rule"}],
                       story_ref="ACME-1", knowledge_revision_ids=[a.id])
    svc.retire_knowledge(a.item_id, str(b.item_id), "merged")
    out = svc.kb_check("ACME")["outdated"]
    entry = next(o for o in out if o["reason"] == "cites_retired")
    assert (entry["item"], entry["into"]) == (str(a.item_id), str(b.item_id))
    assert entry["test"].startswith("ACME-")


def test_unretire_returns_item(svc, db, project):
    a = _item(svc, "Rule a", "Body a")
    svc.retire_knowledge(a.item_id, None, "gone")
    svc.unretire_knowledge(a.item_id)
    assert str(a.item_id) in _current_ids(db)
    assert svc.revise_knowledge(a.item_id, a.version, body="Body a2").version == 3
    with pytest.raises(Invalid, match="not retired"):
        svc.unretire_knowledge(a.item_id)
