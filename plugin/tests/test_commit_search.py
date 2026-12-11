import os
import subprocess
from pathlib import Path

import pytest

from assay import branches
from assay.trackers import DEFAULT_KEYS

BASE_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.test"}


def git(*args, cwd=None, date=None):
    env = {**os.environ, **BASE_ENV}
    if date:
        env["GIT_COMMITTER_DATE"] = date
        env["GIT_AUTHOR_DATE"] = date
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env=env)


def commit(work, subject, day, body=None):
    (work / "f.txt").write_text(subject)
    git("add", ".", cwd=work)
    msg = subject if body is None else f"{subject}\n\n{body}"
    git("commit", "-qm", msg, cwd=work, date=f"2026-01-{day:02d}T10:00:00+00:00")


@pytest.fixture
def clone(tmp_path):
    origin, work, clone = tmp_path / "origin.git", tmp_path / "work", tmp_path / "clone"
    git("init", "-q", "--bare", "-b", "main", str(origin))
    git("clone", "-q", str(origin), str(work))
    commit(work, "init", 1)
    commit(work, "BAD-12: fix cart total", 2)
    git("push", "-q", "origin", "HEAD:refs/heads/release/2.4", cwd=work)
    commit(work, "tidy", 3, body="refs bad-12")
    commit(work, "BAD-123 other", 4)
    commit(work, "XBAD-12 nope", 5)
    git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=work)
    git("clone", "-q", str(origin), str(clone))
    return clone


@pytest.fixture
def clone_never_fetched(clone):
    fh = fetch_head_path(clone)
    if fh.exists():
        fh.unlink()
    return clone


def fetch_head_path(clone):
    out = subprocess.run(["git", "-C", str(clone), "rev-parse", "--git-path", "FETCH_HEAD"],
                         capture_output=True, text=True, check=True).stdout.strip()
    p = Path(out)
    return p if p.is_absolute() else Path(clone) / p


def test_jira_commit_pattern_whole_word_case_insensitive():
    p = DEFAULT_KEYS.commit_pattern("BAD-12")
    assert p.search("BAD-12: x") and p.search("refs bad-12") and not p.search("BAD-123") and not p.search("XBAD-12")


def test_commits_found_by_message_with_branches(clone):
    found = [c for c in branches.search_repos("BAD-12", {"app": {"path": str(clone)}}, use_gh=False)
             if c["kind"] == "commit"]
    assert [c["subject"] for c in found] == ["tidy", "BAD-12: fix cart total"]  # newest first
    a = found[1]
    assert a["found_by"] == "commit_message" and a["repo"] == "app" and len(a["sha"]) == 40
    assert sorted(a["branches"]) == ["origin/main", "origin/release/2.4"]
    assert found[0]["branches"] == ["origin/main"]
    assert set(a) == {"kind", "repo", "sha", "subject", "date", "branches", "found_by"}


def test_non_clone_is_reported_once_by_the_branch_pass(tmp_path):
    out = branches.search_repos("BAD-12", {"app": {"path": str(tmp_path)}}, use_gh=False)
    assert len(out) == 1
    assert out[0]["kind"] == "search_failed" and out[0]["found_by"] == "branch_name"


def test_failing_git_log_on_a_clone_is_reported(clone, monkeypatch):
    real = subprocess.run

    def fake(cmd, *a, **kw):
        if "log" in cmd:
            return subprocess.CompletedProcess(cmd, 128, "", "fatal: boom\n")
        return real(cmd, *a, **kw)

    monkeypatch.setattr(branches.subprocess, "run", fake)
    out = branches.search_repos("BAD-12", {"app": {"path": str(clone)}}, use_gh=False)
    failed = [e for e in out if e.get("found_by") == "commit_message"]
    assert len(failed) == 1
    assert {"kind": "search_failed", "found_by": "commit_message", "reason": "fatal: boom"}.items() <= failed[0].items()


def test_origin_head_alias_is_not_listed_as_a_branch(clone):
    found = [c for c in branches.search_repos("BAD-12", {"app": {"path": str(clone)}}, use_gh=False)
             if c["kind"] == "commit"]
    assert found and all("->" not in b and b != "origin/HEAD" for c in found for b in c["branches"])


def test_commit_message_with_invalid_utf8_is_found_without_raising(tmp_path):
    origin, work = tmp_path / "o.git", tmp_path / "w"
    git("init", "-q", "--bare", "-b", "main", str(origin))
    git("clone", "-q", str(origin), str(work))
    (work / "f.txt").write_text("x")
    git("add", ".", cwd=work)
    msg = tmp_path / "msg.txt"
    msg.write_bytes(b"BAD-12 caf\xe9\n")
    git("commit", "-q", "-F", str(msg), cwd=work)
    git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=work)
    found = branches.search_repos("BAD-12", {"app": {"path": str(work)}}, use_gh=False)
    commits = [c for c in found if c["kind"] == "commit"]
    assert len(commits) == 1 and commits[0]["subject"].startswith("BAD-12 caf")


def test_failing_contains_keeps_commits_already_collected(clone, monkeypatch):
    real = subprocess.run
    calls = []

    def fake(cmd, *a, **kw):
        if "--contains" in cmd:
            calls.append(cmd)
            if len(calls) == 2:
                raise subprocess.TimeoutExpired(cmd, 1)
        return real(cmd, *a, **kw)

    monkeypatch.setattr(branches.subprocess, "run", fake)
    out = branches.search_repos("BAD-12", {"app": {"path": str(clone)}}, use_gh=False)
    assert [e["kind"] for e in out if e.get("found_by") == "commit_message"] == ["commit", "search_failed"]


def test_commit_search_never_fetched_clone_still_finds_commits(clone_never_fetched):
    found = [c for c in branches.search_repos("BAD-12", {"app": {"path": str(clone_never_fetched)}}, use_gh=False)
             if c["kind"] == "commit"]
    assert len(found) == 2


def test_commits_capped_at_fifty(tmp_path):
    origin, work = tmp_path / "o.git", tmp_path / "w"
    git("init", "-q", "--bare", "-b", "main", str(origin))
    git("clone", "-q", str(origin), str(work))
    for i in range(55):
        (work / "f.txt").write_text(str(i))
        git("add", ".", cwd=work)
        git("commit", "-qm", f"BAD-12 step {i}", cwd=work)
    git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=work)
    found = branches._commits("app", str(work), DEFAULT_KEYS.commit_pattern("BAD-12"), "BAD-12")
    assert len([c for c in found if c["kind"] == "commit"]) == 50


def _many_branch_clone(tmp_path):
    origin, work, clone = tmp_path / "o.git", tmp_path / "w", tmp_path / "c"
    git("init", "-q", "--bare", "-b", "main", str(origin))
    git("clone", "-q", str(origin), str(work))
    commit(work, "init", 1)
    commit(work, "BAD-12: fix", 2)
    for i in range(21):
        git("push", "-q", "origin", f"HEAD:refs/heads/dependabot/b{i:02d}", cwd=work)
    git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=work)
    git("push", "-q", "origin", "HEAD:refs/heads/release/2.4", cwd=work)
    git("clone", "-q", str(origin), str(clone))
    return clone


def test_branch_list_cap_keeps_default_and_release_branches(tmp_path):
    clone = _many_branch_clone(tmp_path)
    found = [c for c in branches.search_repos("BAD-12", {"app": {"path": str(clone)}}, use_gh=False)
             if c["kind"] == "commit"]
    assert len(found) == 1
    names = found[0]["branches"]
    assert len(names) == 20 and names[0] == "origin/main" and "origin/release/2.4" in names
    assert "origin/HEAD" not in names


def test_branches_of_other_remotes_are_not_listed(clone):
    git("remote", "add", "fork", str(clone), cwd=clone)
    git("fetch", "-q", "fork", cwd=clone)
    found = [c for c in branches.search_repos("BAD-12", {"app": {"path": str(clone)}}, use_gh=False)
             if c["kind"] == "commit"]
    assert found and all(b.startswith("origin/") for c in found for b in c["branches"])


def test_failing_branch_lookup_is_reported_not_silent(clone, monkeypatch):
    real = subprocess.run

    def fake(cmd, *a, **kw):
        if "for-each-ref" in cmd:
            return subprocess.CompletedProcess(cmd, 1, "", "fatal: nope\n")
        return real(cmd, *a, **kw)

    monkeypatch.setattr(branches.subprocess, "run", fake)
    out = [e for e in branches.search_repos("BAD-12", {"app": {"path": str(clone)}}, use_gh=False)
           if e.get("found_by") == "commit_message"]
    assert [e["kind"] for e in out] == ["search_failed"]
    assert out[0]["reason"] == "fatal: nope"


def test_commit_pass_time_limit_keeps_found_and_reports(clone, monkeypatch):
    ticks = iter([0, 0])  # start, first check; every later reading is past the limit
    monkeypatch.setattr(branches.time, "monotonic", lambda: next(ticks, 1000))
    out = [e for e in branches.search_repos("BAD-12", {"app": {"path": str(clone)}}, use_gh=False)
           if e.get("found_by") == "commit_message"]
    assert [e["kind"] for e in out] == ["commit", "search_failed"]
    assert out[1]["reason"] == "time limit"


def test_git_log_ignores_signature_display_config():
    seen = []
    real = subprocess.run

    def fake(cmd, *a, **kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    import pytest as _p
    mp = _p.MonkeyPatch()
    try:
        mp.setattr(branches.subprocess, "run", fake)
        mp.setattr(branches.Path, "exists", lambda self: True)
        branches._commits("app", "/x", DEFAULT_KEYS.commit_pattern("BAD-12"), "BAD-12")
    finally:
        mp.undo()
    assert "--no-show-signature" in seen[0]


def test_ls_remote_tolerates_non_utf8_refs(clone, monkeypatch):
    real = subprocess.run
    seen = {}

    def fake(cmd, *a, **kw):
        if "ls-remote" in cmd:
            seen.update(kw)
        return real(cmd, *a, **kw)

    monkeypatch.setattr(branches.subprocess, "run", fake)
    branches._branches("app", str(clone), DEFAULT_KEYS.branch_pattern("BAD-12"))
    assert seen["encoding"] == "utf-8" and seen["errors"] == "replace"


def test_needle_is_the_whole_key_so_short_numbers_are_not_lost(tmp_path):
    origin, work = tmp_path / "o.git", tmp_path / "w"
    git("init", "-q", "--bare", "-b", "main", str(origin))
    git("clone", "-q", str(origin), str(work))
    commit(work, "BAD-7 real change", 1)
    commit(work, "unrelated 7 7 7", 2)
    git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=work)
    assert DEFAULT_KEYS.commit_needle("BAD-7") == "BAD-7"
    found = [c for c in branches.search_repos("BAD-7", {"app": {"path": str(work)}}, use_gh=False)
             if c["kind"] == "commit"]
    assert [c["subject"] for c in found] == ["BAD-7 real change"]


def test_match_cap_is_reported_as_truncated(tmp_path):
    work = _fifty_five(tmp_path)
    out = branches.search_repos("BAD-12", {"app": {"path": str(work)}}, use_gh=False)
    assert len([e for e in out if e["kind"] == "commit"]) == 50
    t = [e for e in out if e["kind"] == "search_truncated"]
    assert len(t) == 1 and t[0]["repo"] == "app" and t[0]["found_by"] == "commit_message" and t[0]["reason"]


def test_scan_cap_is_reported_as_truncated(clone, monkeypatch):
    monkeypatch.setattr(branches, "MAX_SCANNED", 4)  # the key's four look-alike commits fill the scan
    out = branches.search_repos("BAD-12", {"app": {"path": str(clone)}}, use_gh=False)
    assert [e["kind"] for e in out if e.get("found_by") == "commit_message"] == ["commit", "commit", "search_truncated"]


def test_under_caps_has_no_truncation_entry(clone):
    out = branches.search_repos("BAD-12", {"app": {"path": str(clone)}}, use_gh=False)
    assert not [e for e in out if e["kind"] == "search_truncated"]


def test_search_repos_passes_repo_remote_and_host_to_commit_pattern(clone):
    import re
    calls = []

    class Keys:
        def branch_pattern(self, key):
            return re.compile("zzz-never")

        def commit_needle(self, key):
            return "BAD-12"

        def commit_pattern(self, key, repo_host=None, repo=None):
            calls.append((repo_host, repo))
            return re.compile("BAD-12")

    branches.search_repos("BAD-12", {"app": {"path": str(clone), "host": "github.com", "remote": "o/n"}},
                          use_gh=False, keys=Keys())
    assert calls == [("github.com", "o/n")]


def _fifty_five(tmp_path):
    origin, work = tmp_path / "o.git", tmp_path / "w"
    git("init", "-q", "--bare", "-b", "main", str(origin))
    git("clone", "-q", str(origin), str(work))
    for i in range(55):
        (work / "f.txt").write_text(str(i))
        git("add", ".", cwd=work)
        git("commit", "-qm", f"BAD-12 step {i}", cwd=work)
    git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=work)
    return work


def test_fetch_times(clone_never_fetched, tmp_path):
    fetched = tmp_path / "fetched"
    git("clone", "-q", str(clone_never_fetched), str(fetched))
    git("fetch", "-q", "origin", cwd=fetched)
    t = branches.fetch_times({"a": {"path": str(clone_never_fetched)}, "b": {"path": str(fetched)}})
    assert t["a"] is None and t["b"].endswith("+00:00")


def test_story_changes_reports_fetched(svc, project, clone, run_cli, monkeypatch):
    svc.update_project_settings("ACME", 1, {
        "tracker": {"type": "jira", "access": "mcp"}, "code": {"repos": {"web": {"path": str(clone)}}}})
    monkeypatch.setattr(branches, "_gh", lambda: None)
    out = run_cli("story", "changes", "ACME-12", "--project", "ACME")
    assert set(out["fetched"]) == {"web"}
