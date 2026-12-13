import json
import subprocess

import httpx
import pytest

from assay import branches
from assay.code_hosts import (HostType, PrRef, PullRequest, format_pr_ref, get, names, parse_pr_ref, register,
                              token_from_env, unregister)
from assay.code_hosts import github as github_host
from assay.code_hosts.github import GitHubHost
from assay.connectors import github_comments
from assay.errors import Invalid, Unavailable
from assay.vendors.github import api_base

TOKEN = "ghp_supersecret123"
HEAD = "h" * 40
BASE = "b" * 40
SHA1 = "1" * 40


def transport(routes, seen=None):
    """A MockTransport answering (method, path) -> Response or callable(request) -> Response."""
    def handler(request: httpx.Request):
        if seen is not None:
            seen.append(request)
        key = (request.method, request.url.path)
        if key not in routes:
            return httpx.Response(404, json={"message": "not found"})
        answer = routes[key]
        return answer(request) if callable(answer) else answer
    return httpx.MockTransport(handler)


def pr_routes(prefix="", web="api.github.com"):
    files_page_2 = f"https://{web}{prefix}/repos/acme/web/pulls/42/files?page=2"

    def files(request):
        if request.url.params.get("page") == "2":
            return httpx.Response(200, json=[{"filename": "c.py", "additions": 3, "deletions": 0}])
        return httpx.Response(200, json=[{"filename": "a.py", "additions": 1, "deletions": 2},
                                         {"filename": "b.py", "additions": 0, "deletions": 5}],
                              headers={"Link": f'<{files_page_2}>; rel="next"'})

    return {
        ("GET", f"{prefix}/repos/acme/web/pulls/42"): httpx.Response(200, json={
            "number": 42, "title": "ACME-12 share dialog", "body": None,
            "html_url": "https://github.com/acme/web/pull/42", "state": "closed", "merged_at": "2026-12-01T00:00:00Z",
            "draft": False, "base": {"ref": "main", "sha": BASE}, "head": {"ref": "feature/ACME-12", "sha": HEAD}}),
        ("GET", f"{prefix}/repos/acme/web/pulls/42/files"): files,
        ("GET", f"{prefix}/repos/acme/web/pulls/42/commits"): httpx.Response(200, json=[
            {"sha": SHA1, "commit": {"message": "ACME-12 share dialog\n\nlonger body"}}]),
    }


# --- references -------------------------------------------------------------------------------------------------

def test_parse_pr_ref_url_and_canonical():
    r = parse_pr_ref("https://github.com/acme/web/pull/42/files")
    assert (r.host, r.repo, r.number, r.canonical) == ("github", "acme/web", 42, "acme/web#42")
    assert parse_pr_ref("acme/web#42") == r
    assert parse_pr_ref("https://ghe.acme.io/acme/web/pull/7").repo == "acme/web"
    with pytest.raises(Invalid):
        parse_pr_ref("step 3")
    with pytest.raises(Invalid):
        parse_pr_ref("#42")


@pytest.mark.skip(reason="superseded by test_code_hosts_registry (Azure DevOps plan)")
def test_parse_pr_ref_bang_needs_a_bang_default_host():
    with pytest.raises(Invalid, match="not a pull request reference"):
        parse_pr_ref("acme/web!42")
    register(HostType("fakelab", "FakeLab", "!", ("FAKELAB_TOKEN",), make=lambda **kw: None,
                      parse_url=lambda text: None))
    try:
        r = parse_pr_ref("acme/web!42", default_host="fakelab")
        assert r == PrRef("fakelab", "acme/web", 42)
        assert r.canonical == "acme/web!42" == format_pr_ref("fakelab", "acme/web", 42)
        assert names() == ["github", "fakelab"]
    finally:
        unregister("fakelab")
    assert names() == ["github"]


def test_parse_pr_ref_hash_form_needs_exactly_owner_and_name():
    for text in ("g/sub/proj#12", "a/b/c/d#1"):
        with pytest.raises(Invalid, match="not a pull request reference"):
            parse_pr_ref(text)
        with pytest.raises(Invalid, match="not a pull request reference"):
            parse_pr_ref(text, default_host="fakelab")
    register(HostType("fakelab", "FakeLab", "!", ("FAKELAB_TOKEN",), make=lambda **kw: None,
                      parse_url=lambda text: None))
    try:
        assert parse_pr_ref("g/sub/proj!12", default_host="fakelab") == PrRef("fakelab", "g/sub/proj", 12)
        with pytest.raises(Invalid, match="not a pull request reference"):
            parse_pr_ref("g/sub/proj#12", default_host="fakelab")
    finally:
        unregister("fakelab")


@pytest.mark.skip(reason="superseded by test_code_host_gitlab (GitLab plan)")
@pytest.mark.skip(reason="superseded by test_code_hosts_registry (Azure DevOps plan)")
def test_unknown_host_is_invalid():
    with pytest.raises(Invalid, match="unknown code host 'gitlab'"):
        get("gitlab")
    with pytest.raises(Invalid, match=r"\(known: github\)"):
        get("gitlab")


def test_github_host_type():
    t = get("github")
    assert (t.name, t.label, t.ref_sep, t.token_env) == ("github", "GitHub", "#", ("GITHUB_TOKEN", "GH_TOKEN"))
    assert t.make is GitHubHost
    assert t.parse_url("https://github.com/acme/web/pull/42?x=1") == ("github.com", "acme/web", 42)
    assert t.parse_url("https://github.com/acme/web/issues/42") is None


def test_token_from_env():
    assert token_from_env("github", {"GITHUB_TOKEN": "", "GH_TOKEN": "b"}) == "b"
    assert token_from_env("github", {"GITHUB_TOKEN": "a", "GH_TOKEN": "b"}) == "a"
    assert token_from_env("github", {}) is None


# --- pull request read ------------------------------------------------------------------------------------------

def test_pull_request_maps_rest_to_gh_json_names():
    host = GitHubHost(TOKEN, transport=transport(pr_routes()))
    pr = host.pull_request("acme/web", 42)
    assert isinstance(pr, PullRequest)
    d = pr.to_dict()
    assert list(d) == ["number", "title", "body", "url", "state", "isDraft", "baseRefName", "headRefName",
                       "baseRefOid", "headRefOid", "files", "commits"]
    assert d["state"] == "MERGED" and d["isDraft"] is False
    assert d["headRefOid"] == HEAD and d["baseRefName"] == "main"
    assert d["body"] == ""
    assert [f["path"] for f in d["files"]] == ["a.py", "b.py", "c.py"]
    assert d["files"][0] == {"path": "a.py", "additions": 1, "deletions": 2}
    assert d["commits"] == [{"oid": SHA1, "messageHeadline": "ACME-12 share dialog"}]


def test_pull_request_open_state_is_upper_case():
    routes = pr_routes()
    routes[("GET", "/repos/acme/web/pulls/42")] = httpx.Response(200, json={
        "number": 42, "title": "t", "body": "b", "html_url": "u", "state": "open", "merged_at": None, "draft": True,
        "base": {"ref": "main", "sha": BASE}, "head": {"ref": "f", "sha": HEAD}})
    d = GitHubHost(TOKEN, transport=transport(routes)).pull_request("acme/web", 42).to_dict()
    assert d["state"] == "OPEN" and d["isDraft"] is True


def test_ghe_api_base_from_url():
    web_host, repo, number = get("github").parse_url("https://ghe.acme.io/acme/web/pull/42")
    seen = []
    host = GitHubHost(TOKEN, api=api_base(web_host), transport=transport(pr_routes("/api/v3", web_host), seen))
    assert host.pull_request(repo, number).number == 42
    assert str(seen[0].url) == "https://ghe.acme.io/api/v3/repos/acme/web/pulls/42"
    assert all(r.url.host == "ghe.acme.io" for r in seen)


# --- diff -------------------------------------------------------------------------------------------------------

def test_diff_uses_the_diff_media_type():
    def diff(request):
        assert request.headers["accept"] == "application/vnd.github.diff"
        return httpx.Response(200, text="diff --git a/a.py b/a.py\n")
    host = GitHubHost(TOKEN, transport=transport({("GET", "/repos/acme/web/pulls/42"): diff}))
    assert host.diff("acme/web", 42).startswith("diff --git")


@pytest.mark.parametrize("status", [406, 422])
def test_diff_too_large_explains_the_clone(status):
    host = GitHubHost(TOKEN, transport=transport({("GET", "/repos/acme/web/pulls/42"): httpx.Response(status)}))
    with pytest.raises(Invalid) as e:
        host.diff("acme/web", 42)
    assert "git -C" in str(e.value) and TOKEN not in str(e.value)


# --- search -----------------------------------------------------------------------------------------------------

def graphql_transport(seen):
    def search(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"data": {"search": {"nodes": [
            {"number": 42, "title": "ACME-12 x", "headRefName": "feature/ACME-12", "baseRefName": "main",
             "state": "OPEN", "url": "https://github.com/acme/web/pull/42"},
            {"number": 43, "title": "ACME-12 y", "headRefName": "fix/ACME-12", "baseRefName": "main",
             "state": "MERGED", "url": "https://github.com/acme/web/pull/43"}]}}})
    return transport({("POST", "/graphql"): search})


def test_search_graphql_without_gh():
    seen = []
    rows = GitHubHost(TOKEN, transport=graphql_transport(seen)).search_pull_requests("acme/web", "ACME-12")
    assert rows[0] == {"number": 42, "title": "ACME-12 x", "head_branch": "feature/ACME-12",
                       "base_branch": "main", "state": "OPEN", "url": "https://github.com/acme/web/pull/42"}
    assert [r["number"] for r in rows] == [42, 43]
    assert len(seen) == 1
    assert seen[0]["variables"] == {"q": "repo:acme/web is:pr ACME-12"}
    assert "type: ISSUE" in seen[0]["query"] and "first: 50" in seen[0]["query"]


def test_search_graphql_failure_is_unavailable_without_the_token():
    t = transport({("POST", "/graphql"): httpx.Response(200, json={"errors": [{"message": TOKEN}]})})
    with pytest.raises(Unavailable) as e:
        GitHubHost(TOKEN, transport=t).search_pull_requests("acme/web", "ACME-12")
    assert TOKEN not in str(e.value)


def test_search_without_gh_or_token_is_empty():
    assert GitHubHost(None).search_pull_requests("acme/web", "ACME-12") == []


def test_search_with_gh_runs_the_branches_gh_call(monkeypatch):
    calls = []

    def run(args, **kw):
        calls.append((args, kw))
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps([
            {"number": 42, "title": "ACME-12 x", "headRefName": "feature/ACME-12", "baseRefName": "main",
             "state": "OPEN", "url": "https://github.com/acme/web/pull/42"}]), stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    rows = GitHubHost(TOKEN, gh="/usr/bin/gh").search_pull_requests("acme/web", "ACME-12")
    assert calls == [(["/usr/bin/gh", "pr", "list", "--repo", "acme/web", "--state", "all", "--search", "ACME-12",
                       "--limit", "50", "--json", "number,title,headRefName,baseRefName,state,url"],
                      {"capture_output": True, "text": True, "timeout": branches.TIMEOUT})]
    assert rows == [{"number": 42, "title": "ACME-12 x", "head_branch": "feature/ACME-12", "base_branch": "main",
                     "state": "OPEN", "url": "https://github.com/acme/web/pull/42"}]


@pytest.mark.parametrize("outcome", [
    subprocess.CompletedProcess([], 1, stdout="", stderr="auth"),
    subprocess.CompletedProcess([], 0, stdout="not json", stderr=""),
    subprocess.TimeoutExpired("gh", 30),
    OSError("no gh"),
])
def test_search_with_gh_failure_is_unavailable(monkeypatch, outcome):
    def run(args, **kw):
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(Unavailable, match=r"gh pr list failed; check `gh auth status`"):
        GitHubHost(TOKEN, gh="gh").search_pull_requests("acme/web", "ACME-12")


# --- comments ---------------------------------------------------------------------------------------------------

def test_comment_client_is_github_comments_and_upsert_delegates(monkeypatch):
    host = GitHubHost(TOKEN, api="https://ghe.acme.io/api/v3", transport=httpx.MockTransport(lambda r: None))
    client = host.comment_client("acme/web")
    assert isinstance(client, github_comments.GitHubComments)
    assert (client.repo, client.api) == ("acme/web", "https://ghe.acme.io/api/v3")

    upserts = []
    monkeypatch.setattr(github_comments.GitHubComments, "upsert",
                        lambda self, pr, body, marker: upserts.append((self.repo, pr, body, marker)) or "url#c")
    assert host.upsert_comment("acme/web", 7, "hello", "<!-- m -->") == "url#c"
    assert upserts == [("acme/web", 7, "hello", "<!-- m -->")]


def test_comment_client_class_is_looked_up_at_call_time(monkeypatch):
    class Fake:
        def __init__(self, token, repo, api, transport):
            self.args = (token, repo, api, transport)

    monkeypatch.setattr(github_comments, "GitHubComments", Fake)
    client = GitHubHost(TOKEN).comment_client("acme/web")
    assert isinstance(client, Fake) and client.args == (TOKEN, "acme/web", "https://api.github.com", None)


def test_module_registers_github():
    assert get("github").make is github_host.GitHubHost
