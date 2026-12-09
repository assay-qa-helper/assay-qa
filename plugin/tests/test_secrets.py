import html
import io
import json
import stat
import urllib.parse

import pytest

from assay import cli, config, paths, secrets
from assay.errors import Invalid
from conftest import pass_step, start_video

providers = [secrets.FileProvider]


@pytest.fixture(params=providers)
def prov(request):
    return request.param()


def test_provider_set_get_delete(prov):
    prov.set("yt-main", "tok-12345")
    assert prov.get("yt-main") == "tok-12345"
    prov.delete("yt-main")
    assert prov.get("yt-main") is None
    prov.delete("yt-main")  # deleting a missing alias is fine


def test_provider_aliases_never_values(prov):
    prov.set("b-one", "value-bbbb")
    prov.set("a-two.password", "value-aaaa")
    aliases = prov.aliases()
    assert aliases == ["a-two.password", "b-one"]
    assert "value-aaaa" not in json.dumps(aliases)
    assert "value-bbbb" not in json.dumps(aliases)


def test_provider_missing_is_none(prov):
    assert prov.get("nothing-here") is None


def test_file_provider_env_override(monkeypatch):
    p = secrets.FileProvider()
    p.set("x", "from-file")
    monkeypatch.setenv("ASSAY_SECRET_X", "from-env")
    assert p.get("x") == "from-env"


def test_file_provider_file_mode_0600():
    secrets.FileProvider().set("a", "bbbbbb")
    assert stat.S_IMODE(paths.secrets_file().stat().st_mode) == 0o600


def test_provider_default_is_file():
    assert isinstance(secrets.provider(), secrets.FileProvider)


def test_scrub_replaces_known_values():
    secrets.provider().set("yt", "tok-abcdef")
    out = secrets.scrub("auth tok-abcdef used; again tok-abcdef")
    assert out == "auth [redacted secret] used; again [redacted secret]"
    assert secrets.scrub(None) is None
    assert secrets.scrub("nothing to hide") == "nothing to hide"


def test_scrub_covers_env_values(monkeypatch):
    monkeypatch.setenv("ASSAY_SECRET_ENVONLY", "env-secret-1")
    assert secrets.scrub("x env-secret-1 y") == "x [redacted secret] y"


def test_scrub_ignores_short_values():
    secrets.provider().set("short", "abc")
    assert secrets.known_values() == []
    assert secrets.scrub("abc abc") == "abc abc"


def test_known_values_longest_first_distinct():
    secrets.provider().set("a", "abcd")
    secrets.provider().set("b", "abcdefgh")
    secrets.provider().set("c", "abcd")
    import base64
    got = secrets.known_values()
    assert [v for v in got if len(v) <= 8 and "=" not in v] == ["abcdefgh", "abcd"]
    assert set(got) == {"abcdefgh", "abcd", base64.b64encode(b"abcdefgh").decode(), base64.b64encode(b"abcd").decode()}
    assert got == sorted(got, key=lambda v: (-len(v), v))


def test_scrub_catches_escaped_forms():
    value = "p&ss w0rd<1>"
    secrets.provider().set("pw", value)
    forms = [value, html.escape(value), urllib.parse.quote(value, safe=""),
             urllib.parse.quote_plus(value)]
    for form in forms:
        out = secrets.scrub(f"before {form} after")
        assert out == "before [redacted secret] after", form


def _body(out):
    data = json.loads(out)
    data.pop("ok", None)
    return data


def test_secret_status_and_forget_cli(capsys, monkeypatch):
    value = "s3cret-value-xyz"
    monkeypatch.setattr("sys.stdin", io.StringIO(value + "\n"))
    assert cli.main(["secret", "set", "yt"]) == 0
    capsys.readouterr()

    assert cli.main(["secret", "status", "yt"]) == 0
    out = capsys.readouterr().out
    assert _body(out) == {"alias": "yt", "status": "present"}
    assert value not in out

    assert cli.main(["secret", "list"]) == 0
    out = capsys.readouterr().out
    assert json.loads(out)["aliases"] == ["yt"]
    assert value not in out

    assert cli.main(["secret", "forget", "yt"]) == 0
    out = capsys.readouterr().out
    assert _body(out) == {"alias": "yt", "forgotten": True}

    assert cli.main(["secret", "status", "yt"]) == 0
    assert _body(capsys.readouterr().out) == {"alias": "yt", "status": "missing"}

    assert cli.main(["secret", "forget", "yt"]) == 0
    assert _body(capsys.readouterr().out) == {"alias": "yt", "forgotten": False}


def test_config_secrets_provider_only_file():
    assert config.load()["secrets"] == {"provider": "file"}
    config.set_value("secrets.provider", "file")
    with pytest.raises(Invalid):
        config.set_value("secrets.provider", "keychain")


# --- known values scrubbed from everything a run stores ---

SECRET = "tok-abcdef-123"


@pytest.fixture
def srun(svc, project):
    from assay.models import Step
    svc.add_source("ACME", "document", "Spec", "Owners can share.", "user")
    t = svc.draft_test("ACME", "Scrub", "", [Step("Open", "Page", basis="observed"),
                                             Step("Share", "Shared", basis="observed")])
    svc.approve_test(t.key, 1, accept_observed=True)
    secrets.provider().set("yt", SECRET)
    run = svc.start_run(t.key, 1, "local")
    start_video(svc, run.id)
    return run


def _stored(ev):
    return open(ev.path, "rb").read()


def test_step_actual_scrubbed(svc, srun):
    s = svc.record_step(srun.id, 1, "assertion_failed", f"saw {SECRET}", f"because {SECRET}",
                        expected=f"not {SECRET}")
    assert SECRET not in (s.actual + s.reason + s.expected)
    assert "[redacted secret]" in s.actual and "[redacted secret]" in s.reason and "[redacted secret]" in s.expected


def test_finish_actual_and_observations_scrubbed(svc, srun):
    pass_step(svc, srun.id, 1)
    r = svc.finish_run(srun.id, f"ended with {SECRET}", "fail", [f"obs {SECRET}", "plain"])
    assert SECRET not in r.actual and "[redacted secret]" in r.actual
    assert r.observations == ["obs [redacted secret]", "plain"]


def test_console_evidence_scrubbed(svc, srun, tmp_path):
    f = tmp_path / "console.txt"
    f.write_text(f"log line {SECRET}\n")
    ev = svc.add_evidence(srun.id, f, "console", kind="console")
    assert SECRET.encode() not in _stored(ev) and b"[redacted secret]" in _stored(ev)
    j = tmp_path / "d.json"
    j.write_text(json.dumps({"k": SECRET}))
    ev = svc.add_evidence(srun.id, j, "json")
    assert SECRET.encode() not in _stored(ev)


def test_page_html_text_node_scrubbed(svc, srun, tmp_path):
    f = tmp_path / "page.html"
    f.write_text(f"<html><body><p>your key is {SECRET}</p></body></html>")
    ev = svc.add_evidence(srun.id, f, "page", kind="page_html")
    data = _stored(ev)
    assert SECRET.encode() not in data and b"[redacted secret]" in data


def test_binary_evidence_untouched(svc, srun, tmp_path):
    import hashlib
    png = b"\x89PNG\r\n\x1a\n" + SECRET.encode() + b"\x00\x01"
    f = tmp_path / "shot.png"
    f.write_bytes(png)
    ev = svc.add_evidence(srun.id, f, "shot")
    assert ev.sha256 == hashlib.sha256(png).hexdigest() and _stored(ev) == png


def test_scrub_accepts_precomputed_values():
    assert secrets.scrub("a abcd b", values=["abcd"]) == "a [redacted secret] b"
    assert secrets.scrub("a abcd b", values=[]) == "a abcd b"


def test_scrub_covers_base64_and_basic_auth_forms():
    import base64
    secrets.provider().set("acct.username", "alice@example.com")
    secrets.provider().set("acct.password", "p4ss-Word-99")
    secrets.provider().set("tok", "tok-abcdef-123")
    basic = base64.b64encode(b"alice@example.com:p4ss-Word-99").decode()
    forms = [base64.b64encode(b"p4ss-Word-99").decode(), base64.b64encode(b"tok-abcdef-123").decode(), basic]
    for form in forms:
        assert secrets.scrub(f"Authorization: Basic {form}") == "Authorization: Basic [redacted secret]", form
    assert basic in secrets.known_values()


def test_scrub_covers_json_escaped_and_text_node_html_forms():
    value = 'pa"ss\\w<&>\'rd'
    secrets.provider().set("pw", value)
    forms = [json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1], html.escape(value, quote=True),
             html.escape(value, quote=False)]
    for form in forms:
        assert secrets.scrub(f"x {form} y") == "x [redacted secret] y", form


def test_secret_status_works_without_database(capsys, monkeypatch):
    from assay.cli import config as cli_config
    from assay.errors import Unavailable

    def _down():
        raise Unavailable("database unreachable: connection refused; run /assay:setup")

    config.set_value("active_project", "ACME")
    monkeypatch.setattr(cli_config, "backend", _down)
    secrets.provider().set("database-password", "db-pass-123")
    assert cli.main(["secret", "status", "database-password"]) == 0
    out = capsys.readouterr().out
    body = _body(out)
    assert body["alias"] == "database-password" and body["status"] == "present"
    assert "not reachable" in body["note"]
    assert "db-pass-123" not in out
    assert cli.main(["secret", "status", "nothing"]) == 0
    assert _body(capsys.readouterr().out)["status"] == "missing"
