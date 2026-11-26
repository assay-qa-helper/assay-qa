import threading

import pytest

from assay.errors import NotApproved
from assay.service.frontier import normalise_locator

BASE = "https://app.local"


@pytest.fixture
def active(svc):
    svc.create_project("ACME", "Acme Notes", {"environments": {"staging": BASE + "/"},
                                              "roles": {"member": {}}})
    e = svc.start_exploration("ACME", "staging", ["member"])
    return svc.approve_exploration(e.id)


def test_locator_normalisation_dedupes(svc, active):
    assert normalise_locator("https://App.local/n/?b=2&a=1#x", BASE) == "https://app.local/n?a=1&b=2"
    assert normalise_locator("/n?a=1&b=2", BASE) == "https://app.local/n?a=1&b=2"
    assert normalise_locator("https://app.local:443/", BASE) == "https://app.local/"
    assert normalise_locator("  Notebook › Share dialog ", BASE) == "Notebook › Share dialog"
    ids = {svc.add_frontier(active.id, u, "Notebook")[0].id
           for u in ("https://App.local/n/?b=2&a=1#x", "https://app.local/n?a=1&b=2", "/n?a=1&b=2")}
    assert len(ids) == 1


def test_outside_origin_is_off_limits(svc, active):
    for u in ("https://other.example/", "https://sub.app.local/", "mailto:a@b.test", "javascript:void(0)", "tel:1"):
        entries = svc.add_frontier(active.id, u, "x")
        assert all(e.status == "off_limits" and e.reason for e in entries), u
    svc.add_frontier(active.id, "/inside", "inside")
    claimed = svc.claim_frontier(active.id, limit=10)
    assert [e.locator for e in claimed] == ["https://app.local/inside"]


def test_concurrent_claims_never_overlap(svc, active, db):
    from assay.service import Service
    for i in range(10):
        svc.add_frontier(active.id, f"/p{i}", f"p{i}")
    results, errors = [], []

    def claim():
        try:
            other = Service.for_local_user(db, "tester")
            results.append([e.id for e in other.claim_frontier(active.id, limit=5)])
        except Exception as exc:  # pragma: no cover - surfaced below
            errors.append(exc)
    threads = [threading.Thread(target=claim) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    flat = [i for r in results for i in r]
    assert len(flat) == 10 and len(set(flat)) == 10


def test_claim_requires_active_exploration(svc):
    svc.create_project("ACME", "Acme", {"environments": {"staging": BASE}, "roles": {"member": {}}})
    e = svc.start_exploration("ACME", "staging", ["member"])
    with pytest.raises(NotApproved):
        svc.claim_frontier(e.id)


def test_claim_stops_at_entry_budget(svc):
    svc.create_project("ACME", "Acme", {"environments": {"staging": BASE}, "roles": {"member": {}}})
    e = svc.approve_exploration(svc.start_exploration("ACME", "staging", ["member"], budget_entries=3).id)
    for i in range(5):
        svc.add_frontier(e.id, f"/p{i}", f"p{i}")
    got = [svc.claim_frontier(e.id) for _ in range(4)]
    assert [len(g) for g in got] == [1, 1, 1, 0]


def test_mark_explored_and_stale_listing(svc, active):
    src = svc.add_source("ACME", "observation", "Home", "Welcome", BASE)
    [entry] = svc.add_frontier(active.id, "/", "Home")
    svc.claim_frontier(active.id)
    done = svc.mark_explored(entry.id, active.id, [src.id])
    assert done.status == "explored" and done.source_ids == [src.id]
    with svc.db.connect() as conn:
        conn.execute("update frontier_entries set explored_at = now() - interval '40 days' where id = %s", (entry.id,))
    assert svc.list_frontier("ACME")[0].status == "stale"


def test_exclude_adds_area_exclusion(svc, active):
    area = svc.propose_area("ACME", "Billing")
    [entry] = svc.add_frontier(active.id, "/billing/delete", "Delete billing", area=area.key)
    out = svc.exclude_frontier(entry.id, "never delete billing data")
    assert out.status == "off_limits"
    assert "https://app.local/billing/delete" in svc.get_area(area.key).exclusions
    [again] = svc.add_frontier(active.id, "/billing/delete?x=1", "again", area=area.key)
    assert again.status == "off_limits"


def test_frontier_cli(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "set", "ACME", "environments.staging", BASE, "--base-version", 1)
    run_cli("project", "set", "ACME", "roles.member.description", "user", "--base-version", 2)
    e = run_cli("explore", "start", "--project", "ACME", "--env", "staging", "--role", "member")["exploration"]["id"]
    run_cli("explore", "approve", e)
    added = run_cli("frontier", "add", e, "/notebooks", "--title", "Notebooks")["entries"]
    assert added[0]["status"] == "found"
    [c] = run_cli("frontier", "claim", e)["entries"]
    assert run_cli("frontier", "mark", c["id"], "--exploration", e)["entry"]["status"] == "explored"
    assert len(run_cli("frontier", "list", "--project", "ACME")["entries"]) == 1
