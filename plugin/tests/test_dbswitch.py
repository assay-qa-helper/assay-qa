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


def _snapshot():
    return config.load()


def test_use_remote_refuses_unreachable(local_is_test_db):
    before = _snapshot()
    with pytest.raises(QAError, match="connect"):
        dbswitch.use("remote", url="postgresql://u@127.0.0.1:1/x?connect_timeout=2")
    assert config.load() == before


def test_use_remote_refuses_old_server(local_is_test_db, pg_uri, monkeypatch):
    before = _snapshot()
    monkeypatch.setattr(dbswitch, "MIN_SERVER_VERSION", 990000)
    with pytest.raises(Invalid, match="server version"):
        dbswitch.use("remote", url=pg_uri)
    assert config.load() == before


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
    assert config.load() == before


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
    assert str(ev.id) in str(exc.value) and config.load() == before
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
        assert config.load() == before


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
