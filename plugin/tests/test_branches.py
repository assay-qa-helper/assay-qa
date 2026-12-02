import json
import os
import subprocess
from pathlib import Path

import httpx
import pytest

from assay import branches, connectors
from assay.connectors.youtrack import YouTrackConnector

BASE = "https://yt.example.test"


def git(*args, cwd=None):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.test"})


@pytest.fixture
def clone(tmp_path):
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    git("init", "-q", "--bare", "-b", "main", str(origin))
    git("clone", "-q", str(origin), str(work))
    (work / "a.txt").write_text("a")
    git("add", ".", cwd=work)
    git("commit", "-qm", "init", cwd=work)
    for b in ("main", "feature/ACME-12-share-dialog", "acme-12_fix", "ACME-123-other", "bugfix/XACME-12"):
        git("push", "-q", "origin", f"HEAD:refs/heads/{b}", cwd=work)
    return work


def test_key_match_needs_boundaries():
    m = branches.key_pattern("ACME-12")
    assert m.search("feature/ACME-12-share") and m.search("acme-12_fix") and m.search("ACME_12")
    assert not m.search("ACME-123") and not m.search("XACME-12") and not m.search("ACME-1")


def test_branches_in_repo_found_by_ticket_key(clone):
    found = branches.search_repos("ACME-12", {"web": {"path": str(clone)}}, use_gh=False)
    assert sorted(c["branch"] for c in found) == ["acme-12_fix", "feature/ACME-12-share-dialog"]
    assert all(c["kind"] == "branch" and c["found_by"] == "branch_name" and c["repo"] == "web" for c in found)
    assert all(len(c["head"]) == 40 for c in found)


def test_repo_that_cannot_be_read_is_reported_not_fatal(tmp_path):
    found = branches.search_repos("ACME-12", {"gone": {"path": str(tmp_path / "missing")}}, use_gh=False)
    assert found == [{"kind": "search_failed", "repo": "gone", "found_by": "branch_name",
                      "reason": f"not a git clone: {tmp_path / 'missing'}"}]


def test_pull_requests_found_with_gh(clone, tmp_path, monkeypatch):
    fake = tmp_path / "bin" / "gh"
    fake.parent.mkdir()
    prs = [{"number": 42, "title": "ACME-12 sharing rules", "headRefName": "feature/ACME-12-share-dialog",
            "baseRefName": "main", "state": "OPEN", "url": "https://github.com/acme/web/pull/42"},
           {"number": 43, "title": "ACME-123 unrelated", "headRefName": "ACME-123-other", "baseRefName": "main",
            "state": "MERGED", "url": "https://github.com/acme/web/pull/43"}]
    fake.write_text("#!/bin/sh\necho '" + json.dumps(prs) + "'\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:{os.environ['PATH']}")
    found = branches.search_repos("ACME-12", {"web": {"path": str(clone), "remote": "acme/web"}})
    prs_found = [c for c in found if c["kind"] == "pull_request"]
    assert [p["number"] for p in prs_found] == [42]
    assert prs_found[0]["found_by"] == "pull_request_search" and prs_found[0]["head_branch"] == "feature/ACME-12-share-dialog"


def test_branch_and_pr_fields_are_read():
    issue = {"idReadable": "ACME-12", "customFields": [
        {"name": "Branch", "value": "feature/ACME-12-share-dialog"},
        {"name": "PR links", "value": {"$type": "TextFieldValue",
                                        "text": "https://github.com/acme/web/pull/42\nhttps://github.com/acme/api/pull/7"}},
        {"name": "State", "value": {"name": "Open"}}]}

    def handler(request):
        assert "text" in request.url.params["fields"]
        return httpx.Response(200, json=issue)

    c = YouTrackConnector(BASE, "tok", fields={"branch": "Branch", "pull_request": "PR links"},
                          transport=httpx.MockTransport(handler))
    found = c.field_changes("ACME-12")
    assert found == [
        {"kind": "branch", "branch": "feature/ACME-12-share-dialog", "found_by": "tracker_field:Branch"},
        {"kind": "pull_request", "url": "https://github.com/acme/web/pull/42", "found_by": "tracker_field:PR links"},
        {"kind": "pull_request", "url": "https://github.com/acme/api/pull/7", "found_by": "tracker_field:PR links"},
    ]


def test_story_changes_combines_tracker_fields_and_repo_search(svc, project, clone, run_cli, monkeypatch):
    svc.update_project_settings("ACME", 1, {
        "tracker": {"type": "youtrack", "base_url": BASE, "token_alias": "yt", "fields": {"branch": "Branch"}},
        "code": {"repos": {"web": {"path": str(clone)}}}})

    def handler(request):
        if request.url.path.endswith("/vcsChanges"):
            return httpx.Response(200, json=[])
        return httpx.Response(200, json={"idReadable": "ACME-12", "customFields": [
            {"name": "Branch", "value": "feature/ACME-12-share-dialog"}]})

    monkeypatch.setattr(connectors, "for_project", lambda p: YouTrackConnector(
        BASE, "tok", fields={"branch": "Branch"}, transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(branches, "_gh", lambda: None)
    out = run_cli("story", "changes", "ACME-12", "--project", "ACME")
    by = sorted((c["found_by"], c.get("branch")) for c in out["changes"])
    assert by == [("branch_name", "acme-12_fix"), ("branch_name", "feature/ACME-12-share-dialog"),
                  ("tracker_field:Branch", "feature/ACME-12-share-dialog")]


def test_story_changes_with_mcp_access_still_searches_repos(svc, project, clone, run_cli, monkeypatch):
    svc.update_project_settings("ACME", 1, {
        "tracker": {"type": "jira", "access": "mcp"}, "code": {"repos": {"web": {"path": str(clone)}}}})
    monkeypatch.setattr(branches, "_gh", lambda: None)
    out = run_cli("story", "changes", "ACME-12", "--project", "ACME")
    assert len([c for c in out["changes"] if c["found_by"] == "branch_name"]) == 2
    assert "MCP" in out["note"]
