import json

import httpx
import pytest

from assay.connectors.github_comments import GitHubComments
from assay.connectors.github_pr import GitHubPR
from assay.errors import Unavailable

TOKEN = "ghp_supersecret123"
REPO = "o/app"


def client(handler):
    return GitHubPR(TOKEN, REPO, transport=httpx.MockTransport(handler))


def paged(pages):
    def handler(request: httpx.Request):
        page = int(request.url.params.get("page", "1"))
        headers = {}
        if page < len(pages):
            headers["Link"] = f'<https://api.github.com{request.url.path}?per_page=100&page={page + 1}>; rel="next"'
        return httpx.Response(200, json=pages[page - 1], headers=headers)
    return handler


def test_review_comments_paginate():
    pages = [[{"id": 1}], [{"id": 2}], [{"id": 3}]]
    assert [c["id"] for c in client(paged(pages)).review_comments(7)] == [1, 2, 3]


def test_issue_comments_paginate():
    pages = [[{"id": 1}, {"id": 2}], [{"id": 3}]]
    assert [c["id"] for c in client(paged(pages)).issue_comments(7)] == [1, 2, 3]


def test_reviews_and_pull():
    def handler(request):
        if request.url.path == "/repos/o/app/pulls/7":
            return httpx.Response(200, json={"head": {"sha": "abc", "repo": {"full_name": "fork/app"}},
                                             "base": {"repo": {"full_name": "o/app"}}, "draft": True})
        assert request.url.path == "/repos/o/app/pulls/7/reviews"
        return httpx.Response(200, json=[{"id": 9}])
    c = client(handler)
    assert c.pull(7) == {"head_sha": "abc", "head_repo": "fork/app", "base_repo": "o/app", "draft": True}
    assert c.reviews(7) == [{"id": 9}]


def test_commits_since_compare():
    def handler(request):
        assert request.url.path == "/repos/o/app/compare/aaa...bbb"
        return httpx.Response(200, json={"commits": [{"sha": "c1", "commit": {"message": "fix"}},
                                                     {"sha": "c2", "commit": {"message": "more"}}]})
    assert client(handler).commits_since("aaa", "bbb") == [{"sha": "c1", "message": "fix"},
                                                           {"sha": "c2", "message": "more"}]


def test_commits_since_missing_base_is_empty():
    assert client(lambda r: httpx.Response(404, json={})).commits_since("gone", "bbb") == []


def test_permission_levels_and_forbidden():
    def handler(request):
        login = request.url.path.rsplit("/", 2)[1]
        if login == "boss":
            return httpx.Response(200, json={"permission": "admin"})
        if login == "nobody":
            return httpx.Response(404, json={})
        return httpx.Response(403, json={})
    c = client(handler)
    assert c.permission("boss") == "admin"
    assert c.permission("nobody") is None
    assert c.permission("x") is None


def test_team_members_forbidden_is_none():
    def handler(request):
        if request.url.path == "/orgs/o/teams/qa/members":
            return httpx.Response(200, json=[{"login": "a"}, {"login": "b"}])
        return httpx.Response(403, json={})
    c = client(handler)
    assert c.team_members("o", "qa") == {"a", "b"}
    assert c.team_members("o", "secret") is None


def test_editors_batches_and_maps():
    seen = []

    def handler(request):
        assert request.url.path == "/graphql"
        ids = json.loads(request.content)["variables"]["ids"]
        seen.append(len(ids))
        return httpx.Response(200, json={"data": {"nodes": [
            {"id": i, "editor": {"login": "ed"} if i == "n0" else None} for i in ids]}})
    out = client(handler).editors([f"n{i}" for i in range(150)])
    assert seen == [100, 50]
    assert len(out) == 150 and out["n0"] == "ed" and out["n1"] is None


def test_editors_deleted_editor_is_ghost_not_never_edited():
    def handler(request):
        return httpx.Response(200, json={"data": {"nodes": [
            {"id": "a", "lastEditedAt": "2026-01-01T00:00:00Z", "editor": None},
            {"id": "b", "lastEditedAt": None, "editor": None},
            {"id": "c", "lastEditedAt": "2026-01-01T00:00:00Z", "editor": {"login": "ed"}}]}})
    assert client(handler).editors(["a", "b", "c"]) == {"a": "ghost", "b": None, "c": "ed"}


def test_me_returns_login_or_none():
    assert client(lambda r: httpx.Response(200, json={"login": "diana"})).me() == "diana"
    assert client(lambda r: httpx.Response(403, json={})).me() is None
    assert client(lambda r: httpx.Response(404, json={})).me() is None


def test_editors_graphql_error_is_empty():
    assert client(lambda r: httpx.Response(200, json={"errors": [{"message": "x"}]})).editors(["a"]) == {}
    assert client(lambda r: httpx.Response(502, json={})).editors(["a"]) == {}
    assert client(lambda r: httpx.Response(200, json={})).editors([]) == {}


def test_react_paths_and_ignored_errors():
    calls = []

    def handler(request):
        calls.append((request.url.path, json.loads(request.content)))
        return httpx.Response(403, json={})
    c = client(handler)
    c.react(5, "eyes")
    c.react(6, "eyes", review_comment=True)
    assert calls == [("/repos/o/app/issues/comments/5/reactions", {"content": "eyes"}),
                     ("/repos/o/app/pulls/comments/6/reactions", {"content": "eyes"})]


def test_errors_never_contain_token():
    with pytest.raises(Unavailable) as err:
        client(lambda r: httpx.Response(500, json={})).issue_comments(7)
    assert TOKEN not in str(err.value)

    def boom(request):
        raise httpx.ConnectError("down", request=request)
    with pytest.raises(Unavailable) as err:
        client(boom).pull(7)
    assert TOKEN not in str(err.value)


def test_github_comments_unchanged():
    assert issubclass(GitHubComments, __import__("assay.connectors.github_api", fromlist=["x"]).GitHubAPI)
