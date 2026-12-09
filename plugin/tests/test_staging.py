"""Bundle import, step 1: a bundle is staged in a throwaway schema with restore's own machinery."""
from __future__ import annotations

import hashlib
import zipfile
from datetime import timedelta

import psycopg
import pytest

from assay.bundle import staging
from assay.bundle.backup import backup
from assay.errors import Invalid
from assay.storage import registry
from assay.storage.db import Database
from test_phase5_e2e import _other_database
from test_restore import _all_counts, _bundle, _rewrite

_B = "assay_staging_b"


@pytest.fixture(scope="module")
def db_b_uri(pg_uri):
    with psycopg.connect(pg_uri, autocommit=True) as admin:
        admin.execute(f"drop database if exists {_B} with (force)")
        admin.execute(f"create database {_B}")
    uri = _other_database(pg_uri, _B)
    yield uri
    with psycopg.connect(pg_uri, autocommit=True) as admin:
        admin.execute(f"drop database if exists {_B} with (force)")


@pytest.fixture
def svc_b(db_b_uri):
    from assay.service import Service

    database = Database.open({"database_url": db_b_uri})
    with database.connect() as conn:
        tables = [r["tablename"] for r in conn.execute(
            "select tablename from pg_tables where schemaname='public' "
            "and tablename not in ('schema_migrations', 'assay_meta')")]
        conn.execute("truncate " + ", ".join(tables) + " cascade")
    return Service.for_local_user(database, "tester")


def _import_schemas(conn) -> list[str]:
    return sorted(r["nspname"] for r in conn.execute(
        r"select nspname from pg_namespace where nspname like 'assay\_import\_%'"))


def _drop_all(database) -> None:
    with database.connect() as conn:
        for s in _import_schemas(conn):
            conn.execute(f'drop schema "{s}" cascade')


@pytest.fixture(autouse=True)
def _no_leftover_schemas(db):
    yield
    _drop_all(db)


def _staged_count(conn, schema: str, table: str) -> int:
    return conn.execute(f'select count(*) n from "{schema}"."{table}"').fetchone()["n"]


def test_stage_loads_all_rows_counts_match_manifest(svc, db, svc_b, tmp_path):
    out, manifest, _ = _bundle(svc, db, tmp_path)
    sha = hashlib.sha256(out.read_bytes()).hexdigest()
    try:
        with svc_b.db.connect() as conn:
            st = staging.stage(conn, out)
            assert st.schema == f"assay_import_{sha[:12]}"
            assert st.bundle_sha == sha
            assert [p["key"] for p in st.projects] == ["ACME"]
            assert st.manifest["counts"] == manifest["counts"]
            for table, n in manifest["counts"].items():
                assert _staged_count(conn, st.schema, table) == n, table
            assert any(n for n in manifest["counts"].values())
            # every registry table has a staging table, blob tables aside (their bytes stay in the bundle)
            staged = {r["table_name"] for r in conn.execute(
                "select table_name from information_schema.tables where table_schema = %s", (st.schema,))}
            assert staged == {n for n in registry.restore_order()} - {"evidence_blobs", "evidence_blob_chunks"}
            # generated columns are computed in staging exactly as in public
            tsv = conn.execute(f'select count(*) n from "{st.schema}".knowledge_revisions where tsv is null'
                               ).fetchone()["n"]
            assert tsv == 0
            # the creation time is recorded on the schema
            assert conn.execute("select obj_description(%s::regnamespace, 'pg_namespace') c",
                                (st.schema,)).fetchone()["c"]
            staging.drop(conn, st)
            assert st.schema not in _import_schemas(conn)
    finally:
        _drop_all(svc_b.db)


def test_stage_does_not_touch_public(svc, db, tmp_path):
    """Staging into the source database itself: every public table keeps its rows, users included."""
    out, manifest, _ = _bundle(svc, db, tmp_path)
    before = _all_counts(db)
    with db.connect() as conn:
        st = staging.stage(conn, out)
        # staging tables carry no keys, foreign keys, unique constraints or triggers
        assert conn.execute("select count(*) n from pg_constraint c join pg_namespace n on n.oid = c.connamespace "
                            "where n.nspname = %s and c.contype in ('p', 'f', 'u', 'x')",
                            (st.schema,)).fetchone()["n"] == 0
        assert conn.execute("select count(*) n from pg_trigger t join pg_class c on c.oid = t.tgrelid "
                            "join pg_namespace n on n.oid = c.relnamespace where n.nspname = %s",
                            (st.schema,)).fetchone()["n"] == 0
    assert _all_counts(db) == before
    with db.connect() as conn:
        assert st.schema in _import_schemas(conn)
        assert _staged_count(conn, st.schema, "projects") == 1


def test_stage_remaps_users(svc, db, svc_b, tmp_path):
    svc.create_project("ACME", "Acme", {})
    with db.connect() as conn:
        alice = conn.execute("insert into users (name, email, is_local) values ('alice', 'a@x.io', false) "
                             "returning id").fetchone()["id"]
    q = svc.open_question("ACME", "who wrote this?")
    with db.connect() as conn:
        conn.execute("update questions set author_id = %s where id = %s", (alice, q.id))
    svc.open_question("ACME", "and this?")  # by tester
    out = tmp_path / "acme.assay"
    backup(svc, out, ["ACME"], False)
    tester_b = svc_b.actor.id
    assert tester_b != svc.actor.id
    try:
        with svc_b.db.connect() as conn:
            st = staging.stage(conn, out)
            rows = {r["text"]: r["author_id"] for r in conn.execute(
                f'select text, author_id from "{st.schema}".questions')}
            assert rows["and this?"] == tester_b
            created = conn.execute("select id, email, is_local from users where name = 'alice'").fetchone()
            assert created is not None and (created["email"], created["is_local"]) == ("a@x.io", False)
            assert rows["who wrote this?"] == created["id"]
            # the staged users are the target users the bundle's users became
            staged_users = {r["id"] for r in conn.execute(f'select id from "{st.schema}".users')}
            assert staged_users == {tester_b, created["id"]}
    finally:
        _drop_all(svc_b.db)


def test_drop_stale_schemas(svc, db, tmp_path, run_cli):
    with db.connect() as conn:
        now = conn.execute("select now() as t").fetchone()["t"]
        for name, when in [("assay_import_aaaaaaaaaaaa", now - timedelta(hours=2)),
                           ("assay_import_bbbbbbbbbbbb", now),
                           ("assay_import_cccccccccccc", None),
                           ("assay_imports_keep", now - timedelta(hours=2))]:
            conn.execute(f'create schema "{name}"')
            if when is not None:
                conn.execute(f"comment on schema \"{name}\" is '{when.isoformat()}'")
    try:
        with db.connect() as conn:
            assert staging.drop_stale(conn) == ["assay_import_aaaaaaaaaaaa", "assay_import_cccccccccccc"]
            assert _import_schemas(conn) == ["assay_import_bbbbbbbbbbbb"]
            assert staging.drop_stale(conn, older_than=timedelta(0)) == ["assay_import_bbbbbbbbbbbb"]
            conn.execute('create schema "assay_import_dddddddddddd"')  # stale: no creation time
        # every import starts by dropping the stale ones
        out, _, _ = _bundle(svc, db, tmp_path)
        with db.connect() as conn:
            st = staging.stage(conn, out)
            assert _import_schemas(conn) == [st.schema]
            conn.execute('create schema "assay_import_eeeeeeeeeeee"')
        # and so does `assay doctor imports`, which never drops a fresh one
        assert run_cli("doctor", "imports")["dropped"] == ["assay_import_eeeeeeeeeeee"]
        with db.connect() as conn:
            assert _import_schemas(conn) == [st.schema]
            assert "assay_imports_keep" in {r["nspname"] for r in conn.execute("select nspname from pg_namespace")}
    finally:
        with db.connect() as conn:
            conn.execute('drop schema if exists "assay_imports_keep" cascade')


def test_stage_refuses_what_restore_refuses(svc, db, tmp_path):
    """The shared steps: parts verified against the manifest, then the schema guard. Nothing is staged."""
    out, _, _ = _bundle(svc, db, tmp_path)
    tampered = tmp_path / "tampered.assay"
    with zipfile.ZipFile(out) as zin, zipfile.ZipFile(tampered, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            zout.writestr(info.filename, data + b"\n" if info.filename == "tables/questions.jsonl" else data)
    with db.connect() as conn, pytest.raises(Invalid, match="parts do not match"):
        staging.stage(conn, tampered)
    newer = _rewrite(out, tmp_path / "newer.assay", manifest=lambda m: m.update(schema_version=10_000))
    with db.connect() as conn, pytest.raises(Invalid, match="newer"):
        staging.stage(conn, newer)
    with db.connect() as conn:
        assert _import_schemas(conn) == []


