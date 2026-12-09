import uuid

import psycopg.errors
import pytest

from assay.storage import registry
from test_registry import _row

TABLES = ["tests", "areas", "executions", "test_sets", "test_plans", "bugs", "trial_rounds"]


def _insert(conn, table, pid, key, uid):
    """One row of `table` in project `pid` with this key (seq and the other required columns are dummies)."""
    extra = {"tests": {"origin": "story"}, "areas": {}, "executions": {"status": "open", "created_by": uid},
             "test_sets": {"created_by": uid}, "test_plans": {"created_by": uid},
             "bugs": {"status": "draft", "created_by": uid}}
    if table == "trial_rounds":
        expl = _row(conn, "explorations", project_id=pid, status="active", started_by=uid)
        extra["trial_rounds"] = {"status": "open", "started_by": uid, "exploration_id": expl["id"]}
    _row(conn, table, project_id=pid, key=key, **extra[table])


@pytest.mark.parametrize("table", TABLES)
def test_child_keys_unique_per_project_only(svc, project, db, table):
    other = svc.create_project("OTHER", "Other", {})
    with db.connect() as conn:
        ids = {r["key"]: r["id"] for r in conn.execute("select id, key from projects")}
        a, b = ids["ACME"], ids[other.key]
        uid = svc.actor.id
        _insert(conn, table, a, "K-1", uid)
        _insert(conn, table, b, "K-1", uid)  # same key, another project
        with pytest.raises(psycopg.errors.UniqueViolation):
            with conn.transaction():
                _insert(conn, table, a, "K-1", uid)


def test_project_key_still_global(svc, project):
    with pytest.raises(Exception):
        svc.create_project("ACME", "Again", {})


def test_no_global_key_constraint_left(db):
    with db.connect() as conn:
        rows = conn.execute("""
            select c.conrelid::regclass::text as t from pg_constraint c
            where c.contype = 'u' and c.connamespace = 'public'::regnamespace
              and c.conrelid::regclass::text = any(%s)
              and (select array_agg(a.attname::text order by a.attnum) from pg_attribute a
                   where a.attrelid = c.conrelid and a.attnum = any(c.conkey)) = array['key']""",
                            (TABLES,)).fetchall()
    assert rows == []


def test_test_area_events_have_uid(svc, project, db):
    with db.connect() as conn:
        pid = conn.execute("select id from projects where key = 'ACME'").fetchone()["id"]
        uid = svc.actor.id
        test = _row(conn, "tests", project_id=pid, origin="story")
        area = _row(conn, "areas", project_id=pid)
        for action in ("added", "removed"):
            _row(conn, "test_area_events", test_id=test["id"], area_id=area["id"], action=action, actor_id=uid)
        uids = [r["uid"] for r in conn.execute("select uid from test_area_events")]
    assert len(uids) == 2 and len(set(uids)) == 2 and all(isinstance(u, uuid.UUID) for u in uids)


def test_registry_classifies_key_aliases(db):
    assert registry.TABLES["key_aliases"].scope == "project"
    assert registry.TABLES["key_aliases"].parents == ("projects", "imports")  # import_id (0035)
