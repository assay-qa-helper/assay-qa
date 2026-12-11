"""Per-machine repo folders: config.yml `repo_paths` overrides code.repos paths without touching the shared project."""
from __future__ import annotations

import copy


def effective_repos(settings: dict, cfg: dict) -> dict:
    """The project's code.repos with this machine's `repo_paths` applied (by `remote`). Pure."""
    repos = copy.deepcopy(((settings or {}).get("code") or {}).get("repos") or {})
    for remote, path in ((cfg or {}).get("repo_paths") or {}).items():
        matched = [r for r in repos.values()
                   if isinstance(r, dict) and str(r.get("remote") or "").casefold() == remote.casefold()]
        for repo in matched:
            repo["path"] = path
        if not matched:
            # A machine-only repo never replaces a shared one of the same name: pick a free name.
            base = remote.split("/")[-1]
            name, n = base, 1
            while name in repos:
                name = f"{base}-local" if n == 1 else f"{base}-local-{n}"
                n += 1
            repos[name] = {"path": path, "remote": remote, "local": True}
    return repos
