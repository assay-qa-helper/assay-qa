import json
import os
from pathlib import Path

import httpx
import pytest

from assay import config, connectors
from assay.connectors.youtrack import YouTrackConnector
from assay.errors import Invalid, NotApproved

ISSUE = json.loads((Path(__file__).parent / "fixtures" / "youtrack" / "ACME-12.json").read_text())
BASE = "https://yt.example.test"


def handler_for(issue=ISSUE, calls=None):
    def handler(request: httpx.Request):
        if calls is not None:
            calls.append((request.method, request.url.path, request.content.decode() or None))
        assert request.headers["Authorization"] == "Bearer tok"
        path = request.url.path
        if request.method == "GET" and path == "/api/issues/ACME-12":
            return httpx.Response(200, json=issue)
        if request.method == "GET" and path.startswith("/api/issues/"):
            return httpx.Response(404, json={"error": "Not Found"})
        if request.method == "GET" and path == "/api/issues":
            return httpx.Response(200, json=[{"idReadable": "ACME-12", "summary": "Share a notebook with a teammate"}])
        if request.method == "POST" and path == "/api/issues/ACME-12/comments":
            return httpx.Response(200, json={"id": "4-1"})
        if request.method == "GET" and path == "/api/tags":
            return httpx.Response(200, json=[])
        if request.method == "POST" and path == "/api/tags":
            return httpx.Response(200, json={"id": "6-1", "name": "qa-reviewed"})
        if request.method == "POST" and path == "/api/issues/ACME-12/tags":
            return httpx.Response(200, json={"id": "6-1"})
        return httpx.Response(500)
    return handler


def yt(handler):
    return YouTrackConnector(BASE, "tok", transport=httpx.MockTransport(handler))


@pytest.fixture
def tracked(svc, project):
    return svc.update_project_settings("ACME", 1, {"tracker": {"type": "youtrack", "base_url": BASE, "token_alias": "yt"}})


def test_fetch_maps_fields():
    issue = yt(handler_for()).fetch_issue("ACME-12")
    assert (issue.key, issue.title, issue.status, issue.sprint) == ("ACME-12", "Share a notebook with a teammate", "In Progress", "Sprint 14")
    assert issue.fix_versions == ["2.4"]
    assert issue.comments[0]["author"] == "pm" and issue.comments[0]["text"].startswith("Editors")
    assert issue.links == [{"type": "Relates", "key": "ACME-7"}]
    assert issue.attachments == [{"name": "mock.png", "url": BASE + "/api/files/1-2?sign=x"}]
    assert issue.url == BASE + "/issue/ACME-12"


def test_custom_field_names_configurable():
    renamed = dict(ISSUE, customFields=[{"name": "Stage", "value": {"name": "Review"}}])
    c = YouTrackConnector(BASE, "tok", fields={"status": "Stage"}, transport=httpx.MockTransport(handler_for(renamed)))
    assert c.fetch_issue("ACME-12").status == "Review"


def test_fetch_stores_snapshot_source(svc, tracked):
    issue, src = connectors.fetch_story(svc, "ACME", "ACME-12", yt(handler_for()))
    assert src.kind == "issue_snapshot" and src.origin == BASE + "/issue/ACME-12"
    assert "Only the owner sees the Share button" in src.content
    assert "Editors should **not** be able to share." in src.content
    assert src.metadata["key"] == "ACME-12" and "raw" not in src.metadata


@pytest.mark.parametrize("kind,code", [("connect", "unavailable"), (401, "unavailable"), (404, "not_found")])
def test_fetch_errors_store_nothing(svc, tracked, kind, code):
    def handler(request):
        if kind == "connect":
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(kind)
    with pytest.raises(Exception) as exc:
        connectors.fetch_story(svc, "ACME", "ACME-12", yt(handler))
    assert exc.value.code == code
    assert svc.find_sources("ACME", BASE + "/issue/ACME-12") == []


def test_comment_requires_tracker_write_gate(svc, tracked):
    calls = []
    c = yt(handler_for(calls=calls))
    with pytest.raises(NotApproved):
        connectors.post_comment(svc, "ACME-12", "Q1?", c)
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    with pytest.raises(NotApproved):
        connectors.post_comment(svc, "ACME-12", "Q1?", c)
    svc.approve_gate("ACME-12", "tracker_write")
    assert connectors.post_comment(svc, "ACME-12", "Q1?", c) == "4-1"
    assert ("POST", "/api/issues/ACME-12/comments", json.dumps({"text": "Q1?"})) in [
        (m, p, b and json.dumps(json.loads(b))) for m, p, b in calls]
    connectors.add_tag(svc, "ACME-12", "qa-reviewed", c)


def test_missing_token_alias_message(svc, tracked):
    with pytest.raises(Invalid, match="assay secret set yt"):
        connectors.for_project(svc.get_project("ACME"))


def test_no_tracker_configured(svc, project):
    with pytest.raises(Invalid, match="tracker"):
        connectors.for_project(svc.get_project("ACME"))


def test_search():
    assert yt(handler_for()).search("sharing")[0].key == "ACME-12"


@pytest.mark.skipif(not os.environ.get("ASSAY_LIVE_YOUTRACK_URL"), reason="live YouTrack not configured")
def test_live_fetch():
    c = YouTrackConnector(os.environ["ASSAY_LIVE_YOUTRACK_URL"], os.environ["ASSAY_LIVE_YOUTRACK_TOKEN"])
    issue = c.fetch_issue(os.environ["ASSAY_LIVE_YOUTRACK_ISSUE"])
    assert issue.key == os.environ["ASSAY_LIVE_YOUTRACK_ISSUE"]


VCS = [
    {"$type": "VcsChange", "id": "1", "version": "a1b2c3d", "text": "Share dialog: hide for editors",
     "urls": ["https://github.com/acme/web/commit/a1b2c3d"], "state": 0, "date": 1764000000000,
     "author": {"login": "dev1"}},
    {"$type": "PullRequest", "id": "2", "idReadable": "42", "title": "ACME-12 sharing rules", "text": "",
     "url": "https://github.com/acme/web/pull/42", "state": {"id": "OPEN"}, "date": 1764000100000,
     "author": {"login": "dev1"}},
    {"$type": "VcsChange", "id": "3", "version": "dead000", "text": "unrelated", "urls": [], "state": 2,
     "date": 1764000200000, "author": {"login": "dev2"}},
]


def test_linked_changes_lists_commits_and_pull_requests_not_detached():
    def handler(request):
        assert request.url.path == "/api/issues/ACME-12/vcsChanges"
        assert "$type" in request.url.params["fields"]
        return httpx.Response(200, json=VCS)
    changes = yt(handler).linked_changes("ACME-12")
    assert [c["kind"] for c in changes] == ["commit", "pull_request"]
    assert changes[0]["commit"] == "a1b2c3d" and changes[0]["urls"] == ["https://github.com/acme/web/commit/a1b2c3d"]
    assert changes[1]["url"] == "https://github.com/acme/web/pull/42" and changes[1]["state"] == "OPEN"


def test_story_changes_cli(tracked, run_cli, monkeypatch):
    monkeypatch.setattr(connectors, "for_project", lambda p: yt(lambda r: httpx.Response(200, json=VCS)))
    out = run_cli("story", "changes", "ACME-12", "--project", "ACME")
    assert len(out["changes"]) == 2


def bug_handler(calls):
    def handler(request: httpx.Request):
        calls.append((request.method, request.url.path, request.content))
        if request.method == "GET" and request.url.path == "/api/admin/projects":
            return httpx.Response(200, json=[{"id": "0-7", "shortName": "ACME"}])
        if request.method == "POST" and request.url.path == "/api/issues":
            return httpx.Response(200, json={"idReadable": "ACME-99"})
        if request.method == "POST" and request.url.path == "/api/commands":
            return httpx.Response(200, json={})
        if request.method == "POST" and request.url.path == "/api/issues/ACME-99/attachments":
            return httpx.Response(200, json=[{"id": "8-1", "name": "shot.png"}])
        return httpx.Response(500)
    return handler


def test_create_bug_applies_fields_links_and_attachments(tmp_path):
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"\x89PNG")
    calls = []
    key = yt(bug_handler(calls)).create_issue(
        "ACME", "Share button shown to editors", "**Steps to reproduce:**\n1. …",
        fields={"Type": "Bug", "Priority": "Show-stopper"}, links=[("relates to", "ACME-12")], attachments=[shot])
    assert key == "ACME-99"
    created = json.loads([c for c in calls if c[1] == "/api/issues"][0][2])
    assert created == {"project": {"id": "0-7"}, "summary": "Share button shown to editors",
                       "description": "**Steps to reproduce:**\n1. …"}
    command = json.loads([c for c in calls if c[1] == "/api/commands"][0][2])
    assert command == {"query": "Type Bug Priority Show-stopper relates to ACME-12", "issues": [{"idReadable": "ACME-99"}]}
    assert any(c[1] == "/api/issues/ACME-99/attachments" for c in calls)


def test_command_values_with_spaces_are_braced():
    from assay.connectors.youtrack import build_command
    assert build_command({"Priority": "Very High", "Type": "Bug"}, [("relates to", "ACME-1")]) == \
        "Priority {Very High} Type Bug relates to ACME-1"
    with pytest.raises(Invalid):
        build_command({"Priority": "a}b"}, [])


def test_bug_create_cli(tracked, run_cli, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(connectors, "for_project", lambda p: yt(bug_handler(calls)))
    f = tmp_path / "bug.json"
    f.write_text(json.dumps({"project": "ACME", "summary": "Share button shown to editors", "description": "d",
                             "fields": {"Type": "Bug"}, "links": [{"type": "relates to", "key": "ACME-12"}]}))
    out = run_cli("bug", "create", "--file", f, "--project", "ACME")
    assert out["key"] == "ACME-99"


ARTICLES = {
    "KB-A-1": {"idReadable": "KB-A-1", "summary": "Checkout guide", "content": "Pick a **delivery** option.",
               "childArticles": [{"idReadable": "KB-A-2"}]},
    "KB-A-2": {"idReadable": "KB-A-2", "summary": "Release checklist", "content": "- [ ] Each payment method works",
               "childArticles": []},
}


def article_handler(request):
    assert request.headers["Authorization"] == "Bearer tok"
    key = request.url.path.rsplit("/", 1)[-1]
    if request.url.path.startswith("/api/articles/") and key in ARTICLES:
        assert "content" in request.url.params["fields"]
        return httpx.Response(200, json=ARTICLES[key])
    return httpx.Response(404, json={"error": "Not Found"})


def test_fetch_article_stores_document_source(svc, tracked):
    out = connectors.fetch_articles(svc, "ACME", "KB-A-1", yt(article_handler))
    assert [r["article"] for r in out["ingested"]] == ["KB-A-1"]
    src = svc.get_source(out["ingested"][0]["source_id"])
    assert src.kind == "document" and src.title == "Checkout guide"
    assert src.origin == BASE + "/articles/KB-A-1"
    assert "Pick a **delivery** option." in src.content


def test_fetch_article_with_children_and_unchanged_refetch(svc, tracked):
    out = connectors.fetch_articles(svc, "ACME", "KB-A-1", yt(article_handler), children=True)
    assert [r["article"] for r in out["ingested"]] == ["KB-A-1", "KB-A-2"]
    again = connectors.fetch_articles(svc, "ACME", "KB-A-1", yt(article_handler), children=True)
    assert again["ingested"] == [] and len(again["unchanged"]) == 2


def test_missing_article_is_not_found(svc, tracked):
    from assay.errors import NotFound

    with pytest.raises(NotFound):
        connectors.fetch_articles(svc, "ACME", "KB-A-9", yt(article_handler))


def test_kb_article_cli(tracked, run_cli, monkeypatch):
    monkeypatch.setattr(connectors, "for_project", lambda p: yt(article_handler))
    out = run_cli("kb", "article", "KB-A-1", "--children", "--project", "ACME")
    assert len(out["ingested"]) == 2
