import io
import json

import pytest

from assay import cli, config, secrets
from conftest import start_video
from assay.errors import Conflict, Invalid
from assay.models import Step
from assay.storage import migrate

from test_storage import _fresh_schema, _seed_pre_0015


def _set_secret(monkeypatch, capsys, key, value):
    monkeypatch.setattr("sys.stdin", io.StringIO(value + "\n"))
    assert cli.main(["secret", "set", key]) == 0
    capsys.readouterr()


def test_0019_credentials_type_checked(db):
    import psycopg
    _fresh_schema(db, 18)
    uid, pids = _seed_pre_0015(db)
    migrate.apply(db)
    with db.connect() as conn:
        conn.execute("insert into credentials (project_id, alias, type, fields, created_by) "
                     "values (%s, 'a', 'login', '{username,password}', %s)", (pids["ACME"], uid))
    with db.connect() as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("insert into credentials (project_id, alias, type, fields, created_by) "
                     "values (%s, 'b', 'password', '{x}', %s)", (pids["ACME"], uid))


@pytest.mark.parametrize("type_,fields", [
    ("login", ["username", "password"]), ("api_token", ["token"]), ("api_key", ["key"]),
    ("oauth_client", ["client_id", "client_secret"]), ("other", ["value"])])
def test_add_credential_default_fields_by_type(svc, project, type_, fields):
    c = svc.add_credential("ACME", "cred-1", type_)
    assert c.fields == fields
    assert c.set_here == {f: False for f in fields}
    assert c.created_by == "tester"


def test_add_credential_validation(svc, project):
    svc.add_credential("ACME", "cred-1", "login")
    with pytest.raises(Conflict):
        svc.add_credential("ACME", "cred-1", "login")
    with pytest.raises(Invalid, match="alias"):
        svc.add_credential("ACME", "bad.alias", "login")
    with pytest.raises(Invalid, match="type"):
        svc.add_credential("ACME", "c2", "password")
    with pytest.raises(Invalid, match="field"):
        svc.add_credential("ACME", "c3", "login", fields=["Bad Field"])
    assert svc.add_credential("ACME", "c4", "login", fields=["user", "pass"]).fields == ["user", "pass"]


def test_add_credential_refuses_secret_in_description(svc, project):
    secrets.provider().set("other", "hunter2-value")
    with pytest.raises(Invalid, match="stored secret value") as exc:
        svc.add_credential("ACME", "c1", "login", description="password is hunter2-value")
    assert "hunter2-value" not in str(exc.value)
    with pytest.raises(Invalid, match="stored secret value"):
        svc.add_credential("ACME", "c1", "login", purpose="use hunter2-value")
    assert svc.list_credentials("ACME") == []


def test_list_marks_set_here_per_field(svc, project):
    svc.add_credential("ACME", "paypal", "login", "PayPal sandbox", "checkout tests")
    secrets.provider().set("paypal.username", "someone@example.com")
    (c,) = svc.list_credentials("ACME")
    assert c.set_here == {"username": True, "password": False}
    assert (c.description, c.purpose) == ("PayPal sandbox", "checkout tests")


def test_remove_keeps_local_values(svc, project):
    svc.add_credential("ACME", "paypal", "login")
    secrets.provider().set("paypal.username", "someone@example.com")
    svc.remove_credential("ACME", "paypal")
    assert svc.list_credentials("ACME") == []
    assert secrets.provider().get("paypal.username") == "someone@example.com"
    with pytest.raises(Exception):
        svc.remove_credential("ACME", "paypal")


@pytest.fixture
def agent_run(svc, project):
    src = svc.add_source("ACME", "document", "Spec", "Owners can share a notebook.", "user")
    k = svc.propose_knowledge("ACME", "domain_rule", "Owner shares", "b", [])
    t = svc.draft_test("ACME", "Owner shares", "", [
        Step("Share", "Shared", basis="rule", citation=f"{src.id}::Owners can share")],
        knowledge_revision_ids=[k.id])
    svc.approve_test(t.key, 1, accept_observed=True)
    s = svc.open_session("ACME", "ACME-1", "A", "execution")
    ar = svc.start_agent_run("ACME", "test-executor", "ACME-T1", None, s.key, None)
    return t.key, s.key, ar.id


def test_session_show_needs_credentials(run_cli, svc, agent_run, monkeypatch, capsys):
    test_key, session_key, ar_id = agent_run
    run = run_cli("run", "start", test_key, "--version", 1, "--env", "qa", "--agent-run", ar_id)["run"]
    run_cli("run", "video", run["id"], "started")
    run_cli("run", "step", run["id"], 1, "--status", "missing_prerequisite", "--credential", "paypal_test_account")
    assert run_cli("session", "show", session_key)["needs_credentials"] == ["paypal_test_account"]
    _set_secret(monkeypatch, capsys, "paypal_test_account.username", "someone@example.com")
    assert run_cli("session", "show", session_key)["needs_credentials"] == ["paypal_test_account"]
    _set_secret(monkeypatch, capsys, "paypal_test_account.password", "pw-123456")
    assert run_cli("session", "show", session_key)["needs_credentials"] == []


def test_missing_credentials_uses_registered_fields(svc, agent_run):
    test_key, session_key, ar_id = agent_run
    svc.add_credential("ACME", "tok", "api_token")
    run = svc.start_run(test_key, 1, "qa", agent_run_id=ar_id)
    start_video(svc, run.id)
    svc.record_step(run.id, 1, "missing_prerequisite", credential_alias="tok")
    assert svc.missing_credentials(session_key) == ["tok"]
    secrets.provider().set("tok.token", "abcdef123")
    assert svc.missing_credentials(session_key, "ACME") == []


def test_cli_credential_flow(run_cli, project, monkeypatch, capsys):
    out = run_cli("credential", "add", "paypal", "--type", "login", "--description", "PayPal sandbox",
                  "--purpose", "checkout", "--project", "ACME")
    assert out["credential"]["fields"] == ["username", "password"]
    run_cli("credential", "add", "svc", "--type", "other", "--field", "blob", "--field", "extra",
            "--project", "ACME")
    run_cli("credential", "add", "paypal", "--type", "login", "--project", "ACME", ok=False)
    _set_secret(monkeypatch, capsys, "paypal.username", "someone@example.com")
    rows = {c["alias"]: c for c in run_cli("credential", "list", "--project", "ACME")["credentials"]}
    assert rows["paypal"]["set_here"] == {"username": True, "password": False}
    assert rows["paypal"]["set_commands"] == ["! assay secret set paypal.password"]
    assert rows["svc"]["set_commands"] == ["! assay secret set svc.blob", "! assay secret set svc.extra"]
    st = run_cli("secret", "status", "paypal", "--project", "ACME")
    assert st["fields"] == {"username": "present", "password": "missing"}
    assert st["status"] == "missing"
    assert "someone@example.com" not in json.dumps(st)
    assert run_cli("credential", "remove", "paypal", "--project", "ACME")["removed"] == "paypal"
    assert [c["alias"] for c in run_cli("credential", "list", "--project", "ACME")["credentials"]] == ["svc"]
    assert secrets.provider().get("paypal.username") == "someone@example.com"
    assert config.load()  # config untouched


def test_secret_forget_env_only_is_not_forgotten(run_cli, monkeypatch, capsys):
    monkeypatch.setenv("ASSAY_SECRET_ENVONLY", "env-secret-1")
    assert cli.main(["secret", "forget", "envonly"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["forgotten"] is False


def test_known_values_include_file_value_under_env_override(monkeypatch):
    secrets.provider().set("x", "from-file-1")
    monkeypatch.setenv("ASSAY_SECRET_X", "from-env-22")
    assert secrets.provider().get("x") == "from-env-22"
    assert {"from-file-1", "from-env-22"} <= set(secrets.known_values())
    assert secrets.scrub("a from-file-1 b from-env-22") == "a [redacted secret] b [redacted secret]"


def test_unknown_provider_is_invalid(monkeypatch):
    monkeypatch.setattr(config, "load", lambda: {"secrets": {"provider": "keychain"}})
    with pytest.raises(Invalid, match="keychain"):
        secrets.provider()
