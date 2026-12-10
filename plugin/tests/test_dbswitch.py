import pytest

from assay import config, dbswitch
from assay.errors import Invalid, QAError, Unavailable
from assay.storage import blobs
from assay.storage.db import Database


def _with_password(uri: str) -> str:
    from urllib.parse import urlsplit, urlunsplit

    p = urlsplit(uri)
    return urlunsplit((p.scheme, "postgres:s3cr3t-pw@" + p.netloc.split("@")[-1], p.path, p.query, p.fragment))


@pytest.fixture
def local_is_test_db(db, monkeypatch):
    """`Database.open` with no URL returns the test db, so no second pgserver starts."""
    real = Database.open.__func__

    def fake(cls, cfg, budget_ms=None):
        return db if not cfg.get("database_url") else real(cls, cfg, budget_ms)

    monkeypatch.setattr(Database, "open", classmethod(fake))
    return db


def test_status_fields_and_redaction(db, pg_uri):
    cfg = {"database_url": pg_uri}
    s = dbswitch.status(cfg)
    assert s["mode"] == "remote" and "s3cr3t" not in str(s) and "@" in s["url"]
    assert s["schema_version"] == s["latest_schema"] and s["size_bytes"] > 0
    assert isinstance(s["server_version"], str) and s["projects"] == 0 and s["blob_bytes"] == 0
    assert dbswitch.redact("postgresql://bob:s3cr3t-pw@db.example:6543/main") == "bob@db.example:6543/main"
    assert dbswitch.redact("host=h user=u password=pw dbname=d") == "u@h:5432/d"


def test_status_mode_follows_the_database_being_read(db, monkeypatch):
    # the local pgserver is a unix-socket URI: local whatever the config names now
    assert dbswitch.status({"database_url": "postgresql://elsewhere:1/x"}, db)["mode"] == "local"
    assert dbswitch.status({}, db)["mode"] == "local"
    # a UI that stays on remote A is remote even after the config changed to local (no database_url)
    seen = []
    monkeypatch.setattr(dbswitch, "_db_status", lambda d, mode: seen.append(mode) or {})
    remote = Database("postgresql://bob@db.example:6543/main")
    dbswitch.status({}, remote)
    dbswitch.status({"database_url": "postgresql://other.example/x"}, remote)
    assert seen == ["remote", "remote"]
    assert dbswitch._is_local_uri("postgresql://postgres:@/postgres?host=/tmp/sock")
    assert not dbswitch._is_local_uri("postgresql://u@db.example/x?host=/tmp/sock")
    assert not dbswitch._is_local_uri("postgresql://u@localhost:5432/x")


def test_use_remote_validates_and_records_previous(local_is_test_db, pg_uri):
    r = dbswitch.use("remote", url=pg_uri)
    assert r["from"] == "local" and r["to"]["mode"] == "remote"
    cfg = config.load()
    assert cfg["database_url"] == pg_uri and cfg["database_previous"] == "local"
    r = dbswitch.use("previous")
    cfg = config.load()
    assert cfg["database_url"] is None and cfg["database_previous"] == pg_uri and r["to"]["mode"] == "local"
    dbswitch.use("previous")  # twice returns to the start
    cfg = config.load()
    assert cfg["database_url"] == pg_uri and cfg["database_previous"] == "local"


def test_password_in_url_goes_to_secrets_and_never_to_output(local_is_test_db, pg_uri):
    r = dbswitch.use("remote", url=_with_password(pg_uri))  # the test server trusts any password
    assert "s3cr3t" not in str(r)
    assert "s3cr3t" not in config.load()["database_url"] and config.secret(config.DB_PASSWORD_ALIAS) == "s3cr3t-pw"


def _secrets():
    return (config.stored_secret(config.DB_PASSWORD_ALIAS), config.stored_secret(dbswitch.PREVIOUS_PASSWORD_ALIAS))


def _snapshot():
    """The config and both password secrets: a refused switch must leave all of it alone."""
    return config.load(), _secrets()


def test_use_remote_refuses_unreachable(local_is_test_db):
    before = _snapshot()
    with pytest.raises(QAError, match="connect"):
        dbswitch.use("remote", url="postgresql://u@127.0.0.1:1/x?connect_timeout=2")
    assert _snapshot() == before


def test_use_remote_refuses_old_server(local_is_test_db, pg_uri, monkeypatch):
    before = _snapshot()
    monkeypatch.setattr(dbswitch, "MIN_SERVER_VERSION", 990000)
    with pytest.raises(Invalid, match="server version"):
        dbswitch.use("remote", url=pg_uri)
    assert _snapshot() == before


def test_use_remote_refuses_newer_schema(local_is_test_db, db, pg_uri):
    before = _snapshot()
    with db.connect() as conn:
        conn.execute("insert into schema_migrations (version, name) values (9999, 'future')")
    try:
        with pytest.raises(Invalid, match="newer than this Assay"):
            dbswitch.use("remote", url=pg_uri)
    finally:
        with db.connect() as conn:
            conn.execute("delete from schema_migrations where version = 9999")
    assert _snapshot() == before


def _loose_evidence(svc, tmp_path, name="a.png"):
    from tests.conftest import PNG_1X1

    svc.create_project("ACME", "Acme", {})
    f = tmp_path / name
    f.write_bytes(PNG_1X1)
    return svc.add_loose_evidence("ACME", f, "shot")


def test_use_remote_refuses_missing_evidence(local_is_test_db, svc, db, pg_uri, tmp_path):
    ev = _loose_evidence(svc, tmp_path)
    blobs.cache_path(ev.sha256).unlink()
    with db.connect() as conn:
        conn.execute("delete from evidence_blobs where sha256 = %s", (ev.sha256,))
    before = _snapshot()
    with pytest.raises(Invalid, match="evidence") as exc:
        dbswitch.use("remote", url=pg_uri)
    assert str(ev.id) in str(exc.value) and _snapshot() == before
    dbswitch.use("remote", url=pg_uri, allow_missing_evidence=True)
    assert config.load()["database_url"] == pg_uri


def test_use_remote_copies_cached_evidence_first(local_is_test_db, svc, db, pg_uri, tmp_path):
    ev = _loose_evidence(svc, tmp_path)
    with db.connect() as conn:
        conn.execute("delete from evidence_blobs where sha256 = %s", (ev.sha256,))
    dbswitch.use("remote", url=pg_uri)
    with db.connect() as conn:
        assert blobs.has(conn, ev.sha256)


def test_failed_validation_leaves_config(local_is_test_db, pg_uri):
    config.set_value("user.name", "dana")
    before = _snapshot()
    for target, url in (("remote", None), ("previous", None), ("remote", "postgresql://u@127.0.0.1:1/x")):
        with pytest.raises(QAError):
            dbswitch.use(target, url=url)
        assert _snapshot() == before


def test_no_silent_fallback(monkeypatch):
    import pgserver

    started = []
    monkeypatch.setattr(pgserver, "get_server", lambda *a, **k: started.append(a))
    cfg = {"database_url": "postgresql://u@127.0.0.1:1/x?connect_timeout=2"}
    with pytest.raises(Unavailable):
        Database.open(cfg)
    assert started == []


def test_db_cli(run_cli, pg_uri):
    out = run_cli("db", "status")
    assert out["mode"] == "remote" and "password" not in str(out)
    run_cli("db", "use", "remote", ok=False)  # --url is required


def test_remote_to_remote_password_follows_url(local_is_test_db, pg_uri, monkeypatch):
    config.set_value("database_url", _with_password(pg_uri))  # remote A, password stored
    assert config.stored_secret(config.DB_PASSWORD_ALIAS) == "s3cr3t-pw"
    seen = []
    real_init = Database.__init__

    def spy(self, uri, password=None, budget_ms=None, connect_timeout=None):
        seen.append((uri, password))
        real_init(self, uri, password, budget_ms, connect_timeout)

    monkeypatch.setattr(Database, "__init__", spy)
    b = pg_uri + "&application_name=b"
    dbswitch.use("remote", url=b)
    assert [pw for uri, pw in seen if uri == b] and all(pw is None for uri, pw in seen if uri == b)
    assert config.stored_secret(config.DB_PASSWORD_ALIAS) is None
    assert config.stored_secret(dbswitch.PREVIOUS_PASSWORD_ALIAS) == "s3cr3t-pw"


def test_previous_round_trips_passwords(local_is_test_db, pg_uri):
    config.set_value("database_url", _with_password(pg_uri))
    dbswitch.use("local")
    assert _secrets() == (None, "s3cr3t-pw")
    dbswitch.use("previous")
    stripped = config.split_database_password(_with_password(pg_uri))[0]
    assert _secrets() == ("s3cr3t-pw", None) and config.load()["database_url"] == stripped
    dbswitch.use("previous")
    assert _secrets() == (None, "s3cr3t-pw") and config.load()["database_url"] is None


def test_unreachable_current_database_is_explained(local_is_test_db, pg_uri):
    config.set_value("database_url", "postgresql://u@127.0.0.1:1/x?connect_timeout=2")
    before = _snapshot()
    with pytest.raises(QAError, match="current database is unreachable.*assay db use local.*--allow-missing-evidence"):
        dbswitch.use("remote", url=pg_uri)
    assert _snapshot() == before
    r = dbswitch.use("remote", url=pg_uri, allow_missing_evidence=True)
    assert "unreachable" in r["sync_skipped"] and config.load()["database_url"] == pg_uri


def test_same_url_with_rotated_password_updates_the_secret(local_is_test_db, pg_uri):
    config.set_value("database_url", _with_password(pg_uri))
    assert config.stored_secret(config.DB_PASSWORD_ALIAS) == "s3cr3t-pw"
    rotated = _with_password(pg_uri).replace("s3cr3t-pw", "rotated-pw")
    r = dbswitch.use("remote", url=rotated)  # same URL (the password is not part of it), new password
    assert config.stored_secret(config.DB_PASSWORD_ALIAS) == "rotated-pw" and "rotated" not in str(r)
    dbswitch.use("remote", url=rotated)  # unchanged: still fine
    assert config.stored_secret(config.DB_PASSWORD_ALIAS) == "rotated-pw"


def test_validation_connections_have_a_connect_timeout(local_is_test_db, pg_uri, monkeypatch):
    seen = []
    real_init = Database.__init__

    def spy(self, uri, password=None, budget_ms=None, connect_timeout=None):
        seen.append((uri, connect_timeout))
        real_init(self, uri, password, budget_ms, connect_timeout)

    monkeypatch.setattr(Database, "__init__", spy)
    dbswitch.use("remote", url=pg_uri)
    dbswitch.validate(pg_uri)
    assert [t for uri, t in seen if uri == pg_uri] == [10, 10, 10] == [dbswitch.CONNECT_TIMEOUT] * 3  # use (check, report) and validate


# ---- the report after a switch (Phase 6.1) -------------------------------------------------------------------------


def _two_databases(svc, db_b):
    """Local (the `db` fixture) holds ACME, SHP ("Shop") and ZED; the remote (server B) holds ACME and SHOP ("Shop")."""
    from assay.service import Service

    svc_b = Service.for_local_user(db_b, "tester")
    for s, key, name in ((svc, "ACME", "Acme Notes"), (svc, "SHP", "Shop"), (svc, "ZED", "Zed"),
                         (svc_b, "ACME", "Acme Notes"), (svc_b, "SHOP", "Shop")):
        s.create_project(key, name, {})
    svc.draft_test("ACME", "One", "", [{"action": "a", "expected": "b"}])
    svc.propose_knowledge("ACME", "domain_rule", "A rule", "Something is true", [])
    return svc_b


def test_use_reports_projects_and_suggestions(local_is_test_db, svc, db_b, pg_uri_b):
    _two_databases(svc, db_b)
    config.set_value("active_project", "ZED")
    r = dbswitch.use("remote", url=pg_uri_b)
    here = {p["key"]: p for p in r["projects"]["here"]}
    left = {p["key"]: p for p in r["projects"]["left"]}
    assert set(here) == {"ACME", "SHOP"} and set(left) == {"ACME", "SHP", "ZED"}
    assert left["ACME"] == {"key": "ACME", "name": "Acme Notes", "tests": 1, "knowledge": 1, "archived": False,
                            "archive_note": None}
    assert here["SHOP"]["tests"] == 0 and here["SHOP"]["archived"] is False
    assert r["active_project_missing"] is True  # ZED is not in the new database
    assert r["suggestions"] == [
        "assay import --from previous --map ACME=ACME --dry-run",
        "assay import --from previous --map SHP=SHOP --dry-run",
        "assay import --from previous --map ZED=new --dry-run"]


def test_use_reports_active_project_missing(local_is_test_db, svc, db_b, pg_uri_b):
    _two_databases(svc, db_b)
    config.set_value("active_project", "ZED")
    assert dbswitch.use("remote", url=pg_uri_b)["active_project_missing"] is True
    config.set_value("active_project", "ACME")
    assert dbswitch.use("remote", url=pg_uri_b)["active_project_missing"] is False


def test_use_left_unreadable_still_switches(local_is_test_db, svc, db_b):
    svc.create_project("ACME", "Acme", {})
    config.set_value("database_url", "postgresql://u@127.0.0.1:1/x?connect_timeout=2")
    r = dbswitch.use("local")  # the database being left cannot be read
    assert r["to"]["mode"] == "local" and config.load()["database_url"] is None
    assert "left_unreadable" in r and r["projects"]["left"] == []
    assert [p["key"] for p in r["projects"]["here"]] == ["ACME"]


def test_active_project_missing_message(run_cli, svc):
    svc.create_project("ACME", "Acme", {})
    config.set_value("active_project", "SHOP")
    out = run_cli("test", "list", ok=False)
    assert out["error"]["message"] == ("active project SHOP does not exist in this database; "
                                       "choose one with: assay project use KEY")
    assert run_cli("test", "list", "--project", "ACME") is not None  # an explicit project is not checked here
    config.set_value("active_project", "ACME")
    run_cli("test", "list")


def test_status_lists_projects_archived_by_import(db, svc, pg_uri):
    svc.create_project("ACME", "Acme", {})
    svc.create_project("OLD", "Old", {})
    svc.create_project("PLAIN", "Plain", {})
    svc.archive_project("OLD", "imported into x@h:1/d ACME on 2026-01-02")
    svc.archive_project("PLAIN", "done with it")
    s = dbswitch.status({"database_url": pg_uri})
    assert s["imported"] == [{"project": "OLD", "note": "imported into x@h:1/d ACME on 2026-01-02"}]


def test_report_opening_a_database_failing_never_fails_the_switch(local_is_test_db, svc, db_b, pg_uri_b, monkeypatch):
    """Opening the database just left happens inside the report's guard: a failure is a note, the switch stands."""
    from assay.errors import Unavailable

    _two_databases(svc, db_b)
    config.set_value("database_url", None)  # the current database is the local one (the test db)
    real = Database.open.__func__

    def open_local(cls, cfg, budget_ms=None):
        if not cfg.get("database_url") and budget_ms:  # the report's attach of the local database
            raise Unavailable("the local database is not running")
        return real(cls, cfg, budget_ms)

    monkeypatch.setattr(Database, "open", classmethod(open_local))
    # the checks open the target as before; only the report's own opening of the left database fails
    r = dbswitch.use("remote", url=pg_uri_b)
    assert config.load()["database_url"] == pg_uri_b
    assert "not running" in r["left_unreadable"] and r["projects"]["left"] == []
    assert {p["key"] for p in r["projects"]["here"]} == {"ACME", "SHOP"}


def test_report_attaches_to_the_local_database_without_starting_or_migrating_it(local_is_test_db, svc, db_b, pg_uri_b,
                                                                                monkeypatch):
    _two_databases(svc, db_b)
    opened = []

    def spy(cls, cfg, budget_ms=None):
        opened.append((cfg.get("database_url"), budget_ms))
        return local_is_test_db

    monkeypatch.setattr(Database, "open", classmethod(spy))
    dbswitch.use("remote", url=pg_uri_b)  # leaves the local database
    assert opened[-1] == (None, dbswitch.ATTACH_BUDGET_MS)  # the report is last; a budgeted open never starts or migrates
    opened.clear()
    dbswitch.ui_report(config.load(), local_is_test_db)  # the UI: previous is the local database
    assert opened and all(budget for url, budget in opened if not url)
