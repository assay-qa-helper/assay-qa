"""`assay ci prepare`: make Assay ready for a headless CI run before Claude starts.

Knowledge mode uses the team's shared database (ASSAY_DATABASE_URL) when it is reachable, at this Assay's schema
version, and already has the project. Anything else falls back to a throwaway mode: the local database under the CI's
ASSAY_HOME, with the project created from the install settings. The result is written to a state file that
`assay ci publish` reads. No password or token is ever returned or written.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

from assay import config, paths, plugin_config
from assay.errors import Invalid, SchemaMismatch, Unavailable

CONNECT_TIMEOUT_S = "10"
_URL_PASSWORD = re.compile(r"(postgres(?:ql)?://[^:/@\s]*:)[^@\s]*@", re.IGNORECASE)
_KEYWORD_PASSWORD = re.compile(r"(password\s*=\s*)('[^']*'|\S+)", re.IGNORECASE)


def redact(text: str) -> str:
    """Replace the password in any postgres(ql)://user:pass@ (and password=...) with ***."""
    return _KEYWORD_PASSWORD.sub(r"\1***", _URL_PASSWORD.sub(r"\1***@", text))


def state_file() -> Path:
    return paths.home() / "ci" / "state.json"


def _backend():
    from assay.backend import get_backend

    return get_backend(config.load())


def _short(exc: Exception, url: str) -> str:
    message = getattr(exc, "message", None) or str(exc)
    line = message.strip().splitlines()[0] if message.strip() else type(exc).__name__
    line = line.split("; ", 1)[0] if line.startswith("database unreachable") else line
    password = config.split_database_password(url)[1] if url else None
    if password:
        line = line.replace(password, "***")
    return redact(line)[:300]


def _probe(url: str, key: str) -> str | None:
    """None when the shared database is usable for this project, else the reason it is not."""
    from assay.storage.db import Database

    previous = os.environ.get("PGCONNECT_TIMEOUT")
    os.environ["PGCONNECT_TIMEOUT"] = CONNECT_TIMEOUT_S
    try:
        db = Database.open({"database_url": url}, migrate_remote=False)
        with db.connect() as conn:
            found = conn.execute("select 1 from projects where key = %s", (key,)).fetchone()
    except SchemaMismatch as exc:
        return _short(exc, url)
    except Unavailable as exc:
        return "database not reachable: " + _short(exc, url)
    except Exception as exc:  # a connection or query failure is "not usable", never a failed CI run
        return "database not reachable: " + _short(exc, url)
    finally:
        if previous is None:
            os.environ.pop("PGCONNECT_TIMEOUT", None)
        else:
            os.environ["PGCONNECT_TIMEOUT"] = previous
    return None if found else f"project {key} not in the database"


def prepare(env: Mapping[str, str], workspace: Path, repo: str, pr: int, head_sha: str) -> dict:
    opts = plugin_config.read_options(env)
    for option in ("project_key", "tracker_url"):
        if not opts.get(option):
            raise Invalid(f"{plugin_config.PREFIX}{option.upper()} is not set; the Assay PR check needs it")
    key = opts["project_key"].upper()
    workspace = Path(workspace)
    url = (env.get("ASSAY_DATABASE_URL") or "").strip()

    reason = _probe(url, key) if url else "no ASSAY_DATABASE_URL"
    opts.pop("database_url", None)
    notes = []
    if reason is None:
        # The shared project is never written: only this machine's token, driver, active project and checkout.
        config.set_value("database_url", url)
        if opts.get("browser_driver"):
            config.set_value("browser_driver", opts["browser_driver"].lower())
        if opts.get("tracker_token"):
            from assay import secrets

            tracker = ((_backend().get_project(key).settings or {}).get("tracker")) or {}
            if tracker.get("token_alias"):
                secrets.provider().set(tracker["token_alias"], opts["tracker_token"])
            else:
                notes.append("shared project has no tracker token alias")
        config.set_value("active_project", key)
        cfg = config.load()
        cfg.setdefault("repo_paths", {})[repo] = str(workspace)
        config.save(cfg)
    else:
        config.set_value("database_url", None)  # a reused ASSAY_HOME must not keep a stale shared url
        plugin_config.apply(opts, _backend, replace=False)
        config.set_value("active_project", key)
        svc = _backend()
        project = svc.get_project(key)
        settings = dict(project.settings or {})
        code = dict(settings.get("code") or {})
        repos = dict(code.get("repos") or {})
        repos[repo.split("/")[-1]] = {"path": str(workspace), "remote": repo}
        settings["code"] = {**code, "repos": repos}
        svc.update_project_settings(key, project.settings_version, settings)

    state = {"mode": "knowledge" if reason is None else "throwaway", "reason": reason, "project": key, "repo": repo,
             "pr": pr, "head_sha": head_sha, "started_at": datetime.now(timezone.utc).isoformat()}
    if notes:
        state["notes"] = notes
    f =state_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(state, indent=2), encoding="utf-8")
    return state
