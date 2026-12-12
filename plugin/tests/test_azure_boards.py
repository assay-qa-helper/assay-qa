import json
from pathlib import Path

import httpx
import pytest

from assay.connectors.azure import AzureBoardsConnector
from assay.errors import Invalid, PartiallyCreated

FIX = Path(__file__).parent / "fixtures" / "azure"
BASE = "https://dev.azure.com/acme"


def fx(name):
    return json.loads((FIX / name).read_text())


def board(calls=None, **kw):
    """A connector over recorded responses; every request is appended to `calls`."""
    calls = calls if calls is not None else []
    state = {"item": fx("workitem-4521.json")}

    def handler(request: httpx.Request):
        calls.append(request)
        path, method = request.url.path, request.method
        if method == "GET" and path == "/acme/_apis/wit/workitems/4521":
            return httpx.Response(200, json=state["item"])
        if method == "GET" and path == "/acme/Acme/_apis/wit/workItems/4521/comments":
            if state.get("paged") and not request.url.params.get("continuationToken"):
                return httpx.Response(200, json={**fx("comments-4521.json"), "comments":
                                                 fx("comments-4521.json")["comments"][:1],
                                                 "continuationToken": "next-page"})
            if state.get("paged"):
                return httpx.Response(200, json={"comments": fx("comments-4521.json")["comments"][1:]})
            return httpx.Response(200, json=fx("comments-4521.json"))
        if method == "POST" and path == "/acme/Acme/_apis/wit/wiql":
            return httpx.Response(200, json=fx("wiql-result.json"))
        if method == "POST" and path == "/acme/_apis/wit/workitemsbatch":
            return httpx.Response(200, json=fx("workitems-batch.json"))
        if method == "PATCH" and path == "/acme/_apis/wit/workitems/4521":
            return httpx.Response(200, json=state["item"])
        if method == "POST" and path == "/acme/Acme/_apis/wit/workItems/4521/comments":
            return httpx.Response(200, json={"id": 3, "text": json.loads(request.content)["text"]})
        if method == "GET" and path == "/acme/Acme/_apis/wit/workitemtypes/Bug/fields":
            return httpx.Response(200, json=fx(state.get("bug_fields", "type-fields-bug.json")))
        if method == "GET" and path.startswith("/acme/_apis/process/processes/"):
            if state.get("process"):
                return httpx.Response(200, json=fx(state["process"]))
            return httpx.Response(404, json={"message": "no such process"})
        if method == "GET" and path == "/acme/Acme/_apis/wit/workitemtypes/Issue/fields":
            return httpx.Response(200, json=fx("type-fields-issue.json"))
        if method == "POST" and path.startswith("/acme/Acme/_apis/wit/workitems/$"):
            return httpx.Response(200, json={"id": 4600, "fields": {}})
        if method == "POST" and path == "/acme/_apis/wit/attachments":
            return httpx.Response(201, json={"id": "aaaa", "url": f"{BASE}/_apis/wit/attachments/aaaa"})
        if method == "PATCH" and path == "/acme/_apis/wit/workitems/4600":
            if b"/9999" in request.content:
                return httpx.Response(400, json={"message": "Work item 9999 does not exist"})
            return httpx.Response(200, json={"id": 4600})
        if method == "GET" and path == "/acme/Acme/_apis/git/repositories":
            return httpx.Response(200, json=fx("repositories.json"))
        if method == "GET" and path == "/acme/_apis/wit/fields":
            return httpx.Response(200, json=fx("fields-list.json"))
        if method == "GET" and path == "/acme/_apis/projects/Acme":
            return httpx.Response(200, json={"id": "11111111-1111-4111-8111-111111111111", "name": "Acme"})
        if method == "GET" and path == "/acme/_apis/projects/11111111-1111-4111-8111-111111111111/properties":
            return httpx.Response(200, json=fx(state.get("props", "project-properties.json")))
        if method == "GET" and path == "/acme/Acme/_apis/wit/workitemtypes/Bug":
            return httpx.Response(200, json={"name": "Bug"})
        if method == "GET" and path.startswith("/acme/Acme/_apis/wit/workitemtypes/"):
            return httpx.Response(404, json={"message": "no such type"})
        return httpx.Response(500)

    conn = AzureBoardsConnector(BASE, "tok", "Acme", transport=httpx.MockTransport(handler), **kw)
    conn._state = state
    return conn, calls


def test_fetch_issue_flattens_html_and_appends_acceptance_criteria():
    conn, calls = board()
    issue = conn.fetch_issue("4521")
    assert issue.key == "4521" and issue.title == "Login fails"
    assert issue.description.startswith("Users cannot sign in.")
    assert "- Reset link & retry both fail" in issue.description
    assert "\n\nAcceptance criteria:\nAn error message is shown." in issue.description
    assert issue.status == "Doing" and issue.sprint == "Sprint 7" and issue.fix_versions == []
    assert issue.url == "https://dev.azure.com/acme/Acme/_workitems/edit/4521"
    assert issue.attachments == [{"name": "screenshot.png",
                                  "url": "https://dev.azure.com/acme/_apis/wit/attachments/0f1e2d3c-0000-4000-8000-000000000001"}]
    assert {"type": "Parent", "key": "4500"} in issue.links and {"type": "Related", "key": "4530"} in issue.links
    assert [c["author"] for c in issue.comments] == ["Sam Tester", "Dana Dev"]
    assert issue.comments[0]["text"] == "Reproduced on staging."
    first = calls[0]
    assert first.url.params["$expand"] == "relations" and first.url.params["api-version"] == "7.0"
    assert any(c.url.params.get("api-version") == "7.0-preview.3" for c in calls)


def test_bug_text_comes_from_repro_steps_when_description_is_empty():
    conn, _ = board()
    fields = conn._state["item"]["fields"]
    fields["System.Description"] = ""
    fields["Microsoft.VSTS.TCM.ReproSteps"] = "<p>Open login</p><p>Click Sign in</p>"
    fields["Microsoft.VSTS.TCM.SystemInfo"] = "<div>Chrome 120</div>"
    desc = conn.fetch_issue("4521").description
    assert desc.startswith("Repro steps:\nOpen login\nClick Sign in\n\nSystem info:\nChrome 120\n\nAcceptance criteria:\n")


def test_paragraphs_are_single_line_breaks():
    from assay.connectors.azure import _text
    assert _text("<div>Given a user</div><p>When they sign in</p><p>Then<br>it works</p>") == \
        "Given a user\nWhen they sign in\nThen\nit works"


def test_fetch_issue_without_acceptance_criteria_has_no_section():
    conn, _ = board()
    del conn._state["item"]["fields"]["Microsoft.VSTS.Common.AcceptanceCriteria"]
    assert "Acceptance criteria" not in conn.fetch_issue("4521").description


def test_search_plain_text_builds_safe_wiql():
    conn, calls = board()
    found = conn.search("it's", limit=5)
    assert [(s.key, s.title) for s in found] == [("4521", "Login fails"), ("4530", "Password reset page")]
    wiql = json.loads(next(c for c in calls if c.url.path.endswith("/wiql")).content)["query"]
    assert "'%it''s%'" not in wiql and "CONTAINS 'it''s'" in wiql and "[System.Id] =" not in wiql
    assert "@project" in wiql
    batch = json.loads(next(c for c in calls if c.url.path.endswith("/workitemsbatch")).content)
    assert batch["ids"] == [4521, 4530]


def test_search_digits_also_matches_the_id():
    conn, calls = board()
    conn.search("4521")
    wiql = json.loads(next(c for c in calls if c.url.path.endswith("/wiql")).content)["query"]
    assert "[System.Id] = 4521" in wiql


def test_search_wiql_passes_through():
    conn, calls = board()
    query = "select [System.Id] FROM WorkItems WHERE [System.State] = 'Doing'"
    conn.search(query)
    assert json.loads(next(c for c in calls if c.url.path.endswith("/wiql")).content)["query"] == query


def test_add_comment_returns_the_id():
    conn, _ = board()
    assert conn.add_comment("4521", "hello") == "3"


def patches(calls):
    return [c for c in calls if c.method == "PATCH"]


def test_add_tag_appends_without_duplicates():
    conn, calls = board()
    conn.add_tag("4521", "b")
    assert patches(calls) == []
    conn.add_tag("4521", "c")
    (patch,) = patches(calls)
    assert patch.headers["content-type"].startswith("application/json-patch+json")
    assert json.loads(patch.content) == [{"op": "add", "path": "/fields/System.Tags", "value": "a; b; c"}]


def test_add_tag_to_an_untagged_item():
    conn, calls = board()
    del conn._state["item"]["fields"]["System.Tags"]
    conn.add_tag("4521", "qa-reviewed")
    assert json.loads(patches(calls)[0].content)[0]["value"] == "qa-reviewed"


def test_bug_fields_shape():
    conn, calls = board()
    rows = conn.bug_fields("Acme", "Bug")
    by = {r["id"]: r for r in rows}
    assert by["System.Title"] == {"id": "System.Title", "name": "Title", "required": True, "type": None,
                                  "allowed": None}
    assert by["Microsoft.VSTS.Common.Severity"]["allowed"][0] == "1 - Critical"
    assert calls[0].url.params["$expand"] == "all"


def test_bug_fields_defaults_to_the_configured_type():
    conn, calls = board(bugs={"type": "Issue"})
    assert {r["id"] for r in conn.bug_fields("Acme")} >= {"Microsoft.VSTS.Common.Priority"}
    assert calls[0].url.path.endswith("/workitemtypes/Issue/fields")


def created(calls):
    return next(c for c in calls if c.method == "POST" and "/workitems/$" in c.url.path)


def test_create_bug_uses_repro_steps_when_the_type_has_it():
    conn, calls = board()
    key = conn.create_issue("Acme", "Crash", "Steps here", fields={"Severity": "2 - High"})
    assert key == "4600"
    req = created(calls)
    assert req.url.path.endswith("/workitems/$Bug")
    assert req.headers["content-type"].startswith("application/json-patch+json")
    ops = {o["path"]: o["value"] for o in json.loads(req.content)}
    assert ops["/fields/System.Title"] == "Crash"
    assert ops["/fields/Microsoft.VSTS.TCM.ReproSteps"] == "Steps here"
    assert "/fields/System.Description" not in ops
    assert ops["/fields/Microsoft.VSTS.Common.Severity"] == "2 - High"


def test_create_issue_basic_process_falls_back_to_description():
    conn, calls = board(bugs={"type": "Issue", "area_path": "Acme\\Web", "iteration_path": "Acme\\Sprint 7"})
    assert conn.create_issue("Acme", "Crash", "Steps here") == "4600"
    req = created(calls)
    assert req.url.path.endswith("/workitems/$Issue")
    ops = {o["path"]: o["value"] for o in json.loads(req.content)}
    assert ops["/fields/System.Description"] == "Steps here"
    assert "/fields/Microsoft.VSTS.TCM.ReproSteps" not in ops
    assert ops["/fields/System.AreaPath"] == "Acme\\Web" and ops["/fields/System.IterationPath"] == "Acme\\Sprint 7"


def test_create_issue_type_field_overrides_the_default():
    conn, calls = board(bugs={"type": "Bug"})
    conn.create_issue("Acme", "Crash", "Steps", fields={"Type": "Issue"})
    assert created(calls).url.path.endswith("/workitems/$Issue")


def test_create_issue_unknown_field_refuses_before_creating():
    conn, calls = board()
    with pytest.raises(Invalid, match="Nothing was created"):
        conn.create_issue("Acme", "Crash", "Steps", fields={"Colour": "red"})
    assert not [c for c in calls if c.method == "POST"]


def test_create_issue_refuses_missing_attachment_before_creating(tmp_path):
    conn, calls = board()
    with pytest.raises(Invalid, match="nothing was created"):
        conn.create_issue("Acme", "Crash", "Steps", attachments=[tmp_path / "missing.png"])
    assert not [c for c in calls if c.method == "POST"]


def test_create_issue_uploads_and_links_attachments(tmp_path):
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"png")
    conn, calls = board()
    assert conn.create_issue("Acme", "Crash", "Steps", attachments=[shot], links=[("Related", "4530")]) == "4600"
    upload = next(c for c in calls if c.url.path.endswith("/attachments"))
    assert upload.url.params["fileName"] == "shot.png" and upload.content == b"png"
    ops = [o for p in patches(calls) for o in json.loads(p.content)]
    rels = {o["value"]["rel"]: o["value"] for o in ops if o["path"] == "/relations/-"}
    assert rels["AttachedFile"]["url"].endswith("/attachments/aaaa")
    assert rels["System.LinkTypes.Related"]["url"] == f"{BASE}/_apis/wit/workItems/4530"


def test_create_issue_reports_a_failed_follow_up_with_the_key(tmp_path):
    conn, _ = board()
    with pytest.raises(PartiallyCreated) as exc:
        conn.create_issue("Acme", "Crash", "Steps", links=[("Related", "9999")])
    assert exc.value.key == "4600"


def test_linked_changes_resolves_artifact_links():
    conn, calls = board()
    changes = conn.linked_changes("4521")
    by_kind = {c["kind"]: c for c in changes}
    assert set(by_kind) == {"commit", "pull_request", "branch"}
    sha = "0123456789abcdef0123456789abcdef01234567"
    # the same keys Jira's linked_changes returns for each kind
    assert by_kind["commit"] == {"kind": "commit", "commit": sha, "message": None,
                                 "urls": [f"{BASE}/Acme/_git/acme-web/commit/{sha}"], "repo": "acme-web",
                                 "author": None, "date": None}
    assert set(by_kind["pull_request"]) == {"kind", "id", "title", "url", "state", "head_branch", "base_branch",
                                            "repo", "author", "date"}
    assert by_kind["pull_request"]["id"] == "88" and by_kind["pull_request"]["repo"] == "acme-web"
    assert by_kind["pull_request"]["url"] == f"{BASE}/Acme/_git/acme-web/pullrequest/88"
    assert by_kind["branch"]["branch"] == "feature/4521-login" and by_kind["branch"]["repo"] == "acme-web"
    assert set(by_kind["branch"]) == {"kind", "branch", "repo", "url"}
    assert len([c for c in calls if c.url.path.endswith("/git/repositories")]) == 1


def test_field_changes_reads_the_configured_branch_field():
    conn, _ = board(fields={"branch": "Branch"})
    assert conn.field_changes("4521") == [{"kind": "branch", "branch": "feature/4521-login",
                                           "found_by": "tracker_field:Branch"}]


def test_field_changes_without_fields_does_nothing():
    conn, calls = board()
    assert conn.field_changes("4521") == [] and calls == []


def test_field_changes_unknown_field_is_reported():
    conn, _ = board(fields={"pull_request": "PR link"})
    (entry,) = conn.field_changes("4521")
    assert entry["kind"] == "search_failed" and "PR link" in entry["reason"]


def test_process_name():
    conn, calls = board()
    assert conn.process_name() == "Basic"
    assert calls[0].url.path == "/acme/_apis/projects/Acme"  # the id is resolved from the name first
    assert "System.CurrentProcessTemplateId" in calls[1].url.params["keys"]
    assert calls[1].url.params["api-version"] == "7.0-preview.1"


def test_process_name_comes_from_the_process_not_the_stale_property():
    conn, calls = board()
    conn._state.update(props="project-properties-agile.json", process="process-agile.json")
    assert conn.process_name() == "Agile"  # the property says Scrum
    assert calls[-1].url.path == "/acme/_apis/process/processes/6fc4352f-8074-483f-811b-18eb52c9ee9a"
    assert calls[-1].url.params["api-version"] == "7.0"


def test_process_name_falls_back_to_the_template_type_guid():
    conn, _ = board()
    conn._state.update(props="project-properties-agile.json")  # the process call 404s
    assert conn.process_name() == "Agile"


def test_bug_fields_required_means_the_person_must_fill_it():
    conn, _ = board()
    conn._state["bug_fields"] = "type-fields-bug-live.json"
    rows = {r["id"]: r for r in conn.bug_fields("Acme", "Bug")}
    assert [i for i, r in rows.items() if r["required"]] == ["System.Title"]
    assert len(rows) == 6 and rows["Microsoft.VSTS.Common.ValueArea"]["allowed"] == ["Architectural", "Business"]


def test_has_type():
    conn, _ = board()
    assert conn.has_type("Bug") is True
    assert conn.has_type("Issue") is False


def test_add_comment_is_sent_as_html():
    conn, calls = board()
    conn.add_comment("4521", "line one\nx < y & z")
    sent = json.loads(next(c for c in calls if c.method == "POST").content)["text"]
    assert sent == "line one<br>x &lt; y &amp; z"


def test_search_title_starting_with_select_is_text_search():
    conn, calls = board()
    conn.search("Select all checkbox does nothing")
    wiql = json.loads(next(c for c in calls if c.url.path.endswith("/wiql")).content)["query"]
    assert "CONTAINS 'Select all checkbox does nothing'" in wiql


def test_search_multiline_wiql_passes_through():
    conn, calls = board()
    query = "SELECT [System.Id]\nFROM WorkItems\nWHERE [System.State] = 'Doing'"
    conn.search(query)
    assert json.loads(next(c for c in calls if c.url.path.endswith("/wiql")).content)["query"] == query


def test_search_non_ascii_digits_are_not_an_id():
    conn, calls = board()
    conn.search("٤٥٢١")
    wiql = json.loads(next(c for c in calls if c.url.path.endswith("/wiql")).content)["query"]
    assert "[System.Id] =" not in wiql


def test_root_iteration_is_no_sprint():
    conn, _ = board()
    conn._state["item"]["fields"]["System.IterationPath"] = "Acme"
    assert conn.fetch_issue("4521").sprint == ""


def test_comments_follow_the_continuation_token():
    conn, calls = board()
    conn._state["paged"] = True
    assert [c["author"] for c in conn.fetch_issue("4521").comments] == ["Sam Tester", "Dana Dev"]
    assert [c.url.params.get("continuationToken") for c in calls if c.url.path.endswith("/comments")] == \
        [None, "next-page"]


# --- `assay bug fields` default type ---------------------------------------------------------------

def test_bug_fields_cli_uses_bugs_type_on_azure(project, run_cli, monkeypatch):
    from assay import connectors

    conn, calls = board(bugs={"type": "Issue"})
    monkeypatch.setattr(connectors, "for_project", lambda p: conn)
    out = run_cli("bug", "fields", "--project", "ACME")
    assert "Microsoft.VSTS.Common.Priority" in [f["id"] for f in out["fields"]]
    assert calls[0].url.path.endswith("/workitemtypes/Issue/fields")


def test_bug_fields_cli_jira_still_asks_for_bug(project, run_cli, monkeypatch):
    from assay import connectors
    from assay.connectors.jira import JiraConnector

    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path.endswith("/issuetypes"):
            return httpx.Response(200, json={"values": [{"id": "1", "name": "Bug"}], "total": 1})
        return httpx.Response(200, json={"values": [], "total": 0})

    jira = JiraConnector("https://acme.atlassian.net", "tok", transport=httpx.MockTransport(handler))
    monkeypatch.setattr(connectors, "for_project", lambda p: jira)
    run_cli("bug", "fields", "--project", "ACME")
    assert seen[-1].endswith("/issuetypes/1")


def test_project_is_required():
    with pytest.raises(Invalid, match="tracker.project"):
        AzureBoardsConnector(BASE, "tok", None)


def test_builtin_factory_requires_the_project_and_passes_bugs():
    from assay.trackers.builtin import _azure

    with pytest.raises(Invalid, match=r"project ACME: set tracker.project"):
        _azure({"base_url": BASE, "project_key": "ACME"}, "tok")
    conn = _azure({"base_url": BASE, "project": "Acme", "bugs": {"type": "Issue"}}, "tok")
    assert conn.project == "Acme" and conn.bugs == {"type": "Issue"}
