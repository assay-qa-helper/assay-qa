"""Each project's tracker type and default repository, remembered in a small file so the hooks need no database to
read keys. An entry is `{"type": ..., "default_repo": ...}`, plus `"base_url"` when the tracker has one; older files
hold the type alone, as a plain string."""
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


def _text(value) -> str | None:
    return value if isinstance(value, str) and value else None


def _new_entry(tracker_type, default_repo, base_url) -> dict:
    """An entry; `base_url` is held only when set, so an entry without one reads (and is written) as before."""
    entry = {"type": _text(tracker_type), "default_repo": _text(default_repo)}
    if _text(base_url):
        entry["base_url"] = _text(base_url)
    return entry


def _entry(value) -> dict | None:
    """The entry as stored; read `base_url` with .get() (None for an entry without one, as older entries are)."""
    if isinstance(value, str):  # the older form: the tracker type alone
        return _new_entry(value, None, None)
    if isinstance(value, dict):
        return _new_entry(value.get("type"), value.get("default_repo"), value.get("base_url"))
    return None


def remember(project_key: str, tracker_type: str | None, default_repo: str | None = None,
             base_url: str | None = None) -> None:
    """Record a project's tracker type (None: the project has no tracker), default repository and tracker URL. Never
    raises: the cache is only a convenience."""
    try:
        data = _read()
        entry = _new_entry(tracker_type, default_repo, base_url)
        if data.get(project_key) == entry:
            return
        data[project_key] = entry
        path = _cache_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(path)
    except Exception:  # noqa: BLE001
        pass


def remember_settings(project_key: str, settings: dict | None) -> None:
    """Record what a project's settings say about its tracker. Never raises."""
    try:
        tracker = (settings or {}).get("tracker") or {}
        tracker = tracker if isinstance(tracker, dict) else {}
        remember(project_key, _text(tracker.get("type")), _text(tracker.get("default_repo")),
                 _text(tracker.get("base_url")))
    except Exception:  # noqa: BLE001
        pass


def _local_file():
    return paths.home() / "state" / "tracker-local.json"


def remember_local(project_key: str, **values) -> None:
    """Record tracker settings that hold on this machine only (a CI run's `bearer` flag in knowledge mode, where the
    shared project is never written). Never raises."""
    try:
        try:
            data = json.loads(_local_file().read_text())
        except (OSError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        data[project_key] = {**(data.get(project_key) or {}), **values}
        path = _local_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(path)
    except Exception:  # noqa: BLE001
        pass


def forget_local(project_key: str, name: str) -> None:
    """Remove one local tracker setting of a project; the file is not touched when it holds none. Never raises."""
    try:
        data = json.loads(_local_file().read_text())
        local = data.get(project_key) if isinstance(data, dict) else None
        if not isinstance(local, dict) or name not in local:
            return
        del local[name]
        if not local:
            del data[project_key]
        tmp = _local_file().with_name(_local_file().name + ".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(_local_file())
    except Exception:  # noqa: BLE001
        pass


def with_local(project_key: str | None, settings: dict | None) -> dict:
    """`settings` with this machine's local tracker settings for the project laid over its tracker."""
    settings = dict(settings or {})
    try:
        local = json.loads(_local_file().read_text()).get(project_key) if project_key else None
    except (OSError, ValueError, AttributeError):
        local = None
    if isinstance(local, dict) and local and isinstance(settings.get("tracker"), dict):
        settings["tracker"] = {**settings["tracker"], **local}
    return settings


def entry(project_key: str | None = None) -> dict | None:
    """The remembered entry of a project (default: the active project), or None when nothing is remembered."""
    try:
        if project_key is None:
            from assay import config

            project_key = config.load().get("active_project")
        if not project_key:
            return None
        return _entry(_read().get(project_key))
    except Exception:  # noqa: BLE001
        return None


def tracker_type(project_key: str | None = None) -> str | None:
    """The remembered tracker type of a project (default: the active project)."""
    found = entry(project_key)
    return found["type"] if found else None


def default_repo(project_key: str | None = None) -> str | None:
    """The remembered default repository of a project's tracker (default: the active project)."""
    found = entry(project_key)
    return found["default_repo"] if found else None


def active_tracker() -> TrackerType | None:
    kind = tracker_type()
    return for_settings({"tracker": {"type": kind}}) if kind else None


def active_format() -> KeyFormat:
    try:
        ttype = active_tracker()
        return ttype.keys if ttype else DEFAULT_KEYS
    except Exception:  # noqa: BLE001
        return DEFAULT_KEYS
