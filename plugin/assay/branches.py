"""Find a story's branches and pull requests in the project's code repositories by its key.

Read-only: `git ls-remote` asks the remote for its branch list and changes nothing locally;
`gh pr list` only reads. A repo that cannot be searched is reported, never fatal."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from assay.trackers import DEFAULT_KEYS
from assay.trackers.keys import KeyFormat

TIMEOUT = 30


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
        out = subprocess.run(["git", "-C", path, "ls-remote", "--heads", "origin"], capture_output=True, text=True,
                             timeout=TIMEOUT, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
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


def _pull_requests(repo: str, remote: str, key: str, pattern: re.Pattern, gh: str) -> list[dict]:
    try:
        out = subprocess.run([gh, "pr", "list", "--repo", remote, "--state", "all", "--search", key, "--limit", "50",
                              "--json", "number,title,headRefName,baseRefName,state,url"],
                             capture_output=True, text=True, timeout=TIMEOUT)
        rows = json.loads(out.stdout) if out.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        rows = None
    if rows is None:
        return [{"kind": "search_failed", "repo": repo, "found_by": "pull_request_search",
                 "reason": "gh pr list failed; check `gh auth status`"}]
    return [{"kind": "pull_request", "repo": repo, "number": r.get("number"), "title": r.get("title"),
             "head_branch": r.get("headRefName"), "base_branch": r.get("baseRefName"), "state": r.get("state"),
             "url": r.get("url"), "found_by": "pull_request_search"}
            for r in rows if pattern.search(r.get("headRefName") or "") or pattern.search(r.get("title") or "")]


def search_repos(key: str, repos: dict, use_gh: bool = True, keys: KeyFormat = DEFAULT_KEYS) -> list[dict]:
    pattern = keys.branch_pattern(key)
    gh = _gh() if use_gh else None
    found = []
    for name, repo in (repos or {}).items():
        repo = repo or {}
        if repo.get("path"):
            found += _branches(name, str(Path(repo["path"]).expanduser()), pattern)
        if gh and repo.get("remote"):
            found += _pull_requests(name, repo["remote"], key, pattern, gh)
    return found
