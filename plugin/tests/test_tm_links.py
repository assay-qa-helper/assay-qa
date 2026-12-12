"""Test-management links (0036): which tool key an Assay test, set, plan or execution maps to, and the history of the
test versions published. A link refers to its item by id (polymorphic by kind), so a key renumbered by a merge keeps
its link; the Assay key is read back through the item."""
from __future__ import annotations

import pytest

from assay.bundle import importer
from assay.bundle.backup import backup
from assay.bundle.restore import restore
from assay.errors import Invalid, NotFound
from assay.models import Step
from test_restore import db_b_uri, svc_b  # noqa: F401  (fixtures: a second, empty database)


def _items(svc, project):
    """Two tests (ACME-T1, ACME-T2), a set (ACME-S1) and a plan (ACME-P1)."""
    for title in ("One", "Two"):
        svc.draft_test(project, title, "", [Step("Open", "Opened")], story_ref=f"{project}-1")
    svc.create_set(project, "Smoke")
    svc.create_plan(project, "Release")


@pytest.fixture
def items(svc, project):
    _items(svc, "ACME")


def test_link_and_list(svc, items):
    link = svc.tm_link("ACME", "xray-cloud", "test", "ACME-T1", "QA-101", version=1)
    assert link["tool"] == "xray-cloud" and link["kind"] == "test"
    assert link["assay_key"] == "ACME-T1" and link["tool_key"] == "QA-101"
    assert [v["version"] for v in link["versions"]] == [1]
    svc.tm_link("ACME", "xray-cloud", "set", "ACME-S1", "QA-200")
    svc.tm_link("ACME", "testrail", "test", "ACME-T1", "C55")
    assert len(svc.tm_links("ACME")) == 3
    assert [l["tool_key"] for l in svc.tm_links("ACME", tool="xray-cloud", kind="test")] == ["QA-101"]
    assert [l["tool_key"] for l in svc.tm_links("ACME", assay_key="ACME-T1")] == ["QA-101", "C55"]
    assert [l["assay_key"] for l in svc.tm_links("ACME", kind="set")] == ["ACME-S1"]
    assert svc.tm_links("ACME", kind="plan") == []
    assert svc.tm_links("ACME", assay_key="ACME-T9") == []  # an unknown key in a filter matches nothing
    assert svc.tm_links("ACME", tool="xray-cloud", kind="set")[0]["versions"] == []


def test_link_stores_the_item_id(svc, items):
    svc.tm_link("ACME", "xray-cloud", "plan", "ACME-P1", "QA-7")
    with svc.db.connect() as conn:
        row = conn.execute("select l.item_id, p.key from tm_links l join test_plans p on p.id = l.item_id").fetchone()
    assert row["key"] == "ACME-P1"


def test_unknown_key_is_refused(svc, items):
    for kind, key in (("test", "ACME-T9"), ("set", "ACME-S9"), ("plan", "ACME-P9"), ("execution", "ACME-E1"),
                      ("test", "ACME-S1")):  # a set's key is not a test
        with pytest.raises(NotFound):
            svc.tm_link("ACME", "xray-cloud", kind, key, "QA-1")
    svc.create_project("BETA", "Beta", {})
    _items(svc, "BETA")
    with pytest.raises(Invalid, match="BETA-T1"):  # another project's item
        svc.tm_link("ACME", "xray-cloud", "test", "BETA-T1", "QA-1")
    assert svc.tm_links("ACME") == []


def test_republish_updates_not_duplicates(svc, items):
    first = svc.tm_link("ACME", "xray-cloud", "test", "ACME-T1", "QA-101", version=1)
    again = svc.tm_link("ACME", "xray-cloud", "test", "ACME-T1", "QA-999")
    assert again["id"] == first["id"] and again["tool_key"] == "QA-999"
    assert again["updated_at"] >= first["updated_at"] and again["created_at"] == first["created_at"]
    assert [l["tool_key"] for l in svc.tm_links("ACME")] == ["QA-999"]
    with svc.db.connect() as conn:
        assert conn.execute("select count(*) n from tm_links").fetchone()["n"] == 1


def test_version_history_kept(svc, items):
    svc.tm_link("ACME", "xray-cloud", "test", "ACME-T1", "QA-101", version=1)
    svc.tm_link("ACME", "xray-cloud", "test", "ACME-T1", "QA-101", version=2)
    svc.tm_link("ACME", "xray-cloud", "test", "ACME-T1", "QA-101")  # no version: history unchanged
    [link] = svc.tm_links("ACME")
    assert [v["version"] for v in link["versions"]] == [1, 2]
    # the same version published again refreshes its published_at; it is still one row
    before = link["versions"][0]["published_at"]
    svc.tm_link("ACME", "xray-cloud", "test", "ACME-T1", "QA-101", version=1)
    [link] = svc.tm_links("ACME")
    assert [v["version"] for v in link["versions"]] == [1, 2]
    assert link["versions"][0]["published_at"] >= before


def test_validation(svc, items):
    with pytest.raises(Invalid):
        svc.tm_link("ACME", "xray-cloud", "story", "ACME-T1", "QA-1")
    with pytest.raises(Invalid):
        svc.tm_link("ACME", "xray-cloud", "test", "ACME-T1", " ")
    with pytest.raises(Invalid):
        svc.tm_link("ACME", "", "test", "ACME-T1", "QA-1")
    with pytest.raises(Invalid):
        svc.tm_link("ACME", "xray-cloud", "set", "ACME-S1", "QA-1", version=1)  # only tests have versions
    with pytest.raises(Invalid):
        svc.tm_link("ACME", "xray-cloud", "test", "ACME-T1", "QA-1", version=0)
    with pytest.raises(Invalid):
        svc.tm_links("ACME", kind="story")
    for tool in ("xray", "acme", "jira"):  # the catalog's test_management tool keys only
        with pytest.raises(Invalid, match="xray-cloud"):
            svc.tm_link("ACME", tool, "test", "ACME-T1", "QA-1")
    assert svc.tm_links("ACME") == []


def test_archived_project_refuses_writes(svc, items):
    svc.tm_link("ACME", "xray-cloud", "test", "ACME-T1", "QA-101", version=1)
    svc.archive_project("ACME", "done")
    with pytest.raises(Invalid, match="is archived"):
        svc.tm_link("ACME", "xray-cloud", "test", "ACME-T2", "QA-102")
    with pytest.raises(Invalid, match="is archived"):
        svc.tm_link("ACME", "xray-cloud", "test", "ACME-T1", "QA-101", version=2)
    assert [l["tool_key"] for l in svc.tm_links("ACME")] == ["QA-101"]  # reads still work


def _shape(s, project="ACME"):
    return [(l["tool"], l["kind"], l["assay_key"], l["tool_key"], [v["version"] for v in l["versions"]])
            for l in s.tm_links(project)]


def test_backup_restore_round_trips_links(svc, svc_b, items, tmp_path):  # noqa: F811
    svc.tm_link("ACME", "xray-cloud", "test", "ACME-T1", "QA-101", version=1)
    svc.tm_link("ACME", "xray-cloud", "test", "ACME-T1", "QA-101", version=2)
    svc.tm_link("ACME", "testrail", "plan", "ACME-P1", "R7")
    out = tmp_path / "acme.assay"
    manifest = backup(svc, out, ["ACME"], False)
    assert manifest["counts"]["tm_links"] == 2 and manifest["counts"]["tm_link_versions"] == 2
    restore(svc_b, out)
    assert _shape(svc_b) == _shape(svc) and len(_shape(svc_b)) == 2


def test_key_renumbered_by_a_merge_keeps_its_link(svc, svc_b, tmp_path):  # noqa: F811
    """The bundle's SHOP-T1 is published; the target already has its own SHOP-T1, so the import renumbers the
    incoming test to SHOP-T2. The link follows the item: it names SHOP-T2, never the target's SHOP-T1."""
    svc_b.create_project("SHOP", "Shop", {})
    svc_b.draft_test("SHOP", "Published", "", [Step("Open", "Opened")], story_ref="SHOP-1")
    svc_b.tm_link("SHOP", "xray-cloud", "test", "SHOP-T1", "QA-1", version=1)
    out = tmp_path / "shop.assay"
    backup(svc_b, out, ["SHOP"], False)

    svc.create_project("SHOP", "Shop", {})
    own = svc.draft_test("SHOP", "Local only", "", [Step("Look", "Seen")], story_ref="SHOP-2")
    assert own.key == "SHOP-T1"
    result = importer.import_bundle(svc, out, {"SHOP": "SHOP"}, dry_run=False, decisions_path=None)
    assert [p["status"] for p in result["projects"]] == ["applied"]
    assert svc.get_test("SHOP-T2").title == "Published"
    assert _shape(svc, "SHOP") == [("xray-cloud", "test", "SHOP-T2", "QA-1", [1])]
    assert svc.tm_links("SHOP", assay_key="SHOP-T1") == []  # the target's own SHOP-T1 was never published
    # republishing the imported test updates its one link
    svc.tm_link("SHOP", "xray-cloud", "test", "SHOP-T2", "QA-1", version=2)
    assert _shape(svc, "SHOP") == [("xray-cloud", "test", "SHOP-T2", "QA-1", [1, 2])]


def test_old_key_resolves_through_its_alias(svc, svc_b, tmp_path):  # noqa: F811
    """Imported into a project with another prefix, SHOP-T1 becomes WEB-T2 with an alias; linking by the old key
    finds the same item, and so the same link."""
    svc_b.create_project("SHOP", "Shop", {})
    svc_b.draft_test("SHOP", "Published", "", [Step("Open", "Opened")], story_ref="SHOP-1")
    svc_b.tm_link("SHOP", "xray-cloud", "test", "SHOP-T1", "QA-1", version=1)
    out = tmp_path / "shop.assay"
    backup(svc_b, out, ["SHOP"], False)
    svc.create_project("WEB", "Web", {})
    svc.draft_test("WEB", "Local only", "", [Step("Look", "Seen")], story_ref="WEB-2")
    importer.import_bundle(svc, out, {"SHOP": "WEB"}, dry_run=False, decisions_path=None)
    [link] = svc.tm_links("WEB")
    assert link["assay_key"] == "WEB-T2"
    again = svc.tm_link("WEB", "xray-cloud", "test", "SHOP-T1", "QA-1", version=2)
    assert again["id"] == link["id"] and again["assay_key"] == "WEB-T2"
    assert [l["assay_key"] for l in svc.tm_links("WEB", assay_key="SHOP-T1")] == ["WEB-T2"]


def _linked_on_both_sides(svc, svc_b, tmp_path):
    """The reviewer's scenario up to the second export: B creates SHOP-T1 and exports it, A imports it as new (the
    test keeps its id). The caller links it on both sides, then calls the returned export."""
    svc_b.create_project("SHOP", "Shop", {})
    svc_b.draft_test("SHOP", "Published", "", [Step("Open", "Opened")], story_ref="SHOP-1")
    first = tmp_path / "first.assay"
    backup(svc_b, first, ["SHOP"], False)
    importer.import_bundle(svc, first, {"SHOP": "new"}, dry_run=False, decisions_path=None)
    assert svc.get_test("SHOP-T1").id == svc_b.get_test("SHOP-T1").id

    def export():
        second = tmp_path / "second.assay"
        backup(svc_b, second, ["SHOP"], False)
        return second
    return export


def _versions(s, project="SHOP"):
    return {v["version"]: v["published_at"] for l in s.tm_links(project) for v in l["versions"]}


def test_same_link_made_on_both_sides_merges(svc, svc_b, tmp_path):  # noqa: F811
    """Both sides linked SHOP-T1 to the same Xray key: the import keeps the one link (the target's row), unites the
    published versions and keeps the later published_at of a version both published."""
    export = _linked_on_both_sides(svc, svc_b, tmp_path)
    svc_b.tm_link("SHOP", "xray-cloud", "test", "SHOP-T1", "QA-1", version=1)
    local = svc.tm_link("SHOP", "xray-cloud", "test", "SHOP-T1", "QA-1", version=1)  # later here
    svc.tm_link("SHOP", "xray-cloud", "test", "SHOP-T1", "QA-1", version=2)
    svc_b.tm_link("SHOP", "xray-cloud", "test", "SHOP-T1", "QA-1", version=2)  # later there
    svc_b.tm_link("SHOP", "xray-cloud", "test", "SHOP-T1", "QA-1", version=3)  # only there
    here, there = _versions(svc), _versions(svc_b)

    result = importer.import_bundle(svc, export(), {"SHOP": "SHOP"}, dry_run=False, decisions_path=None)
    assert [p["status"] for p in result["projects"]] == ["applied"]
    [link] = svc.tm_links("SHOP")
    assert link["id"] == local["id"] and link["tool_key"] == "QA-1" and link["assay_key"] == "SHOP-T1"
    assert _versions(svc) == {1: here[1], 2: there[2], 3: there[3]}
    with svc.db.connect() as conn:
        assert conn.execute("select count(*) n from tm_links").fetchone()["n"] == 1


def test_different_tool_keys_keep_the_local_link(svc, svc_b, tmp_path):  # noqa: F811
    """Both sides linked SHOP-T1, to different Xray keys: the target's link and its history stay, the incoming link
    and its versions are skipped, and the plan (dry run and real import) names both keys."""
    export = _linked_on_both_sides(svc, svc_b, tmp_path)
    svc.tm_link("SHOP", "xray-cloud", "test", "SHOP-T1", "QA-1", version=1)
    svc_b.tm_link("SHOP", "xray-cloud", "test", "SHOP-T1", "QA-9", version=1)
    svc_b.tm_link("SHOP", "xray-cloud", "test", "SHOP-T1", "QA-9", version=2)
    before = _shape(svc, "SHOP")
    file = export()

    def skipped(project):
        return [o for o in project["omitted"] if o["table"] == "tm_links"]

    preview = importer.import_bundle(svc, file, {"SHOP": "SHOP"}, dry_run=True, decisions_path=None)
    [row] = skipped(preview["projects"][0])
    assert row["reason"] == "tm_link_kept_local"
    for word in ("SHOP-T1", "xray-cloud", "kept local link QA-1", "incoming QA-9 skipped"):
        assert word in row["summary"], word
    assert [o["reason"] for o in preview["projects"][0]["omitted"] if o["table"] == "tm_link_versions"] == \
        ["tm_link_kept_local"] * 2
    assert _shape(svc, "SHOP") == before

    result = importer.import_bundle(svc, file, {"SHOP": "SHOP"}, dry_run=False, decisions_path=None)
    [p] = result["projects"]
    assert p["status"] == "applied" and len(skipped(p)) == 1
    assert _shape(svc, "SHOP") == before == [("xray-cloud", "test", "SHOP-T1", "QA-1", [1])]
    with svc.db.connect() as conn:  # the skipped link's versions did not come in (they would dangle)
        assert conn.execute("select count(*) n from tm_link_versions").fetchone()["n"] == 1


def test_unlink(svc, items):
    svc.tm_link("ACME", "xray-cloud", "test", "ACME-T1", "QA-1", version=1)
    svc.tm_link("ACME", "testrail", "test", "ACME-T1", "C1")
    gone = svc.tm_unlink("ACME", "xray-cloud", "test", "ACME-T1")
    assert gone["tool_key"] == "QA-1" and [v["version"] for v in gone["versions"]] == [1]
    assert [l["tool"] for l in svc.tm_links("ACME")] == ["testrail"]
    with svc.db.connect() as conn:
        assert conn.execute("select count(*) n from tm_link_versions").fetchone()["n"] == 0
    with pytest.raises(NotFound, match="no xray-cloud link"):  # no link (any more)
        svc.tm_unlink("ACME", "xray-cloud", "test", "ACME-T1")
    with pytest.raises(NotFound):  # an unknown key
        svc.tm_unlink("ACME", "testrail", "test", "ACME-T9")
    with pytest.raises(Invalid):
        svc.tm_unlink("ACME", "testrail", "story", "ACME-T1")
    # the link can be made again
    assert svc.tm_link("ACME", "xray-cloud", "test", "ACME-T1", "QA-2")["tool_key"] == "QA-2"


def test_unlink_refused_in_an_archived_project(svc, items):
    svc.tm_link("ACME", "xray-cloud", "test", "ACME-T1", "QA-1", version=1)
    svc.archive_project("ACME", "done")
    with pytest.raises(Invalid, match="is archived"):
        svc.tm_unlink("ACME", "xray-cloud", "test", "ACME-T1")
    assert [l["tool_key"] for l in svc.tm_links("ACME")] == ["QA-1"]


def test_unlink_cli(run_cli, svc, items):
    svc.tm_link("ACME", "xray-cloud", "test", "ACME-T1", "QA-1")
    out = run_cli("tm", "unlink", "--project", "ACME", "--tool", "xray-cloud", "--kind", "test", "--assay", "ACME-T1")
    assert out["unlinked"]["tool_key"] == "QA-1" and svc.tm_links("ACME") == []
    run_cli("tm", "unlink", "--project", "ACME", "--tool", "xray-cloud", "--kind", "test", "--assay", "ACME-T1",
            ok=False)


def test_tm_cli(run_cli, svc, items):
    out = run_cli("tm", "link", "--project", "ACME", "--tool", "xray-cloud", "--kind", "test", "--assay", "ACME-T1",
                  "--tool-key", "QA-101", "--version", "2")
    assert out["link"]["tool_key"] == "QA-101" and [v["version"] for v in out["link"]["versions"]] == [2]
    out = run_cli("tm", "link", "--project", "ACME", "--tool", "testrail", "--kind", "set", "--assay", "ACME-S1",
                  "--tool-key", "R9")
    assert out["link"]["versions"] == []
    run_cli("tm", "link", "--project", "ACME", "--tool", "xray-cloud", "--kind", "set", "--assay", "ACME-S1",
            "--tool-key", "QA-5")
    assert len(run_cli("tm", "links", "--project", "ACME")["links"]) == 3
    got = run_cli("tm", "links", "--project", "ACME", "--tool", "xray-cloud")["links"]
    assert sorted(l["tool_key"] for l in got) == ["QA-101", "QA-5"]
    got = run_cli("tm", "links", "--project", "ACME", "--kind", "set")["links"]
    assert sorted(l["tool_key"] for l in got) == ["QA-5", "R9"]
    got = run_cli("tm", "links", "--project", "ACME", "--assay", "ACME-T1")["links"]
    assert [l["tool_key"] for l in got] == ["QA-101"]
    run_cli("tm", "link", "--project", "ACME", "--tool", "xray-cloud", "--kind", "set", "--assay", "ACME-S1",
            "--tool-key", "K", "--version", "1", ok=False)
    run_cli("tm", "link", "--project", "ACME", "--tool", "xray-cloud", "--kind", "test", "--assay", "ACME-T7",
            "--tool-key", "K", ok=False)  # no such test
