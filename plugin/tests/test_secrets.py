import html
import io
import json
import stat
import urllib.parse

import pytest

from assay import cli, config, paths, secrets
from assay.errors import Invalid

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
    assert secrets.known_values() == ["abcdefgh", "abcd"]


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
