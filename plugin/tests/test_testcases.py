import json

import pytest

from assay.errors import Conflict, Invalid, NotApproved
from assay.models import Step

STEPS = [Step("Open a notebook as its owner", "Share button is visible"),
         Step("Share with member@example.test", "Member appears in the share list")]


def test_keys_increment_per_project(svc, project):
    svc.create_project("BETA", "Beta", {})
    a = svc.draft_test("ACME", "Owner shares", "", STEPS)
    b = svc.draft_test("ACME", "Member cannot share", "", STEPS)
    c = svc.draft_test("BETA", "Other", "", STEPS)
    assert (a.key, b.key, c.key) == ("ACME-T1", "ACME-T2", "BETA-T1")
    assert (a.version, a.status) == (1, "draft")


def test_revise_creates_new_draft_version(svc, project):
    t = svc.draft_test("ACME", "Owner shares", "logged in", STEPS, story_ref="ACME-12")
    svc.approve_test(t.key, 1)
    t2 = svc.revise_test(t.key, 1, title="Owner shares a notebook")
    assert (t2.version, t2.status, t2.preconditions, t2.story_ref) == (2, "draft", "logged in", "ACME-12")
    assert svc.get_test(t.key, 1).status == "approved"
    assert [v.version for v in svc.test_history(t.key)] == [1, 2]


def test_approve_only_latest_version(svc, project):
    t = svc.draft_test("ACME", "Owner shares", "", STEPS)
    svc.revise_test(t.key, 1, title="v2")
    with pytest.raises(Invalid):
        svc.approve_test(t.key, 1)
    a = svc.approve_test(t.key, 2)
    assert (a.status, a.approved_by) == ("approved", "tester")
    assert svc.approve_test(t.key, 2).approved_at == a.approved_at


def test_stale_test_revision_conflicts(svc, project):
    t = svc.draft_test("ACME", "Owner shares", "", STEPS)
    svc.revise_test(t.key, 1, title="a")
    with pytest.raises(Conflict) as exc:
        svc.revise_test(t.key, 1, title="b")
    assert exc.value.current["version"] == 2


def test_empty_steps_invalid(svc, project):
    with pytest.raises(Invalid):
        svc.draft_test("ACME", "Nothing", "", [])
    with pytest.raises(Invalid):
        svc.draft_test("ACME", "Blank", "", [Step("", "x")])


def test_links_knowledge_and_lists_latest(svc, project):
    k = svc.propose_knowledge("ACME", "domain_rule", "Owner shares", "b", [])
    t = svc.draft_test("ACME", "Owner shares", "", STEPS, knowledge_revision_ids=[k.id])
    assert t.knowledge_revision_ids == [k.id]
    svc.revise_test(t.key, 1, title="v2")
    svc.retire_test(t.key, 2)
    assert [(x.key, x.version, x.status) for x in svc.list_tests("ACME")] == [("ACME-T1", 3, "retired")]
    assert svc.list_tests("ACME", status="draft") == []


def test_cli_test_lifecycle(run_cli, tmp_path):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"title": "Owner shares", "preconditions": "", "story_ref": "ACME-12",
                             "steps": [{"action": "Share", "expected": "Shared"}]}), encoding="utf-8")
    t = run_cli("test", "draft", "--file", f)["test"]
    assert t["key"] == "ACME-T1"
    assert run_cli("test", "approve", "ACME-T1", "--version", "1")["test"]["status"] == "approved"
    assert run_cli("test", "show", "ACME-T1")["test"]["steps"] == [{"action": "Share", "expected": "Shared", "basis": "rule", "citation": None}]
    assert len(run_cli("test", "list")["tests"]) == 1


def test_area_only_test_allowed(svc, project):
    area = svc.propose_area("ACME", "Sharing")
    t = svc.draft_test("ACME", "Owner shares", "", [Step("Share", "Shared", "observed")], area_ref=area.key)
    assert t.areas == [area.key] and t.story_ref is None
    assert [x.key for x in svc.list_tests("ACME", area=area.key)] == [t.key]
    with pytest.raises(Invalid):
        svc.draft_test("ACME", "x", "", [Step("Share", "Shared", "observed")], area_ref="ACME-A99")


def test_observed_step_needs_acknowledgement(svc, project):
    t = svc.draft_test("ACME", "Share list", "", [Step("Open share list", "Shows 'Shared with 1 person'", "observed")])
    with pytest.raises(NotApproved, match="accept-observed"):
        svc.approve_test(t.key, 1)
    a = svc.approve_test(t.key, 1, accept_observed=True)
    assert a.status == "approved"
    with svc.db.connect() as conn:
        assert conn.execute("select note from approvals where subject_id = %s", (a.id,)).fetchone()["note"] == "accept_observed"


def test_step_basis_validated(svc, project):
    with pytest.raises(Invalid, match="basis"):
        svc.draft_test("ACME", "x", "", [Step("a", "b", "guess")])


def test_step_citation_must_match_source(svc, project):
    src = svc.add_source("ACME", "document", "Sharing", "Only the owner can share a notebook.", "docs/sharing.md")
    ok = svc.draft_test("ACME", "Owner shares", "", [Step("Share", "Shared", "rule", f"{src.id}::Only the owner can share")])
    assert ok.steps[0].citation.endswith("Only the owner can share")
    with pytest.raises(Invalid, match="quote not found"):
        svc.draft_test("ACME", "x", "", [Step("Share", "Shared", "rule", f"{src.id}::Anyone can share")])


def test_cli_area_test_and_accept_observed(run_cli, tmp_path):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("area", "propose", "Sharing", "--project", "ACME")
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"title": "Share list", "areas": ["ACME-A1"],
                             "steps": [{"action": "Open", "expected": "Shows 1 person", "basis": "observed"}]}))
    t = run_cli("test", "draft", "--file", f, "--project", "ACME")["test"]
    assert t["areas"] == ["ACME-A1"]
    assert run_cli("test", "approve", t["key"], "--version", 1, ok=False)["error"]["code"] == "not_approved"
    assert run_cli("test", "approve", t["key"], "--version", 1, "--accept-observed")["test"]["status"] == "approved"
    assert len(run_cli("test", "list", "--project", "ACME", "--area", "ACME-A1")["tests"]) == 1


# ---------------------------------------------------------------- 6.0 fix wave

def test_new_test_version_refuses_citing_a_retired_revision_or_another_projects(svc, project):
    from assay.errors import Invalid

    steps = [Step("Open a notebook", "It opens")]
    r = svc.propose_knowledge("ACME", "domain_rule", "Title rule", "A title may not exceed 80 characters", [])
    svc.retire_knowledge(r.item_id, None, "obsolete")
    with pytest.raises(Invalid, match="retired"):
        svc.draft_test("ACME", "One", "", steps, story_ref="ACME-1", knowledge_revision_ids=[r.id])
    svc.create_project("OTHER", "Other", {})
    o = svc.propose_knowledge("OTHER", "domain_rule", "Other rule", "Another project's rule body text here", [])
    with pytest.raises(Invalid, match="another project"):
        svc.draft_test("ACME", "Two", "", steps, story_ref="ACME-1", knowledge_revision_ids=[o.id])


def test_a_test_citing_knowledge_retired_later_can_still_be_revised_and_retired(svc, project):
    steps = [Step("Open a notebook", "It opens")]
    r = svc.propose_knowledge("ACME", "domain_rule", "Title rule", "A title may not exceed 80 characters", [])
    t = svc.draft_test("ACME", "One", "", steps, story_ref="ACME-1", knowledge_revision_ids=[r.id])
    svc.retire_knowledge(r.item_id, None, "obsolete")
    t2 = svc.revise_test(t.key, t.version, title="One, renamed")
    assert t2.knowledge_revision_ids == [r.id]
    assert svc.retire_test(t.key, t2.version).status == "retired"
