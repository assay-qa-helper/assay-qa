"""The Playwright MCP secrets file: credential fields as NAME=value lines Playwright MCP reads at its start."""
import os
import stat
import sys

import pytest

from assay import config, mcp_secrets


def _parse(text):
    return mcp_secrets.parse(text)


def test_holds_credential_fields_not_tokens_or_authenticator_keys():
    config.set_secret("acme.username", "olivia@acme.test")
    config.set_secret("acme.password", "demo")
    config.set_secret("acme.totp", "JBSWY3DPEHPK3PXP")
    config.set_secret("jira", "tracker-token")
    config.set_secret("database-password", "pg")
    data = _parse(mcp_secrets.path().read_text(encoding="utf-8"))
    assert data == {"ASSAY_SECRET_ACME_USERNAME": "olivia@acme.test", "ASSAY_SECRET_ACME_PASSWORD": "demo"}


@pytest.mark.parametrize("value", [
    'a%PATH%&echo ^"x', "it's", "back`tick", "both ' and `", "mixed '\"`", "trailing\\", "x\\'y", "#hash", " pad ",
    "lit\\nnot newline", "ünïcode ✓", "a=b", "$HOME",
])
def test_values_read_back_exactly(value):
    config.set_secret("acme.password", value)
    assert _parse(mcp_secrets.path().read_text(encoding="utf-8")) == {"ASSAY_SECRET_ACME_PASSWORD": value}


def test_a_value_it_cannot_write_is_left_out_and_named():
    config.set_secret("acme.password", "it's `a` \"#\" mix")  # every quote and a #: dotenv cannot carry it
    assert _parse(mcp_secrets.path().read_text(encoding="utf-8")) == {}
    assert mcp_secrets.write()["skipped"] == ["acme.password"]


def test_forgetting_a_secret_removes_it():
    config.set_secret("acme.password", "demo")
    config.delete_secret("acme.password")
    assert _parse(mcp_secrets.path().read_text(encoding="utf-8")) == {}


def test_file_always_exists_and_is_private():
    out = mcp_secrets.write()
    p = mcp_secrets.path()
    assert out["path"] == str(p) and p.exists() and p.read_text() == ""
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(p).st_mode) == 0o600


def test_name_of():
    assert mcp_secrets.name_of("acme-prod", "password") == "ASSAY_SECRET_ACME_PROD_PASSWORD"


def test_configured_reads_the_environment(monkeypatch):
    mcp_secrets.write()
    monkeypatch.delenv(mcp_secrets.ENV, raising=False)
    assert mcp_secrets.configured() is False
    monkeypatch.setenv(mcp_secrets.ENV, str(mcp_secrets.path()))
    assert mcp_secrets.configured() is True
    monkeypatch.setenv(mcp_secrets.ENV, "/elsewhere/file.env")
    assert mcp_secrets.configured() is False


@pytest.fixture
def acme_login(run_cli, project):
    run_cli("project", "use", "ACME")
    run_cli("credential", "add", "acme", "--type", "login_totp")
    config.set_secret("acme.password", "demo")


def test_secret_name_gives_the_name_to_type_never_the_value(run_cli, acme_login, monkeypatch):
    monkeypatch.setenv(mcp_secrets.ENV, str(mcp_secrets.path()))
    out = run_cli("secret", "name", "acme", "--field", "password")
    assert out["name"] == "ASSAY_SECRET_ACME_PASSWORD" and "demo" not in str(out) and "note" not in out


def test_secret_name_refuses_what_is_not_in_the_file(run_cli, acme_login):
    assert "authenticator" in run_cli("secret", "name", "acme", "--field", "totp", ok=False)["error"]["message"]
    assert "not stored" in run_cli("secret", "name", "acme", "--field", "username", ok=False)["error"]["message"]
    assert "not a credential" in run_cli("secret", "name", "jira", ok=False)["error"]["message"]


def test_secret_name_says_when_the_mcp_cannot_see_the_file(run_cli, acme_login, monkeypatch):
    monkeypatch.delenv(mcp_secrets.ENV, raising=False)
    assert "/assay:setup" in run_cli("secret", "name", "acme", "--field", "password")["note"]


def test_secret_set_reminds_to_reconnect_the_mcp(run_cli, monkeypatch):
    import io
    monkeypatch.setenv(mcp_secrets.ENV, str(mcp_secrets.path()))
    monkeypatch.setattr("sys.stdin", io.StringIO("demo\n"))
    out = run_cli("secret", "set", "acme.password")
    assert "/mcp" in out["playwright_mcp"]
    monkeypatch.setattr("sys.stdin", io.StringIO("tok\n"))
    assert "playwright_mcp" not in run_cli("secret", "set", "jira")  # not a credential field: the MCP never sees it


def test_setup_check_says_how_to_let_the_mcp_driver_log_in(run_cli, project, monkeypatch):
    run_cli("project", "use", "ACME")
    run_cli("config", "set", "browser_driver", "mcp")
    monkeypatch.delenv(mcp_secrets.ENV, raising=False)
    mcp_secrets.path().unlink(missing_ok=True)
    out = run_cli("setup", "check")
    assert out["playwright_mcp_secrets"] == "not_configured" and mcp_secrets.path().exists()  # exists before the env
    hint = next(h for h in out["hints"] if h.startswith("playwright_mcp"))
    assert mcp_secrets.ENV in hint and mcp_secrets.path().as_posix() in hint and "settings.json" in hint
    monkeypatch.setenv(mcp_secrets.ENV, str(mcp_secrets.path()))
    out = run_cli("setup", "check")
    assert out["playwright_mcp_secrets"] == "ok" and not any(h.startswith("playwright_mcp") for h in out["hints"])


def test_setup_check_is_silent_about_it_for_the_cli_driver(run_cli, project):
    run_cli("project", "use", "ACME")
    run_cli("config", "set", "browser_driver", "cli")
    assert "playwright_mcp_secrets" not in run_cli("setup", "check")


def test_session_start_creates_the_file(monkeypatch):
    from assay import hooks, plugin_config
    monkeypatch.setattr(plugin_config, "bootstrap_needed", lambda: True)
    monkeypatch.setattr(plugin_config, "last_failure", lambda: None)
    monkeypatch.setattr(plugin_config, "start_bootstrap", lambda: "installing")
    hooks.session_start(env={})
    assert mcp_secrets.path().exists()
