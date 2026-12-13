"""The tracker registry: what each supported tracker is called, how it is reached and how its keys look."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from assay.errors import Invalid
from assay.trackers.keys import JiraStyleKeys, KeyContext, KeyFormat


@dataclass(frozen=True)
class TrackerType:
    name: str
    label: str
    default_token_alias: str
    default_base_url: str | None
    needs_email: bool
    mcp_hints: tuple[str, ...]
    keys: KeyFormat
    make_connector: Callable[[dict, str], object]  # (tracker settings, token) -> TrackerConnector
    mcp_issue_key: Callable[[dict], str | None] | None = None
    api: bool = True
    # (tracker settings) -> a setup-check hint when tracker access mcp cannot work for these settings, else None
    mcp_unsupported: Callable[[dict], str | None] | None = None


_REGISTRY: dict[str, TrackerType] = {}

# Without a known tracker type, keys are read the Jira/YouTrack way.
DEFAULT_KEYS: KeyFormat = JiraStyleKeys("/browse/{key}")


def register(t: TrackerType) -> None:
    _REGISTRY[t.name] = t


def unregister(name: str) -> None:
    """Remove a tracker type (for tests that register a fake one)."""
    _REGISTRY.pop(name, None)


def names() -> tuple[str, ...]:
    return tuple(_REGISTRY)


def api_names() -> tuple[str, ...]:
    return tuple(n for n, t in _REGISTRY.items() if t.api)


def get(name: str) -> TrackerType:
    t = _REGISTRY.get(name)
    if t is None:
        raise Invalid(f"tracker type '{name}' is not supported yet (supported: {', '.join(names())})")
    return t


def for_settings(settings: dict | None) -> TrackerType | None:
    kind = ((settings or {}).get("tracker") or {}).get("type")
    return _REGISTRY.get(kind) if kind else None


def keys_for_settings(settings: dict | None) -> KeyFormat:
    t = for_settings(settings)
    return t.keys if t else DEFAULT_KEYS


def context_for_settings(settings: dict | None, kind: str = "text", repo: str | None = None,
                         repo_host: str | None = None) -> KeyContext:
    """How keys are read for a project's settings: `kind`, `repo` and the repo's code host from the caller, the
    default repository and the tracker URL from the tracker settings."""
    tracker = (settings or {}).get("tracker") or {}
    tracker = tracker if isinstance(tracker, dict) else {}
    return KeyContext(kind=kind, repo=repo, default_repo=tracker.get("default_repo") or None,
                      base_url=tracker.get("base_url") or None, repo_host=repo_host or None)


from assay.trackers import builtin  # noqa: E402,F401  (registers the built-in trackers)
