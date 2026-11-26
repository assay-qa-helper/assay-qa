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
