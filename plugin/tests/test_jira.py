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


# --- branches and pull requests (Task 2) ---------------------------------------------------------

DEV_SUMMARY = {"errors": [], "configErrors": [], "summary": {
    "branch": {"overall": {"count": 1}, "byInstanceType": {"GitHub": {"count": 1, "name": "GitHub"}}},
    "pullrequest": {"overall": {"count": 1, "state": "OPEN"}, "byInstanceType": {"GitHub": {"count": 1, "name": "GitHub"}}},
    "repository": {"overall": {"count": 1}, "byInstanceType": {"GitHub": {"count": 1, "name": "GitHub"}}},
    "build": {"overall": {"count": 0}, "byInstanceType": {}}}}
DEV_DETAIL = {
    "branch": {"errors": [], "detail": [{"branches": [
        {"name": "feature/ACME-12-share-dialog", "url": "https://github.com/acme/web/tree/feature/ACME-12-share-dialog",
         "repository": {"name": "acme/web", "url": "https://github.com/acme/web"}}]}]},
    "pullrequest": {"errors": [], "detail": [{"pullRequests": [
        {"id": "#42", "name": "ACME-12 sharing rules", "url": "https://github.com/acme/web/pull/42", "status": "OPEN",
         "author": {"name": "dev1"}, "lastUpdate": "2026-11-21T09:00:00.000+0000",
         "source": {"branch": "feature/ACME-12-share-dialog", "url": "https://github.com/acme/web/tree/feature/ACME-12-share-dialog"},
         "destination": {"branch": "main", "url": "https://github.com/acme/web/tree/main"},
         "repositoryName": "acme/web"}]}]},
    "repository": {"errors": [], "detail": [{"repositories": [
        {"name": "acme/web", "url": "https://github.com/acme/web", "commits": [
            {"id": "a1b2c3d4e5f6", "displayId": "a1b2c3d", "message": "ACME-12 hide share for editors",
             "url": "https://github.com/acme/web/commit/a1b2c3d4e5f6", "author": {"name": "dev1"},
             "authorTimestamp": "2026-11-21T08:00:00.000+0000"}]}]}]},
}


def dev_handler(seen=None, summary_status=200):
    def handler(request):
        if seen is not None:
            seen.append(request)
        p = request.url.path
        if p == "/rest/api/2/issue/ACME-12":
            return httpx.Response(200, json={"id": "10012", "key": "ACME-12", "fields": {}})
        if p == "/rest/dev-status/latest/issue/summary":
            assert request.url.params["issueId"] == "10012"
            if summary_status != 200:
                return httpx.Response(summary_status, json={"errorMessages": ["nope"]})
            return httpx.Response(200, json=DEV_SUMMARY)
        if p == "/rest/dev-status/latest/issue/detail":
            assert request.url.params["issueId"] == "10012"
            assert request.url.params["applicationType"] == "GitHub"
            return httpx.Response(200, json=DEV_DETAIL[request.url.params["dataType"]])
        return httpx.Response(500)
    return handler


def test_linked_changes_from_development_panel():
    changes = jira(dev_handler()).linked_changes("ACME-12")
    by_kind = {c["kind"]: c for c in changes}
    assert sorted(by_kind) == ["branch", "commit", "pull_request"]
    assert by_kind["branch"] == {"kind": "branch", "branch": "feature/ACME-12-share-dialog", "repo": "acme/web",
                                 "url": "https://github.com/acme/web/tree/feature/ACME-12-share-dialog"}
    pr = by_kind["pull_request"]
    assert (pr["id"], pr["title"], pr["url"], pr["state"], pr["head_branch"], pr["base_branch"]) == \
        ("#42", "ACME-12 sharing rules", "https://github.com/acme/web/pull/42", "OPEN",
         "feature/ACME-12-share-dialog", "main")
    commit = by_kind["commit"]
    assert commit["commit"] == "a1b2c3d4e5f6" and commit["repo"] == "acme/web"
    assert commit["urls"] == ["https://github.com/acme/web/commit/a1b2c3d4e5f6"]
    assert commit["message"] == "ACME-12 hide share for editors"


def test_linked_changes_skips_empty_data_types():
    seen = []
    summary = copy.deepcopy(DEV_SUMMARY)
    summary["summary"]["repository"] = {"overall": {"count": 0}, "byInstanceType": {}}

    def handler(request):
        seen.append(request)
        if request.url.path == "/rest/dev-status/latest/issue/summary":
            return httpx.Response(200, json=summary)
        return dev_handler()(request)
    jira(handler).linked_changes("ACME-12")
    asked = [r.url.params.get("dataType") for r in seen if r.url.path.endswith("/detail")]
    assert sorted(asked) == ["branch", "pullrequest"]


@pytest.mark.parametrize("status", [400, 403, 404])
def test_development_panel_unavailable_is_one_entry(status):
    changes = jira(dev_handler(summary_status=status)).linked_changes("ACME-12")
    assert changes == [{"kind": "search_failed", "found_by": "tracker_vcs",
                        "reason": f"Jira development information not available (HTTP {status})"}]


FIELD_LIST = [
    {"id": "summary", "name": "Summary", "custom": False, "schema": {"type": "string", "system": "summary"}},
    {"id": "customfield_10101", "name": "Branch", "custom": True, "schema": {"type": "string"}},
    {"id": "customfield_10102", "name": "Pull request", "custom": True, "schema": {"type": "string"}},
]


def field_handler(values, seen=None):
    def handler(request):
        if seen is not None:
            seen.append(request)
        if request.url.path == "/rest/api/2/field":
            return httpx.Response(200, json=FIELD_LIST)
        if request.url.path == "/rest/api/2/issue/ACME-12":
            return httpx.Response(200, json={"id": "10012", "key": "ACME-12", "fields": values})
        return httpx.Response(500)
    return handler


def test_field_changes_reads_named_fields():
    seen = []
    c = jira(field_handler({"customfield_10101": "feature/ACME-12-share-dialog",
                            "customfield_10102": "https://github.com/acme/web/pull/42, https://github.com/acme/api/pull/7"},
                           seen), fields={"branch": "Branch", "pull_request": "Pull request"})
    assert c.field_changes("ACME-12") == [
        {"kind": "branch", "branch": "feature/ACME-12-share-dialog", "found_by": "tracker_field:Branch"},
        {"kind": "pull_request", "url": "https://github.com/acme/web/pull/42", "found_by": "tracker_field:Pull request"},
        {"kind": "pull_request", "url": "https://github.com/acme/api/pull/7", "found_by": "tracker_field:Pull request"},
    ]
    issue_req = [r for r in seen if r.url.path == "/rest/api/2/issue/ACME-12"][0]
    assert set(issue_req.url.params["fields"].split(",")) == {"customfield_10101", "customfield_10102"}


def test_field_changes_reads_rich_text_and_nulls():
    adf = {"type": "doc", "version": 1, "content": [{"type": "paragraph", "content": [
        {"type": "text", "text": "https://github.com/acme/web/pull/42"},
        {"type": "hardBreak"}, {"type": "text", "text": "https://example.test/docs"}]}]}
    c = jira(field_handler({"customfield_10101": None, "customfield_10102": adf}),
             fields={"branch": "Branch", "pull_request": "Pull request"})
    assert c.field_changes("ACME-12") == [
        {"kind": "pull_request", "url": "https://github.com/acme/web/pull/42", "found_by": "tracker_field:Pull request"},
        {"kind": "link", "url": "https://example.test/docs", "found_by": "tracker_field:Pull request"},
    ]


def test_field_changes_url_list_value():
    c = jira(field_handler({"customfield_10102": ["https://github.com/acme/web/pull/42"]}),
             fields={"pull_request": "Pull request"})
    assert [e["url"] for e in c.field_changes("ACME-12")] == ["https://github.com/acme/web/pull/42"]


def test_field_changes_none_configured_makes_no_call():
    seen = []
    assert jira(field_handler({}, seen)).field_changes("ACME-12") == [] and seen == []


def test_field_changes_unknown_field_is_reported():
    c = jira(field_handler({}), fields={"branch": "Git branch"})
    out = c.field_changes("ACME-12")
    assert out[0]["kind"] == "search_failed" and "Git branch" in out[0]["reason"]


def test_field_list_is_cached():
    seen = []
    c = jira(field_handler({"customfield_10101": "b1"}, seen), fields={"branch": "Branch"})
    c.field_changes("ACME-12")
    c.field_changes("ACME-12")
    assert len([r for r in seen if r.url.path == "/rest/api/2/field"]) == 1


def test_story_changes_on_jira_combines_tracker_and_repo_search(svc, project, tmp_path, run_cli, monkeypatch):
    from assay import branches
    from tests.test_branches import git

    origin, work = tmp_path / "origin.git", tmp_path / "work"
    git("init", "-q", "--bare", "-b", "main", str(origin))
    git("clone", "-q", str(origin), str(work))
    (work / "a.txt").write_text("a")
    git("add", ".", cwd=work)
    git("commit", "-qm", "init", cwd=work)
    for b in ("main", "feature/ACME-12-share-dialog"):
        git("push", "-q", "origin", f"HEAD:refs/heads/{b}", cwd=work)
    svc.update_project_settings("ACME", 1, {
        "tracker": {"type": "jira", "base_url": BASE, "fields": {"branch": "Branch"}},
        "code": {"repos": {"web": {"path": str(work)}}}})

    def handler(request):
        if request.url.path == "/rest/api/2/field":
            return httpx.Response(200, json=FIELD_LIST)
        if request.url.path == "/rest/api/2/issue/ACME-12" and "customfield" in request.url.params.get("fields", ""):
            return httpx.Response(200, json={"id": "10012", "key": "ACME-12",
                                             "fields": {"customfield_10101": "feature/ACME-12-share-dialog"}})
        return dev_handler()(request)

    monkeypatch.setattr(connectors, "for_project", lambda p: jira(handler, fields={"branch": "Branch"}))
    monkeypatch.setattr(branches, "_gh", lambda: None)
    out = run_cli("story", "changes", "ACME-12", "--project", "ACME")
    by = sorted((c["found_by"], c["kind"]) for c in out["changes"])
    assert by == [("branch_name", "branch"), ("tracker_field:Branch", "branch"), ("tracker_vcs", "branch"),
                  ("tracker_vcs", "commit"), ("tracker_vcs", "pull_request")]
