"""`assay pr view|diff` on GitLab merge requests: the same commands and output as GitHub and Azure."""
import dataclasses
import json

import httpx
import pytest

from assay import ci, cli, code_hosts, config
from assay.code_hosts.github import GitHubHost
from assay.code_hosts.gitlab import GitLabHost

DIFF = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+y\n"
HEAD = "h" * 40
BASE = "b" * 40


def _handler(seen, web):
    mr = {"iid": 7, "title": "Add login", "description": "text", "state": "opened", "draft": False,
          "source_branch": "feature/NOTES-7", "target_branch": "main", "web_url": f"{web}/acme/sub/notes/-/merge_requests/7",
          "diff_refs": {"base_sha": BASE, "head_sha": HEAD}}

    def handler(request: httpx.Request):
        seen.append(request)
        path = request.url.path
        root = "/api/v4/projects/acme/sub/notes/merge_requests/7"
        if path == root:
            return httpx.Response(200, json=mr)
        if path == f"{root}/diffs":
            return httpx.Response(200, json=[{"new_path": "a.py", "old_path": "a.py", "diff": "@@ -1 +1 @@\n-x\n+y\n"}])
        if path == f"{root}/commits":
            return httpx.Response(200, json=[{"id": "c1", "title": "first"}])
        if path == f"{root}/raw_diffs":
            return httpx.Response(200, content=DIFF.encode())
        return httpx.Response(404, json={"message": "404 Not Found"})
    return handler


@pytest.fixture
def seen(monkeypatch):
    """GitLab answered by a MockTransport (no clone, so the diff comes from raw_diffs); the requests it saw."""
    requests = []
    transport = httpx.MockTransport(_handler(requests, "https://gitlab.example.com"))
    real = code_hosts.get("gitlab")
    monkeypatch.setitem(code_hosts._REGISTRY, "gitlab", dataclasses.replace(
        real, make=lambda **kw: GitLabHost(**{**kw, "transport": transport})))
    monkeypatch.setattr("assay.code_hosts.gitlab._clone_path", lambda repo: None)
    monkeypatch.delenv("ASSAY_CI", raising=False)
    return requests


def _configure(svc, base_url="https://gitlab.example.com"):
    svc.create_project("ACME", "Acme Notes", {"code_hosts": {"gitlab": {"base_url": base_url}}})
    config.set_value("active_project", "ACME")


URL = "https://gitlab.example.com/acme/sub/notes/-/merge_requests/7"


def test_view_by_url_on_the_configured_host(run_cli, svc, seen):
    _configure(svc)
    out = run_cli("pr", "view", URL)
    assert out["number"] == 7 and out["title"] == "Add login" and out["headRefOid"] == HEAD
    assert out["baseRefName"] == "main" and out["files"] == [{"path": "a.py", "additions": 1, "deletions": 1}]
    assert {r.url.host for r in seen} == {"gitlab.example.com"}


def test_view_by_bang_ref_and_by_repo_number(run_cli, svc, seen):
    _configure(svc)
    by_ref = run_cli("pr", "view", "acme/sub/notes!7", "--host", "gitlab")
    by_flags = run_cli("pr", "view", "--host", "gitlab", "--repo", "acme/sub/notes", "--number", 7)
    assert by_ref["number"] == by_flags["number"] == 7 and by_ref == by_flags


@pytest.mark.parametrize("netloc", ["gitlab.example.com@evil.test", "evil.test@gitlab.example.com",
                                    "gitlab.example.com:8443"])
def test_tricky_hosts_are_refused_without_a_request(run_cli, svc, seen, netloc):
    _configure(svc)
    for cmd in ("view", "diff"):
        out = run_cli("pr", cmd, f"https://{netloc}/acme/notes/-/merge_requests/7", ok=False)
        assert out["error"]["code"] == "invalid", netloc
    assert seen == []


def test_nothing_configured_means_gitlab_com(run_cli, seen):
    out = run_cli("pr", "view", "acme/sub/notes!7", "--host", "gitlab")
    assert out["number"] == 7 and {r.url.host for r in seen} == {"gitlab.com"}
    seen.clear()
    assert run_cli("pr", "view", "https://gitlab.com/acme/sub/notes/-/merge_requests/7")["number"] == 7


@pytest.mark.parametrize("cmd", ["view", "diff"])
def test_url_on_another_host_is_refused_without_a_request(run_cli, svc, seen, cmd):
    _configure(svc)
    out = run_cli("pr", cmd, "https://evil.test/acme/notes/-/merge_requests/7", ok=False)
    assert out["error"]["code"] == "invalid"
    assert out["error"]["message"] == ("evil.test is not the configured GitLab host; "
                                       "set tracker.base_url or code_hosts.gitlab.base_url")
    assert seen == []


def test_diff_prints_the_raw_diff(run_cli, capsys, svc, seen):
    _configure(svc)
    code = cli.main(["pr", "diff", URL])
    assert code == 0 and capsys.readouterr().out.rstrip("\n") == DIFF.rstrip("\n")
    assert seen and seen[-1].url.path.endswith("/raw_diffs")


def test_ci_run_reads_with_the_run_token(run_cli, seen, monkeypatch):
    monkeypatch.setenv("ASSAY_CI", "1")
    monkeypatch.setenv("ASSAY_GITLAB_TOKEN", "run-token-xyz")
    ci.state_file().parent.mkdir(parents=True, exist_ok=True)
    ci.state_file().write_text(json.dumps({"host": "gitlab", "host_url": "https://gitlab.example.com"}))
    out = run_cli("pr", "view", URL)
    assert out["number"] == 7
    assert {r.headers.get("private-token") for r in seen} == {"run-token-xyz"}


def test_github_and_azure_view_unchanged(run_cli, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "t0ken")
    requests = []
    pr = {"number": 42, "title": "Add login", "body": "text", "html_url": "https://github.com/acme/web/pull/42",
          "state": "open", "draft": False, "base": {"ref": "main", "sha": "b1"},
          "head": {"ref": "feature/ACME-12", "sha": "h1"}}

    def handler(request):
        requests.append(request)
        if request.url.path.endswith(("/files", "/commits")):
            return httpx.Response(200, json=[])
        return httpx.Response(200, json=pr)
    real = code_hosts.get("github")
    monkeypatch.setitem(code_hosts._REGISTRY, "github", dataclasses.replace(
        real, make=lambda **kw: GitHubHost(**{**kw, "transport": httpx.MockTransport(handler)})))
    out = run_cli("pr", "view", "https://github.com/acme/web/pull/42")
    assert out["number"] == 42 and out["headRefOid"] == "h1" and {r.url.host for r in requests} == {"api.github.com"}
    azure = run_cli("pr", "view", "--host", "azure", "--repo", "proj/repo", "--number", 1, ok=False)
    assert "set the Azure DevOps organization URL" in azure["error"]["message"]
