"""An area name is used once among live areas under the same parent: creating, proposing or renaming into a taken
name is refused, and a suggestion that names an existing area lands in it instead of creating another."""
import pytest

from assay.errors import Conflict
from assay.models import Step


def _test(svc, title):
    return svc.draft_test("ACME", title, "", [Step("Open", "Shows 1 person", "observed")], story_ref="ACME-1").key


def _live_named(svc, name):
    return [a.key for a in svc.list_areas("ACME") if a.name.lower() == name.lower()]


def test_create_and_propose_refuse_a_taken_name(svc, project):
    a = svc.create_area("ACME", "QA menu")
    with pytest.raises(Conflict, match=a.key):
        svc.create_area("ACME", "qa menu ")
    with pytest.raises(Conflict, match=a.key):
        svc.propose_area("ACME", "QA Menu")
    assert _live_named(svc, "QA menu") == [a.key]


def test_same_name_under_another_parent_is_allowed(svc, project):
    p1, p2 = svc.create_area("ACME", "Accounts"), svc.create_area("ACME", "Offers")
    s1 = svc.create_area("ACME", "Settings", parent=p1.key)
    s2 = svc.create_area("ACME", "Settings", parent=p2.key)
    assert s1.key != s2.key


def test_a_retired_name_can_be_used_again(svc, project):
    a = svc.create_area("ACME", "Old")
    svc.retire_area(a.key, a.version)
    assert svc.create_area("ACME", "Old").key != a.key


def test_rename_into_a_taken_name_is_refused(svc, project):
    a = svc.create_area("ACME", "QA menu")
    b = svc.create_area("ACME", "Other")
    with pytest.raises(Conflict, match=a.key):
        svc.revise_area(b.key, b.version, name="QA MENU")
    assert svc.revise_area(a.key, a.version, name="QA Menu").name == "QA Menu"  # renaming itself is fine


def test_suggestions_for_one_new_name_make_one_area(svc, project):
    tests = [_test(svc, f"T{i}") for i in range(3)]
    sids = [svc.suggest_area(t, None, "QA menu", "menu tests").id for t in tests]
    for sid in sids:
        svc.accept_area_suggestion(sid)
    keys = _live_named(svc, "QA menu")
    assert len(keys) == 1
    assert svc.list_areas("ACME")[0].test_count == 3


def test_suggesting_an_existing_name_points_at_that_area(svc, project):
    a = svc.create_area("ACME", "QA menu")
    s = svc.suggest_area(_test(svc, "T"), None, "qa menu", "menu test")
    assert s.area == a.key and s.new_name is None
