import pytest

from assay.errors import Conflict, Invalid


def test_area_keys_are_sequential(svc, project):
    assert svc.propose_area("ACME", "Sharing").key == "ACME-A1"
    a2 = svc.propose_area("ACME", "Billing", "Invoices and plans")
    assert (a2.key, a2.status, a2.action_policy, a2.version) == ("ACME-A2", "proposed", "look", 1)


def test_area_revision_conflicts_on_stale_base(svc, project):
    a = svc.propose_area("ACME", "Sharing")
    svc.revise_area(a.key, 1, description="Who can share a notebook")
    with pytest.raises(Conflict) as exc:
        svc.revise_area(a.key, 1, name="Share")
    assert exc.value.current["version"] == 2


def test_policy_change_records_approval(svc, project):
    a = svc.propose_area("ACME", "Sharing")
    b = svc.set_area_action_policy(a.key, 1, "submit_safe")
    assert b.action_policy == "submit_safe" and b.version == 2
    with svc.db.connect() as conn:
        row = conn.execute("select approver_id from approvals where subject_kind = 'area_action_policy'").fetchone()
    assert row["approver_id"] == svc.actor.id


def test_invalid_policy_rejected(svc, project):
    a = svc.propose_area("ACME", "Sharing")
    with pytest.raises(Invalid):
        svc.set_area_action_policy(a.key, 1, "everything")


def test_parent_must_be_same_project(svc, project):
    svc.create_project("OTHER", "Other", {})
    other = svc.propose_area("OTHER", "Admin")
    with pytest.raises(Invalid):
        svc.propose_area("ACME", "Admin users", parent=other.key)
    parent = svc.propose_area("ACME", "Admin")
    assert svc.propose_area("ACME", "Users", parent=parent.key).parent_key == parent.key


def test_find_and_list_areas(svc, project):
    svc.propose_area("ACME", "Sharing")
    assert svc.find_area("ACME", "sharing").key == "ACME-A1"
    assert svc.find_area("ACME", "nope") is None
    c = svc.confirm_area("ACME-A1", 1)
    assert c.status == "confirmed"
    assert [a.key for a in svc.list_areas("ACME", status="confirmed")] == ["ACME-A1"]


def test_area_cli(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    out = run_cli("area", "propose", "Sharing", "--project", "ACME", "--description", "who can share")
    assert out["area"]["key"] == "ACME-A1"
    assert run_cli("area", "list", "--project", "ACME")["areas"][0]["name"] == "Sharing"
    assert run_cli("area", "policy", "ACME-A1", "--policy", "submit_safe", "--base-version", 1)["area"]["version"] == 2
    assert run_cli("area", "show", "ACME-A1")["area"]["action_policy"] == "submit_safe"
