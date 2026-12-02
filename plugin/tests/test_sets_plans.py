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


def test_plan_without_links_and_with_story_and_bug_links(svc, project):
    p1 = svc.create_plan("ACME", "Smoke")
    p2 = svc.create_plan("ACME", "Release", "before ship", [("ACME-12", "story"), ("ACME-13", "bug")])
    assert (p1.key, p2.key) == ("ACME-P1", "ACME-P2")
    assert (p1.links, p1.entries, p1.archived) == ([], [], False)
    assert p2.links == [{"key": "ACME-12", "kind": "story"}, {"key": "ACME-13", "kind": "bug"}]
    assert svc.link_plan(p1.key, "ACME-14").links == [{"key": "ACME-14", "kind": "story"}]
    assert svc.unlink_plan(p1.key, "ACME-14").links == []
    with pytest.raises(Invalid):
        svc.link_plan(p1.key, "ACME-14", "epic")
    assert [x.key for x in svc.list_plans("ACME")] == ["ACME-P1", "ACME-P2"]
    svc.archive_plan(p1.key)
    assert [x.key for x in svc.list_plans("ACME")] == ["ACME-P2"]
    assert svc.get_plan(p1.key).archived is True


def test_plan_entries_keep_order_and_hold_only_tests(svc, project):
    t1, t2, t3 = mk(svc), mk(svc, title="B"), mk(svc, title="C")
    p = svc.create_plan("ACME", "Ordered")
    svc.add_to_plan(p.key, [t3.key])
    svc.add_to_plan(p.key, [t1.key, t3.key])
    assert svc.get_plan(p.key).entries == [{"kind": "test", "key": t3.key}, {"kind": "test", "key": t1.key}]
    svc.remove_from_plan(p.key, [t3.key])
    assert [e["key"] for e in svc.get_plan(p.key).entries] == [t1.key]
    with pytest.raises(Invalid):
        svc.remove_from_plan(p.key, [t2.key])


def test_adding_a_set_copies_its_tests(svc, project):
    t1, t2 = mk(svc), mk(svc, title="B")
    s = svc.create_set("ACME", "Cart")
    svc.add_to_set(s.key, [t1.key])
    p = svc.create_plan("ACME", "Copy")
    plan = svc.add_to_plan(p.key, [s.key])
    assert plan.entries == [{"kind": "test", "key": t1.key}]
    svc.add_to_set(s.key, [t2.key])
    assert svc.plan_tests(p.key) == [t1.key]


def test_set_copy_skips_tests_already_in_plan_and_keeps_order(svc, project):
    t1, t2, t3, t4 = mk(svc), mk(svc, title="B"), mk(svc, title="C"), mk(svc, title="D")
    s = svc.create_set("ACME", "Cart")
    svc.add_to_set(s.key, [t3.key, t1.key, t2.key])
    p = svc.create_plan("ACME", "Skip")
    svc.add_to_plan(p.key, [t2.key, t4.key])
    svc.add_to_plan(p.key, [s.key])
    assert svc.plan_tests(p.key) == [t2.key, t4.key, t1.key, t3.key]
    assert all(e["kind"] == "test" for e in svc.get_plan(p.key).entries)


def test_remove_set_key_from_plan_is_invalid(svc, project):
    t1 = mk(svc)
    s = svc.create_set("ACME", "Cart")
    svc.add_to_set(s.key, [t1.key])
    p = svc.create_plan("ACME", "NoSets")
    svc.add_to_plan(p.key, [s.key])
    with pytest.raises(Invalid, match="plans hold tests"):
        svc.remove_from_plan(p.key, [s.key])
    assert svc.plan_tests(p.key) == [t1.key]


def test_rename_set_and_plan(svc, project, run_cli):
    s = svc.create_set("ACME", "Cart", "old")
    p = svc.create_plan("ACME", "Smoke", "old")
    r = svc.rename_set(s.key, " Basket ")
    assert (r.name, r.description) == ("Basket", "old")
    assert svc.rename_set(s.key, "Basket", "new").description == "new"
    assert svc.rename_plan(p.key, "Release", "").description == ""
    assert svc.get_plan(p.key).name == "Release"
    with pytest.raises(Invalid):
        svc.rename_set(s.key, "  ")
    with pytest.raises(Invalid):
        svc.rename_plan(p.key, "")
    with pytest.raises(NotFound):
        svc.rename_set("ACME-S99", "x")
    assert run_cli("set", "rename", s.key, "--name", "Cart2")["set"]["name"] == "Cart2"
    out = run_cli("plan", "rename", p.key, "--name", "Rel2", "--description", "d")["plan"]
    assert (out["name"], out["description"]) == ("Rel2", "d")


def test_migration_0006_replaces_set_entries(pg_uri, request):
    import uuid

    import psycopg
    from psycopg.conninfo import make_conninfo

    from assay.storage import migrate
    from assay.storage.db import Database

    name = f"assay_migration_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(pg_uri, autocommit=True) as admin:
        admin.execute(f"create database {name}")

    def drop():
        with psycopg.connect(pg_uri, autocommit=True) as admin:
            admin.execute(f"drop database if exists {name} with (force)")

    request.addfinalizer(drop)
    db = Database(make_conninfo(pg_uri, dbname=name))
    assert migrate.apply(db, upto=5) == 5
    with db.connect() as conn:
        uid = conn.execute("insert into users (name, is_local) values ('tester', true) returning id").fetchone()["id"]
        pid = conn.execute("insert into projects (key, name, settings) values ('ACME', 'ACME', '{}') returning id"
                           ).fetchone()["id"]
        tid = {n: conn.execute("insert into tests (project_id, key, seq) values (%s, %s, %s) returning id",
                               (pid, f"ACME-T{n}", n)).fetchone()["id"] for n in (1, 2, 3, 4)}
        sid = conn.execute("""insert into test_sets (project_id, key, seq, name, created_by)
                              values (%s, 'ACME-S1', 1, 'S', %s) returning id""", (pid, uid)).fetchone()["id"]
        for n in (2, 1, 3):
            conn.execute("insert into test_set_members (set_id, test_id, added_by) values (%s,%s,%s)",
                         (sid, tid[n], uid))
        plan = conn.execute("""insert into test_plans (project_id, key, seq, name, created_by)
                               values (%s, 'ACME-P1', 1, 'P', %s) returning id""", (pid, uid)).fetchone()["id"]
        for pos, (kind, ref) in enumerate([("test", tid[1]), ("set", sid), ("test", tid[4])], 1):
            conn.execute("""insert into test_plan_entries (plan_id, kind, ref_id, position, added_by)
                            values (%s,%s,%s,%s,%s)""", (plan, kind, ref, pos, uid))
    assert migrate.apply(db, upto=6) == 6
    with db.connect() as conn:
        rows = conn.execute("""select e.kind, t.key, e.position from test_plan_entries e
                               join tests t on t.id = e.ref_id order by e.position""").fetchall()
        assert [(r["kind"], r["key"], r["position"]) for r in rows] == [
            ("test", "ACME-T1", 1), ("test", "ACME-T2", 2), ("test", "ACME-T3", 3), ("test", "ACME-T4", 4)]
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("""insert into test_plan_entries (plan_id, kind, ref_id, position, added_by)
                            values (%s, 'set', %s, 9, %s)""", (plan, sid, uid))


def test_plan_tests_deduplicate_first_position(svc, project):
    t1, t2, t3 = mk(svc), mk(svc, title="B"), mk(svc, title="C")
    s = svc.create_set("ACME", "Cart")
    svc.add_to_set(s.key, [t1.key, t2.key])
    p = svc.create_plan("ACME", "Dedup")
    svc.add_to_plan(p.key, [t3.key, t2.key, s.key])
    assert svc.plan_tests(p.key) == [t3.key, t2.key, t1.key]


def test_plan_add_rejects_unknown_and_foreign_keys(svc, project):
    svc.create_project("OTHR", "Other", {})
    mk(svc, project="OTHR")
    t = mk(svc)
    p = svc.create_plan("ACME", "Strict")
    with pytest.raises(NotFound):
        svc.add_to_plan(p.key, [t.key, "ACME-T99"])
    with pytest.raises(Invalid):
        svc.add_to_plan(p.key, [t.key, "OTHR-T1"])
    with pytest.raises(Invalid):
        svc.add_to_plan(p.key, [t.key, "ACME-E1"])
    assert svc.get_plan(p.key).entries == []


def test_cli_plan_flow(run_cli, svc, project):
    t = mk(svc)
    out = run_cli("plan", "create", "--name", "Rel", "--link", "ACME-12:bug", "--link", "ACME-13", "--project", "ACME")
    assert out["plan"]["key"] == "ACME-P1"
    assert out["plan"]["links"] == [{"key": "ACME-12", "kind": "bug"}, {"key": "ACME-13", "kind": "story"}]
    run_cli("plan", "add", "ACME-P1", t.key)
    shown = run_cli("plan", "show", "ACME-P1")
    assert shown["tests"] == [t.key] and shown["plan"]["entries"] == [{"kind": "test", "key": t.key}]
    assert run_cli("plan", "list", "--project", "ACME")["plans"][0]["key"] == "ACME-P1"
    run_cli("plan", "unlink", "ACME-P1", "ACME-12")
    run_cli("plan", "link", "ACME-P1", "ACME-14", "--kind", "other")
    run_cli("plan", "remove", "ACME-P1", t.key)
    assert run_cli("plan", "archive", "ACME-P1")["plan"]["archived"] is True
