"""Phase 5 schema: migration 0029 makes evidence independent of runs, adds blob tables and the `evidence` ref kind."""
from __future__ import annotations

from pathlib import Path

import psycopg
import pytest

from assay.errors import NotFound
from assay.models import RefTarget
from assay.storage import migrate

MIGRATION = Path(migrate.__file__).parent / "migrations" / "0029_evidence_beyond_runs.sql"


def _fresh_schema(db, upto):
    with db.connect() as conn:
        conn.execute("drop schema public cascade")
        conn.execute("create schema public")
    migrate.apply(db, upto=upto)


def _seed_run(conn):
    uid = conn.execute("insert into users (name, is_local) values ('u', true) returning id").fetchone()["id"]
    pid = conn.execute("insert into projects (key, name) values ('ACME', 'Acme') returning id").fetchone()["id"]
    tid = conn.execute("insert into tests (project_id, key, seq) values (%s, 'ACME-T1', 1) returning id",
                       (pid,)).fetchone()["id"]
    vid = conn.execute("insert into test_versions (test_id, version, title, steps, status, author_id) "
                       "values (%s, 1, 't', '[]', 'draft', %s) returning id", (tid, uid)).fetchone()["id"]
    rid = conn.execute("insert into runs (test_version_id, environment, method, author_id) "
                       "values (%s, 'qa', 'manual', %s) returning id", (vid, uid)).fetchone()["id"]
    return pid, rid


def test_0029_backfills_project_without_files(db):
    _fresh_schema(db, 28)
    missing = "/nonexistent/assay/evidence/aa/aaaa"
    with db.connect() as conn:
        pid, rid = _seed_run(conn)
        conn.execute("insert into evidence (run_id, label, sha256, path, size_bytes, media_type) "
                     "values (%s, 'shot', 'aaaa', %s, 1, 'image/png')", (rid, missing))
    migrate.apply(db)
    with db.connect() as conn:
        row = conn.execute("select * from evidence").fetchone()
    assert row["project_id"] == pid
    assert row["agent_run_id"] is None
    assert not Path(missing).exists()


def _insert(conn, pid, **kw):
    cols = {"project_id": pid, "label": "l", "sha256": "x", "path": "p", "size_bytes": 1, "media_type": "text/plain"}
    cols.update(kw)
    conn.execute(f"insert into evidence ({', '.join(cols)}) values ({', '.join(['%s'] * len(cols))})",
                 tuple(cols.values()))


def test_evidence_without_run_needs_no_step(db, svc, project):
    with db.connect() as conn:
        pid = conn.execute("select id from projects").fetchone()["id"]
    with db.connect() as conn, pytest.raises(psycopg.errors.CheckViolation):
        _insert(conn, pid, step=2)
    with db.connect() as conn, pytest.raises(psycopg.errors.CheckViolation):
        _insert(conn, pid, attached_after_run=True)
    with db.connect() as conn:
        _insert(conn, pid, step=None)
        assert conn.execute("select count(*) as n from evidence").fetchone()["n"] == 1


def test_migration_0029_reruns(db):
    sql = MIGRATION.read_text()
    with db.connect() as conn:
        conn.execute(sql)
        conn.execute(sql)


def test_blob_chunks_fk_is_deferred(db):
    with db.connect() as conn:
        conn.execute("insert into evidence_blob_chunks (sha256, seq, data) values ('s', 0, %s)", (b"ab",))
        conn.execute("insert into evidence_blobs (sha256, size_bytes, chunk_count) values ('s', 2, 1)")
    with db.connect() as conn:
        conn.execute("delete from evidence_blobs where sha256 = 's'")
        assert conn.execute("select count(*) as n from evidence_blob_chunks").fetchone()["n"] == 0
    with pytest.raises(psycopg.errors.ForeignKeyViolation):  # checked at commit, when the connection closes
        with db.connect() as conn:
            conn.execute("insert into evidence_blob_chunks (sha256, seq, data) values ('orphan', 0, %s)", (b"x",))


def _evidence_of(db, project_key):
    with db.connect() as conn:
        pid = conn.execute("select id from projects where key = %s", (project_key,)).fetchone()["id"]
        return conn.execute("insert into evidence (project_id, label, sha256, path, size_bytes, media_type) "
                            "values (%s, 'l', 'x', 'p', 1, 'text/plain') returning id", (pid,)).fetchone()["id"]


def test_ref_to_evidence(svc, db, project):
    svc.create_project("OTHER", "Other", {})
    q = svc.open_question("ACME", "Is it recorded?")
    eid = _evidence_of(db, "ACME")
    r = svc.add_ref("ACME", RefTarget("question", q.id), "evidence", RefTarget("evidence", eid))
    assert (r["rel"], r["to_kind"]) == ("evidence", "evidence")
    other = _evidence_of(db, "OTHER")
    with pytest.raises(NotFound):  # the existing cross-project check
        svc.add_ref("ACME", RefTarget("question", q.id), "evidence", RefTarget("evidence", other))
