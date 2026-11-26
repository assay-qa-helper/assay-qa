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
