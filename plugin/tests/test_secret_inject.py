import json
import stat

import pytest

from assay import cli, secrets
from assay.errors import Invalid

VALUE = "s3cret-Value-42"


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    """A fake playwright-cli on PATH: writes argv to a file, echoes argv to stderr when asked, exits $FAKE_EXIT."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    argv_file = tmp_path / "argv.txt"
    script = bindir / "playwright-cli"
    script.write_text(
        '#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a" >> "' + str(argv_file) + '"; done\n'
        'if [ -n "$FAKE_ECHO" ]; then echo "$@" >&2; echo "$@"; fi\n'
        'exit ${FAKE_EXIT:-0}\n')
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    return argv_file


@pytest.fixture(autouse=True)
def registered(run_cli, project, svc):
    """Credentials registered in the active project: paypal-test-account (login), tok (api_token), blob (other)."""
    run_cli("project", "use", "ACME")
    svc.add_credential("ACME", "paypal-test-account", "login")
    svc.add_credential("ACME", "tok", "api_token")
    svc.add_credential("ACME", "blob", "other")


def _run(capsys, *argv):
    code = cli.main(list(argv))
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def test_fill_calls_playwright_with_value_never_prints_it(fake_cli, capsys):
    secrets.provider().set("paypal-test-account.password", VALUE)
    code, out, err = _run(capsys, "secret", "fill", "paypal-test-account", "--field", "password",
                          "--target", "e12", "--session", "s1")
    assert code == 0
    assert fake_cli.read_text().split("\n")[:5] == ["-s=s1", "fill", "e12", "--", VALUE]
    assert VALUE not in out and VALUE not in err
    assert json.loads(out) == {"ok": True, "alias": "paypal-test-account", "field": "password",
                               "target": "e12", "filled": True}


def test_fill_value_starting_with_dash_follows_double_dash(fake_cli, capsys):
    secrets.provider().set("tok.token", "-Xy9-leading-dash")
    code, out, _ = _run(capsys, "secret", "fill", "tok", "--field", "token", "--target", "e1", "--session", "s1")
    assert code == 0
    argv = fake_cli.read_text().split("\n")
    assert argv.index("--") < argv.index("-Xy9-leading-dash")


def test_fill_single_field_credential_needs_no_field_flag(fake_cli, capsys):
    secrets.provider().set("tok.token", VALUE)
    code, out, _ = _run(capsys, "secret", "fill", "tok", "--target", "e1", "--session", "s1")
    assert code == 0 and json.loads(out)["field"] == "token"


def test_fill_failure_never_echoes_value(fake_cli, capsys, monkeypatch):
    secrets.provider().set("tok.token", VALUE)
    monkeypatch.setenv("FAKE_EXIT", "1")
    monkeypatch.setenv("FAKE_ECHO", "1")
    code, out, err = _run(capsys, "secret", "fill", "tok", "--target", "e1", "--session", "s1")
    assert code == 1
    assert VALUE not in out and VALUE not in err
    assert json.loads(out)["ok"] is False
    assert "exit 1" in json.loads(out)["error"]["message"]


def test_fill_missing_value_code(fake_cli, capsys):
    code, out, _ = _run(capsys, "secret", "fill", "paypal-test-account", "--field", "password", "--target", "e1",
                        "--session", "s1")
    assert code == 1
    err = json.loads(out)["error"]
    assert err["code"] == "missing_credential"
    assert "`paypal-test-account.password` is not set on this machine" in err["message"]
    assert "--status missing_prerequisite --credential paypal-test-account" in err["message"]
    assert not fake_cli.exists()


@pytest.mark.parametrize("alias", ["database-password", "youtrack", "nope"])
def test_fill_refuses_unregistered_alias_without_leaking_value(fake_cli, capsys, alias):
    secrets.provider().set(alias, VALUE)
    code, out, err = _run(capsys, "secret", "fill", alias, "--target", "e1", "--session", "s1")
    assert code == 1
    body = json.loads(out)
    assert body["error"]["code"] == "invalid"
    assert alias in body["error"]["message"]
    assert VALUE not in out and VALUE not in err
    assert not fake_cli.exists()


@pytest.mark.parametrize("alias", ["database-password", "youtrack"])
def test_env_refuses_unregistered_alias_without_leaking_value(capsys, alias):
    secrets.provider().set(alias, VALUE)
    code, out, err = _run(capsys, "secret", "env", alias, "--", "sh", "-c", "echo $DATABASE_PASSWORD")
    assert code == 1
    body = json.loads(out)
    assert body["error"]["code"] == "invalid"
    assert alias in body["error"]["message"]
    assert VALUE not in out and VALUE not in err


def test_fill_refuses_field_the_credential_lacks(fake_cli, capsys):
    secrets.provider().set("tok.other", VALUE)
    code, out, _ = _run(capsys, "secret", "fill", "tok", "--field", "other", "--target", "e1", "--session", "s1")
    assert code == 1 and json.loads(out)["error"]["code"] == "invalid"
    assert VALUE not in out


def test_env_sets_named_vars_and_scrubs_output(capsys):
    secrets.provider().set("paypal-test-account.username", "someone-user")
    secrets.provider().set("paypal-test-account.password", VALUE)
    code, out, err = _run(capsys, "secret", "env", "paypal-test-account", "--",
                          "sh", "-c", "echo $PAYPAL_TEST_ACCOUNT_PASSWORD")
    assert code == 0
    body = json.loads(out)
    assert body["stdout"].strip() == "[redacted secret]"
    assert body["exit_code"] == 0
    assert VALUE not in out and VALUE not in err


def test_env_single_field_variable_and_stderr_scrubbed(capsys):
    secrets.provider().set("blob.value", VALUE)
    code, out, _ = _run(capsys, "secret", "env", "blob", "--", "sh", "-c", "echo $BLOB_VALUE >&2")
    body = json.loads(out)
    assert body["variables"] == ["BLOB_VALUE"]
    assert VALUE not in out and "[redacted secret]" in body["stderr"]


def test_env_scrubs_basic_auth_header_form(capsys):
    secrets.provider().set("paypal-test-account.username", "alice@example.com")
    secrets.provider().set("paypal-test-account.password", VALUE)
    code, out, _ = _run(capsys, "secret", "env", "paypal-test-account", "--", "sh", "-c",
                        'printf "%s:%s" "$PAYPAL_TEST_ACCOUNT_USERNAME" "$PAYPAL_TEST_ACCOUNT_PASSWORD" | base64')
    body = json.loads(out)
    assert body["stdout"].strip() == "[redacted secret]"


def test_env_propagates_exit_code(capsys):
    secrets.provider().set("tok.token", VALUE)
    code, out, _ = _run(capsys, "secret", "env", "tok", "--", "sh", "-c", "exit 3")
    assert code == 0
    assert json.loads(out)["exit_code"] == 3


def test_env_missing_alias(capsys):
    code, out, _ = _run(capsys, "secret", "env", "tok", "--", "true")
    assert code == 1
    assert json.loads(out)["error"]["code"] == "missing_credential"


def test_env_requires_command(capsys):
    secrets.provider().set("tok.token", VALUE)
    code, out, _ = _run(capsys, "secret", "env", "tok")
    assert code == 1
    with pytest.raises(Invalid):
        from assay import secret_inject
        secret_inject.run_with_env("tok", ["token"], [])


def test_env_child_gets_no_assay_secret_variables_and_times_out(monkeypatch):
    from assay import secret_inject
    secrets.provider().set("tok.token", VALUE)
    monkeypatch.setenv("ASSAY_SECRET_OTHER", "other-secret-value")
    out = secret_inject.run_with_env("tok", ["token"], ["sh", "-c", "env | grep -c '^ASSAY_SECRET_' || true"])
    assert out["stdout"].strip() == "0"
    monkeypatch.setattr(secret_inject, "TIMEOUT", 1)
    with pytest.raises(Invalid, match="timed out"):
        secret_inject.run_with_env("tok", ["token"], ["sleep", "5"])


TOTP_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"


def test_fill_totp_types_current_code(svc, fake_cli, capsys, monkeypatch):
    svc.add_credential("ACME", "editor", "login_totp")
    secrets.provider().set("editor.totp", TOTP_SECRET)
    monkeypatch.setattr("time.time", lambda: 59)
    code, out, err = _run(capsys, "secret", "fill", "editor", "--field", "totp", "--target", "e7", "--session", "s1")
    assert code == 0
    assert fake_cli.read_text().split("\n")[:5] == ["-s=s1", "fill", "e7", "--", "287082"]
    assert TOTP_SECRET not in out and TOTP_SECRET not in err


def test_secret_code_prints_code_never_secret(svc, capsys, monkeypatch):
    svc.add_credential("ACME", "editor", "login_totp")
    secrets.provider().set("editor.totp", TOTP_SECRET)
    monkeypatch.setattr("time.time", lambda: 59)
    code, out, _ = _run(capsys, "secret", "code", "editor")
    assert code == 0
    data = json.loads(out)
    assert data["code"] == "287082" and data["alias"] == "editor"
    assert data["valid_for_seconds"] == 1
    assert TOTP_SECRET not in out


def test_secret_code_needs_totp_field(capsys):
    secrets.provider().set("paypal-test-account.password", VALUE)
    code, out, _ = _run(capsys, "secret", "code", "paypal-test-account")
    assert code != 0 and VALUE not in out


def test_bad_totp_secret_names_alias_never_value(svc, capsys):
    svc.add_credential("ACME", "editor", "login_totp")
    secrets.provider().set("editor.totp", "not!base32!secret")
    code, out, _ = _run(capsys, "secret", "code", "editor")
    assert code != 0
    err = json.loads(out)["error"]
    assert err["code"] == "bad_totp_secret" and "editor.totp" in err["message"]
    assert "not!base32!secret" not in out


def test_fill_windows_bypasses_cmd_shim(tmp_path, monkeypatch):
    """cmd.exe re-parses a .cmd shim's arguments (% ^ & | < > "): a secret goes to node and the CLI's js directly."""
    import subprocess as sp

    from assay import procs, secret_inject
    from tests.test_procs import _shim_dir

    d = _shim_dir(tmp_path)
    monkeypatch.setattr(procs, "IS_WINDOWS", True)
    monkeypatch.setenv("PATH", str(d))
    value = '%PATH% & echo ^"x'
    monkeypatch.setattr(secret_inject, "value_for", lambda alias, field: value)
    seen = []
    monkeypatch.setattr(sp, "run", lambda argv, **k: seen.append(argv) or sp.CompletedProcess(argv, 0, b"", b""))
    secret_inject.fill("acme", "password", "e5", "s1", ["password"])
    argv = seen[0]
    assert argv[:2] == [str(d / "node.exe"), str(d / "node_modules" / "@playwright" / "cli" / "cli.js")]
    assert argv[-1] == value and not any(a.endswith(".cmd") for a in argv)


def test_fill_windows_unresolvable_cli_refused(tmp_path, monkeypatch):
    from assay import procs, secret_inject
    from assay.errors import Invalid

    from tests.test_procs import _shim_dir

    monkeypatch.setattr(procs, "IS_WINDOWS", True)
    monkeypatch.setenv("PATH", str(_shim_dir(tmp_path, text="@ECHO off\r\nunknown layout %*\r\n")))
    monkeypatch.setattr(secret_inject, "value_for", lambda alias, field: "x")
    with pytest.raises(Invalid) as exc:
        secret_inject.fill("acme", "password", "e5", "s1", ["password"])
    assert "cannot call safely on Windows" in exc.value.message
