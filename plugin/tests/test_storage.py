from pathlib import Path
import subprocess
import sys
import textwrap

import pytest

from assay.errors import QAError
from assay.storage import migrate
from assay.storage.db import Database


def test_migrate_is_idempotent(db):
    latest = len(list((Path(migrate.__file__).parent / "migrations").glob("*.sql")))
    assert migrate.apply(db) == latest
    assert migrate.apply(db) == latest


def test_core_tables_exist(db):
    with db.connect() as conn:
        names = {r["tablename"] for r in conn.execute("select tablename from pg_tables where schemaname='public'")}
    assert {"users", "projects", "sources", "knowledge_items", "knowledge_revisions", "citations",
            "questions", "question_links", "tests", "test_versions", "test_version_knowledge",
            "approvals", "runs", "evidence", "sessions", "gate_approvals"} <= names


def test_concurrent_open_shares_one_server(tmp_path):
    home = tmp_path / "home"
    script = textwrap.dedent(f"""
        import os
        os.environ["ASSAY_HOME"] = {str(home)!r}
        from assay.storage.db import Database
        db = Database.open({{}})
        with db.connect() as c:
            assert c.execute("select 1 as one").fetchone()["one"] == 1
        print("ok")
    """)
    procs = [subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for _ in range(2)]
    results = [p.communicate(timeout=120) for p in procs]
    try:
        for p, (out, err) in zip(procs, results):
            assert p.returncode == 0, err
            assert out.strip() == "ok"
        assert (home / "data" / "pg" / "PG_VERSION").exists()
    finally:
        subprocess.run([sys.executable, "-c", textwrap.dedent(f"""
            import pgserver
            pgserver.get_server({str(home / 'data' / 'pg')!r}, cleanup_mode='stop').cleanup()
        """)], timeout=60)


def test_database_url_bypasses_pgserver(monkeypatch, pg_uri):
    import pgserver

    def boom(*a, **k):
        raise AssertionError("pgserver must not be used when database_url is set")

    monkeypatch.setattr(pgserver, "get_server", boom)
    db = Database.open({"database_url": pg_uri})
    with db.connect() as conn:
        assert conn.execute("select 1 as one").fetchone()["one"] == 1


def test_startup_failure_is_unavailable(monkeypatch):
    import pgserver

    def boom(*a, **k):
        raise RuntimeError("initdb failed")

    monkeypatch.setattr(pgserver, "get_server", boom)
    with pytest.raises(QAError) as exc:
        Database.open({})
    assert exc.value.code == "unavailable"
    assert "setup" in exc.value.message


def test_migration_0003_applies_once(db):
    migrate.apply(db)
    migrate.apply(db)
    with db.connect() as conn:
        rows = conn.execute("select count(*) as n from schema_migrations where version = 3").fetchone()
        names = {r["tablename"] for r in conn.execute("select tablename from pg_tables where schemaname='public'")}
    assert rows["n"] == 1
    assert {"areas", "area_revisions", "explorations", "frontier_entries", "frontier_sources"} <= names


def test_run_verdict_matches_kind(svc, project):
    import psycopg
    t = svc.draft_test("ACME", "t", "", [{"action": "a", "expected": "e"}], story_ref="ACME-1")
    with svc.db.connect() as conn:
        vid = conn.execute("select id from test_versions where test_id = (select id from tests where key=%s)",
                           (t.key,)).fetchone()["id"]
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("""insert into runs (test_version_id, environment, method, kind, status, verdict, author_id)
                            values (%s,'local','agent_browser','trial','finished','pass',%s)""", (vid, svc.actor.id))


def test_gate_approval_needs_a_target(svc, project):
    import psycopg
    with svc.db.connect() as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("insert into gate_approvals (gate, approver_id) values ('explore', %s)", (svc.actor.id,))
