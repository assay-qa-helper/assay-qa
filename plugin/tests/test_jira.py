import base64
import copy
import json
from pathlib import Path

import httpx
import pytest

from assay import config, connectors
from assay.connectors.jira import JiraConnector
from assay.errors import Invalid, NotApproved, NotFound, QAError, Unavailable

ISSUE = json.loads((Path(__file__).parent / "fixtures" / "jira" / "ACME-12.json").read_text())
BASE = "https://acme.atlassian.net"


def jira(handler, **kw):
    return JiraConnector(BASE, "tok", transport=httpx.MockTransport(handler), **kw)


def issue_handler(issue=ISSUE, calls=None):
    def handler(request: httpx.Request):
        if calls is not None:
            calls.append(request)
        path = request.url.path
        if request.method == "GET" and path == "/rest/api/2/issue/ACME-12":
            return httpx.Response(200, json=issue)
        if request.method == "GET" and path.startswith("/rest/api/2/issue/"):
            return httpx.Response(404, json={"errorMessages": ["Issue does not exist or you do not have permission to see it."], "errors": {}})
        if request.method == "POST" and path == "/rest/api/2/issue/ACME-12/comment":
            return httpx.Response(201, json={"id": "10501", "body": json.loads(request.content)["body"]})
        if request.method == "PUT" and path == "/rest/api/2/issue/ACME-12":
            return httpx.Response(204)
        return httpx.Response(500)
    return handler


@pytest.fixture
def tracked(svc, project):
    return svc.update_project_settings("ACME", 1, {"tracker": {"type": "jira", "base_url": BASE, "token_alias": "jira",
                                                               "email": "qa@example.test"}})


# --- auth ---------------------------------------------------------------------------------------

def test_basic_auth_when_email_given():
    seen = []
    c = jira(issue_handler(calls=seen), email="qa@example.test")
    c.fetch_issue("ACME-12")
    expected = "Basic " + base64.b64encode(b"qa@example.test:tok").decode()
    assert seen[0].headers["Authorization"] == expected


def test_bearer_auth_without_email():
    seen = []
    jira(issue_handler(calls=seen)).fetch_issue("ACME-12")
    assert seen[0].headers["Authorization"] == "Bearer tok"


def test_fetch_asks_for_all_fields_and_names():
    seen = []
    jira(issue_handler(calls=seen)).fetch_issue("ACME-12")
    assert seen[0].url.params["expand"] == "names" and seen[0].url.params["fields"] == "*all"


# --- fetch --------------------------------------------------------------------------------------

def test_fetch_maps_fields():
    issue = jira(issue_handler()).fetch_issue("ACME-12")
    assert (issue.key, issue.title, issue.status, issue.sprint) == \
        ("ACME-12", "Share a notebook with a teammate", "In Progress", "Sprint 14")
    assert issue.description.startswith("Owners can share a notebook.")
    assert issue.fix_versions == ["2.4"]
    assert issue.comments == [{"author": "Product Manager", "created": "2026-11-20T10:15:30.000+0000",
                               "text": "Editors can view but not share."}]
    assert issue.links == [{"type": "relates to", "key": "ACME-7"}, {"type": "is blocked by", "key": "ACME-5"},
                           {"type": "subtask", "key": "ACME-13"}]
    assert issue.attachments == [{"name": "mock.png", "url": BASE + "/rest/api/2/attachment/content/10400"}]
    assert issue.url == BASE + "/browse/ACME-12"


def test_legacy_sprint_string_form():
    raw = copy.deepcopy(ISSUE)
    raw["fields"]["customfield_10020"] = [
        "com.atlassian.greenhopper.service.sprint.Sprint@1a2b[id=6,rapidViewId=1,state=CLOSED,name=Sprint 6,startDate=2026-10-01]",
        "com.atlassian.greenhopper.service.sprint.Sprint@3c4d[id=7,rapidViewId=1,state=ACTIVE,name=Sprint 7,startDate=2026-11-01]",
    ]
    assert jira(issue_handler(raw)).fetch_issue("ACME-12").sprint == "Sprint 7"


def test_sprint_field_name_configurable_and_missing_is_none():
    raw = copy.deepcopy(ISSUE)
    raw["names"]["customfield_10030"] = "Iteration"
    raw["fields"]["customfield_10030"] = [{"name": "Iteration 3"}]
    assert jira(issue_handler(raw), fields={"sprint": "Iteration"}).fetch_issue("ACME-12").sprint == "Iteration 3"
    raw["fields"]["customfield_10020"] = None
    assert jira(issue_handler(raw)).fetch_issue("ACME-12").sprint is None


def test_null_description_and_no_comments():
    raw = copy.deepcopy(ISSUE)
    raw["fields"]["description"] = None
    del raw["fields"]["comment"]
    issue = jira(issue_handler(raw)).fetch_issue("ACME-12")
    assert issue.description == "" and issue.comments == []


def test_fetch_stores_snapshot_source(svc, tracked):
    issue, src = connectors.fetch_story(svc, "ACME", "ACME-12", jira(issue_handler()))
    assert src.kind == "issue_snapshot" and src.origin == BASE + "/browse/ACME-12"
    assert "Only the owner sees the Share button" in src.content
    assert src.metadata["key"] == "ACME-12" and "raw" not in src.metadata


# --- errors -------------------------------------------------------------------------------------

@pytest.mark.parametrize("status", [401, 403])
def test_rejected_token_names_alias_not_token(status):
    c = JiraConnector(BASE, "s3cret-token", email="qa@example.test", token_alias="jira",
                      transport=httpx.MockTransport(lambda r: httpx.Response(status)))
    with pytest.raises(Unavailable) as exc:
        c.fetch_issue("ACME-12")
    assert "alias jira" in exc.value.message
    assert "s3cret" not in exc.value.message and "Basic" not in exc.value.message


def test_missing_issue_is_not_found():
    with pytest.raises(NotFound):
        jira(issue_handler()).fetch_issue("ACME-404")


def test_other_errors_carry_jira_messages_not_headers():
    def handler(request):
        return httpx.Response(400, json={"errorMessages": ["Field 'x' cannot be set."],
                                         "errors": {"labels": "bad label"}})
    with pytest.raises(QAError) as exc:
        JiraConnector(BASE, "s3cret-token", email="qa@example.test",
                      transport=httpx.MockTransport(handler)).fetch_issue("ACME-12")
    assert exc.value.code == "unavailable"
    assert "Field 'x' cannot be set." in exc.value.message and "bad label" in exc.value.message
    assert "s3cret" not in exc.value.message and "Basic" not in exc.value.message


def test_unreachable_is_unavailable():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)
    with pytest.raises(Unavailable):
        jira(handler).fetch_issue("ACME-12")


def test_html_login_page_is_unavailable():
    with pytest.raises(Unavailable, match="did not return JSON"):
        jira(lambda r: httpx.Response(200, text="<html>login</html>")).fetch_issue("ACME-12")


# --- search -------------------------------------------------------------------------------------

def search_handler(seen, cloud=True):
    def handler(request):
        seen.append(request)
        if request.url.path == "/rest/api/2/search/jql":
            if not cloud:
                return httpx.Response(404)
            return httpx.Response(200, json={"issues": [{"key": "ACME-12", "fields": {"summary": "Share a notebook"}}]})
        if request.url.path == "/rest/api/2/search":
            return httpx.Response(200, json={"issues": [{"key": "ACME-12", "fields": {"summary": "Share a notebook"}}],
                                             "total": 1})
        return httpx.Response(500)
    return handler


def test_search_text_becomes_jql():
    seen = []
    found = jira(search_handler(seen)).search("share dialog", limit=5)
    assert [(i.key, i.title) for i in found] == [("ACME-12", "Share a notebook")]
    assert seen[0].url.params["jql"] == 'text ~ "share dialog" ORDER BY updated DESC'
    assert seen[0].url.params["maxResults"] == "5"


def test_search_quotes_are_escaped():
    seen = []
    jira(search_handler(seen)).search('the "share" button')
    assert seen[0].url.params["jql"] == 'text ~ "the \\"share\\" button" ORDER BY updated DESC'


@pytest.mark.parametrize("jql", ["project = ACME AND status = Open", "summary ~ share",
                                 "project in (ACME) order by created"])
def test_search_jql_sent_as_is(jql):
    seen = []
    jira(search_handler(seen)).search(jql)
    assert seen[0].url.params["jql"] == jql


@pytest.mark.parametrize("gone", [404, 410])
def test_search_falls_back_to_server_endpoint(gone):
    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path == "/rest/api/2/search/jql":
            return httpx.Response(gone)
        return httpx.Response(200, json={"issues": [{"key": "ACME-12", "fields": {"summary": "S"}}]})
    assert jira(handler).search("share")[0].key == "ACME-12"
    assert seen == ["/rest/api/2/search/jql", "/rest/api/2/search"]


# --- comment and label --------------------------------------------------------------------------

def test_add_comment_posts_body():
    seen = []
    assert jira(issue_handler(calls=seen)).add_comment("ACME-12", "Q1?") == "10501"
    assert seen[0].url.path == "/rest/api/2/issue/ACME-12/comment"
    assert json.loads(seen[0].content) == {"body": "Q1?"}


def test_add_tag_adds_label():
    seen = []
    jira(issue_handler(calls=seen)).add_tag("ACME-12", "qa-reviewed")
    assert (seen[0].method, seen[0].url.path) == ("PUT", "/rest/api/2/issue/ACME-12")
    assert json.loads(seen[0].content) == {"update": {"labels": [{"add": "qa-reviewed"}]}}


def test_label_with_whitespace_rejected():
    seen = []
    with pytest.raises(Invalid, match="space"):
        jira(issue_handler(calls=seen)).add_tag("ACME-12", "two words")
    assert seen == []


def test_comment_requires_tracker_write_gate(svc, tracked):
    c = jira(issue_handler())
    with pytest.raises(NotApproved):
        connectors.post_comment(svc, "ACME-12", "Q1?", c)
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    svc.approve_gate("ACME-12", "tracker_write")
    assert connectors.post_comment(svc, "ACME-12", "Q1?", c) == "10501"


def test_story_comment_cli_needs_gate(tracked, run_cli, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(connectors, "for_project", lambda p: jira(issue_handler(calls=calls)))
    body = tmp_path / "c.md"
    body.write_text("Q1?")
    out = run_cli("story", "comment", "ACME-12", "--project", "ACME", "--body-file", body, ok=False)
    assert out["error"]["code"] == "not_approved" and calls == []


# --- for_project --------------------------------------------------------------------------------

def test_for_project_builds_jira_connector(svc, tracked):
    config.set_secret("jira", "tok")
    c = connectors.for_project(svc.get_project("ACME"))
    assert isinstance(c, JiraConnector)
    assert c.client.headers["Authorization"].startswith("Basic ")


def test_for_project_default_alias_is_jira(svc, project):
    svc.update_project_settings("ACME", 1, {"tracker": {"type": "jira", "base_url": BASE}})
    with pytest.raises(Invalid, match="assay secret set jira"):
        connectors.for_project(svc.get_project("ACME"))


def test_for_project_jira_mcp_still_points_to_mcp(svc, project):
    svc.update_project_settings("ACME", 1, {"tracker": {"type": "jira", "access": "mcp"}})
    with pytest.raises(Invalid, match="MCP"):
        connectors.for_project(svc.get_project("ACME"))
