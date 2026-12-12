"""The PR check on Azure Repos: the host URL in the CI state, the same-vendor tracker token, readable permission
errors on publish, and the org URL for `pr view` and branch search."""
import base64
import dataclasses
import functools
import json
import subprocess
import sys
import uuid

import httpx
import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from assay import branches, ci, ci_runner, code_hosts, config, connectors, secrets
from assay.code_hosts import azure as azure_host
from assay.errors import Unavailable
from assay.service import Service
from assay.storage.db import Database

REPO = "Fabrikam/web"
ORG = "https://dev.azure.com/acme"
GH_OPTS = {"CLAUDE_PLUGIN_OPTION_PROJECT_KEY": "ACME", "CLAUDE_PLUGIN_OPTION_TRACKER_URL": "https://yt.example.test",
           "CLAUDE_PLUGIN_OPTION_TRACKER_TOKEN": "perm:abc"}
AZ_OPTS = {"CLAUDE_PLUGIN_OPTION_PROJECT_KEY": "ACME", "CLAUDE_PLUGIN_OPTION_TRACKER": "azure",
           "CLAUDE_PLUGIN_OPTION_TRACKER_PROJECT": "Fabrikam"}
TOKEN = "sys-access-token-123"


@pytest.fixture
def local(qa_home, db, monkeypatch):
    svc = Service.for_local_user(db, "tester")
    monkeypatch.setattr(ci, "_backend", lambda: svc)
    return svc


def prepare(env, tmp_path, **kw):
    return ci.prepare(env, tmp_path / "ws", REPO, 7, "abc123", **kw)


def auth(conn) -> str:
    """How a connector's Azure client authenticates: its Bearer header, else "Basic"."""
    client = conn.api._client
    return client.headers.get("Authorization") or ("Basic" if isinstance(client.auth, httpx.BasicAuth) else "")


# ---------- prepare ----------

def test_prepare_azure_writes_host_url_only_for_azure(local, tmp_path):
    github = prepare(dict(GH_OPTS), tmp_path)
    assert "host_url" not in github and "host" not in github
    state = prepare(dict(GH_OPTS), tmp_path, host="azure", host_url=f"{ORG}/")
    assert state["host"] == "azure" and state["host_url"] == ORG
    assert json.loads(ci.state_file().read_text())["host_url"] == ORG
    entry = local.get_project("ACME").settings["code"]["repos"]["web"]
    assert entry == {"path": str(tmp_path / "ws"), "remote": REPO, "host": "azure"}


def test_failed_azure_state_keeps_the_host_url(local, tmp_path):
    with pytest.raises(Exception):
        prepare({}, tmp_path, host="azure", host_url=f"{ORG}/Fabrikam")
    failed = json.loads(ci.state_file().read_text())
    assert failed["mode"] == "failed" and failed["host_url"] == ORG


def test_same_vendor_token_becomes_tracker_token(local, tmp_path):
    env = {**AZ_OPTS, "SYSTEM_ACCESSTOKEN": TOKEN}
    state = prepare(env, tmp_path, host="azure", host_url=f"{ORG}/")
    assert state["mode"] == "throwaway"
    assert secrets.provider().get("azure") == TOKEN
    project = local.get_project("ACME")
    tracker = project.settings["tracker"]
    assert tracker["base_url"] == ORG and tracker["bearer"] is True and tracker["token_alias"] == "azure"
    assert auth(connectors.for_project(project)) == f"Bearer {TOKEN}"
    assert TOKEN not in ci.state_file().read_text()
    assert TOKEN not in json.dumps(project.settings)


def test_an_explicit_tracker_token_is_kept_and_not_bearer(local, tmp_path):
    env = {**AZ_OPTS, "SYSTEM_ACCESSTOKEN": TOKEN, "CLAUDE_PLUGIN_OPTION_TRACKER_TOKEN": "pat-xyz",
           "CLAUDE_PLUGIN_OPTION_TRACKER_URL": ORG}
    prepare(env, tmp_path, host="azure", host_url=ORG)
    assert secrets.provider().get("azure") == "pat-xyz"
    assert "bearer" not in local.get_project("ACME").settings["tracker"]


def test_same_vendor_pat_becomes_tracker_token_with_basic(local, tmp_path):
    env = {**AZ_OPTS, "ASSAY_AZURE_TOKEN": "pat-xyz"}
    prepare(env, tmp_path, host="azure", host_url=ORG)
    assert secrets.provider().get("azure") == "pat-xyz"
    project = local.get_project("ACME")
    assert "bearer" not in project.settings["tracker"]
    assert auth(connectors.for_project(project)) == "Basic"


def test_tracker_project_option_sets_tracker_project(local, tmp_path):
    env = {**AZ_OPTS, "CLAUDE_PLUGIN_OPTION_TRACKER_URL": ORG, "CLAUDE_PLUGIN_OPTION_TRACKER_TOKEN": "pat-xyz"}
    prepare(env, tmp_path)
    assert local.get_project("ACME").settings["tracker"]["project"] == "Fabrikam"


def test_azure_tracker_url_is_still_required_on_github(local, tmp_path):
    env = {**AZ_OPTS, "CLAUDE_PLUGIN_OPTION_TRACKER_TOKEN": "pat-xyz"}
    with pytest.raises(Exception, match="tracker-url is not set"):
        prepare(env, tmp_path)


@pytest.fixture
def remote(pg_uri_b):
    name = f"ciazure_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(pg_uri_b, autocommit=True) as conn:
        conn.execute(f"create database {name}")
    uri = make_conninfo(pg_uri_b, dbname=name)
    Database.open({"database_url": uri})
    yield uri
    with psycopg.connect(pg_uri_b, autocommit=True) as conn:
        conn.execute(f"drop database if exists {name} with (force)")


def test_knowledge_mode_bearer_stays_local(qa_home, remote, tmp_path):
    shared = Service.for_local_user(Database.open({"database_url": remote}), "t")
    shared.create_project("ACME", "Acme", {"tracker": {"type": "azure", "access": "api", "token_alias": "team-az",
                                                       "base_url": ORG, "project": "Fabrikam"}})
    before = shared.get_project("ACME")
    env = {**AZ_OPTS, "SYSTEM_ACCESSTOKEN": TOKEN, "ASSAY_DATABASE_URL": remote}
    state = prepare(env, tmp_path, host="azure", host_url=ORG)
    assert state["mode"] == "knowledge"
    after = shared.get_project("ACME")
    assert after.settings == before.settings and after.settings_version == before.settings_version
    assert secrets.provider().get("team-az") == TOKEN
    assert auth(connectors.for_project(after)) == f"Bearer {TOKEN}"


def test_knowledge_mode_same_vendor_follows_the_shared_tracker_type(qa_home, remote, tmp_path):
    from assay.trackers import active

    shared = Service.for_local_user(Database.open({"database_url": remote}), "t")
    shared.create_project("ACME", "Acme", {"tracker": {"type": "azure", "access": "api", "token_alias": "team-az",
                                                       "base_url": ORG, "project": "Fabrikam"}})
    # The options name another tracker; the shared project's Azure tracker decides.
    env = {**GH_OPTS, "ASSAY_DATABASE_URL": remote, "SYSTEM_ACCESSTOKEN": TOKEN}
    del env["CLAUDE_PLUGIN_OPTION_TRACKER_TOKEN"]
    prepare(env, tmp_path, host="azure", host_url=ORG)
    assert secrets.provider().get("team-az") == TOKEN
    assert active.with_local("ACME", shared.get_project("ACME").settings)["tracker"]["bearer"] is True


def test_knowledge_mode_other_shared_vendor_gets_no_host_token(qa_home, remote, tmp_path):
    from assay.trackers import active

    shared = Service.for_local_user(Database.open({"database_url": remote}), "t")
    shared.create_project("ACME", "Acme", {"tracker": {"type": "jira", "access": "api", "token_alias": "team-jira",
                                                       "base_url": "https://acme.atlassian.net"}})
    env = {**AZ_OPTS, "ASSAY_DATABASE_URL": remote, "SYSTEM_ACCESSTOKEN": TOKEN}
    prepare(env, tmp_path, host="azure", host_url=ORG)
    assert secrets.provider().get("team-jira") is None and secrets.provider().get("azure") is None
    assert "bearer" not in active.with_local("ACME", shared.get_project("ACME").settings)["tracker"]


def test_prepare_clears_a_stale_bearer_flag(local, tmp_path):
    from assay.trackers import active

    active.remember_local("ACME", bearer=True)  # left by an earlier run in a reused ASSAY_HOME
    prepare({**AZ_OPTS, "ASSAY_AZURE_TOKEN": "pat-xyz"}, tmp_path, host="azure", host_url=ORG)
    project = local.get_project("ACME")
    assert "bearer" not in active.with_local("ACME", project.settings)["tracker"]
    assert auth(connectors.for_project(project)) == "Basic"


# ---------- the CI run's host for `pr view` and branch search ----------

class CapturingHost:
    made: dict = {}

    def __init__(self, **kw):
        CapturingHost.made = kw

    def pull_request(self, repo, number):
        raise Unavailable("stop here")


def run_state(**extra):
    return {"mode": "knowledge", "reason": None, "project": "ACME", "repo": REPO, "pr": 7, "head_sha": "abc",
            "started_at": "2026-01-01T00:00:00+00:00", "host": "azure", "host_url": ORG, **extra}


@pytest.fixture
def jira_project(local, monkeypatch):
    local.create_project("ACME", "Acme", {"tracker": {"type": "jira", "access": "api", "token_alias": "jira",
                                                      "base_url": "https://acme.atlassian.net"}})
    config.set_value("active_project", "ACME")
    monkeypatch.setitem(code_hosts._REGISTRY, "azure",
                        dataclasses.replace(code_hosts.get("azure"), make=CapturingHost))
    for var in ("SYSTEM_ACCESSTOKEN", "ASSAY_AZURE_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ASSAY_CI", "1")  # the runner sets it
    ci.state_file().parent.mkdir(parents=True, exist_ok=True)
    ci.state_file().write_text(json.dumps(run_state()))
    return local


def test_outside_ci_a_leftover_run_state_is_not_used(run_cli, jira_project, monkeypatch):
    from assay.cli import story

    monkeypatch.delenv("ASSAY_CI", raising=False)
    monkeypatch.setenv("SYSTEM_ACCESSTOKEN", TOKEN)
    CapturingHost.made = {}
    out = run_cli("pr", "view", "--host", "azure", "--repo", REPO, "--number", 5, ok=False)
    assert "set the Azure DevOps organization URL" in out["error"]["message"]
    assert CapturingHost.made == {}
    settings = jira_project.get_project("ACME").settings
    assert story._other_hosts("ACME", settings, {"web": {"remote": REPO, "host": "azure"}}) == {}


def test_pr_view_with_a_jira_tracker_uses_the_runs_host_url_and_bearer(run_cli, jira_project, monkeypatch):
    monkeypatch.setenv("SYSTEM_ACCESSTOKEN", TOKEN)
    before = jira_project.get_project("ACME")
    run_cli("pr", "view", "--host", "azure", "--repo", REPO, "--number", 5, ok=False)
    assert CapturingHost.made == {"api": ORG, "token": TOKEN, "bearer": True}
    after = jira_project.get_project("ACME")
    assert after.settings == before.settings and after.settings_version == before.settings_version


def test_pr_view_run_fallback_with_a_pat_is_basic(run_cli, jira_project, monkeypatch):
    monkeypatch.setenv("ASSAY_AZURE_TOKEN", "pat-xyz")
    run_cli("pr", "view", "--host", "azure", "--repo", REPO, "--number", 5, ok=False)
    assert CapturingHost.made == {"api": ORG, "token": "pat-xyz", "bearer": False}


def test_pr_view_settings_win_over_the_run(run_cli, jira_project, monkeypatch):
    secrets.provider().set("ado", "pat-2")
    project = jira_project.get_project("ACME")
    jira_project.update_project_settings("ACME", project.settings_version, {
        **project.settings, "code_hosts": {"azure": {"base_url": "https://dev.azure.com/other", "token_alias": "ado"}}})
    monkeypatch.setenv("SYSTEM_ACCESSTOKEN", TOKEN)
    run_cli("pr", "view", "--host", "azure", "--repo", REPO, "--number", 5, ok=False)
    assert CapturingHost.made == {"api": "https://dev.azure.com/other", "token": "pat-2", "bearer": False}


def test_branch_search_with_a_jira_tracker_uses_the_runs_host(jira_project, monkeypatch):
    from assay.cli import story

    monkeypatch.setenv("SYSTEM_ACCESSTOKEN", TOKEN)
    settings = jira_project.get_project("ACME").settings
    assert story._other_hosts("ACME", settings, {"web": {"remote": REPO, "host": "azure"}}) == {
        "azure": {"api": ORG, "token": TOKEN, "bearer": True}}


# ---------- publish ----------

def azure_state(**extra):
    return {"mode": "failed", "reason": "boom", "repo": REPO, "pr": 7, "head_sha": "abc1234",
            "started_at": "2026-01-01T00:00:00+00:00", "host": "azure", "host_url": ORG, **extra}


def test_publish_403_names_the_permission(qa_home, tmp_path):
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.path.endswith("/_apis/connectionData"):
            return httpx.Response(200, json={"authenticatedUser": {"id": "me"}})
        if request.method == "GET":
            return httpx.Response(200, json={"value": []})
        return httpx.Response(403, json={"message": "denied"})

    with pytest.raises(Unavailable) as caught:
        ci.publish(None, azure_state(), TOKEN, tmp_path / "out", transport=httpx.MockTransport(handler), bearer=True)
    message = caught.value.message
    assert message == ("could not post: the pipeline identity needs \"Contribute to pull requests\" on the "
                       "repository (Project Settings › Repositories › Security › Fabrikam Build Service)")
    assert TOKEN not in message
    assert all(str(r.url).startswith(f"{ORG}/") for r in seen)
    assert seen[0].headers["Authorization"] == f"Bearer {TOKEN}"


def test_publish_403_names_a_project_with_spaces_decoded(qa_home, tmp_path):
    def handler(request):
        if request.url.path.endswith("/_apis/connectionData"):
            return httpx.Response(200, json={"authenticatedUser": {"id": "me"}})
        if request.method == "GET":
            return httpx.Response(200, json={"value": []})
        return httpx.Response(403, json={"message": "denied"})

    with pytest.raises(Unavailable) as caught:
        ci.publish(None, {**azure_state(), "repo": "My%20Project/Web%20App"}, TOKEN, tmp_path / "out",
                   transport=httpx.MockTransport(handler), bearer=True)
    assert caught.value.message.endswith("› Security › My Project Build Service)")


def test_publish_other_azure_errors_pass_through(qa_home, tmp_path):
    handler = lambda request: httpx.Response(500)  # noqa: E731
    with pytest.raises(Unavailable) as caught:
        ci.publish(None, azure_state(), TOKEN, tmp_path / "out", transport=httpx.MockTransport(handler))
    assert "Contribute to pull requests" not in caught.value.message


def test_publish_403_through_the_cli_is_a_readable_result(run_cli, qa_home, monkeypatch, tmp_path):
    def handler(request):
        if request.url.path.endswith("/_apis/connectionData"):
            return httpx.Response(200, json={"authenticatedUser": {"id": "me"}})
        if request.method == "GET":
            return httpx.Response(200, json={"value": []})
        return httpx.Response(403)

    transport = httpx.MockTransport(handler)
    patched = dataclasses.replace(code_hosts.get("azure"),
                                  make=lambda **kw: azure_host.AzureReposHost(**{**kw, "transport": transport}))
    monkeypatch.setitem(code_hosts._REGISTRY, "azure", patched)
    monkeypatch.setenv("SYSTEM_ACCESSTOKEN", TOKEN)
    ci.state_file().parent.mkdir(parents=True, exist_ok=True)
    ci.state_file().write_text(json.dumps(azure_state()))
    out = run_cli("ci", "publish", "--out", str(tmp_path / "out"), ok=False)
    assert "Contribute to pull requests" in out["error"]["message"]
    assert TOKEN not in json.dumps(out)


def test_publish_host_url_option_fills_a_state_without_one(run_cli, qa_home, monkeypatch, tmp_path):
    made = {}

    class Host:
        def __init__(self, **kw):
            made.update(kw)

        def comment_client(self, repo):
            raise Unavailable("stop here")

    monkeypatch.setitem(code_hosts._REGISTRY, "azure", dataclasses.replace(code_hosts.get("azure"), make=Host))
    monkeypatch.setenv("SYSTEM_ACCESSTOKEN", TOKEN)
    ci.state_file().parent.mkdir(parents=True, exist_ok=True)
    state = azure_state()
    del state["host_url"]
    ci.state_file().write_text(json.dumps(state))
    run_cli("ci", "publish", "--out", str(tmp_path / "out"), "--host-url", f"{ORG}/Fabrikam", ok=False)
    assert made["api"] == ORG and made["bearer"] is True


@pytest.mark.parametrize("env,bearer", [({"SYSTEM_ACCESSTOKEN": TOKEN}, True),
                                        ({"ASSAY_AZURE_TOKEN": "pat-xyz"}, False),
                                        ({"SYSTEM_ACCESSTOKEN": TOKEN, "ASSAY_AZURE_TOKEN": "pat-xyz"}, True),
                                        ({"SYSTEM_ACCESSTOKEN": "  ", "ASSAY_AZURE_TOKEN": "pat-xyz"}, False)])
def test_publish_uses_bearer_only_for_the_pipeline_token(run_cli, qa_home, monkeypatch, tmp_path, env, bearer):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(403)

    transport = httpx.MockTransport(handler)
    patched = dataclasses.replace(code_hosts.get("azure"),
                                  make=lambda **kw: azure_host.AzureReposHost(**{**kw, "transport": transport}))
    monkeypatch.setitem(code_hosts._REGISTRY, "azure", patched)
    for var in ("SYSTEM_ACCESSTOKEN", "ASSAY_AZURE_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    for var, value in env.items():
        monkeypatch.setenv(var, value)
    ci.state_file().parent.mkdir(parents=True, exist_ok=True)
    ci.state_file().write_text(json.dumps(azure_state()))
    run_cli("ci", "publish", "--out", str(tmp_path / "out"), ok=False)
    header = seen[0].headers["Authorization"]
    if bearer:
        assert header == f"Bearer {TOKEN}"
    else:
        assert header.startswith("Basic ") and "pat-xyz" not in header
        assert base64.b64decode(header[len("Basic "):]).decode().endswith(":pat-xyz")  # the PAT, not a blank


# ---------- runner ----------

def test_runner_all_forwards_host_url(tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, env=None, cwd=None, timeout_s=None, capture=False, input_text=None):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 1 if "prepare" in cmd else 0, "")

    monkeypatch.setattr(ci_runner, "_run", fake_run)
    monkeypatch.setattr(ci_runner, "install_claude", lambda dest: tmp_path)
    monkeypatch.setenv("ASSAY_HOME", str(tmp_path / "home"))
    code = ci_runner.main(["all", "--assay-src", str(tmp_path), "--workspace", str(tmp_path / "ws"),
                           "--host", "azure", "--host-url", ORG, "--repo", REPO, "--pr", "7",
                           "--head-sha", "abc123", "--prompt-file", str(tmp_path / "p.md"),
                           "--out", str(tmp_path / "out")])
    assert code == 0
    prepare_cmd = next(c for c in calls if c[1:5] == ["-m", "assay", "ci", "prepare"])
    publish_cmd = next(c for c in calls if c[1:5] == ["-m", "assay", "ci", "publish"])
    assert prepare_cmd[prepare_cmd.index("--host-url") + 1] == ORG
    assert publish_cmd[publish_cmd.index("--host-url") + 1] == ORG
    assert prepare_cmd[0] == sys.executable


def test_runner_encodes_an_azure_repo_for_every_step(tmp_path, monkeypatch):
    calls, prompts = [], []

    def fake_run(cmd, env=None, cwd=None, timeout_s=None, capture=False, input_text=None):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "")

    monkeypatch.setattr(ci_runner, "_run", fake_run)
    monkeypatch.setattr(ci_runner, "install_claude", lambda dest: tmp_path)
    monkeypatch.setattr(ci_runner, "_review", lambda template, repo, *a, **kw: prompts.append(
        ci_runner.render_prompt(template, repo, 12, None, kw.get("host", "github"))) or 0)
    monkeypatch.setenv("ASSAY_HOME", str(tmp_path / "home"))
    (tmp_path / "p.md").write_text("Review {ref} on {host}.")
    ci_runner.main(["all", "--assay-src", str(tmp_path), "--workspace", str(tmp_path / "ws"), "--host", "azure",
                    "--host-url", ORG, "--repo", "My Project/Web App", "--pr", "12", "--head-sha", "abc123",
                    "--prompt-file", str(tmp_path / "p.md"), "--out", str(tmp_path / "out")])
    for step in ("prepare", "discussion"):
        cmd = next(c for c in calls if step in c)
        assert cmd[cmd.index("--repo") + 1] == "My%20Project/Web%20App", step
    assert prompts == ["Review My%20Project/Web%20App!12 on Azure Repos."]
    assert ci_runner.host_repo("azure", "My%20Project/Web App") == "My%20Project/Web%20App"
    assert ci_runner.host_repo("github", "o/My App") == "o/My App"  # GitHub is untouched


def test_prepare_encodes_an_azure_repo_and_finds_the_check_saved_under_it(local, tmp_path):
    env = {**AZ_OPTS, "SYSTEM_ACCESSTOKEN": TOKEN}
    state = ci.prepare(env, tmp_path / "ws", "My Project/Web App", 12, "abc123", host="azure", host_url=ORG)
    encoded = "My%20Project/Web%20App"
    assert state["repo"] == encoded and json.loads(ci.state_file().read_text())["repo"] == encoded
    entry = local.get_project("ACME").settings["code"]["repos"]["Web App"]
    assert entry["remote"] == encoded and entry["host"] == "azure"
    strict = {**state, "mode": "knowledge"}  # no throwaway fallback: the title must match
    session = local.open_session("ACME", f"{encoded}!12", "pr", "pr", subject_kind="pr")
    art, _ = local.save_artifact("ACME", session=session.key, kind="pr_check", title=f"PR check {encoded}!12",
                                 body_md="Verdict: **Ready**\n")
    assert ci.find_pr_check(local, strict).artifact_key == art.key
    # a state written before the repo was encoded finds it too
    assert ci.find_pr_check(local, {**strict, "repo": "My Project/Web App"}).artifact_key == art.key


def test_find_pr_check_reads_a_title_written_with_the_raw_name(local, tmp_path):
    state = ci.prepare({**AZ_OPTS, "SYSTEM_ACCESSTOKEN": TOKEN}, tmp_path / "ws", "My Project/Web App", 12, "abc123",
                       host="azure", host_url=ORG)
    strict = {**state, "mode": "knowledge"}
    session = local.open_session("ACME", "My%20Project/Web%20App!12", "pr", "pr", subject_kind="pr")
    art, _ = local.save_artifact("ACME", session=session.key, kind="pr_check", title="PR check My Project/Web App!12",
                                 body_md="Verdict: **Ready**\n")
    assert ci.find_pr_check(local, strict).artifact_key == art.key
    local.save_artifact("ACME", session=session.key, kind="pr_check", title="PR check My Project/Other!12",
                        body_md="x")
    assert ci.find_pr_check(local, strict).artifact_key == art.key


# ---------- the trackers' `_azure` and the other host callers ----------

def test_azure_connector_uses_bearer_when_the_tracker_says_so():
    from assay import trackers

    tracker = {"type": "azure", "base_url": ORG, "project": "Fabrikam", "token_alias": "azure"}
    basic = trackers.get("azure").make_connector(tracker, TOKEN)
    bearer = trackers.get("azure").make_connector({**tracker, "bearer": True}, TOKEN)
    assert auth(basic) == "Basic"
    assert auth(bearer) == f"Bearer {TOKEN}"


def test_host_connection_same_vendor_uses_the_tracker(qa_home):
    secrets.provider().set("az-pat", "pat-1")
    settings = {"tracker": {"type": "azure", "base_url": f"{ORG}/Fabrikam", "token_alias": "az-pat"}}
    assert code_hosts.host_connection("azure", settings) == {"api": ORG, "token": "pat-1", "bearer": False}


def test_host_connection_other_vendor_uses_the_code_hosts_block(qa_home):
    secrets.provider().set("ado", "pat-2")
    settings = {"tracker": {"type": "jira", "base_url": "https://acme.atlassian.net", "token_alias": "jira"},
                "code_hosts": {"azure": {"base_url": ORG, "token_alias": "ado"}}}
    assert code_hosts.host_connection("azure", settings) == {"api": ORG, "token": "pat-2", "bearer": False}
    assert code_hosts.host_connection("azure", {"tracker": {"type": "jira"}}) == {}


def pr_handler(seen):
    def handler(request):
        seen.append(request)
        path = request.url.path
        if path.endswith("/pullrequests/5"):
            return httpx.Response(200, json={"pullRequestId": 5, "title": "T", "status": "active",
                                             "sourceRefName": "refs/heads/f", "targetRefName": "refs/heads/main",
                                             "repository": {"webUrl": f"{ORG}/Fabrikam/_git/web"}})
        if path.endswith("/pullrequests"):
            return httpx.Response(200, json={"value": [
                {"pullRequestId": 9, "title": "ACME-1 share", "status": "active",
                 "sourceRefName": "refs/heads/feature/ACME-1", "targetRefName": "refs/heads/main",
                 "repository": {"webUrl": f"{ORG}/Fabrikam/_git/web"}}]})
        return httpx.Response(200, json={"value": []})
    return handler


def use_azure_transport(monkeypatch, handler):
    real = code_hosts.get("azure")
    patched = dataclasses.replace(real, make=functools.partial(azure_host.AzureReposHost,
                                                                transport=httpx.MockTransport(handler)))
    monkeypatch.setitem(code_hosts._REGISTRY, "azure", patched)


def test_pr_view_reads_an_azure_pull_request_from_the_tracker_org(run_cli, local, monkeypatch):
    secrets.provider().set("az-pat", "pat-1")
    local.create_project("ACME", "Acme", {"tracker": {"type": "azure", "base_url": ORG, "token_alias": "az-pat",
                                                      "project": "Fabrikam"}})
    config.set_value("active_project", "ACME")
    seen = []
    use_azure_transport(monkeypatch, pr_handler(seen))
    out = run_cli("pr", "view", "--host", "azure", "--repo", REPO, "--number", 5)
    assert out["number"] == 5
    assert seen and all(str(r.url).startswith(f"{ORG}/") for r in seen)
    assert seen[0].headers["Authorization"].startswith("Basic ")


def test_pr_view_refuses_an_azure_url_on_another_host(run_cli, local, monkeypatch):
    secrets.provider().set("az-pat", "pat-1")
    local.create_project("ACME", "Acme", {"tracker": {"type": "azure", "base_url": ORG, "token_alias": "az-pat",
                                                      "project": "Fabrikam"}})
    config.set_value("active_project", "ACME")
    seen = []
    use_azure_transport(monkeypatch, pr_handler(seen))
    out = run_cli("pr", "view", "https://evil.example.test/tfs/Coll/Fabrikam/_git/web/pullrequest/5", ok=False)
    assert out["error"]["code"] == "invalid" and not seen


def test_story_changes_passes_the_azure_connection_from_the_tracker(qa_home):
    from assay.cli import story
    from assay.trackers import active

    secrets.provider().set("azure", TOKEN)
    active.remember_local("ACME", bearer=True)
    settings = {"tracker": {"type": "azure", "base_url": ORG}}
    repos = {"web": {"remote": REPO, "host": "azure"}, "gh": {"remote": "o/n"}}
    assert story._other_hosts("ACME", settings, repos) == {"azure": {"api": ORG, "token": TOKEN, "bearer": True}}
    assert story._other_hosts("ACME", settings, {"gh": {"remote": "o/n"}}) == {}


def test_branch_search_uses_the_azure_connection(monkeypatch, qa_home):
    monkeypatch.setattr(branches, "_gh", lambda: None)
    monkeypatch.delenv("SYSTEM_ACCESSTOKEN", raising=False)
    monkeypatch.delenv("ASSAY_AZURE_TOKEN", raising=False)
    seen = []
    use_azure_transport(monkeypatch, pr_handler(seen))
    repos = {"web": {"remote": REPO, "host": "azure"}}
    out = branches.search_repos("ACME-1", repos, hosts={"azure": {"api": ORG, "token": "pat-1", "bearer": False}})
    prs = [c for c in out if c["kind"] == "pull_request"]
    assert [p["number"] for p in prs] == [9]
    assert all(str(r.url).startswith(f"{ORG}/") for r in seen)
