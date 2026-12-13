"""GitLab merge request refs (any number of path parts) in parsing, artifacts, drafts, routing and branch search."""
import pytest

from assay import branches, config, pr_drafts
from assay.code_hosts import PrRef, format_pr_ref, parse_pr_ref
from assay.route import route
from assay.service.artifacts import PR_REF_RE
from assay.trackers import DEFAULT_KEYS, active
from assay.trackers.keys import GitLabKeys


def test_three_part_ref_round_trips(tmp_path):
    ref = format_pr_ref("gitlab", "acme/sub/notes", 7)
    assert ref == "acme/sub/notes!7"
    assert parse_pr_ref(ref, default_host="gitlab") == PrRef("gitlab", "acme/sub/notes", 7)
    assert PR_REF_RE.match(ref)
    name = f"pr-check-{pr_drafts.flat(ref)}-abc123"
    assert pr_drafts.NAME_RE.match(name)
    (tmp_path / name).write_text("body")
    found = pr_drafts.scan(tmp_path, {ref})
    assert [i["ref"] for i in found["identified"]] == [ref]
    assert found["unidentified"] == []


@pytest.mark.parametrize("text", [
    "check https://gitlab.com/acme/sub/notes/-/merge_requests/7",
    "https://gitlab.example.org/acme/notes/-/merge_requests/12",
    "acme/notes!7",
    "acme/sub/notes!7",
    "acme/a/b/c/notes!7",
    "review acme/sub/notes!7",
])
def test_mr_url_and_bang_ref_route_to_pr_check(text):
    assert route(text)["intent"] == "pr_check"


@pytest.mark.parametrize("text", [
    "acme/notes#7",
    "https://gitlab.com/acme/notes/-/issues/7",
    "https://gitlab.com/acme/sub/notes/-/issues/7",
])
def test_issue_refs_do_not_route_to_pr_check(text):
    assert route(text)["intent"] != "pr_check"


def test_github_and_azure_refs_unchanged():
    assert parse_pr_ref("o/r#3") == PrRef("github", "o/r", 3)
    assert route("o/r#3")["intent"] != "pr_check"
    azure = "My%20Project/Web%20App!12"
    assert format_pr_ref("azure", "My%20Project/Web%20App", 12) == azure
    assert PR_REF_RE.match(azure)
    assert route(azure)["intent"] == "pr_check"
    assert route("check the PR https://github.com/o/r/pull/3")["intent"] == "pr_check"
    assert route("and/or!5 is fine")["intent"] != "pr_check"


@pytest.fixture
def two_repos(monkeypatch):
    """Two clones, web (remote acme/web) and notes (remote acme/notes); every branch search finds "12-fix"."""
    branch_calls, commit_calls = [], []

    def fake_branches(repo, path, pattern):
        branch_calls.append(repo)
        return [{"kind": "branch", "repo": repo, "branch": "12-fix", "head": "abc", "found_by": "branch_name"}]

    def fake_commits(repo, path, pattern, needle):
        commit_calls.append(repo)
        return []

    monkeypatch.setattr(branches, "_branches", fake_branches)
    monkeypatch.setattr(branches, "_commits", fake_commits)
    repos = {"web": {"path": "/x/web", "remote": "acme/web", "host": "gitlab"},
             "notes": {"path": "/x/notes", "remote": "acme/notes", "host": "gitlab"}}
    return repos, branch_calls, commit_calls


def test_branch_matches_only_in_the_issues_project(two_repos):
    repos, branch_calls, commit_calls = two_repos
    found = branches.search_repos("acme/notes#12", repos, use_gh=False, keys=GitLabKeys())
    assert [(f["repo"], f["branch"]) for f in found] == [("notes", "12-fix")]
    assert branch_calls == ["notes"]
    assert commit_calls == ["web", "notes"]  # the pattern scopes #n; every repo is still searched


def test_pull_requests_only_from_the_issues_project(two_repos, monkeypatch):
    repos, _, _ = two_repos
    asked = []
    monkeypatch.setattr(branches, "_pull_requests", lambda repo, *a, **kw: asked.append(repo) or [])
    branches.search_repos("acme/notes#12", repos, use_gh=True, keys=GitLabKeys())
    assert asked == ["notes"]


def test_jira_branch_search_unchanged(two_repos):
    repos, branch_calls, commit_calls = two_repos
    found = branches.search_repos("ACME-12", repos, use_gh=False, keys=DEFAULT_KEYS)
    assert [f["repo"] for f in found] == ["web", "notes"]
    assert branch_calls == ["web", "notes"] and commit_calls == ["web", "notes"]


@pytest.fixture
def project(qa_home):
    config.set_value("active_project", "ACME")
    return qa_home


def test_prompt_with_remembered_gitlab_repo_reads_short_reference(project):
    active.remember("ACME", "gitlab", "acme/notes")
    r = route("story #12")
    assert r["keys"] == ["acme/notes#12"] and r["key"] == "acme/notes#12"


def test_prompt_without_default_repo_reads_no_short_reference(project):
    active.remember("ACME", "gitlab", None)
    assert route("story #12")["keys"] == []


def test_prompt_reads_issue_url_on_a_self_managed_instance(project):
    active.remember("ACME", "gitlab", "acme/notes", "https://gl.corp")
    r = route("analyse https://gl.corp/acme/notes/-/issues/5")
    assert r["keys"] == ["acme/notes#5"] and r["intent"] == "analyse"


def test_jira_project_routing_unchanged(project):
    active.remember("ACME", "jira", None)
    r = route("analyse ACME-12")
    assert r["keys"] == ["ACME-12"] and r["intent"] == "analyse"


def _keys_project(svc, tmp_path, host):
    svc.create_project("ACME", "Acme", {"tracker": {"type": "gitlab", "default_repo": "acme/notes"},
                                        "code": {"repos": {"web": {"remote": "acme/web", **host}}}})
    f = tmp_path / "pr.txt"
    f.write_text("Fixes #12; see acme/notes#3")
    return str(f)


def test_story_keys_expands_a_short_number_only_for_a_gitlab_repo(run_cli, svc, tmp_path, monkeypatch):
    monkeypatch.delenv("ASSAY_CI", raising=False)
    f = _keys_project(svc, tmp_path, {"host": "github"})
    keys = lambda *extra: run_cli("story", "keys", "--text-file", f, "--project", "ACME", *extra)["keys"]  # noqa: E731
    assert keys("--repo", "acme/web") == ["acme/notes#3"]                          # the repo entry says GitHub
    assert keys("--repo", "acme/web", "--host", "gitlab") == ["acme/web#12", "acme/notes#3"]
    assert keys("--repo", "acme/other") == ["acme/notes#3"]                        # no entry, no CI run: unknown


def test_story_keys_reads_the_host_from_the_repo_entry_or_the_ci_run(run_cli, svc, tmp_path, monkeypatch):
    import json

    from assay import ci

    monkeypatch.delenv("ASSAY_CI", raising=False)
    f = _keys_project(svc, tmp_path, {"host": "gitlab"})
    keys = lambda *extra: run_cli("story", "keys", "--text-file", f, "--project", "ACME", *extra)["keys"]  # noqa: E731
    assert keys("--repo", "Acme/Web") == ["acme/web#12", "acme/notes#3"]
    ci.state_file().parent.mkdir(parents=True, exist_ok=True)
    ci.state_file().write_text(json.dumps({"host": "gitlab", "repo": "acme/other"}))
    assert keys("--repo", "acme/other") == ["acme/notes#3"]                        # outside CI the state is not read
    monkeypatch.setenv("ASSAY_CI", "1")
    assert keys("--repo", "acme/other") == ["acme/other#12", "acme/notes#3"]
