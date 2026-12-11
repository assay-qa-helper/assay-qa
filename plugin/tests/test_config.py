import io
import json
import stat

import pytest

from assay import cli, config, paths
from assay.errors import Invalid


def test_defaults_when_missing():
    cfg = config.load()
    assert cfg == {
        "mode": "solo",
        "user": {"name": None, "email": None},
        "active_project": None,
        "browser_driver": None,
        "database_url": None,
        "database_previous": None,
        "secrets": {"provider": "file"},
        "repo_paths": {},
        "environment_rules": {},
        "machines": {},
        "machine_for": {},
    }


def test_set_nested_value_roundtrip():
    config.set_value("user.name", "Dana")
    config.set_value("browser_driver", "cli")
    cfg = config.load()
    assert cfg["user"]["name"] == "Dana"
    assert cfg["browser_driver"] == "cli"


def test_unknown_key_and_bad_driver_rejected():
    with pytest.raises(Invalid):
        config.set_value("colour", "blue")
    with pytest.raises(Invalid):
        config.set_value("browser_driver", "selenium")


def test_secret_env_overrides_file(monkeypatch):
    config.set_secret("youtrack-main", "from-file")
    assert config.secret("youtrack-main") == "from-file"
    monkeypatch.setenv("ASSAY_SECRET_YOUTRACK_MAIN", "from-env")
    assert config.secret("youtrack-main") == "from-env"
    assert config.secret("nope") is None


def test_secrets_file_mode_0600():
    config.set_secret("a", "b")
    mode = stat.S_IMODE(paths.secrets_file().stat().st_mode)
    assert mode == 0o600


def test_secret_list_never_prints_values(capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("s3cret-value\n"))
    assert cli.main(["secret", "set", "yt"]) == 0
    out = capsys.readouterr().out
    assert "s3cret-value" not in out
    assert cli.main(["secret", "list"]) == 0
    out = capsys.readouterr().out
    assert json.loads(out)["aliases"] == ["yt"]
    assert "s3cret-value" not in out
    assert config.secret("yt") == "s3cret-value"


def test_database_password_goes_to_secrets_not_config():
    config.set_value("database_url", "postgresql://qa:p%40ss w0rd@db.example.test:5432/assay?sslmode=require")
    raw = paths.config_file().read_text(encoding="utf-8")
    assert "p%40ss" not in raw and "w0rd" not in raw
    assert config.load()["database_url"] == "postgresql://qa@db.example.test:5432/assay?sslmode=require"
    assert config.secret(config.DB_PASSWORD_ALIAS) == "p@ss w0rd"


def test_database_password_in_query_or_keyword_form_is_moved_too():
    config.set_value("database_url", "postgresql://qa@db.example.test/assay?password=hunter2&sslmode=require")
    assert "hunter2" not in paths.config_file().read_text(encoding="utf-8")
    assert config.secret(config.DB_PASSWORD_ALIAS) == "hunter2"
    config.set_value("database_url", "host=db.example.test user=qa password=kw-secret dbname=assay")
    assert "kw-secret" not in paths.config_file().read_text(encoding="utf-8")
    assert config.secret(config.DB_PASSWORD_ALIAS) == "kw-secret"


def test_database_url_without_password_keeps_secret_and_clearing_removes_it():
    config.set_value("database_url", "postgresql://qa:one@db.example.test/assay")
    config.set_value("database_url", "postgresql://qa@db.example.test/assay")
    assert config.secret(config.DB_PASSWORD_ALIAS) == "one"
    config.set_value("database_url", "")
    assert config.secret(config.DB_PASSWORD_ALIAS) is None


def test_old_config_with_password_is_migrated_on_load():
    paths.config_file().parent.mkdir(parents=True, exist_ok=True)
    paths.config_file().write_text("database_url: postgresql://qa:legacy@db.example.test/assay\n", encoding="utf-8")
    assert config.load()["database_url"] == "postgresql://qa@db.example.test/assay"
    assert "legacy" not in paths.config_file().read_text(encoding="utf-8")
    assert config.secret(config.DB_PASSWORD_ALIAS) == "legacy"


def test_database_password_is_passed_separately(monkeypatch):
    from assay.storage import db as dbmod

    seen = {}

    def fake_connect(uri, **kw):
        seen.update(uri=uri, **kw)
        raise dbmod.psycopg.OperationalError("stop")

    monkeypatch.setattr(dbmod.psycopg, "connect", fake_connect)
    config.set_secret(config.DB_PASSWORD_ALIAS, "pw")
    d = dbmod.Database("postgresql://qa@db.example.test/assay", password=config.secret(config.DB_PASSWORD_ALIAS))
    with pytest.raises(Exception):
        with d.connect():
            pass
    assert seen["uri"] == "postgresql://qa@db.example.test/assay" and seen["password"] == "pw"


def test_agent_model_settings():
    config.set_value("agents.explorer.model", "opus")
    assert config.load()["agents"]["explorer"]["model"] == "opus"
    with pytest.raises(Invalid):
        config.set_value("agents.explorer.model", "gpt-4")
    config.set_value("agents.explorer.effort", "low")
    config.set_value("agents.explorer.effort", None)
    assert config.load()["agents"]["explorer"]["effort"] is None


def test_agents_stale_hours_positive_number():
    assert config.set_value("agents.stale_hours", "2.5")["agents"]["stale_hours"] == 2.5
    from assay.service.agent_runs import stale_hours

    assert stale_hours() == 2.5
    for bad in ("0", "-1", "abc", "nan", "inf"):
        with pytest.raises(Invalid):
            config.set_value("agents.stale_hours", bad)
    assert config.load()["agents"]["stale_hours"] == 2.5
