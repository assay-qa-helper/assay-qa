"""Phase 4 schema foundation: migration 0026 (basis, pending, decision, planned), knowledge_current, labels."""
from __future__ import annotations

import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from assay.service.knowledge import knowledge_label
from assay.storage import migrate
from assay.storage.db import Database

MIGRATION = Path(migrate.__file__).parent / "migrations" / "0026_knowledge_evolution.sql"


@pytest.fixture
def old_db(pg_uri, request):
    """A fresh database migrated up to 0025, to seed legacy data before 0026 runs."""
    name = f"assay_kev_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(pg_uri, autocommit=True) as admin:
        admin.execute(f"create database {name}")

    def drop():
        with psycopg.connect(pg_uri, autocommit=True) as admin:
            admin.execute(f"drop database if exists {name} with (force)")

    request.addfinalizer(drop)
    db = Database(make_conninfo(pg_uri, dbname=name))
    assert migrate.apply(db, upto=25) == 25
    return db


class Seed:
    def __init__(self, conn):
        self.conn = conn
        self.uid = conn.execute("insert into users (name, is_local) values ('tester', true) returning id").fetchone()["id"]
        self.pid = conn.execute("insert into projects (key, name, settings) values ('ACME', 'Acme', '{}') returning id"
                                ).fetchone()["id"]

    def source(self, kind, content="The rule is stated here."):
        return self.conn.execute(
            "insert into sources (project_id, kind, title, content, origin, author_id) values (%s,%s,'s',%s,'o',%s) returning id",
            (self.pid, kind, content, self.uid)).fetchone()["id"]

    def item(self):
        return self.conn.execute("insert into knowledge_items (project_id, type) values (%s, 'domain_rule') returning id",
                                 (self.pid,)).fetchone()["id"]

    def rev(self, item, version, status, body="body", cite=None, supersedes=None):
        rid = self.conn.execute(
            """insert into knowledge_revisions (item_id, version, title, body, status, author_id, supersedes)
               values (%s,%s,'Rule',%s,%s,%s,%s) returning id""",
            (item, version, body, status, self.uid, supersedes)).fetchone()["id"]
        if cite:
            self.conn.execute("insert into citations (revision_id, source_id, quote) values (%s,%s,'rule')", (rid, cite))
        return rid


def _rows(conn, item):
    return {r["version"]: r for r in conn.execute("select * from knowledge_revisions where item_id = %s", (item,))}


def test_backfill_basis(old_db):
    with old_db.connect() as conn:
        s = Seed(conn)
        a, b, c = s.item(), s.item(), s.item()
        s.rev(a, 1, "confirmed")
        s.rev(b, 1, "proposed", cite=s.source("observation"))
        s.rev(c, 1, "proposed", cite=s.source("document"))
    migrate.apply(old_db)
    with old_db.connect() as conn:
        assert _rows(conn, a)[1]["basis"] == "documented"
        assert _rows(conn, b)[1]["basis"] == "observed"
        assert _rows(conn, c)[1]["basis"] == "inferred"


def test_backfill_pending_after_confirmed(old_db):
    with old_db.connect() as conn:
        s = Seed(conn)
        item = s.item()
        v1 = s.rev(item, 1, "confirmed", body="old")
        s.rev(item, 2, "proposed", body="new", supersedes=v1)
    migrate.apply(old_db)
    with old_db.connect() as conn:
        rows = _rows(conn, item)
        assert rows[2]["pending"] is True and rows[1]["pending"] is False
        assert [r["version"] for r in conn.execute("select * from knowledge_current where item_id = %s", (item,))] == [1]


def test_backfill_dispute_stays_current(old_db):
    with old_db.connect() as conn:
        s = Seed(conn)
        item = s.item()
        v1 = s.rev(item, 1, "confirmed", body="same")
        s.rev(item, 2, "disputed", body="same", supersedes=v1)
    migrate.apply(old_db)
    with old_db.connect() as conn:
        rows = _rows(conn, item)
        assert rows[2]["pending"] is False
        assert rows[2]["basis"] == "documented"  # the basis of the revision it supersedes
        assert [r["version"] for r in conn.execute("select * from knowledge_current where item_id = %s", (item,))] == [2]


def test_current_query_old_vs_new(old_db):
    with old_db.connect() as conn:
        s = Seed(conn)
        item = s.item()
        v1 = s.rev(item, 1, "confirmed", body="old")
        s.rev(item, 2, "proposed", body="new", supersedes=v1)
    migrate.apply(old_db)
    with old_db.connect() as conn:
        old = conn.execute("select distinct on (item_id) * from knowledge_revisions where item_id = %s "
                           "order by item_id, version desc", (item,)).fetchone()
        new = conn.execute("select * from knowledge_current where item_id = %s", (item,)).fetchone()
        assert (old["version"], new["version"]) == (2, 1)


def test_migration_reruns(old_db):
    with old_db.connect() as conn:
        s = Seed(conn)
        item = s.item()
        v1 = s.rev(item, 1, "confirmed", body="old")
        s.rev(item, 2, "proposed", body="new", supersedes=v1)
    migrate.apply(old_db)
    sql = MIGRATION.read_text()
    with old_db.connect() as conn:
        before = conn.execute("select * from knowledge_revisions order by item_id, version").fetchall()
        conn.execute(sql)
        conn.execute(sql)
        assert conn.execute("select * from knowledge_revisions order by item_id, version").fetchall() == before


def test_artifact_kind_check_accepts_kb_check(old_db):
    migrate.apply(old_db)
    with old_db.connect() as conn:
        s = Seed(conn)
        conn.execute("insert into artifacts (project_id, kind, key, seq) values (%s, 'kb_check', 'ACME-D1', 1)", (s.pid,))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("insert into artifacts (project_id, kind, key, seq) values (%s, 'bogus', 'ACME-D2', 2)", (s.pid,))


@pytest.mark.parametrize("status,basis,unresolved,planned_for,pending,label", [
    ("confirmed", "documented", True, None, False, "Unresolved"),
    ("confirmed", "documented", False, None, False, "Confirmed"),
    ("disputed", "inferred", False, None, False, "Disputed"),
    ("proposed", "inferred", False, None, False, "Assumption"),
    ("proposed", "observed", False, None, False, "Observation"),
    ("proposed", "documented", False, None, False, "Proposed"),
    ("proposed", "answered", False, None, False, "Proposed"),
    ("proposed", "inferred", False, "ACME-7", True, "Planned for ACME-7"),
    ("confirmed", "documented", False, "ACME-7", True, "Approved, planned for ACME-7"),
])
def test_knowledge_label(status, basis, unresolved, planned_for, pending, label):
    assert knowledge_label(status, basis, unresolved, planned_for=planned_for, pending=pending) == label


def test_planned_requires_pending(db):
    with db.connect() as conn:
        s = Seed(conn)
        item = s.item()
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("""insert into knowledge_revisions (item_id, version, title, body, status, author_id, planned_for)
                            values (%s, 1, 't', 'b', 'proposed', %s, 'ACME-7')""", (item, s.uid))


def test_planned_flag_requires_planned_for(db):
    with db.connect() as conn:
        s = Seed(conn)
        item = s.item()
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("""insert into knowledge_revisions (item_id, version, title, body, status, author_id, pending, planned_flag)
                            values (%s, 1, 't', 'b', 'proposed', %s, true, 'new_flow')""", (item, s.uid))


def test_revision_carries_new_fields(db, svc, project):
    item = svc.propose_knowledge("ACME", "domain_rule", "Rule", "body", [])
    with db.connect() as conn:
        conn.execute("""update knowledge_revisions set basis = 'observed', decision_note = 'ok', decided_at = now(),
                        decided_by = author_id, planned_for = 'ACME-7', planned_when = 'flag x', planned_flag = 'x',
                        planned_removal = true, pending = true where item_id = %s""", (item.item_id,))
    rev = svc.knowledge_history(item.item_id)[0]
    assert (rev.basis, rev.pending, rev.decided_by, rev.decision_note) == ("observed", True, "tester", "ok")
    assert (rev.planned_for, rev.planned_when, rev.planned_flag, rev.planned_removal) == ("ACME-7", "flag x", "x", True)
    assert rev.decided_at is not None and rev.decision == "accepted"
    assert rev.session_key is None and rev.agent is None and rev.supersedes_version is None
