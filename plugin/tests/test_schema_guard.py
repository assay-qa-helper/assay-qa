"""The database version guard: a newer shared database is refused, an older remote is migrated and announced
(never under ASSAY_CI=1), and the local database always migrates."""
import itertools

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from assay import config, hooks
from assay.errors import SchemaMismatch
from assay.storage import migrate
from assay.storage.db import Database

_counter = itertools.count()


@pytest.fixture
def fresh_uri(pg_uri_b):
    """A new, empty database on the 'remote' server."""
    name = f"guard_{next(_counter)}"
    with psycopg.connect(pg_uri_b, autocommit=True) as conn:
        conn.execute(f"create database {name}")
    yield make_conninfo(pg_uri_b, dbname=name)
    with psycopg.connect(pg_uri_b, autocommit=True) as conn:
        conn.execute(f"drop database if exists {name} with (force)")


def _migrated_to(uri, version):
    db = Database(uri)
    migrate.apply(db, upto=version)
    return db


def _version(uri):
    return migrate.db_version(Database(uri))


def _insert_version(db, version):
    with db.connect() as conn:
        conn.execute("insert into schema_migrations (version, name) values (%s, 'from_the_future')", (version,))


def test_newer_database_is_refused(fresh_uri):
    bundled = migrate.bundled_version()
    _insert_version(_migrated_to(fresh_uri, bundled), bundled + 2)
    with pytest.raises(SchemaMismatch) as exc:
        Database.open({"database_url": fresh_uri})
    msg = exc.value.message
    assert f"version {bundled + 2}" in msg and f"knows up to {bundled}" in msg and "/plugin update assay@assay" in msg
    assert exc.value.code == "schema_mismatch"
    assert (exc.value.db_version, exc.value.client_version) == (bundled + 2, bundled)


def test_newer_database_refused_on_budgeted_open(fresh_uri):
    bundled = migrate.bundled_version()
    _insert_version(_migrated_to(fresh_uri, bundled), bundled + 2)
    with pytest.raises(SchemaMismatch):
        Database.open({"database_url": fresh_uri}, budget_ms=500)


def test_budgeted_open_never_migrates(fresh_uri):
    bundled = migrate.bundled_version()
    _migrated_to(fresh_uri, bundled - 1)
    db = Database.open({"database_url": fresh_uri}, budget_ms=500)
    assert db.upgraded_from is None and _version(fresh_uri) == bundled - 1


def test_older_remote_is_migrated_and_announced(fresh_uri):
    bundled = migrate.bundled_version()
    _migrated_to(fresh_uri, bundled - 1)
    db = Database.open({"database_url": fresh_uri})
    assert migrate.db_version(db) == bundled
    assert db.upgraded_from == bundled - 1


def test_older_remote_not_migrated_under_ci(fresh_uri, monkeypatch):
    monkeypatch.setenv("ASSAY_CI", "1")
    bundled = migrate.bundled_version()
    _migrated_to(fresh_uri, bundled - 1)
    with pytest.raises(SchemaMismatch) as exc:
        Database.open({"database_url": fresh_uri})
    assert f"version {bundled - 1}" in exc.value.message and f"expects {bundled}" in exc.value.message
    assert _version(fresh_uri) == bundled - 1


def test_migrate_remote_flag_overrides_the_environment(fresh_uri, monkeypatch):
    monkeypatch.setenv("ASSAY_CI", "1")
    bundled = migrate.bundled_version()
    _migrated_to(fresh_uri, bundled - 1)
    db = Database.open({"database_url": fresh_uri}, migrate_remote=True)
    assert db.upgraded_from == bundled - 1 and _version(fresh_uri) == bundled


def test_empty_remote_is_initialised_without_an_upgrade_notice(fresh_uri):
    db = Database.open({"database_url": fresh_uri})
    assert migrate.db_version(db) == migrate.bundled_version() and db.upgraded_from is None


def test_local_database_always_migrates_under_ci(qa_home, monkeypatch):
    monkeypatch.setenv("ASSAY_CI", "1")
    db = Database.open({})
    assert db.upgraded_from is None and migrate.db_version(db) == migrate.bundled_version()


def test_cli_prints_upgrade_notice(fresh_uri, run_cli):
    _migrated_to(fresh_uri, migrate.bundled_version() - 1)
    config.set_value("database_url", fresh_uri)
    out = run_cli("project", "list")
    joined = " ".join(out["notices"])
    assert "upgraded the shared Assay database from" in joined
    assert "teammates on older Assay must update" in joined


def test_status_line_names_too_new_database(fresh_uri):
    bundled = migrate.bundled_version()
    _insert_version(_migrated_to(fresh_uri, bundled), bundled + 2)
    config.set_value("database_url", fresh_uri)
    line = hooks._status_line()
    assert "database is newer than this Assay" in line
    assert Database.update_hint() in line
