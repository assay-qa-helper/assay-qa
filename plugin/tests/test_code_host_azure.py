import json
import subprocess

import httpx
import pytest

from assay import code_hosts
from assay.code_hosts import PrRef, parse_pr_ref, pr_ref_part
from assay.code_hosts import azure as azure_host
from assay.code_hosts.azure import AzureReposHost, AzureThreads, parse_url
from assay.errors import Invalid, Unavailable

TOKEN = "azure-pat-supersecret"
ORG = "https://dev.azure.com/acme"
PR = "/acme/P/_apis/git/repositories/r/pullrequests/12"
SRC = "s" * 40
TGT = "t" * 40


def transport(routes, seen=None):
    def handler(request: httpx.Request):
        if seen is not None:
            seen.append(request)
        key = (request.method, request.url.path)
        if key not in routes:
            return httpx.Response(404, json={"message": "not found"})
        answer = routes[key]
        return answer(request) if callable(answer) else answer
    return httpx.MockTransport(handler)


def pr_json(status="active"):
    return {"pullRequestId": 12, "title": "Add login", "description": "Body", "status": status, "isDraft": False,
            "sourceRefName": "refs/heads/feature/PROJ-1", "targetRefName": "refs/heads/main",
            "lastMergeSourceCommit": {"commitId": SRC}, "lastMergeTargetCommit": {"commitId": TGT},
            "repository": {"webUrl": f"{ORG}/P/_git/r"}}


def host(routes, seen=None, **kw):
    return AzureReposHost(TOKEN, api=ORG, transport=transport(routes, seen), **kw)


def test_parse_url_forms():
    assert parse_url("https://dev.azure.com/acme/P/_git/r/pullrequest/12") == ("dev.azure.com", "P/r", 12)
    assert parse_url("https://acme.visualstudio.com/P/_git/r/pullrequest/12") == ("acme.visualstudio.com", "P/r", 12)
    assert parse_url("https://tfs.corp.local/tfs/Coll/P/_git/r/pullrequest/12?_a=files") == \
        ("tfs.corp.local", "P/r", 12)
    assert parse_url("https://dev.azure.com/acme/My%20Project/_git/my%20repo/pullrequest/3") == \
        ("dev.azure.com", "My%20Project/my%20repo", 3)
    assert parse_url("https://github.com/o/r/pull/3") is None


def test_parse_url_decodes_each_segment_once():
    # a project literally named "100%25" and a repo literally named "a%25b"
    assert parse_url("https://dev.azure.com/acme/100%2525/_git/a%2525b/pullrequest/1") == \
        ("dev.azure.com", "100%2525/a%2525b", 1)


def test_parse_url_short_form_repo_is_the_project():
    assert parse_url("https://dev.azure.com/org/_git/Proj/pullrequest/5") == ("dev.azure.com", "Proj/Proj", 5)
    assert parse_url("https://org.visualstudio.com/_git/Proj/pullrequest/5") == \
        ("org.visualstudio.com", "Proj/Proj", 5)


def test_identity_request_uses_the_preview_api_version():
    seen = []
    client = host(threads_routes([]), seen).comment_client("P/r")
    client.find(12, "<!-- assay:m -->")
    [req] = [r for r in seen if r.url.path.endswith("/connectionData")]
    assert req.url.params["api-version"] == "7.0-preview"


@pytest.mark.parametrize("answer", [httpx.Response(200, json={"authenticatedUser": {}}), httpx.Response(401),
                                    httpx.Response(404)])
def test_unknown_identity_fails_closed_without_posting(answer):
    posts = []
    routes = threads_routes([], posts=posts)
    routes[("GET", "/acme/_apis/connectionData")] = answer
    client = host(routes).comment_client("P/r")
    with pytest.raises(Unavailable, match="not posting to avoid a duplicate comment"):
        client.upsert(12, "hello", "<!-- assay:m -->")
    with pytest.raises(Unavailable, match="pipeline identity"):
        client.find(12, "<!-- assay:m -->")
    assert posts == []


def test_github_urls_still_parse_as_github():
    assert parse_pr_ref("https://github.com/o/r/pull/3").host == "github"


def test_azure_url_is_not_taken_by_github():
    assert parse_pr_ref("https://dev.azure.com/acme/P/_git/r/pullrequest/12").host == "azure"
    assert parse_pr_ref("https://dev.azure.com/acme/P/_git/r/pullrequest/12") == PrRef("azure", "P/r", 12)


def test_pr_ref_part_is_idempotent_and_encodes():
    assert pr_ref_part("My Project") == "My%20Project"
    assert pr_ref_part("My%20Project") == "My%20Project"
    assert pr_ref_part("a!b") == "a%21b"


def test_short_ref_splits_on_last_bang_and_encodes_parts():
    assert parse_pr_ref("P/a!b!7", default_host="azure") == PrRef("azure", "P/a%21b", 7)
    assert parse_pr_ref("acme/web#42") == PrRef("github", "acme/web", 42)


def test_pull_request_maps_state_and_refs():
    seen = []
    routes = {
        ("GET", PR): httpx.Response(200, json=pr_json("completed")),
        ("GET", f"{PR}/iterations"): httpx.Response(200, json={"value": [{"id": 1}, {"id": 2}]}),
        ("GET", f"{PR}/iterations/2/changes"): httpx.Response(200, json={"changeEntries": [
            {"item": {"path": "/src/a.py"}}, {"item": {"path": "/b.py"}}, {"item": {}}]}),
        ("GET", f"{PR}/commits"): httpx.Response(200, json={"value": [
            {"commitId": "c1", "comment": "first line\nmore"}]}),
    }
    pr = host(routes, seen).pull_request("P/r", 12)
    assert pr.state == "MERGED"
    assert (pr.base_ref, pr.head_ref) == ("main", "feature/PROJ-1")
    assert (pr.base_sha, pr.head_sha) == (TGT, SRC)
    assert pr.url == f"{ORG}/P/_git/r/pullrequest/12"
    assert [f["path"] for f in pr.files] == ["src/a.py", "b.py"]
    assert pr.commits == [{"oid": "c1", "messageHeadline": "first line"}]
    assert all(r.url.params["api-version"] == "7.0" for r in seen)
    assert TOKEN not in json.dumps([str(r.url) for r in seen])


@pytest.mark.parametrize("status,state", [("active", "OPEN"), ("completed", "MERGED"), ("abandoned", "CLOSED")])
def test_state_mapping(status, state):
    routes = {("GET", PR): httpx.Response(200, json=pr_json(status)),
              ("GET", f"{PR}/iterations"): httpx.Response(200, json={"value": []}),
              ("GET", f"{PR}/commits"): httpx.Response(200, json={"value": []})}
    assert host(routes).pull_request("P/r", 12).state == state


def test_diff_without_clone_explains(monkeypatch):
    monkeypatch.setattr(azure_host, "_clone_path", lambda repo: None)
    routes = {("GET", PR): httpx.Response(200, json=pr_json())}
    with pytest.raises(Invalid, match="no unified diff API: clone the repo"):
        host(routes).diff("P/r", 12)


def test_diff_runs_git_in_the_clone(monkeypatch):
    monkeypatch.setattr(azure_host, "_clone_path", lambda repo: "/work/r")
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="DIFF", stderr="")
    monkeypatch.setattr(azure_host.subprocess, "run", run)
    routes = {("GET", PR): httpx.Response(200, json=pr_json())}
    assert host(routes).diff("P/r", 12) == "DIFF"
    assert calls[0][:4] == ["git", "-C", "/work/r", "diff"]
    assert calls[0][-1] == f"{TGT}...{SRC}"


def test_search_pull_requests_filters_client_side():
    def listing(request):
        assert request.url.params["searchCriteria.status"] == "all"
        return httpx.Response(200, json={"value": [
            {"pullRequestId": 1, "title": "Fix PROJ-1 bug", "sourceRefName": "refs/heads/x", "targetRefName": "refs/heads/main",
             "status": "active", "repository": {"webUrl": f"{ORG}/P/_git/r"}},
            {"pullRequestId": 2, "title": "other", "sourceRefName": "refs/heads/feature/proj-1-y",
             "targetRefName": "refs/heads/main", "status": "completed", "repository": {"webUrl": f"{ORG}/P/_git/r"}},
            {"pullRequestId": 3, "title": "unrelated", "sourceRefName": "refs/heads/z",
             "targetRefName": "refs/heads/main", "status": "abandoned", "repository": {"webUrl": f"{ORG}/P/_git/r"}}]})
    rows = host({("GET", "/acme/P/_apis/git/repositories/r/pullrequests"): listing}).search_pull_requests("P/r", "PROJ-1")
    assert [r["number"] for r in rows] == [1, 2]
    assert set(rows[0]) == {"number", "title", "head_branch", "base_branch", "state", "url"}
    assert rows[1]["head_branch"] == "feature/proj-1-y" and rows[1]["state"] == "MERGED"


def threads_routes(threads, me="me-id", posts=None, patches=None):
    base = f"{PR}/threads"

    def post(request):
        posts.append(json.loads(request.content))
        return httpx.Response(200, json={"id": 9, "comments": [{"id": 1}]})

    def patch(request):
        patches.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"id": 1})
    routes = {("GET", "/acme/_apis/connectionData"): httpx.Response(200, json={"authenticatedUser": {"id": me}}),
              ("GET", base): httpx.Response(200, json={"value": threads})}
    if posts is not None:
        routes[("POST", base)] = post
    if patches is not None:
        routes[("PATCH", f"{base}/5/comments/1")] = patch
    return routes


def thread(tid, author, content):
    return {"id": tid, "comments": [{"id": 1, "content": content, "author": {"id": author}}]}


def test_upsert_creates_then_edits_own_thread_only():
    posts = []
    other = thread(4, "someone-else", "<!-- assay:m --> theirs")
    client = host(threads_routes([other], posts=posts)).comment_client("P/r")
    assert isinstance(client, AzureThreads)
    url = client.upsert(12, "hello", "<!-- assay:m -->")
    assert url.startswith(f"{ORG}/P/_git/r/pullrequest/12")
    assert posts == [{"comments": [{"parentCommentId": 0, "content": "hello", "commentType": "text"}],
                      "status": "active"}]
    patches = []
    mine = thread(5, "me-id", "<!-- assay:m --> old")
    client = host(threads_routes([other, mine], patches=patches)).comment_client("P/r")
    assert client.find(12, "<!-- assay:m -->")["id"] == "5:1"
    client.upsert(12, "new", "<!-- assay:m -->")
    assert patches == [(f"{PR}/threads/5/comments/1", {"content": "new"})]


def test_commit_status_maps_state_and_posts_to_the_pr():
    posted = []

    def post(request):
        posted.append(json.loads(request.content))
        return httpx.Response(200, json={"id": 1})
    routes = threads_routes([thread(5, "me-id", "m")])
    routes[("POST", f"{PR}/statuses")] = post
    client = host(routes).comment_client("P/r")
    client.find(12, "m")
    assert client.commit_status(SRC, "failure", "Assay verdict", "x" * 300, "https://x/y") is True
    body = posted[0]
    assert body["state"] == "failed" and body["context"] == {"name": "Assay verdict", "genre": "assay"}
    assert body["targetUrl"] == "https://x/y" and len(body["description"]) <= 140


def test_commit_status_403_returns_false():
    routes = threads_routes([thread(5, "me-id", "m")])
    routes[("POST", f"{PR}/statuses")] = httpx.Response(403, json={})
    client = host(routes).comment_client("P/r")
    client.find(12, "m")
    assert client.commit_status(SRC, "success", "Assay verdict", "ok") is False


def test_commit_status_without_a_known_pull_request_is_false():
    assert host({}).comment_client("P/r").commit_status(SRC, "success", "c", "d") is False


def test_no_api_url_is_invalid():
    with pytest.raises(Invalid, match="organization"):
        AzureReposHost(TOKEN).pull_request("P/r", 1)


def test_registered_with_bang_separator():
    t = code_hosts.get("azure")
    assert (t.label, t.ref_sep, t.token_env) == ("Azure Repos", "!", ("SYSTEM_ACCESSTOKEN", "ASSAY_AZURE_TOKEN"))
    assert PrRef("azure", "P/r", 12).canonical == "P/r!12"


def test_refused_token_is_unavailable_without_the_token():
    with pytest.raises(Unavailable) as err:
        host({("GET", PR): httpx.Response(401)}).pull_request("P/r", 12)
    assert TOKEN not in str(err.value)


def test_missing_url_names_the_real_settings():
    with pytest.raises(Invalid) as caught:
        AzureReposHost(TOKEN, api=None).pull_request("P/r", 12)
    message = caught.value.message
    assert "tracker.base_url" in message and "code_hosts.azure.base_url" in message and "--host-url" in message
    assert "code.api" not in message and "--azure-url" not in message
