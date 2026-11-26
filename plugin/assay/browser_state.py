"""Saved browser sessions per project, environment and role (Playwright storage state files).

They are secrets: never stored in the database, never exported, and unreadable by subagents (hooks).
The browser driver loads them itself."""
from __future__ import annotations

import re
import time
from pathlib import Path

from assay import paths
from assay.errors import Invalid

PART = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def _part(value: str, what: str) -> str:
    if not value or not PART.match(value) or value in (".", ".."):
        raise Invalid(f"{what} '{value}' may only use letters, digits, '.', '-' and '_'")
    return value


def state_file(project: str, environment: str, role: str) -> Path:
    folder = paths.browser_state_dir() / _part(project, "project") / _part(environment, "environment")
    folder.mkdir(parents=True, exist_ok=True)
    for p in (paths.browser_state_dir(), paths.browser_state_dir() / project, folder):
        p.chmod(0o700)
    return folder / f"{_part(role, 'role')}.json"


def status(project: str, environment: str, role: str) -> dict:
    f = state_file(project, environment, role)
    if not f.exists():
        return {"path": str(f), "exists": False, "age_hours": None}
    return {"path": str(f), "exists": True, "age_hours": round((time.time() - f.stat().st_mtime) / 3600, 1)}


def forget(project: str, environment: str, role: str) -> bool:
    f = state_file(project, environment, role)
    if f.exists():
        f.unlink()
        return True
    return False
