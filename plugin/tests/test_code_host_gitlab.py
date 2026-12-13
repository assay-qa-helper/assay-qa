import json
import subprocess

import httpx
import pytest

from assay import code_hosts
from assay.code_hosts import gitlab as gitlab_host
from assay.code_hosts import parse_pr_ref
from assay.code_hosts.gitlab import GitLabHost, GitLabNotes, parse_url
from assay.errors import Invalid

TOKEN = "glpat-supersecret"
BASE = "https://gitlab.com"
MR = "/api/v4/projects/acme/notes/merge_requests/7"
HEAD = "h" * 40
BASE_SHA = "b" * 40
WEB = f"{BASE}/acme/notes/-/merge_requests/7"


def transport(routes, seen=None):
    def handler(request: httpx.Request):
        if seen is not None:
            seen.append(request)
        key = (request.method, request.url.path)
        if key not in routes:
            return httpx.Response(404, json={"message": "404 Not Found"})
        answer = routes[key]
        return answer(request) if callable(answer) else answer
    return httpx.MockTransport(handler)


def mr_json(state="opened", **extra):
    body = {"iid": 7, "title": "Add login", "description": "Body", "state": state, "draft": False,
            "source_branch": "feature/NOTES-7", "target_branch": "main", "web_url": WEB,
            "source_project_id": 11, "target_project_id": 11,
            "diff_refs": {"base_sha": BASE_SHA, "head_sha": HEAD, "start_sha": BASE_SHA}}
    body.update(extra)
    return body


def host(routes, seen=None, api=BASE):
    return GitLabHost(TOKEN, api=api, transport=transport(routes, seen))


def test_parse_url_forms():
    assert parse_url("https://gitlab.com/acme/sub/notes/-/merge_requests/7") == ("gitlab.com", "acme/sub/notes", 7)
    assert parse_url("https://gl.corp/acme/sub/notes/-/merge_requests/7/diffs") == ("gl.corp", "acme/sub/notes", 7)
    assert parse_url("https://gl.corp/acme/notes/-/merge_requests/7?tab=commits") == ("gl.corp", "acme/notes", 7)
    assert parse_url("https://gl.corp/acme/notes/-/merge_requests/7#note_5") == ("gl.corp", "acme/notes", 7)
    assert parse_url("https://gitlab.com/acme/notes/-/issues/7") is None
    assert parse_url("https://gitlab.com/acme/notes/merge_requests/7") is None


def test_parse_url_encodes_each_part_once():
    assert parse_url("https://gitlab.com/acme/my%20group/notes/-/merge_requests/7")[1] == "acme/my%20group/notes"


def test_gitlab_mr_url_routes_to_gitlab_and_others_stay():
    assert parse_pr_ref("https://gitlab.com/acme/notes/-/merge_requests/7").host == "gitlab"
    assert parse_pr_ref("https://github.com/o/r/pull/3").host == "github"
    assert parse_pr_ref("https://dev.azure.com/acme/P/_git/r/pullrequest/12").host == "azure"
    ref = parse_pr_ref("acme/sub/notes!7", default_host="gitlab")
    assert (ref.host, ref.repo, ref.number) == ("gitlab", "acme/sub/notes", 7)
    assert ref.canonical == "acme/sub/notes!7"


def test_host_type_is_registered_with_its_token_variable():
    t = code_hosts.get("gitlab")
    assert (t.label, t.ref_sep, t.token_env) == ("GitLab", "!", ("ASSAY_GITLAB_TOKEN",))
    assert code_hosts.names()[:3] == ["azure", "gitlab", "github"]


def diffs_pages():
    first = httpx.Response(200, headers={"x-next-page": "2"}, json=[
        {"new_path": "src/a.py", "old_path": "src/a.py", "diff": "@@ -1,2 +1,3 @@\n keep\n-old\n+new\n+more\n"}])
    second = httpx.Response(200, json=[
        {"new_path": "docs/b.md", "old_path": "docs/b.md", "diff": "@@ -1 +1 @@\n-x\n+++ y\n\\ No newline at end of file\n"}])

    def answer(request):
        return second if request.url.params.get("page") == "2" else first
    return answer


def test_pull_request_maps_state_refs_and_files():
    seen = []
    routes = {("GET", MR): httpx.Response(200, json=mr_json(draft=True)),
              ("GET", f"{MR}/diffs"): diffs_pages(),
              ("GET", f"{MR}/commits"): httpx.Response(200, json=[
                  {"id": "c1", "title": "First", "message": "First\n\nlong"}, {"id": "c2", "title": "Second"}])}
    pr = host(routes, seen).pull_request("acme/notes", 7)
    assert (pr.number, pr.title, pr.body, pr.url) == (7, "Add login", "Body", WEB)
    assert (pr.state, pr.draft, pr.base_ref, pr.head_ref) == ("OPEN", True, "main", "feature/NOTES-7")
    assert (pr.base_sha, pr.head_sha) == (BASE_SHA, HEAD)
    assert pr.files == [{"path": "src/a.py", "additions": 2, "deletions": 1},
                        {"path": "docs/b.md", "additions": 1, "deletions": 1}]
    assert pr.commits == [{"oid": "c1", "messageHeadline": "First"}, {"oid": "c2", "messageHeadline": "Second"}]
    assert not any(r.url.path.endswith("/changes") for r in seen)
    assert all(r.headers["private-token"] == TOKEN for r in seen)


@pytest.mark.parametrize("state,expected", [("opened", "OPEN"), ("merged", "MERGED"), ("closed", "CLOSED"),
                                            ("locked", "CLOSED")])
def test_state_mapping(state, expected):
    routes = {("GET", MR): httpx.Response(200, json=mr_json(state=state)),
              ("GET", f"{MR}/diffs"): httpx.Response(200, json=[]),
              ("GET", f"{MR}/commits"): httpx.Response(200, json=[])}
    assert host(routes).pull_request("acme/notes", 7).state == expected


def test_fork_is_detected_by_project_ids():
    same = {("GET", MR): httpx.Response(200, json=mr_json())}
    forked = {("GET", MR): httpx.Response(200, json=mr_json(source_project_id=99))}
    assert host(same).is_fork("acme/notes", 7) is False
    assert host(forked).is_fork("acme/notes", 7) is True


def test_diff_without_clone_uses_raw_diffs(monkeypatch):
    monkeypatch.setattr(gitlab_host, "_clone_path", lambda repo: None)
    routes = {("GET", f"{MR}/raw_diffs"): httpx.Response(200, content=b"diff --git a/x b/x\n+new\n")}
    assert host(routes).diff("acme/notes", 7) == "diff --git a/x b/x\n+new\n"


def test_diff_runs_git_in_the_clone(monkeypatch):
    monkeypatch.setattr(gitlab_host, "_clone_path", lambda repo: "/work/notes")
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="DIFF", stderr="")
    monkeypatch.setattr(gitlab_host.subprocess, "run", run)
    routes = {("GET", MR): httpx.Response(200, json=mr_json())}
    assert host(routes).diff("acme/notes", 7) == "DIFF"
    assert calls[0][:4] == ["git", "-C", "/work/notes", "diff"] and calls[0][-1] == f"{BASE_SHA}...{HEAD}"


def test_head_commit_is_known_before_gitlab_computes_diff_refs():
    routes = {("GET", MR): httpx.Response(200, json=mr_json(diff_refs=None, sha=HEAD)),
              ("GET", f"{MR}/diffs"): httpx.Response(200, json=[]),
              ("GET", f"{MR}/commits"): httpx.Response(200, json=[])}
    pr = host(routes).pull_request("acme/notes", 7)
    assert (pr.base_sha, pr.head_sha) == ("", HEAD)


def test_diff_without_base_sha_uses_raw_diffs_and_runs_no_git(monkeypatch):
    monkeypatch.setattr(gitlab_host, "_clone_path", lambda repo: "/work/notes")
    calls = []
    monkeypatch.setattr(gitlab_host.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    routes = {("GET", MR): httpx.Response(200, json=mr_json(diff_refs=None, sha=HEAD)),
              ("GET", f"{MR}/raw_diffs"): httpx.Response(200, content=b"diff --git a/x b/x\n+new\n")}
    assert host(routes).diff("acme/notes", 7) == "diff --git a/x b/x\n+new\n"
    assert calls == []


def test_search_uses_hash_n_for_an_issue_key():
    seen = []
    listing = httpx.Response(200, json=[
        {"iid": 3, "title": "Fix 12", "source_branch": "fix-12", "target_branch": "main", "state": "merged",
         "web_url": f"{BASE}/acme/notes/-/merge_requests/3"}])
    routes = {("GET", "/api/v4/projects/acme/notes/merge_requests"): listing}
    rows = host(routes, seen).search_pull_requests("acme/notes", "acme/notes#12")
    params = seen[0].url.params
    assert params["search"] == "#12" and params["state"] == "all" and params["in"] == "title,description"
    assert rows == [{"number": 3, "title": "Fix 12", "head_branch": "fix-12", "base_branch": "main",
                     "state": "MERGED", "url": f"{BASE}/acme/notes/-/merge_requests/3"}]
    host(routes, seen).search_pull_requests("acme/notes", "NOTES-12")
    assert seen[1].url.params["search"] == "NOTES-12"


def test_search_is_capped_at_100():
    page = [{"iid": n, "title": "t", "source_branch": "s", "target_branch": "m", "state": "opened", "web_url": ""}
            for n in range(100)]
    routes = {("GET", "/api/v4/projects/acme/notes/merge_requests"):
              httpx.Response(200, headers={"x-next-page": "2"}, json=page)}
    assert len(host(routes).search_pull_requests("acme/notes", "x")) == 100


NOTES = f"{MR}/notes"
ME = {"id": 5, "username": "assay-bot"}


def note(nid, author, body, system=False):
    return {"id": nid, "body": body, "system": system, "author": {"id": author}}


def notes_routes(notes, posts=None, puts=None):
    def post(request):
        posts.append(json.loads(request.content))
        return httpx.Response(201, json={"id": 90, "body": "x"})

    def put(request):
        puts.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"id": 31})
    routes = {("GET", "/api/v4/user"): httpx.Response(200, json=ME),
              ("GET", MR): httpx.Response(200, json=mr_json()),
              ("GET", NOTES): httpx.Response(200, json=notes)}
    if posts is not None:
        routes[("POST", NOTES)] = post
    if puts is not None:
        routes[("PUT", f"{NOTES}/31")] = put
    return routes


MARK = "<!-- assay:pr-check -->"


def test_upsert_creates_then_edits_own_note_only():
    posts = []
    theirs = note(30, 8, f"{MARK} theirs")
    system = note(29, 5, f"{MARK} changed", system=True)
    client = host(notes_routes([theirs, system], posts=posts)).comment_client("acme/notes")
    assert isinstance(client, GitLabNotes)
    url = client.upsert(7, f"{MARK} hello", MARK)
    assert url == f"{WEB}#note_90" and posts == [{"body": f"{MARK} hello"}]
    puts = []
    mine = note(31, 5, f"{MARK} old")
    client = host(notes_routes([theirs, system, mine], puts=puts)).comment_client("acme/notes")
    found = client.find(7, MARK)
    assert found == {"id": 31, "body": f"{MARK} old", "url": f"{WEB}#note_31"}
    assert client.upsert(7, "new", MARK) == f"{WEB}#note_31"
    assert puts == [(f"{NOTES}/31", {"body": "new"})]


def test_edit_before_find_is_refused():
    with pytest.raises(Invalid, match="edit follows find"):
        host(notes_routes([])).comment_client("acme/notes").edit(31, "x")


def test_marker_survives_body_normalisation():
    stored = f"line one  \r\nline two\t\r\n\r\n{MARK}  \r\n"
    client = host(notes_routes([note(31, 5, stored)])).comment_client("acme/notes")
    assert client.find(7, MARK)["id"] == 31


def test_the_token_user_is_read_once():
    seen = []
    client = host(notes_routes([note(31, 5, MARK)]), seen).comment_client("acme/notes")
    client.find(7, MARK)
    client.find(7, MARK)
    assert sum(r.url.path == "/api/v4/user" for r in seen) == 1
    assert client.user() == ME


def test_unreadable_identity_does_not_post():
    routes = notes_routes([], posts=[])
    routes[("GET", "/api/v4/user")] = httpx.Response(401, json={})
    with pytest.raises(Exception, match="401"):
        host(routes).comment_client("acme/notes").upsert(7, "x", MARK)


def test_commit_status_sends_pipeline_id_and_403_returns_false():
    posted = []

    def post(request):
        posted.append((request.url.path, json.loads(request.content)))
        return httpx.Response(201, json={"id": 1})
    path = f"/api/v4/projects/acme/notes/statuses/{HEAD}"
    api = gitlab_host.GitLabAPI(BASE, TOKEN, transport=transport({("POST", path): post}))
    client = GitLabNotes(api, "acme/notes", pipeline_id=88)
    assert client.commit_status(HEAD, "failure", "Assay verdict", "d", "https://x/y") is True
    assert posted[0] == (path, {"state": "failed", "name": "Assay verdict", "description": "d",
                                "target_url": "https://x/y", "pipeline_id": 88})
    for given, sent in (("success", "success"), ("error", "failed"), ("pending", "pending")):
        client.commit_status(HEAD, given, "c", "d")
        assert posted[-1][1]["state"] == sent
    assert "target_url" not in posted[-1][1]
    no_pipeline = GitLabNotes(api, "acme/notes")
    no_pipeline.commit_status(HEAD, "success", "c", "d")
    assert "pipeline_id" not in posted[-1][1]
    for status in (401, 403):
        denied = gitlab_host.GitLabAPI(BASE, TOKEN, transport=transport({("POST", path): httpx.Response(status)}))
        assert GitLabNotes(denied, "acme/notes").commit_status(HEAD, "success", "c", "d") is False


def test_discussions_user_and_member_level():
    routes = notes_routes([])
    routes[("GET", f"{MR}/discussions")] = httpx.Response(200, json=[{"id": "d1", "notes": [{"id": 1}]}])
    routes[("GET", "/api/v4/projects/acme/notes/members/all/5")] = httpx.Response(200, json={"access_level": 30})
    routes[("GET", "/api/v4/projects/acme/notes/members/all/6")] = httpx.Response(404, json={})
    routes[("GET", "/api/v4/projects/acme/notes/members/all/7")] = httpx.Response(403, json={})
    client = host(routes).comment_client("acme/notes")
    assert [d["id"] for d in client.discussions(7)] == ["d1"]
    assert client.member_level(5) == 30
    assert client.member_level(6) is None
    assert client.member_level(7) is None


def test_a_project_path_with_subgroups_is_encoded_once():
    seen = []
    routes = {("GET", "/api/v4/projects/acme/sub/notes/merge_requests/7"): httpx.Response(200, json=mr_json())}
    host(routes, seen).is_fork("acme/sub/notes", 7)
    assert seen[0].url.raw_path.startswith(b"/api/v4/projects/acme%2Fsub%2Fnotes/merge_requests/7")


def test_a_self_managed_instance_url_is_used():
    seen = []
    routes = {("GET", "/gl/api/v4/projects/acme/notes/merge_requests/7"): httpx.Response(200, json=mr_json())}
    host(routes, seen, api="https://gl.corp/gl/").is_fork("acme/notes", 7)
    assert seen[0].url.host == "gl.corp"


def test_default_instance_is_gitlab_com():
    seen = []
    h = GitLabHost(TOKEN, transport=transport({("GET", MR): httpx.Response(200, json=mr_json())}, seen))
    h.is_fork("acme/notes", 7)
    assert seen[0].url.host == "gitlab.com"


def test_token_never_appears_in_errors():
    routes = {("GET", MR): httpx.Response(403, json={})}
    with pytest.raises(Exception) as exc:
        host(routes).pull_request("acme/notes", 7)
    assert TOKEN not in str(exc.value)


# host_connection: a GitLab tracker (or code_hosts.gitlab block) needs no base_url

def test_host_connection_defaults_to_gitlab_com(monkeypatch):
    from assay import secrets

    class Provider:
        def get(self, alias):
            return f"secret-of-{alias}"
    monkeypatch.setattr(secrets, "provider", lambda: Provider())
    conn = code_hosts.host_connection("gitlab", {"tracker": {"type": "gitlab"}})
    assert conn["api"] == "https://gitlab.com" and conn["token"] == "secret-of-gitlab"
    conn = code_hosts.host_connection("gitlab", {"tracker": {"type": "gitlab", "base_url": "https://gl.corp/"}})
    assert conn["api"] == "https://gl.corp"
    conn = code_hosts.host_connection("gitlab", {"tracker": {"type": "jira"},
                                                 "code_hosts": {"gitlab": {"token_alias": "gl"}}})
    assert conn["api"] == "https://gitlab.com" and conn["token"] == "secret-of-gl"
    assert code_hosts.host_connection("gitlab", {"tracker": {"type": "jira"}}) == {}
    assert code_hosts.host_connection("gitlab", None) == {}
    assert code_hosts.host_connection("azure", {"tracker": {"type": "azure"}}) == {}


def test_host_connection_gitlab_conn_builds_a_host(monkeypatch):
    from assay import secrets
    monkeypatch.setattr(secrets, "provider", lambda: type("P", (), {"get": lambda self, a: "tok"})())
    conn = code_hosts.host_connection("gitlab", {"tracker": {"type": "gitlab"}})
    assert code_hosts.get("gitlab").make(**conn).name == "gitlab"


def test_ci_runner_knows_gitlab():
    from assay import ci_runner
    assert ci_runner.HOST_LABELS["gitlab"] == "GitLab" and ci_runner.REF_SEP["gitlab"] == "!"


# replacing the named skips (gitlab is now a registered host; bitbucket is the one nobody registered)

def test_unknown_host_is_still_an_error():
    with pytest.raises(Invalid, match="unknown code host 'bitbucket'"):
        code_hosts.get("bitbucket")
    with pytest.raises(Invalid, match=r"unknown code host 'bitbucket' \(known: .*azure.*gitlab.*github"):
        code_hosts.get("bitbucket")


def test_registry_contains_three_hosts():
    assert {"github", "azure", "gitlab"} <= set(code_hosts.names())
