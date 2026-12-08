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


def _run(capsys, *argv):
    code = cli.main(list(argv))
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def test_fill_calls_playwright_with_value_never_prints_it(fake_cli, capsys):
    secrets.provider().set("paypal-test-account.password", VALUE)
    code, out, err = _run(capsys, "secret", "fill", "paypal-test-account", "--field", "password",
                          "--target", "e12", "--session", "s1")
    assert code == 0
    assert fake_cli.read_text().split("\n")[:4] == ["-s=s1", "fill", "e12", VALUE]
    assert VALUE not in out and VALUE not in err
    assert json.loads(out) == {"ok": True, "alias": "paypal-test-account", "field": "password",
                               "target": "e12", "filled": True}


def test_fill_failure_never_echoes_value(fake_cli, capsys, monkeypatch):
    secrets.provider().set("tok", VALUE)
    monkeypatch.setenv("FAKE_EXIT", "1")
    monkeypatch.setenv("FAKE_ECHO", "1")
    code, out, err = _run(capsys, "secret", "fill", "tok", "--target", "e1", "--session", "s1")
    assert code == 1
    assert VALUE not in out and VALUE not in err
    assert json.loads(out)["ok"] is False
    assert "exit 1" in json.loads(out)["error"]["message"]


def test_fill_missing_value_code(fake_cli, capsys):
    code, out, _ = _run(capsys, "secret", "fill", "nope", "--field", "password", "--target", "e1",
                        "--session", "s1")
    assert code == 1
    err = json.loads(out)["error"]
    assert err["code"] == "missing_credential"
    assert "`nope.password` is not set on this machine" in err["message"]
    assert "--status missing_prerequisite --credential nope" in err["message"]
    assert not fake_cli.exists()


def test_env_sets_named_vars_and_scrubs_output(capsys):
    secrets.provider().set("paypal-test-account.password", VALUE)
    code, out, err = _run(capsys, "secret", "env", "paypal-test-account", "--",
                          "sh", "-c", "echo $PAYPAL_TEST_ACCOUNT_PASSWORD")
    assert code == 0
    body = json.loads(out)
    assert body["stdout"].strip() == "[redacted secret]"
    assert body["exit_code"] == 0
    assert VALUE not in out and VALUE not in err


def test_env_plain_alias_variable_and_stderr_scrubbed(capsys):
    secrets.provider().set("database-password", VALUE)
    code, out, _ = _run(capsys, "secret", "env", "database-password", "--",
                        "sh", "-c", "echo $DATABASE_PASSWORD >&2")
    body = json.loads(out)
    assert body["variables"] == ["DATABASE_PASSWORD"]
    assert VALUE not in out and "[redacted secret]" in body["stderr"]


def test_env_propagates_exit_code(capsys):
    secrets.provider().set("tok", VALUE)
    code, out, _ = _run(capsys, "secret", "env", "tok", "--", "sh", "-c", "exit 3")
    assert code == 0
    assert json.loads(out)["exit_code"] == 3


def test_env_missing_alias(capsys):
    code, out, _ = _run(capsys, "secret", "env", "nope", "--", "true")
    assert code == 1
    assert json.loads(out)["error"]["code"] == "missing_credential"


def test_env_requires_command(capsys):
    secrets.provider().set("tok", VALUE)
    code, out, _ = _run(capsys, "secret", "env", "tok")
    assert code == 1
    with pytest.raises(Invalid):
        from assay import secret_inject
        secret_inject.run_with_env("tok", [])


def test_env_child_gets_no_assay_secret_variables_and_times_out(monkeypatch):
    from assay import secret_inject
    secrets.provider().set("tok", VALUE)
    monkeypatch.setenv("ASSAY_SECRET_OTHER", "other-secret-value")
    out = secret_inject.run_with_env("tok", ["sh", "-c", "env | grep -c '^ASSAY_SECRET_' || true"])
    assert out["stdout"].strip() == "0"
    monkeypatch.setattr(secret_inject, "TIMEOUT", 1)
    with pytest.raises(Invalid, match="timed out"):
        secret_inject.run_with_env("tok", ["sleep", "5"])
