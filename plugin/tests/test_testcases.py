import json

import pytest

from assay.errors import Conflict, Invalid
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
