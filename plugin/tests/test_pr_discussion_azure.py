"""PR discussion on Azure Repos: threads read as comments, Build Service identities treated as bots, and trust only
from accept-from entries (Azure has no per-user permission or team lookup here)."""
import argparse

import httpx

from assay import ci, pr_discussion
from assay.code_hosts.azure import AzureReposHost

TOKEN = "azure-pat-supersecret"
ORG = "https://dev.azure.com/acme"
PR = "/acme/P/_apis/git/repositories/r/pullrequests/12"
ME = "me-id"
ACCEPT_WARNING = "Azure Repos: on-reply accept trusts only accept-from entries"
TEAM_WARNING = "Azure Repos: team: entries are not supported; nobody from them is trusted"


def comment(cid, unique, content, ctype="text", author_id=None, parent=0, display=None, when="2026-12-01T10:00:00Z"):
    return {"id": cid, "parentCommentId": parent, "content": content, "commentType": ctype,
            "publishedDate": when, "lastUpdatedDate": when,
            "author": {"id": author_id or f"id-{unique}", "uniqueName": unique, "displayName": display or unique}}


def source(threads, seen=None):
    routes = {("GET", "/acme/_apis/connectionData"): httpx.Response(200, json={"authenticatedUser": {"id": ME}}),
              ("GET", f"{PR}/threads"): httpx.Response(200, json={"value": threads})}

    def handler(request):
        if seen is not None:
            seen.append(request)
        return routes.get((request.method, request.url.path)) or httpx.Response(404, json={"message": "not found"})

    host = AzureReposHost(TOKEN, api=ORG, transport=httpx.MockTransport(handler))
    return pr_discussion.AzureDiscussion(host.comment_client("P/r"))


def two_authors():
    return [{"id": 3, "comments": [comment(1, "ann@acme.com", "please fix"),
                                   comment(2, "dev@acme.com", "done", parent=1, when="2026-12-01T11:00:00Z")]}]


def test_azure_discussion_skips_system_and_build_service():
    threads = [
        {"id": 1, "comments": [comment(1, "build", "Policy check passed", ctype="system")]},
        {"id": 2, "comments": [comment(1, "x@acme.com", "Fabrikam Build Service (acme)",
                                       display="Fabrikam Build Service (acme)")]},
        {"id": 3, "comments": [comment(1, "acme\\Project Collection Build Service (acme)", "automated note")]},
        {"id": 4, "comments": [comment(1, "renovate[bot]", "bump deps")]},
        {"id": 5, "comments": [comment(1, "ann@acme.com", "", ctype="text")]},     # no text: skipped
        {"id": 6, "comments": [comment(1, "ann@acme.com", "please fix"),
                               comment(2, "dev@acme.com", "done", parent=1, when="2026-12-01T11:00:00Z")]},
        {"id": 7, "threadContext": {"filePath": "/src/app.py", "rightFileStart": {"line": 4, "offset": 1}},
         "comments": [comment(1, "dev@acme.com", "inline note", when="2026-12-01T12:00:00Z")]},
        {"id": 8, "isDeleted": True, "comments": [comment(1, "ann@acme.com", "gone")]},
    ]
    result = pr_discussion.collect(source(threads), 12)
    comments = result["comments"]
    # a display name is not an identity: only the Build Service uniqueName, and [bot], make a bot
    assert [(c["id"], c["author"]) for c in comments] == [
        ("2.1", "x@acme.com"), ("6.1", "ann@acme.com"), ("6.2", "dev@acme.com"), ("7.1", "dev@acme.com")]
    assert comments[2]["in_reply_to"] == "6.1"
    inline = comments[3]
    assert inline["kind"] == "inline" and inline["path"] == "src/app.py" and inline["line"] == 4
    assert inline["url"] == f"{ORG}/P/_git/r/pullrequest/12?discussionId=7"
    assert comments[1]["kind"] == "conversation"
    assert all(c["permission"] is None and not c["trusted"] and not c["withheld"] for c in comments)
    assert result["previous"] is None and result["commits_since"] == []
    assert result["warnings"] == []
    assert TOKEN not in pr_discussion.render(result)


def test_azure_build_identities_by_unique_name_or_descriptor_are_bots():
    build = comment(1, "Build\\0b7c1f2e-1111-4222-8333-444455556666", "automated", display="x")
    svc = comment(1, "someone", "automated too")
    svc["author"]["descriptor"] = "svc.YmFzZTY0"
    threads = [{"id": 1, "comments": [build]}, {"id": 2, "comments": [svc]},
               {"id": 3, "comments": [comment(1, "[bot] fan", "a person whose name starts with [bot]")]},
               {"id": 4, "comments": [comment(1, "dependabot[bot]", "bump")]}]
    result = pr_discussion.collect(source(threads), 12)
    assert [(c["id"], c["author"]) for c in result["comments"]] == [("3.1", "[bot] fan")]


def test_azure_previous_review_is_the_build_service_marker_thread():
    marker = f"Assay verdict\n{ci.COMMENT_MARKER}"
    threads = [{"id": 9, "comments": [comment(1, "Fabrikam Build Service (acme)", marker, author_id="bs")]},
               *two_authors()]
    result = pr_discussion.collect(source(threads), 12)
    assert result["previous"]["comment_url"] == f"{ORG}/P/_git/r/pullrequest/12?discussionId=9"
    assert [c["id"] for c in result["comments"]] == ["3.1", "3.2"]


def test_azure_previous_review_by_the_tokens_own_user():
    marker = f"Assay verdict\n{ci.COMMENT_MARKER}"
    threads = [{"id": 9, "comments": [comment(1, "pat-user@acme.com", marker, author_id=ME)]}, *two_authors()]
    result = pr_discussion.collect(source(threads), 12)
    assert result["previous"]["comment_url"].endswith("discussionId=9")


def test_azure_accept_trusts_only_accept_from():
    result = pr_discussion.collect(source(two_authors()), 12, on_reply="accept", accept_from=["dev@acme.com"])
    assert {c["author"]: c["trusted"] for c in result["comments"]} == {"ann@acme.com": False, "dev@acme.com": True}
    assert result["warnings"].count(ACCEPT_WARNING) == 1


def test_azure_accept_from_has_no_accept_warning():
    result = pr_discussion.collect(source(two_authors()), 12, on_reply="accept-from", accept_from=["DEV@acme.com"])
    assert {c["author"]: c["trusted"] for c in result["comments"]} == {"ann@acme.com": False, "dev@acme.com": True}
    assert ACCEPT_WARNING not in result["warnings"]


def test_azure_keep_trusts_nobody():
    result = pr_discussion.collect(source(two_authors()), 12, on_reply="keep", accept_from=["dev@acme.com"])
    assert not any(c["trusted"] for c in result["comments"]) and result["warnings"] == []


def test_azure_team_entry_trusts_nobody():
    result = pr_discussion.collect(source(two_authors()), 12, on_reply="accept-from",
                                   accept_from=["team:acme/qa", "team:acme/dev"])
    assert not any(c["trusted"] for c in result["comments"])
    assert result["warnings"].count(TEAM_WARNING) == 1
    assert not [w for w in result["warnings"] if w.startswith("Could not read team")]


def discussion_args(tmp_path, **kw):
    values = {"repo": "P/r", "pr": 12, "out": str(tmp_path / "d.md"), "on_reply": "keep", "accept_from": "",
              "authors": "collaborators", "host": "azure", "host_url": f"{ORG}/"}
    values.update(kw)
    return argparse.Namespace(**values)


def test_cli_discussion_on_azure_uses_the_host_url_and_the_run_token(tmp_path, monkeypatch):
    from assay.cli import pr as pr_cli

    seen = {}

    def fake_collect(src, pr, on_reply, accept_from, authors):
        seen.update(src=src, pr=pr, on_reply=on_reply, accept_from=accept_from)
        return {"previous": None, "questions_asked": [], "commits_since": [], "comments": [], "warnings": []}

    monkeypatch.setattr(pr_discussion, "collect", fake_collect)
    monkeypatch.setenv("ASSAY_CI", "1")
    monkeypatch.setenv("SYSTEM_ACCESSTOKEN", "run-token-xyz")
    out = pr_cli.discussion(discussion_args(tmp_path, on_reply="accept", accept_from="dev@acme.com, team:a/b"))
    src = seen["src"]
    assert isinstance(src, pr_discussion.AzureDiscussion)
    assert src.client.api == ORG and src.client.repo == "P/r"
    assert src.client.http._client.headers.get("Authorization") == "Bearer run-token-xyz"
    assert seen["accept_from"] == ["dev@acme.com", "team:a/b"] and seen["pr"] == 12
    assert (tmp_path / "d.md").is_file() and out["comments"] == 0
