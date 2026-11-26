import pytest

from assay.errors import Conflict
from assay.models import Citation, Step


@pytest.fixture
def area(svc):
    svc.create_project("ACME", "Acme", {"environments": {"staging": "https://app.local"}, "roles": {"member": {}}})
    return svc.propose_area("ACME", "Sharing")


def obs(svc, text="Share opens a dialog. Editors see no Share button. Owner sees Share."):
    return svc.add_source("ACME", "observation", "Sharing page", text, "https://app.local/n/1")


def page(svc, area, title, quote="Share opens a dialog", type="page"):
    src = obs(svc)
    return svc.propose_knowledge("ACME", type, title, "b", [Citation(src.id, quote)], area=area.key)


def test_review_groups_by_type(svc, area):
    page(svc, area, "Notebook page")
    page(svc, area, "Editor", quote="Editors see no Share button", type="role")
    svc.draft_test("ACME", "Editor cannot share", "", [Step("Open as editor", "No Share button", "observed")],
                   area_ref=area.key)
    r = svc.review_area(area.key)
    assert r["area"]["key"] == area.key
    assert set(r["knowledge"]) == {"page", "role"} and len(r["tests"]) == 1


def test_bulk_confirm_skips_disputed_and_questioned(svc, area):
    ok = page(svc, area, "Notebook page")
    disputed = page(svc, area, "Share dialog")
    svc.revise_knowledge(disputed.item_id, 1, status="disputed")
    questioned = page(svc, area, "Owner", quote="Owner sees Share", type="role")
    svc.open_question("ACME", "Docs say editors can share too?", knowledge_item_ids=[questioned.item_id])
    r = svc.review_area(area.key)
    assert {b["id"] for b in r["blocked"]} == {str(questioned.item_id), str(disputed.item_id)}
    out = svc.confirm_area_review(area.key, 1)
    assert out["confirmed"] == [str(ok.item_id)]
    assert {s["id"] for s in out["skipped"]} == {str(questioned.item_id), str(disputed.item_id)}
    assert svc.get_area(area.key).status == "confirmed"
    assert svc.list_knowledge("ACME", area=area.key, status="confirmed")[0].item_id == ok.item_id


def test_bulk_confirm_is_all_or_nothing(svc, area):
    k = page(svc, area, "Notebook page")
    svc.revise_area(area.key, 1, description="changed")
    with pytest.raises(Conflict):
        svc.confirm_area_review(area.key, 1)
    assert svc.knowledge_history(k.item_id)[-1].status == "proposed"


def test_except_items_stay_proposed(svc, area):
    a = page(svc, area, "Notebook page")
    b = page(svc, area, "Share dialog")
    out = svc.confirm_area_review(area.key, 1, except_items=[b.item_id])
    assert out["confirmed"] == [str(a.item_id)]
    assert svc.knowledge_history(b.item_id)[-1].status == "proposed"
    with svc.db.connect() as conn:
        assert conn.execute("select count(*) as n from approvals where subject_kind='area_review'").fetchone()["n"] == 1


def test_review_cli(run_cli, tmp_path):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("area", "propose", "Sharing", "--project", "ACME")
    r = run_cli("review", "area", "ACME-A1")
    assert r["area"]["key"] == "ACME-A1"
    assert run_cli("review", "confirm", "ACME-A1", "--base-version", 1, "--reviewed-at", r["reviewed_at"])["confirmed"] == []
