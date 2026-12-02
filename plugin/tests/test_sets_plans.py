import pytest

from assay.errors import Invalid, NotFound
from assay.models import Step


def mk(svc, project="ACME", title="Owner shares", area=None):
    t = svc.draft_test(project, title, "", [Step("Share", "Shared")], story_ref="ACME-1", area_ref=area)
    return svc.approve_test(t.key, 1)


def test_create_set_gets_project_key(svc, project):
    a = svc.create_set("ACME", "Cart")
    b = svc.create_set("ACME", "Sellers", "seller flows")
    assert (a.key, b.key) == ("ACME-S1", "ACME-S2")
    assert (b.description, b.project_key, b.test_keys, b.archived) == ("seller flows", "ACME", [], False)


def test_one_test_in_two_sets(svc, project):
    t = mk(svc)
    s1, s2 = svc.create_set("ACME", "One"), svc.create_set("ACME", "Two")
    svc.add_to_set(s1.key, [t.key])
    svc.add_to_set(s2.key, [t.key])
    assert svc.get_set(s1.key).test_keys == [t.key]
    assert svc.get_set(s2.key).test_keys == [t.key]


def test_add_is_idempotent_and_remove_non_member_invalid(svc, project):
    t1, t2 = mk(svc), mk(svc, title="Other")
    s = svc.create_set("ACME", "Cart")
    svc.add_to_set(s.key, [t1.key])
    assert svc.add_to_set(s.key, [t1.key, t2.key]).test_keys == [t1.key, t2.key]
    assert svc.remove_from_set(s.key, [t1.key]).test_keys == [t2.key]
    with pytest.raises(Invalid, match=t1.key):
        svc.remove_from_set(s.key, [t1.key])


def test_add_rejects_other_project_test(svc, project):
    svc.create_project("OTHR", "Other", {})
    other = mk(svc, project="OTHR")
    mine = mk(svc)
    s = svc.create_set("ACME", "Cart")
    with pytest.raises(Invalid, match="OTHR-T1"):
        svc.add_to_set(s.key, [mine.key, other.key])
    assert svc.get_set(s.key).test_keys == []
    with pytest.raises(NotFound):
        svc.add_to_set(s.key, [mine.key, "ACME-T99"])
    assert svc.get_set(s.key).test_keys == []


def test_archive_hides_from_list(svc, project):
    s = svc.create_set("ACME", "Cart")
    keep = svc.create_set("ACME", "Keep")
    svc.archive_set(s.key)
    assert [x.key for x in svc.list_sets("ACME")] == [keep.key]
    assert svc.get_set(s.key).archived is True


def test_suggest_one_set_per_area_without_set(svc, project):
    a1 = svc.propose_area("ACME", "Cart")
    a2 = svc.propose_area("ACME", "Sellers")
    svc.propose_area("ACME", "Empty")
    t1 = mk(svc, area=a1.key)
    t2 = mk(svc, title="Seller", area=a2.key)
    svc.create_set("ACME", "Cart", area=a1.key)
    assert svc.suggest_sets("ACME") == [{"area_key": a2.key, "name": "Sellers", "test_keys": [t2.key]}]
    assert [s.key for s in svc.list_sets("ACME", area=a1.key)] == ["ACME-S1"]
    assert t1.key not in str(svc.suggest_sets("ACME"))


def test_set_cli(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    out = run_cli("set", "create", "--name", "Cart", "--project", "ACME")
    assert out["set"]["key"] == "ACME-S1"
    assert run_cli("set", "list", "--project", "ACME")["sets"][0]["name"] == "Cart"
    assert run_cli("set", "show", "ACME-S1")["set"]["test_keys"] == []
    assert run_cli("set", "suggest", "--project", "ACME")["suggestions"] == []
    assert run_cli("set", "archive", "ACME-S1")["set"]["archived"] is True
