"""`assay ci prepare`: pick the knowledge database or a throwaway one, and configure Assay for a headless CI run."""
import itertools
import json
import os

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from assay import ci, config, hooks, plugin_config
from assay.service import Service
from assay.storage import migrate
from assay.storage.db import Database

_counter = itertools.count()
REPO = "o/app.js"
OPTS = {"CLAUDE_PLUGIN_OPTION_PROJECT_KEY": "ACME", "CLAUDE_PLUGIN_OPTION_TRACKER_URL": "https://yt.example.test",
        "CLAUDE_PLUGIN_OPTION_TRACKER_TOKEN": "perm:abc"}


def env_with(url=None, **extra):
    env = dict(OPTS)
    if url is not None:
        env["ASSAY_DATABASE_URL"] = url
    env.update(extra)
    return env


@pytest.fixture
def remote(pg_uri_b):
    """A new, current-version database on the 'remote' server."""
    name = f"ciprep_{next(_counter)}"
    with psycopg.connect(pg_uri_b, autocommit=True) as conn:
        conn.execute(f"create database {name}")
    uri = make_conninfo(pg_uri_b, dbname=name)
    Database.open({"database_url": uri})
    yield uri
    with psycopg.connect(pg_uri_b, autocommit=True) as conn:
        conn.execute(f"drop database if exists {name} with (force)")


@pytest.fixture
def local(qa_home, db, monkeypatch):
    """The shared test database stands in for the local throwaway pgserver."""
    svc = Service.for_local_user(db, "tester")
    monkeypatch.setattr(ci, "_backend", lambda: svc)
    return svc


def prepare(env, tmp_path):
    return ci.prepare(env, tmp_path / "ws", REPO, 7, "abc123")


def test_absent_url_is_throwaway(local, tmp_path):
    state = prepare(env_with(), tmp_path)
    assert state["mode"] == "throwaway" and state["reason"] == "no ASSAY_DATABASE_URL"
    assert not config.load().get("database_url")


def test_empty_url_is_throwaway(local, tmp_path):
    state = prepare(env_with(url=""), tmp_path)
    assert state["mode"] == "throwaway" and state["reason"] == "no ASSAY_DATABASE_URL"


def test_unreachable_url_is_throwaway_with_redacted_reason(local, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "3")
    state = prepare(env_with(url="postgresql://u:pw@127.0.0.1:1/x"), tmp_path)
    assert state["mode"] == "throwaway"
    assert state["reason"] == "database not reachable: connection refused"
    assert "pw" not in ci.state_file().read_text() and "127.0.0.1" not in ci.state_file().read_text()
    err = capsys.readouterr().err
    assert "127.0.0.1" in err and ":pw@" not in err  # the detail goes to the job log only, redacted
    assert os.environ["PGCONNECT_TIMEOUT"] == "3"  # restored


@pytest.mark.parametrize("message, category", [
    ('connection to server at "db.corp.example" (10.0.0.5), port 5432 failed: timeout expired', "timeout"),
    ('connection to server at "db.corp.example" (10.0.0.5), port 5432 failed: FATAL:  password authentication '
     'failed for user "assay_admin"', "authentication failed"),
    ('connection to server at "db.corp.example" (10.0.0.5), port 5432 failed: Connection refused',
     "connection refused"),
    ('could not translate host name "db.corp.example" to address: nodename nor servname provided', "unreachable"),
])
def test_unreachable_reason_is_a_short_category(local, tmp_path, monkeypatch, capsys, message, category):
    from assay.storage import db as dbmod

    def boom(*a, **k):
        raise dbmod.Unavailable(f"database unreachable: {message}; run /assay:setup")

    monkeypatch.setattr(dbmod.Database, "open", boom)
    state = prepare(env_with(url="postgresql://assay_admin:pw@db.corp.example/x"), tmp_path)
    assert state["reason"] == f"database not reachable: {category}"
    assert "db.corp.example" not in ci.state_file().read_text() and "assay_admin" not in state["reason"]
    assert "db.corp.example" in capsys.readouterr().err


def test_redact():
    assert ci.redact("connect postgresql://u:s3cret@h:5432/d failed") == "connect postgresql://u:***@h:5432/d failed"
    assert ci.redact("postgres://u:p%40ss@h/d") == "postgres://u:***@h/d"
    assert ci.redact("nothing here") == "nothing here"


def test_newer_schema_is_throwaway_with_versions(local, remote, tmp_path):
    bundled = migrate.bundled_version()
    with psycopg.connect(remote, autocommit=True) as conn:
        conn.execute("insert into schema_migrations (version, name) values (%s, 'future')", (bundled + 2,))
    state = prepare(env_with(url=remote), tmp_path)
    assert state["mode"] == "throwaway"
    assert f"version {bundled + 2}" in state["reason"] and f"knows up to {bundled}" in state["reason"]


def test_older_schema_is_throwaway_and_not_migrated(local, remote, tmp_path):
    with psycopg.connect(remote, autocommit=True) as conn:
        conn.execute("delete from schema_migrations where version = (select max(version) from schema_migrations)")
    before = migrate.db_version(Database(remote))
    state = prepare(env_with(url=remote), tmp_path)
    assert state["mode"] == "throwaway" and "expects" in state["reason"]
    assert migrate.db_version(Database(remote)) == before


def test_missing_project_is_throwaway(local, remote, tmp_path):
    state = prepare(env_with(url=remote), tmp_path)
    assert state["mode"] == "throwaway" and state["reason"] == "project ACME not in the database"


def test_reachable_with_project_is_knowledge_and_sets_repo_override(qa_home, remote, tmp_path):
    Service.for_local_user(Database.open({"database_url": remote}), "t").create_project("ACME", "Acme", {})
    ws = tmp_path / "ws"
    state = prepare(env_with(url=remote), tmp_path)
    assert state["mode"] == "knowledge" and state["reason"] is None
    cfg = config.load()
    assert cfg["database_url"] == remote and cfg["active_project"] == "ACME"
    assert cfg["repo_paths"] == {REPO: str(ws)}


def test_knowledge_mode_does_not_overwrite_shared_settings(qa_home, remote, tmp_path):
    shared = Service.for_local_user(Database.open({"database_url": remote}), "t")
    shared.create_project("ACME", "Acme", {"tracker": {"type": "youtrack", "access": "mcp",
                                                       "base_url": "https://shared.example.test"}})
    before = shared.get_project("ACME")
    state = prepare(env_with(url=remote), tmp_path)
    assert state["mode"] == "knowledge"
    after = shared.get_project("ACME")
    assert after.settings == before.settings and after.settings_version == before.settings_version
    assert not plugin_config.pending_changes()
    assert state["notes"] == ["shared project has no tracker token alias"]


def test_knowledge_mode_stores_token_under_the_shared_alias(qa_home, remote, tmp_path):
    from assay import secrets

    shared = Service.for_local_user(Database.open({"database_url": remote}), "t")
    shared.create_project("ACME", "Acme", {"tracker": {"type": "youtrack", "access": "api",
                                                       "token_alias": "team-yt"}})
    state = prepare(env_with(url=remote), tmp_path)
    assert "notes" not in state
    assert secrets.provider().get("team-yt") == "perm:abc"
    assert "perm:abc" not in ci.state_file().read_text()


def test_throwaway_clears_a_stale_shared_url(local, tmp_path):
    config.set_value("database_url", "postgresql://u@old.example.test/x")
    prepare(env_with(), tmp_path)
    assert not config.load().get("database_url")


def test_empty_shared_database_is_throwaway_under_ci(local, pg_uri_b, tmp_path, monkeypatch):
    monkeypatch.setenv("ASSAY_CI", "1")
    name = f"ciprep_empty_{next(_counter)}"
    with psycopg.connect(pg_uri_b, autocommit=True) as conn:
        conn.execute(f"create database {name}")
    try:
        state = prepare(env_with(url=make_conninfo(pg_uri_b, dbname=name)), tmp_path)
    finally:
        with psycopg.connect(pg_uri_b, autocommit=True) as conn:
            conn.execute(f"drop database if exists {name} with (force)")
    assert state["mode"] == "throwaway" and "version 0" in state["reason"]


def test_throwaway_writes_repo_into_project(local, tmp_path):
    ws = tmp_path / "ws"
    state = prepare(env_with(), tmp_path)
    settings = local.get_project("ACME").settings
    assert settings["code"]["repos"]["app.js"] == {"path": str(ws), "remote": REPO}
    assert settings["tracker"]["base_url"] == "https://yt.example.test"
    assert config.load()["active_project"] == "ACME" and state["project"] == "ACME"


def test_missing_project_key_fails_naming_variable(local, tmp_path):
    from assay.errors import Invalid

    env = {k: v for k, v in OPTS.items() if "PROJECT_KEY" not in k}
    with pytest.raises(Invalid) as exc:
        prepare(env, tmp_path)
    assert ("project is not set (action input `project`, variable CLAUDE_PLUGIN_OPTION_PROJECT_KEY)"
            in exc.value.message)
    env = {k: v for k, v in OPTS.items() if "TRACKER_URL" not in k}
    with pytest.raises(Invalid) as exc:
        prepare(env, tmp_path)
    assert ("tracker-url is not set (action input `tracker-url`, variable CLAUDE_PLUGIN_OPTION_TRACKER_URL)"
            in exc.value.message)


def test_prepare_creates_the_tmp_dir(local, tmp_path):
    from assay import paths

    prepare(env_with(), tmp_path)
    assert paths.tmp_dir().is_dir()


def test_failed_validation_leaves_a_failed_state_with_the_reason(local, tmp_path):
    env = {k: v for k, v in OPTS.items() if "PROJECT_KEY" not in k}
    with pytest.raises(Exception):
        prepare(env, tmp_path)
    state = json.loads(ci.state_file().read_text())
    assert state["mode"] == "failed" and "PROJECT_KEY" in state["reason"]
    assert (state["repo"], state["pr"], state["head_sha"]) == (REPO, 7, "abc123") and state["started_at"]


def test_state_file_written(local, tmp_path):
    state = prepare(env_with(), tmp_path)
    assert ci.state_file() == config.paths.home() / "ci" / "state.json"
    assert json.loads(ci.state_file().read_text()) == state
    assert set(state) == {"mode", "reason", "project", "repo", "pr", "head_sha", "started_at"}
    assert (state["repo"], state["pr"], state["head_sha"]) == (REPO, 7, "abc123")
    assert state["started_at"].endswith("+00:00") or state["started_at"].endswith("Z")


def test_cli_prepare(local, tmp_path, run_cli, monkeypatch):
    for k, v in env_with().items():
        monkeypatch.setenv(k, v)
    out = run_cli("ci", "prepare", "--workspace", str(tmp_path / "ws"), "--repo", REPO, "--pr", "7",
                  "--head-sha", "abc123")
    assert out["state"]["mode"] == "throwaway" and out["state"]["pr"] == 7


def test_cli_prepare_missing_setting_fails(local, tmp_path, run_cli, monkeypatch):
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_PROJECT_KEY", raising=False)
    out = run_cli("ci", "prepare", "--workspace", str(tmp_path), "--repo", REPO, "--pr", "7",
                  "--head-sha", "abc123", ok=False)
    assert "action input `project`, variable CLAUDE_PLUGIN_OPTION_PROJECT_KEY" in out["error"]["message"]


def test_ci_marker_skips_bootstrap_and_apply(qa_home, monkeypatch):
    monkeypatch.setenv("ASSAY_CI", "1")
    assert plugin_config.bootstrap_needed() is False
    calls = []
    monkeypatch.setattr(plugin_config, "save_options", lambda o: calls.append("save"))
    monkeypatch.setattr(plugin_config, "apply", lambda *a, **k: calls.append("apply"))
    monkeypatch.setattr(plugin_config, "start_bootstrap", lambda: calls.append("bootstrap"))
    monkeypatch.setattr(hooks, "_default_backend", lambda: None)
    hooks.session_start(env=dict(OPTS))
    assert calls == []


def test_real_throwaway_starts_local_database(qa_home, tmp_path):
    state = prepare(env_with(), tmp_path)
    assert state["mode"] == "throwaway"
    assert "database_url" not in config.load() or not config.load()["database_url"]
    assert Service.for_local_user(Database.open(config.load()), "t").get_project("ACME")
