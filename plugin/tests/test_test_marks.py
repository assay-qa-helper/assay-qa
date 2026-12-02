import pytest

from assay.errors import Invalid
from assay.models import Step

ENVS = {"environments": {"staging": "https://staging.app.local"}}


def mk(svc, title="Owner shares"):
    t = svc.draft_test("ACME", title, "", [Step("Share", "Shared")], story_ref="ACME-1")
    return svc.approve_test(t.key, 1)


@pytest.fixture
def acme(svc):
    return svc.create_project("ACME", "Acme Notes", ENVS)


def test_obsolete_is_skipped_in_executions_and_restore_brings_back(svc, acme):
    a, b = mk(svc, "A"), mk(svc, "B")
    s = svc.create_set("ACME", "Cart")
    svc.add_to_set(s.key, [a.key, b.key])
    assert svc.mark_obsolete(a.key)["obsolete"] is True
    assert svc.get_test(a.key).marks["obsolete"] is True
    out = svc.start_execution("ACME", [s.key], "staging")
    assert [i.test_key for i in out["execution"].items] == [b.key]
    assert out["skipped"] == [{"test_key": a.key, "reason": "obsolete"}]
    assert svc.restore_test(a.key)["obsolete"] is False
    out = svc.start_execution("ACME", [s.key], "staging")
    assert [i.test_key for i in out["execution"].items] == [a.key, b.key]


def test_needs_change_runs_and_item_carries_flag(svc, acme):
    a, b = mk(svc, "A"), mk(svc, "B")
    svc.mark_needs_change(a.key, "button renamed")
    e = svc.start_execution("ACME", [a.key, b.key], "staging")["execution"]
    first, second = e.items
    assert first.needs_change["note"] == "button renamed" and first.needs_change["at"]
    assert second.needs_change is None
    svc.clear_needs_change(a.key)  # the item keeps what it froze
    assert svc.get_execution(e.key).items[0].needs_change["note"] == "button renamed"
    assert svc.test_marks(a.key) == {"obsolete": False, "needs_change": None}


def test_rerun_freezes_mark_and_skips_obsolete(svc, acme):
    a, b = mk(svc, "A"), mk(svc, "B")
    e = svc.start_execution("ACME", [a.key, b.key], "staging")["execution"]
    svc.mark_needs_change(a.key, "old label")
    svc.mark_obsolete(b.key)
    out = svc.rerun_execution(e.key, tests=[a.key, b.key])
    assert [i.test_key for i in out["execution"].items] == [a.key]
    assert out["execution"].items[0].needs_change["note"] == "old label"
    assert out["skipped"] == [{"test_key": b.key, "reason": "obsolete"}]


def test_approving_newer_version_clears_needs_change(svc, acme):
    a = mk(svc)
    svc.mark_needs_change(a.key, "label changed")
    svc.revise_test(a.key, 1, title="Owner shares v2")
    assert svc.test_marks(a.key)["needs_change"]["note"] == "label changed"  # a draft does not clear it
    svc.approve_test(a.key, 2)
    assert svc.test_marks(a.key)["needs_change"] is None


def test_approving_same_old_version_keeps_needs_change(svc, acme):
    a = mk(svc)
    svc.mark_needs_change(a.key, "label changed")
    svc.approve_test(a.key, 1)  # already approved, created before the mark
    assert svc.test_marks(a.key)["needs_change"]["note"] == "label changed"


def test_needs_change_requires_note(svc, acme):
    a = mk(svc)
    for note in ("", "   ", None):
        with pytest.raises(Invalid):
            svc.mark_needs_change(a.key, note)


def test_list_tests_filters_by_marks(svc, acme):
    a, b, c = mk(svc, "A"), mk(svc, "B"), mk(svc, "C")
    svc.mark_obsolete(a.key)
    svc.mark_needs_change(b.key, "x")
    assert [t.key for t in svc.list_tests("ACME", marks="obsolete")] == [a.key]
    assert [t.key for t in svc.list_tests("ACME", marks="needs_change")] == [b.key]
    assert len(svc.list_tests("ACME")) == 3
    assert svc.list_tests("ACME", marks="needs_change")[0].marks["needs_change"]["note"] == "x"
    with pytest.raises(Invalid):
        svc.list_tests("ACME", marks="bogus")
