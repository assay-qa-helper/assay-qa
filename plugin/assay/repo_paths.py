"""Per-machine repo folders: config.yml `repo_paths` overrides code.repos paths without touching the shared project."""
from __future__ import annotations

import copy


def effective_repos(settings: dict, cfg: dict) -> dict:
    """The project's code.repos with this machine's `repo_paths` applied (by `remote`). Pure."""
    repos = copy.deepcopy(((settings or {}).get("code") or {}).get("repos") or {})
    for remote, path in ((cfg or {}).get("repo_paths") or {}).items():
        matched = [r for r in repos.values() if isinstance(r, dict) and r.get("remote") == remote]
        for repo in matched:
            repo["path"] = path
        if not matched:
            repos[remote.split("/")[-1]] = {"path": path, "remote": remote, "local": True}
    return repos
