import pytest


@pytest.fixture(autouse=True)
def no_tracker_mcp(monkeypatch):
    """Tests never see this machine's Claude Code configuration (its MCP servers and plugins)."""
    from assay import plugin_config

    monkeypatch.setattr(plugin_config, "_mcp_servers", lambda: [])


@pytest.fixture(autouse=True)
def qa_home(tmp_path, monkeypatch):
    """Every test runs against its own ASSAY_HOME."""
    home = tmp_path / "qa-home"
    monkeypatch.setenv("ASSAY_HOME", str(home))
    for k in list(__import__("os").environ):
        if k.startswith("ASSAY_SECRET_"):
            monkeypatch.delenv(k)
    return home


@pytest.fixture(scope="session")
def pg_uri(tmp_path_factory):
    """One real Postgres per test session (pgserver), torn down at the end."""
    import pgserver

    srv = pgserver.get_server(tmp_path_factory.mktemp("pg") / "data", cleanup_mode="stop")
    yield srv.get_uri()
    srv.cleanup()


@pytest.fixture
def db(pg_uri):
    from assay.storage.db import Database

    database = Database.open({"database_url": pg_uri})
    with database.connect() as conn:
        tables = [r["tablename"] for r in conn.execute(
            "select tablename from pg_tables where schemaname='public' and tablename <> 'schema_migrations'")]
        if tables:
            conn.execute("truncate " + ", ".join(tables) + " cascade")
    return database


@pytest.fixture
def svc(db):
    from assay.service import Service

    return Service.for_local_user(db, "tester")


@pytest.fixture
def project(svc):
    return svc.create_project("ACME", "Acme Notes", {})


@pytest.fixture
def run_cli(db, capsys):
    """Run `assay ...` in-process against the test database; returns the parsed JSON."""
    import json

    from assay import cli, config

    config.set_value("database_url", db.uri)
    config.set_value("user.name", "tester")

    def _run(*argv, ok=True):
        code = cli.main([str(a) for a in argv])
        out = json.loads(capsys.readouterr().out)
        assert (code == 0) == ok, out
        return out

    return _run


def pass_steps(svc, run_id):
    """Record every step of the run's pinned version as passed (a pass or runnable verdict needs that)."""
    run = svc.get_run(run_id)
    for n in range(1, len(svc.get_test(run.test_key, run.test_version).steps) + 1):
        svc.record_step(run_id, n, "passed", "as expected")
