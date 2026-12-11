"""The active project's tracker type, remembered in a small file so the hooks need no database to read keys."""
from __future__ import annotations

import json

from assay import paths
from assay.trackers import DEFAULT_KEYS, TrackerType, for_settings
from assay.trackers.keys import KeyFormat


def _cache_file():
    return paths.home() / "state" / "tracker-types.json"


def _read() -> dict:
    try:
        data = json.loads(_cache_file().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def remember(project_key: str, tracker_type: str | None) -> None:
    """Record the tracker type of a project. Never raises: the cache is only a convenience."""
    try:
        data = _read()
        if tracker_type:
            if data.get(project_key) == tracker_type:
                return
            data[project_key] = tracker_type
        elif project_key in data:
            del data[project_key]
        else:
            return
        path = _cache_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(path)
    except Exception:  # noqa: BLE001
        pass


def tracker_type(project_key: str | None = None) -> str | None:
    """The remembered tracker type of a project (default: the active project)."""
    try:
        if project_key is None:
            from assay import config

            project_key = config.load().get("active_project")
        if not project_key:
            return None
        value = _read().get(project_key)
        return value if isinstance(value, str) and value else None
    except Exception:  # noqa: BLE001
        return None


def active_tracker() -> TrackerType | None:
    kind = tracker_type()
    return for_settings({"tracker": {"type": kind}}) if kind else None


def active_format() -> KeyFormat:
    try:
        ttype = active_tracker()
        return ttype.keys if ttype else DEFAULT_KEYS
    except Exception:  # noqa: BLE001
        return DEFAULT_KEYS
