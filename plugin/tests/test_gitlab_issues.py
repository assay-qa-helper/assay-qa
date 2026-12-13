import json
from pathlib import Path

import httpx
import pytest

from assay.connectors.gitlab import GitLabIssuesConnector
from assay.errors import Invalid, NotFound

FIX = Path(__file__).parent / "fixtures" / "gitlab"
API = "/api/v4"
ISSUE = f"{API}/projects/acme/notes/issues/5"  # request.url.path is percent-decoded


def fx(name):
    return json.loads((FIX / name).read_text())


def tracker(calls=None, state=None, **kw):
    """A connector over recorded responses; every request is appended to `calls`."""
    calls = calls if calls is not None else []
    state = state if state is not None else {}

    def handler(request: httpx.Request):
        calls.append(request)
        path, method = request.url.path, request.method
        q = request.url.params
        if method == "GET" and path == ISSUE:
            return httpx.Response(200, json=state.get("issue") or fx("issue-5.json"))
        if method == "GET" and path == f"{ISSUE}/notes":
            return httpx.Response(200, json=fx("notes-5.json"))
        if method == "GET" and path == f"{ISSUE}/links":
            return httpx.Response(200, json=fx("links-5.json"))
        if method == "GET" and path == f"{ISSUE}/related_merge_requests":
            return httpx.Response(200, json=fx("related-mrs-5.json"))
        if method == "GET" and path == f"{ISSUE}/closed_by":
            return httpx.Response(200, json=fx("closed-by-5.json"))
        if method == "POST" and path == f"{ISSUE}/notes":
            return httpx.Response(201, json={"id": 777, "body": json.loads(request.content)["body"]})
        if method == "PUT" and path == ISSUE:
            return httpx.Response(200, json=fx("issue-5.json"))
        if method == "GET" and path == f"{API}/projects/acme/notes/issues":
            return httpx.Response(200, json=fx("issues-search.json"))
        if method == "GET" and path == f"{API}/projects/acme/other/issues":
            return httpx.Response(200, json=fx("issues-search.json")[:1])
        if method == "GET" and path == f"{API}/groups/acme/issues":
            return httpx.Response(200, json=fx("issues-search.json"))
        if method == "GET" and path == f"{API}/projects/acme/notes/labels":
            return httpx.Response(200, json=fx("labels.json"))
        if method == "GET" and path == f"{API}/projects/acme/notes/milestones":
            return httpx.Response(200, json=fx("milestones.json"))
        if method == "GET" and path == f"{API}/users":
            return httpx.Response(200, json=[{"id": 31, "username": q.get("username")}])
        if method == "POST" and path == f"{API}/projects/acme/notes/uploads":
            return httpx.Response(201, json=fx("upload.json"))
        if method == "POST" and path == f"{API}/projects/acme/notes/issues":
            return httpx.Response(201, json={"iid": 20, "references": {"full": "acme/notes#20"}})
        if method == "POST" and path == f"{API}/projects/acme/notes/issues/20/links":
            return httpx.Response(201, json={})
        return httpx.Response(404, json={"message": "404 Not Found"})

    kw.setdefault("default_repo", "acme/notes")
    return GitLabIssuesConnector("https://gitlab.example.com", "tok", transport=httpx.MockTransport(handler), **kw)


def sent(calls, method):
    return [c for c in calls if c.method == method]


def test_fetch_issue_maps_state_labels_and_milestone():
    issue = tracker().fetch_issue("acme/notes#5")
    assert issue.key == "acme/notes#5"
    assert issue.title == "Saving a note twice duplicates it"
    assert issue.url == "https://gitlab.example.com/acme/notes/-/issues/5"
    assert issue.status == "Open · in review"  # priority::2 is not a workflow scope
    assert issue.sprint == "Sprint 7" and issue.fix_versions == ["Sprint 7"]
    assert [c["text"] for c in issue.comments][0] == "Reproduced on build 41."
    assert issue.comments[0]["author"] == "Sam Tester"
    assert issue.links == [{"type": "relates_to", "key": "acme/notes#6"},
                           {"type": "is_blocked_by", "key": "acme/sync#2"}]


def test_closed_issue_without_milestone():
    raw = {**fx("issue-5.json"), "state": "closed", "labels": ["bug"], "milestone": None}
    issue = tracker(state={"issue": raw}).fetch_issue("acme/notes#5")
    assert issue.status == "Closed" and issue.sprint is None and issue.fix_versions == []


def test_iteration_wins_over_milestone_for_sprint():
    raw = {**fx("issue-5.json"), "iteration": {"id": 4, "title": "Iteration 2026-12"}}
    issue = tracker(state={"issue": raw}).fetch_issue("acme/notes#5")
    assert issue.sprint == "Iteration 2026-12" and issue.fix_versions == ["Sprint 7"]


def test_system_notes_are_left_out():
    calls = []
    issue = tracker(calls).fetch_issue("acme/notes#5")
    assert [c["text"] for c in issue.comments] == ["Reproduced on build 41.", "Fix is in review."]
    notes = [c for c in calls if c.url.path.endswith("/notes")][0]
    assert notes.url.params["activity_filter"] == "only_comments" and notes.url.params["sort"] == "asc"


def test_uploads_in_the_description_become_attachments():
    issue = tracker().fetch_issue("acme/notes#5")
    assert issue.attachments == [
        {"name": "shot.png", "url": "projects/acme%2Fnotes/uploads/0123456789abcdef0123456789abcdef/shot.png"},
        {"name": "trace.txt", "url": "projects/acme%2Fnotes/uploads/fedcba9876543210fedcba9876543210/trace.txt"}]


def test_attachment_url_downloads_through_the_api():
    conn = tracker()
    url = conn.fetch_issue("acme/notes#5").attachments[0]["url"]
    # the stored URL is an API path: the same client fetches it (a 404 here only proves the path is requested)
    with pytest.raises(NotFound):
        conn.api.raw(url)


def test_key_from_another_case_reads_the_same_issue():
    calls = []
    conn = tracker(calls)
    a = conn.fetch_issue("acme/notes#5")
    b = conn.fetch_issue("Acme/Notes#5")
    assert a.key == b.key == "acme/notes#5"
    gets = {c.url.raw_path.split(b"?")[0] for c in calls if c.url.path == ISSUE}
    assert gets == {b"/api/v4/projects/acme%2Fnotes/issues/5"}


def test_bad_key_is_invalid():
    with pytest.raises(Invalid):
        tracker().fetch_issue("PROJ-12")


def test_search_scopes():
    calls = []
    found = tracker(calls, repos=["acme/other", "acme/notes"]).search("save", 10)
    projects = [c.url.path for c in calls]
    assert projects == [f"{API}/projects/acme/notes/issues", f"{API}/projects/acme/other/issues"]
    assert calls[0].url.params["search"] == "save" and calls[0].url.params["in"] == "title,description"
    assert [f.key for f in found] == ["acme/notes#5", "acme/notes#8"]  # de-duplicated by key
    calls.clear()
    tracker(calls, group="acme").search("save", 10)
    assert [c.url.path for c in calls] == [f"{API}/groups/acme/issues"]


def test_search_is_cut_to_the_limit():
    assert len(tracker().search("save", 1)) == 1


def test_digit_query_also_fetches_that_iid():
    calls = []
    found = tracker(calls).search("5", 10)
    assert any(c.url.path == ISSUE for c in calls)
    assert [f.key for f in found].count("acme/notes#5") == 1


def test_add_comment_returns_the_note_id():
    calls = []
    assert tracker(calls).add_comment("acme/notes#5", "hello") == "777"
    assert json.loads(sent(calls, "POST")[0].content) == {"body": "hello"}


def test_add_tag_puts_add_labels():
    calls = []
    tracker(calls).add_tag("acme/notes#5", "needs-qa")
    put = sent(calls, "PUT")[0]
    assert json.loads(put.content) == {"add_labels": "needs-qa"}


def test_add_tag_skips_an_existing_label():
    calls = []
    tracker(calls).add_tag("acme/notes#5", "BUG")
    assert not sent(calls, "PUT")


def test_bug_fields_shape():
    fields = {f["id"]: f for f in tracker().bug_fields("acme/notes")}
    assert fields["title"]["required"] is True
    assert fields["labels"]["allowed"] == ["bug", "workflow::in review", "priority::2"]
    assert fields["milestone"]["allowed"] == ["Sprint 7"]
    assert {"id", "name", "required", "type", "allowed"} <= set(fields["assignee"])


def posted_issue(calls):
    return json.loads([c for c in sent(calls, "POST") if c.url.path.endswith("/notes/issues")][0].content)


def test_create_issue_uses_assignee_id_never_assignee_ids():
    calls = []
    key = tracker(calls, bugs={"labels": ["qa"]}).create_issue(
        "acme/notes", "Title", "Body", fields={"labels": "bug,ui", "milestone": "Sprint 7", "assignee": "sam"})
    assert key == "acme/notes#20"
    body = posted_issue(calls)
    assert body["assignee_id"] == 31 and "assignee_ids" not in body
    assert body["milestone_id"] == 12
    assert body["labels"] == "qa,bug,ui"
    assert body["title"] == "Title" and body["description"] == "Body"
    assert "issue_type" not in body


def test_create_issue_falls_back_to_the_bugs_project_then_default_repo():
    calls = []
    tracker(calls, default_repo="acme/other", bugs={"project": "acme/notes"}).create_issue("demo", "T", "D")
    assert posted_issue(calls)["title"] == "T"  # the Assay key "demo" is no path: bugs.project wins


def test_create_issue_uploads_attachments_into_the_description(tmp_path):
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"\x89PNG")
    calls = []
    tracker(calls).create_issue("acme/notes", "T", "Body", attachments=[str(shot)])
    assert "![shot](/uploads/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/shot.png)" in posted_issue(calls)["description"]
    assert posted_issue(calls)["description"].startswith("Body")


def test_create_issue_refuses_missing_attachment_before_creating(tmp_path):
    calls = []
    with pytest.raises(Invalid, match="not found"):
        tracker(calls).create_issue("acme/notes", "T", "D", attachments=[str(tmp_path / "gone.png")])
    assert not sent(calls, "POST")


def test_create_issue_needs_a_project():
    with pytest.raises(Invalid, match="set bugs.project or tracker.default_repo"):
        tracker(default_repo=None).create_issue(None, "T", "D")


def test_create_issue_links_to_other_issues():
    calls = []
    tracker(calls).create_issue("acme/notes", "T", "D", links=[("relates", "acme/notes#5")])
    link = [c for c in sent(calls, "POST") if c.url.path.endswith("/issues/20/links")][0]
    assert json.loads(link.content) == {"target_project_id": "acme/notes", "target_issue_iid": 5,
                                        "link_type": "relates_to"}


def test_linked_changes_merges_related_and_closing():
    out = tracker().linked_changes("acme/notes#5")
    assert out == [
        {"kind": "pr", "repo": "acme/notes", "ref": 12, "url": "https://gitlab.example.com/acme/notes/-/merge_requests/12",
         "found_by": "tracker_link"},
        {"kind": "pr", "repo": "acme/notes", "ref": 9, "url": "https://gitlab.example.com/acme/notes/-/merge_requests/9",
         "found_by": "tracker_link"}]


def test_field_changes_is_empty():
    assert tracker().field_changes("acme/notes#5") == []


def test_a_gitlab_project_without_a_url_reads_gitlab_com(svc):
    from assay import connectors, secrets

    p = svc.create_project("ACME", "Acme", {"tracker": {"type": "gitlab", "default_repo": "acme/notes"}})
    secrets.provider().set("gitlab", "tok")
    conn = connectors.for_project(p)
    calls = []
    conn.api._client = httpx.Client(transport=httpx.MockTransport(
        lambda r: calls.append(r) or httpx.Response(404, json={"message": "404 Not Found"})))
    with pytest.raises(NotFound):
        conn.fetch_issue("acme/notes#5")
    assert calls and calls[0].url.host == "gitlab.com"
    assert connectors.issue_url(p, "acme/notes#5") == "https://gitlab.com/acme/notes/-/issues/5"


def test_a_jira_project_without_a_url_still_needs_one(svc):
    from assay import connectors, secrets

    p = svc.create_project("ACME", "Acme", {"tracker": {"type": "jira"}})
    secrets.provider().set("jira", "tok")
    with pytest.raises(Invalid, match="set tracker.base_url"):
        connectors.for_project(p)
    assert connectors.issue_url(p, "ACME-5") is None


def test_setup_apply_does_not_ask_for_a_gitlab_url(svc):
    from assay import plugin_config

    opts = plugin_config.read_options({"CLAUDE_PLUGIN_OPTION_TRACKER": "gitlab",
                                       "CLAUDE_PLUGIN_OPTION_TRACKER_ACCESS": "api",
                                       "CLAUDE_PLUGIN_OPTION_TRACKER_REPO": "acme/notes",
                                       "CLAUDE_PLUGIN_OPTION_PROJECT_KEY": "ACME"})
    out = plugin_config.apply(opts, lambda: svc)
    assert "tracker_url" not in out["missing"]
