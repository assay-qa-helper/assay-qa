"""Find a story's branches and pull requests in the project's code repositories by its key.

Read-only: `git ls-remote` asks the remote for its branch list and changes nothing locally;
the code host only reads. A repo that cannot be searched is reported, never fatal."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from assay import code_hosts
from assay.errors import Invalid, QAError, Unavailable
from assay.trackers import DEFAULT_KEYS
from assay.trackers.keys import KeyFormat

TIMEOUT = 30
GITLAB_NO_TOKEN = ("GitLab: set code_hosts.gitlab.base_url and code_hosts.gitlab.token_alias (assay secret set "
                   "<alias>) to search merge requests")


def key_pattern(key: str) -> re.Pattern:
    """ACME-12 also matches acme-12 and ACME_12, but not ACME-123 or XACME-12."""
    return DEFAULT_KEYS.branch_pattern(key)


def changes_from_field(field_name: str, text: str) -> list[dict]:
    """Branches, pull request URLs and other links people typed into a story field."""
    # wiki markup links: [url], [title|url] and [url|url|smart-link] keep only the URL
    text = re.sub(r"\[(?:[^\[\]|]*\|)?(https?://[^\[\]|\s]+)(?:\|[^\[\]]*)?\]", r" \1 ", text or "")
    out = []
    for token in re.split(r"[\s,;]+", text):
        token = token.strip("<>()[]")
        if not token:
            continue
        if re.match(r"https?://", token):
            is_pr = bool(re.search(r"/(pull|pull-requests|merge_requests)/\d+", token))
            out.append({"kind": "pull_request" if is_pr else "link", "url": token,
                        "found_by": f"tracker_field:{field_name}"})
        else:
            out.append({"kind": "branch", "branch": token, "found_by": f"tracker_field:{field_name}"})
    return out


def _gh() -> str | None:
    return shutil.which("gh")


def _branches(repo: str, path: str, pattern: re.Pattern) -> list[dict]:
    if not (Path(path) / ".git").exists() and not (Path(path) / "HEAD").exists():
        return [{"kind": "search_failed", "repo": repo, "found_by": "branch_name", "reason": f"not a git clone: {path}"}]
    try:
        out = subprocess.run(["git", "-C", path, "ls-remote", "--heads", "origin"], capture_output=True,
                             encoding="utf-8", errors="replace", timeout=TIMEOUT, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [{"kind": "search_failed", "repo": repo, "found_by": "branch_name", "reason": str(exc)}]
    if out.returncode != 0:
        return [{"kind": "search_failed", "repo": repo, "found_by": "branch_name",
                 "reason": (out.stderr.strip().splitlines() or ["git ls-remote failed"])[-1]}]
    found = []
    for line in out.stdout.splitlines():
        sha, _, ref = line.partition("\t")
        name = ref.removeprefix("refs/heads/")
        if pattern.search(name):
            found.append({"kind": "branch", "repo": repo, "branch": name, "head": sha, "found_by": "branch_name"})
    return found


MAX_COMMITS = 50
MAX_SCANNED = 2000
MAX_COMMIT_BRANCHES = 20
COMMIT_PASS_SECONDS = 60
_PRIORITY_BRANCHES = ("origin/main", "origin/master", "origin/develop")


def _default_branch(path: str, env: dict) -> str | None:
    out = subprocess.run(["git", "-C", path, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"],
                         capture_output=True, encoding="utf-8", errors="replace", timeout=TIMEOUT, env=env)
    return out.stdout.strip() or None if out.returncode == 0 else None


def _order_branches(names: list[str], default: str | None) -> list[str]:
    """The default branch first, then release branches, main, master, develop, then git's own order."""
    first = [default] if default in names else [n for n in _PRIORITY_BRANCHES[:2] if n in names][:1]
    ordered = first + [n for n in names if n.startswith("origin/release") and n not in first]
    ordered += [n for n in _PRIORITY_BRANCHES if n in names and n not in ordered]
    return ordered + [n for n in names if n not in ordered]


def _commits(repo: str, path: str, pattern: re.Pattern, needle: str) -> list[dict]:
    """Commits on the clone's remote-tracking branches whose message names the story. Local and read-only."""
    def entry(kind: str, reason: str) -> list[dict]:
        return [{"kind": kind, "repo": repo, "found_by": "commit_message", "reason": reason}]

    if not (Path(path) / ".git").exists() and not (Path(path) / "HEAD").exists():
        return []  # the branch pass already reports a path that is not a clone
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    found: list[dict] = []
    started = time.monotonic()
    try:
        out = subprocess.run(["git", "-C", path, "log", "--remotes=origin", "--no-show-signature", "-F", "-i",
                              f"--grep={needle}", "-n", str(MAX_SCANNED),
                              "--format=%H%x1f%cI%x1f%s%x1f%B%x1e"],
                             capture_output=True, encoding="utf-8", errors="replace", timeout=TIMEOUT, env=env)
        if out.returncode != 0:
            return entry("search_failed", (out.stderr.strip().splitlines() or ["git log failed"])[-1])
        records = [r.lstrip("\n") for r in out.stdout.split("\x1e")]
        records = [r for r in records if r]
        default = _default_branch(path, env) if records else None
        truncated = ""
        for record in records:
            sha, _, rest = record.partition("\x1f")
            date, _, rest = rest.partition("\x1f")
            subject, _, body = rest.partition("\x1f")
            if not pattern.search(f"{subject}\n{body}"):
                continue
            if len(found) >= MAX_COMMITS:
                truncated = f"more than {MAX_COMMITS} matching commits; showing the newest {MAX_COMMITS}"
                break
            if time.monotonic() - started > COMMIT_PASS_SECONDS:
                return found + entry("search_failed", "time limit")
            contains = subprocess.run(["git", "-C", path, "for-each-ref", "--contains", sha,
                                       "--format=%(refname)", "refs/remotes/origin/"],
                                      capture_output=True, encoding="utf-8", errors="replace",
                                      timeout=TIMEOUT, env=env)
            if contains.returncode != 0:
                return found + entry("search_failed",
                                     (contains.stderr.strip().splitlines() or ["git for-each-ref failed"])[-1])
            names = [ln.strip().removeprefix("refs/remotes/") for ln in contains.stdout.splitlines() if ln.strip()]
            names = _order_branches([n for n in names if n != "origin/HEAD"], default)
            found.append({"kind": "commit", "repo": repo, "sha": sha, "subject": subject, "date": date,
                          "branches": names[:MAX_COMMIT_BRANCHES], "found_by": "commit_message"})
        if not truncated and len(records) >= MAX_SCANNED:
            truncated = f"only the newest {MAX_SCANNED} commits whose message contains the key were read"
        return found + (entry("search_truncated", truncated) if truncated else [])
    except (OSError, subprocess.TimeoutExpired) as exc:
        return found + entry("search_failed", str(exc))  # keep what was collected before the failure


def fetch_times(repos: dict) -> dict[str, str | None]:
    """When each clone was last fetched (UTC ISO-8601, from FETCH_HEAD), or None if never or unreadable."""
    times: dict[str, str | None] = {}
    for name, repo in (repos or {}).items():
        path = (repo or {}).get("path")
        if not path:
            continue
        path = str(Path(path).expanduser())
        times[name] = None
        try:
            out = subprocess.run(["git", "-C", path, "rev-parse", "--git-path", "FETCH_HEAD"],
                                 capture_output=True, encoding="utf-8", errors="replace", timeout=TIMEOUT)
            if out.returncode != 0 or not out.stdout.strip():
                continue
            fh = Path(out.stdout.strip())
            fh = fh if fh.is_absolute() else Path(path) / fh
            if fh.exists():
                times[name] = datetime.fromtimestamp(fh.stat().st_mtime, tz=timezone.utc).isoformat()
        except (OSError, subprocess.TimeoutExpired):
            pass
    return times


def _pull_requests(repo: str, remote: str, host: str, key: str, pattern: re.Pattern, gh: str | None,
                   github_api: str | None = None, conn: dict | None = None) -> list[dict]:
    """Pull requests whose head branch or title names the story, found through the repo's code host.
    The API base is the project's (github_api for GitHub, `conn` for other hosts: api, token, bearer) or the host's
    default: the remote comes from trusted settings, never from untrusted text."""
    def failed(reason: str) -> list[dict]:
        return [{"kind": "search_failed", "repo": repo, "found_by": "pull_request_search", "reason": reason}]

    try:
        host_type = code_hosts.get(host)
        if host != "github" and conn:
            conn = {**conn, "token": conn.get("token") or code_hosts.token_from_env(host, os.environ)}
            if not conn["token"]:
                return failed(GITLAB_NO_TOKEN) if host == "gitlab" else []
            rows = host_type.make(gh=gh, **conn).search_pull_requests(remote, key)
            return _matching(repo, rows, pattern)
        token = code_hosts.token_from_env(host, os.environ)
        if host == "gitlab" and not token:  # never an anonymous search: a private project would only answer 404
            return failed(GITLAB_NO_TOKEN)
        if gh is None and not token:
            return []
        extra = {"api": github_api} if host == "github" and github_api else {}
        rows = host_type.make(token=token, gh=gh, **extra).search_pull_requests(remote, key)
    except QAError as exc:
        if host == "github" and not isinstance(exc, (Unavailable, Invalid)):
            raise  # GitHub's search behaves as before
        return failed(str(exc))
    return _matching(repo, rows, pattern)


def _matching(repo: str, rows: list[dict], pattern: re.Pattern) -> list[dict]:
    return [{"kind": "pull_request", "repo": repo, "number": r.get("number"), "title": r.get("title"),
             "head_branch": r.get("head_branch"), "base_branch": r.get("base_branch"), "state": r.get("state"),
             "url": r.get("url"), "found_by": "pull_request_search"}
            for r in rows if pattern.search(r.get("head_branch") or "") or pattern.search(r.get("title") or "")]


def search_repos(key: str, repos: dict, use_gh: bool = True, keys: KeyFormat = DEFAULT_KEYS, *,
                 github_api: str | None = None, hosts: dict | None = None) -> list[dict]:
    """github_api: the project's GitHub REST API base (GitHub Enterprise); default https://api.github.com.
    hosts: other code hosts' `make()` arguments by host name (code_hosts.host_connection)."""
    pattern = keys.branch_pattern(key)
    gh = _gh() if use_gh else None
    in_repo = getattr(keys, "in_repo", None)  # a format whose keys name a project (GitLab's)
    found = []
    for name, repo in (repos or {}).items():
        repo = repo or {}
        own = in_repo is None or in_repo(key, repo.get("remote"))  # branches and PRs count only in the key's project
        if repo.get("path"):
            path = str(Path(repo["path"]).expanduser())
            if own:
                found += _branches(name, path, pattern)
            found += _commits(name, path, keys.commit_pattern(key, repo.get("host"), repo.get("remote")),
                              keys.commit_needle(key))
        if use_gh and repo.get("remote") and own:
            host = repo.get("host") or "github"
            found += _pull_requests(name, repo["remote"], host, key, pattern, gh, github_api=github_api,
                                    conn=(hosts or {}).get(host))
    return found
