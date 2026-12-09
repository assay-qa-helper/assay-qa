"""Tests belong to several areas: a membership beside the test (no new version), and `tests.origin` for the run rule."""
import json
import uuid

import pytest

from assay.errors import Invalid, NotApproved
from assay.models import Step


@pytest.fixture
def proj(svc):
    return svc.create_project("ACME", "Acme", {"environments": {"staging": "https://staging.app.local",
                                                                 "prod": "https://app.example.test"}})


@pytest.fixture
def areas(svc, proj):
    return [svc.propose_area("ACME", n).key for n in ("Sharing", "Checkout", "Profile")]


def story_test(svc, **kw):
    return svc.draft_test("ACME", "Share list", "", [Step("Open", "Shows 1 person", "observed")],
                          story_ref=kw.pop("story_ref", "ACME-1"), **kw)


def origin(svc, key):
    with svc.db.connect() as conn:
        return conn.execute("select origin from tests where key = %s", (key,)).fetchone()["origin"]


def events(svc, key):
    with svc.db.connect() as conn:
        return [(r["action"], r["key"]) for r in conn.execute(
            """select e.action, a.key from test_area_events e join tests t on t.id = e.test_id
               join areas a on a.id = e.area_id where t.key = %s order by e.at, e.id""", (key,))]


def test_add_remove_move_are_instant_no_new_version(svc, areas):
    a1, a2, a3 = areas
    t = story_test(svc)
    svc.approve_test(t.key, 1, accept_observed=True)
    out = svc.add_test_areas(t.key, [a1, a2])
    assert [(x["key"], x["name"], x["status"]) for x in out] == [(a1, "Sharing", "proposed"),
                                                                   (a2, "Checkout", "proposed")]
    assert svc.test_areas(t.key) == out
    cur = svc.get_test(t.key)
    assert (cur.version, cur.status, cur.areas) == (1, "approved", [a1, a2])
    assert [x["key"] for x in svc.remove_test_areas(t.key, [a1])] == [a2]
    assert [x["key"] for x in svc.move_test_area(t.key, a2, a3)] == [a3]
    cur = svc.get_test(t.key)
    assert (cur.version, cur.status, cur.areas) == (1, "approved", [a3])
    assert len(svc.test_history(t.key)) == 1


def test_events_recorded(svc, areas):
    a1, a2, a3 = areas
    t = story_test(svc)
    svc.add_test_areas(t.key, [a1, a2])
    svc.add_test_areas(t.key, [a1])  # already a member: nothing to record
    svc.remove_test_areas(t.key, [a1])
    svc.move_test_area(t.key, a2, a3)
    assert events(svc, t.key) == [("added", a1), ("added", a2), ("removed", a1), ("removed", a2), ("added", a3)]
    with svc.db.connect() as conn:
        actors = {r["actor_id"] for r in conn.execute("select actor_id from test_area_events")}
    assert actors == {svc.actor.id}


def test_move_into_existing_area_dedupes(svc, areas):
    a1, a2, _ = areas
    t = story_test(svc, areas=[a1, a2])
    assert [x["key"] for x in svc.move_test_area(t.key, a1, a2)] == [a2]
    assert events(svc, t.key)[-1] == ("removed", a1)
    with pytest.raises(Invalid):
        svc.move_test_area(t.key, a1, a2)  # no longer in a1


def test_area_of_other_project_invalid_nothing_written(svc, areas):
    a1, a2, _ = areas
    svc.create_project("OTHR", "Other", {})
    other = svc.propose_area("OTHR", "Elsewhere").key
    t = story_test(svc)
    with pytest.raises(Invalid, match="not an area of this project"):
        svc.add_test_areas(t.key, [a1, other])
    with pytest.raises(Invalid):
        svc.add_test_areas(t.key, [a1, "ACME-A99"])
    assert svc.test_areas(t.key) == [] and events(svc, t.key) == []
    svc.add_test_areas(t.key, [a1])
    with pytest.raises(Invalid, match="not in"):
        svc.remove_test_areas(t.key, [a1, a2])
    with pytest.raises(Invalid):
        svc.move_test_area(t.key, a1, other)
    assert [x["key"] for x in svc.test_areas(t.key)] == [a1] and events(svc, t.key) == [("added", a1)]
    with pytest.raises(Invalid):
        svc.add_test_areas(t.key, [])


def test_list_tests_by_any_membership_and_none(svc, areas):
    a1, a2, a3 = areas
    both = story_test(svc, areas=[a1, a2])
    one = story_test(svc, areas=[a2])
    none = story_test(svc)
    assert [t.key for t in svc.list_tests("ACME", area=a1)] == [both.key]
    assert [t.key for t in svc.list_tests("ACME", area=a2)] == [both.key, one.key]
    assert svc.list_tests("ACME", area=a3) == []
    assert [t.key for t in svc.list_tests("ACME", area="none")] == [none.key]
    assert [t.areas for t in svc.list_tests("ACME")] == [[a1, a2], [a2], []]


def test_origin_rule_exploration_needs_open_env_regardless_of_areas(svc, areas):
    a1, _, _ = areas
    t = svc.draft_test("ACME", "Share list", "", [Step("Open", "Shows 1 person", "observed")], areas=[a1])
    assert origin(svc, t.key) == "exploration"
    svc.remove_test_areas(t.key, [a1])
    svc.approve_test(t.key, 1, accept_observed=True)
    with pytest.raises(NotApproved, match="not open to exploration"):
        svc.start_run(t.key, 1, "prod")
    assert svc.start_run(t.key, 1, "staging").kind == "official"
    plain = svc.draft_test("ACME", "No story, no area", "", [Step("Open", "Shown", "observed")])
    assert origin(svc, plain.key) == "story"


def test_story_test_with_areas_runs_anywhere(svc, areas):
    a1, a2, _ = areas
    t = story_test(svc, areas=[a1])
    assert origin(svc, t.key) == "story"
    svc.add_test_areas(t.key, [a2])
    svc.approve_test(t.key, 1, accept_observed=True)
    assert svc.start_run(t.key, 1, "prod").kind == "official"


def test_draft_with_several_areas(svc, areas, run_cli, tmp_path):
    a1, a2, a3 = areas
    t = svc.draft_test("ACME", "Share list", "", [Step("Open", "Shows 1 person", "observed")],
                       areas=[a1, a2, a1], area_ref=a3)
    assert t.areas == [a1, a2, a3] and t.area_ref is None
    with svc.db.connect() as conn:
        assert conn.execute("select count(*) as n from test_versions where area_ref is not null").fetchone()["n"] == 0
    assert events(svc, t.key) == [("added", a1), ("added", a2), ("added", a3)]
    revised = svc.revise_test(t.key, 1, title="Share list v2")
    assert revised.areas == [a1, a2, a3]
    with pytest.raises(Invalid):
        svc.revise_test(t.key, 2, areas=[a1])  # membership is not a version field
    with pytest.raises(Invalid, match="not an area"):
        svc.draft_test("ACME", "x", "", [Step("Open", "Shown", "observed")], areas=["ACME-A99"])
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"title": "From JSON", "areas": [a2], "area_ref": a3,
                             "steps": [{"action": "Open", "expected": "Shown", "basis": "observed"}]}))
    key = run_cli("test", "draft", "--file", f, "--project", "ACME")["test"]["key"]
    assert run_cli("test", "show", key)["test"]["areas"] == [a2, a3]
    assert origin(svc, key) == "exploration"


def test_cli_membership_commands(svc, areas, run_cli):
    a1, a2, a3 = areas
    t = story_test(svc)
    assert run_cli("test", "area-add", t.key, a1, a2)["areas"][0]["key"] == a1
    assert [a["key"] for a in run_cli("test", "areas", t.key)["areas"]] == [a1, a2]
    assert [a["key"] for a in run_cli("test", "area-remove", t.key, a1)["areas"]] == [a2]
    assert [a["key"] for a in run_cli("test", "area-move", t.key, "--from", a2, "--to", a3)["areas"]] == [a3]
    assert [x["key"] for x in run_cli("test", "list", "--project", "ACME", "--area", a3)["tests"]] == [t.key]
    run_cli("test", "area-remove", t.key, a1, ok=False)


def test_suggest_sets_uses_memberships(svc, areas):
    a1, a2, a3 = areas
    t = story_test(svc, areas=[a1, a2])
    u = story_test(svc, areas=[a2])
    assert [(s["area_key"], s["test_keys"]) for s in svc.suggest_sets("ACME")] == [(a1, [t.key]),
                                                                                  (a2, [t.key, u.key])]


def test_migration_0009_backfills_membership_and_origin(pg_uri, request):
    import psycopg
    from psycopg.conninfo import make_conninfo

    from assay.service import Service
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
    assert migrate.apply(db, upto=8) == 8
    with db.connect() as conn:
        uid = conn.execute("insert into users (name, is_local) values ('tester', true) returning id").fetchone()["id"]
        pid = conn.execute("""insert into projects (key, name, settings) values ('ACME', 'Acme', '{}')
                              returning id""").fetchone()["id"]
        for seq, nm in ((1, "Sharing"), (2, "Checkout")):
            aid = conn.execute("insert into areas (project_id, key, seq) values (%s, %s, %s) returning id",
                               (pid, f"ACME-A{seq}", seq)).fetchone()["id"]
            conn.execute("""insert into area_revisions (area_id, version, name, status, author_id)
                            values (%s, 1, %s, 'proposed', %s)""", (aid, nm, uid))
        # test seq -> [(story_ref, area_ref) per version]
        cases = {1: [(None, "ACME-A1"), (None, "ACME-A2")],      # exploration; latest area A2
                 2: [("ACME-9", "ACME-A1")],                     # story with an area
                 3: [(None, None), (None, "ACME-A1")],           # a later version had an area and no story: exploration
                 4: [(None, None)],                              # nothing
                 5: [(None, "ACME-A1"), (None, None)],           # exploration; latest version has no area
                 6: [("ACME-9", "ACME-A1"), ("ACME-9", "ACME-A2")],  # areas only beside a story: story
                 7: [(None, None), (None, "ACME-A2"), ("ACME-9", None)]}  # once area-only: stays gated
        for seq, versions in cases.items():
            tid = conn.execute("insert into tests (project_id, key, seq) values (%s, %s, %s) returning id",
                               (pid, f"ACME-T{seq}", seq)).fetchone()["id"]
            for n, (story, area) in enumerate(versions, 1):
                conn.execute("""insert into test_versions (test_id, version, title, steps, status, author_id, story_ref,
                                                           area_ref)
                                values (%s, %s, 'One', '[{"action": "a", "expected": "b"}]', 'draft', %s, %s, %s)""",
                             (tid, n, uid, story, area))
    assert migrate.apply(db, upto=9) == 9
    with db.connect() as conn:
        rows = conn.execute("""select t.key, t.origin,
                                      coalesce(array_agg(a.key order by a.key) filter (where a.key is not null), '{}') as areas
                               from tests t left join test_areas ta on ta.test_id = t.id
                               left join areas a on a.id = ta.area_id group by t.id order by t.seq""").fetchall()
        assert [(r["key"], r["origin"], r["areas"]) for r in rows] == [
            ("ACME-T1", "exploration", ["ACME-A2"]), ("ACME-T2", "story", ["ACME-A1"]),
            ("ACME-T3", "exploration", ["ACME-A1"]), ("ACME-T4", "story", []), ("ACME-T5", "exploration", []),
            ("ACME-T6", "story", ["ACME-A2"]), ("ACME-T7", "exploration", [])]
        assert {r["added_by"] for r in conn.execute("select added_by from test_areas")} == {uid}
        for table in ("test_area_events", "area_suggestions"):
            assert conn.execute(f"select to_regclass('{table}') as t").fetchone()["t"] is not None
    migrate.apply(db)  # the service reads the newest schema

    svc = Service.for_local_user(db, "tester")
    assert svc.get_test("ACME-T1").areas == ["ACME-A2"]
    assert [t.key for t in svc.list_tests("ACME", area="ACME-A1")] == ["ACME-T2", "ACME-T3"]


def test_draft_rejects_malformed_areas(svc, areas, run_cli, tmp_path):
    steps = [{"action": "Open", "expected": "Shown", "basis": "observed"}]
    for bad in ({"areas": [1]}, {"areas": [areas[0], None]}, {"area_ref": 5}, {"areas": [["ACME-A1"]]}):
        f = tmp_path / "t.json"
        f.write_text(json.dumps({"title": "Bad", "steps": steps, **bad}))
        assert run_cli("test", "draft", "--file", f, "--project", "ACME", ok=False)["error"]["code"] == "invalid"
    with pytest.raises(Invalid):
        svc.draft_test("ACME", "Bad", "", [Step("Open", "Shown", "observed")], areas=[{"k": 1}])
    assert svc.list_tests("ACME") == []
