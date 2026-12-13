"""A Jira (or YouTrack) tracker with the code on GitLab: the PR check, `assay pr view|discussion`, `assay story keys`,
the branch search and the gate each use GitLab for the merge request and the tracker's own settings for the story."""
import dataclasses
import functools
import json

import httpx
import pytest

from assay import branches, ci, code_hosts, config, hooks, secrets
from assay.code_hosts.gitlab import GitLabHost
from assay.errors import NotFound
from assay.service import Service
from assay.trackers import active

GL = "https://gitlab.example.test"
REPO = "acme/notes"
GITLAB_TOKEN = "glpat-gitlab-run-token"
JIRA_TOKEN = "jira-api-token-xyz"
JIRA_URL = "https://acme.atlassian.net"
OPTS = {"CLAUDE_PLUGIN_OPTION_PROJECT_KEY": "ACME", "CLAUDE_PLUGIN_OPTION_TRACKER": "jira",
        "CLAUDE_PLUGIN_OPTION_TRACKER_URL": JIRA_URL, "CLAUDE_PLUGIN_OPTION_TRACKER_TOKEN": JIRA_TOKEN,
        "CLAUDE_PLUGIN_OPTION_TRACKER_EMAIL": "qa@acme.test", "ASSAY_GITLAB_TOKEN": GITLAB_TOKEN}
MR = f"/api/v4/projects/{REPO}/merge_requests/7"
NO_TOKEN = ("GitLab: set code_hosts.gitlab.base_url and code_hosts.gitlab.token_alias (assay secret set <alias>) to "
            "search merge requests")


def mr_json():
    return {"iid": 7, "title": "ACME-12: fix the share dialog", "description": "closes #5", "state": "opened",
            "draft": False, "source_branch": "ACME-12-fix", "target_branch": "main",
            "web_url": f"{GL}/{REPO}/-/merge_requests/7", "source_project_id": 1, "target_project_id": 1,
            "diff_refs": {"base_sha": "b" * 40, "head_sha": "h" * 40}}


def gitlab_api(seen):
    def handler(request):
        seen.append(request)
        path = request.url.path
        if path == "/api/v4/user":
            return httpx.Response(200, json={"id": 1, "username": "assay-runner"})
        if path == MR:
            return httpx.Response(200, json=mr_json())
        if path in (f"{MR}/diffs", f"{MR}/commits", f"{MR}/discussions") or path.endswith("/notes") \
                and request.method == "GET":
            return httpx.Response(200, json=[])
        if path.endswith("/notes"):
            return httpx.Response(201, json={"id": 77})
        if path == f"/api/v4/projects/{REPO}/merge_requests":
            return httpx.Response(200, json=[{"iid": 7, "title": "Fix the share dialog", "source_branch": "ACME-12-fix",
                                              "target_branch": "main", "state": "opened",
                                              "web_url": f"{GL}/{REPO}/-/merge_requests/7"}])
        return httpx.Response(404, json={"message": "404 Not Found"})
    return httpx.MockTransport(handler)


@pytest.fixture
def seen(monkeypatch):
    """Every GitLabHost talks to the recorded GitLab; the requests it saw."""
    requests = []
    transport = gitlab_api(requests)
    real = code_hosts.get("gitlab")
    monkeypatch.setitem(code_hosts._REGISTRY, "gitlab", dataclasses.replace(
        real, make=lambda **kw: GitLabHost(**{**kw, "transport": transport})))
    monkeypatch.setattr("assay.code_hosts.gitlab._clone_path", lambda repo: None)
    return requests


@pytest.fixture
def local(qa_home, db, monkeypatch):
    svc = Service.for_local_user(db, "tester")
    monkeypatch.setattr(ci, "_backend", lambda: svc)
    return svc


def prepare(tmp_path):
    return ci.prepare(OPTS, tmp_path / "ws", REPO, 7, "abc1234", host="gitlab", host_url=GL)


def tokens_sent(requests):
    return {r.headers.get("private-token") for r in requests}


# ---------- the PR check ----------

def test_prepare_keeps_jiras_settings_and_token(local, tmp_path):
    state = prepare(tmp_path)
    tracker = local.get_project("ACME").settings["tracker"]
    assert tracker["type"] == "jira" and tracker["base_url"] == JIRA_URL and "default_repo" not in tracker
    alias = tracker.get("token_alias") or "jira"
    assert secrets.provider().get(alias) == JIRA_TOKEN
    assert GITLAB_TOKEN not in json.dumps(local.get_project("ACME").settings)
    assert state["host"] == "gitlab" and state["host_url"] == GL
    assert GITLAB_TOKEN not in ci.state_file().read_text() and JIRA_TOKEN not in ci.state_file().read_text()


def test_publish_posts_with_the_gitlab_token_only(local, run_cli, tmp_path, monkeypatch):
    prepare(tmp_path)
    requests = []
    monkeypatch.setattr(ci, "publish", functools.partial(ci.publish, transport=gitlab_api(requests)))
    monkeypatch.setattr(ci, "find_pr_check", lambda svc, st: None)
    monkeypatch.setenv("ASSAY_GITLAB_TOKEN", GITLAB_TOKEN)
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_TRACKER_TOKEN", JIRA_TOKEN)
    run_cli("ci", "publish", "--out", str(tmp_path / "out"))
    assert [r for r in requests if r.method == "POST" and r.url.path.endswith("/notes")]
    assert tokens_sent(requests) == {GITLAB_TOKEN}
    assert not any(JIRA_TOKEN in str(r.headers) or JIRA_TOKEN.encode() in r.content for r in requests)


# ---------- pr view and pr discussion ----------

def test_pr_view_and_discussion_in_the_ci_run(local, run_cli, tmp_path, seen, monkeypatch):
    from assay.cli import pr as pr_cli
    from assay import pr_discussion

    prepare(tmp_path)
    monkeypatch.setenv("ASSAY_CI", "1")
    monkeypatch.setenv("ASSAY_GITLAB_TOKEN", GITLAB_TOKEN)
    out = run_cli("pr", "view", f"{GL}/{REPO}/-/merge_requests/7")
    assert out["number"] == 7 and out["headRefName"] == "ACME-12-fix"
    grabbed = {}
    monkeypatch.setattr(pr_discussion, "collect", lambda src, *a, **kw: grabbed.update(src=src) or {
        "previous": None, "questions_asked": [], "commits_since": [], "comments": [], "warnings": []})
    import argparse
    pr_cli.discussion(argparse.Namespace(repo=REPO, pr=7, out=str(tmp_path / "d.md"), on_reply="keep",
                                         accept_from="", authors="collaborators", host="gitlab", host_url=None))
    assert grabbed["src"].notes.api.base_url == f"{GL}/api/v4"
    assert grabbed["src"].notes.api._client.headers.get("PRIVATE-TOKEN") == GITLAB_TOKEN
    assert tokens_sent(seen) == {GITLAB_TOKEN}


def test_pr_view_and_discussion_on_a_laptop_from_code_hosts(run_cli, svc, tmp_path, seen, monkeypatch):
    monkeypatch.delenv("ASSAY_CI", raising=False)
    svc.create_project("ACME", "Acme", {
        "tracker": {"type": "jira", "base_url": JIRA_URL, "token_alias": "jira"},
        "code": {"repos": {"notes": {"remote": REPO, "host": "gitlab"}}},
        "code_hosts": {"gitlab": {"base_url": GL, "token_alias": "gitlab-acme"}}})
    config.set_value("active_project", "ACME")
    secrets.provider().set("gitlab-acme", GITLAB_TOKEN)
    secrets.provider().set("jira", JIRA_TOKEN)
    assert run_cli("pr", "view", f"{GL}/{REPO}/-/merge_requests/7")["number"] == 7
    run_cli("pr", "discussion", "--host", "gitlab", "--repo", REPO, "--pr", 7, "--out", str(tmp_path / "d.md"))
    assert (tmp_path / "d.md").is_file()
    assert tokens_sent(seen) == {GITLAB_TOKEN} and {r.url.host for r in seen} == {"gitlab.example.test"}


# ---------- story keys and the branch search ----------

def test_story_keys_reads_only_jira_keys(run_cli, svc, tmp_path):
    svc.create_project("ACME", "Acme", {"tracker": {"type": "jira", "base_url": JIRA_URL},
                                        "code": {"repos": {"notes": {"remote": REPO, "host": "gitlab"}}}})
    f = tmp_path / "pr.txt"
    f.write_text("ACME-12: fix; closes #5")
    assert run_cli("story", "keys", "--text-file", str(f), "--repo", REPO, "--project", "ACME")["keys"] == ["ACME-12"]


def test_branch_search_finds_the_merge_request_by_the_jira_key(seen, monkeypatch):
    monkeypatch.setattr(branches, "_gh", lambda: None)
    repos = {"notes": {"remote": REPO, "host": "gitlab"}}
    out = branches.search_repos("ACME-12", repos, hosts={"gitlab": {"api": GL, "token": GITLAB_TOKEN}})
    assert [(c["kind"], c["number"], c["head_branch"]) for c in out] == [("pull_request", 7, "ACME-12-fix")]
    assert seen[0].url.params["search"] == "ACME-12"


def test_branch_search_without_a_gitlab_token_says_how_to_set_one(seen, monkeypatch):
    monkeypatch.setattr(branches, "_gh", lambda: "/usr/bin/gh")
    monkeypatch.delenv("ASSAY_GITLAB_TOKEN", raising=False)
    repos = {"notes": {"remote": REPO, "host": "gitlab"}}
    for hosts in (None, {"gitlab": {"api": GL, "token": None}}):
        out = branches.search_repos("ACME-12", repos, hosts=hosts)
        assert out == [{"kind": "search_failed", "repo": "notes", "found_by": "pull_request_search",
                        "reason": NO_TOKEN}]
    assert seen == []


def test_branch_search_not_found_is_a_search_failed_entry(monkeypatch):
    monkeypatch.setattr(branches, "_gh", lambda: None)

    class Missing:
        def search_pull_requests(self, remote, key):
            raise NotFound("GitLab project acme/notes not found")

    real = code_hosts.get("gitlab")
    monkeypatch.setitem(code_hosts._REGISTRY, "gitlab", dataclasses.replace(real, make=lambda **kw: Missing()))
    out = branches.search_repos("ACME-12", {"notes": {"remote": REPO, "host": "gitlab"}},
                                hosts={"gitlab": {"api": GL, "token": GITLAB_TOKEN}})
    assert len(out) == 1 and out[0]["kind"] == "search_failed" and "not found" in out[0]["reason"]


# ---------- the gate ----------

def test_gitlab_writes_are_not_tracker_writes_in_a_jira_project(qa_home):
    config.set_value("active_project", "ACME")
    active.remember("ACME", "jira")
    policy = hooks.load_policy()

    def no_db():
        raise AssertionError("this call needs no database")

    note = {"tool_name": "mcp__GitLab__save_note",
            "tool_input": {"project_id": REPO, "work_item_iid": 5, "body": "hi"}}
    close = {"tool_name": "Bash", "tool_input": {"command": "glab issue close 5"}}
    assert hooks.pre_tool_use(note, policy, no_db).allow
    assert hooks.pre_tool_use(close, policy, no_db).allow
