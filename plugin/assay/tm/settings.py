"""The project's `test_management` setting: which tool, which MCP server, which project, what evidence to publish.

    test_management: {tool, server, project, folder_root?, evidence: {passed, failed, video}, statuses?: {...}}

`tool` is a catalog key (xray-cloud, testrail, allure-testops) or the name of a tool outside the catalog
(`integrations.check_tool_name`); `server` is a catalog server id of that tool or the name of a custom server saved by
`assay integrations save-custom` (which lives in the local config, never in the project). A tool outside the catalog
can only use a custom server, and a complete setting for it needs the statuses pass, fail and blocked.
"""
from __future__ import annotations

import copy

from assay import integrations
from assay.errors import Invalid

CATEGORY = "test_management"
EVIDENCE_CHOICES = {"passed": ("final", "steps", "none"), "failed": ("full", "screenshots", "none"),
                    "video": ("failed", "never")}
EVIDENCE_DEFAULT = {"passed": "final", "failed": "full", "video": "failed"}  # equals results.EVIDENCE_DEFAULT
STATUS_KEYS = ("pass", "fail", "blocked", "data_issue", "not_run")
# a tool outside the catalog needs these; data_issue falls back to blocked, and without not_run not-run tests are not sent
OTHER_TOOL_STATUSES = ("pass", "fail", "blocked")
_KEYS = ("tool", "server", "project", "folder_root", "evidence", "statuses")


def _server_ids(tool: str) -> list[str]:
    ids = [s["id"] for s in integrations.servers(CATEGORY, tool)] if integrations.is_catalog_tool(tool) else []
    ids += [name for name, entry in integrations.custom(CATEGORY).items() if entry.get("tool") == tool]
    return ids


def validate(setting, complete: bool = False) -> dict:
    """Check a test_management mapping and return it with the evidence defaults filled. Unknown keys, tools, servers and
    evidence values are refused. `complete` also requires tool, server and project (a setting that can publish)."""
    if not isinstance(setting, dict):
        raise Invalid("test_management must be a mapping: tool, server, project, folder_root, evidence, statuses")
    unknown = sorted(set(setting) - set(_KEYS))
    if unknown:
        raise Invalid(f"unknown test_management setting {unknown}; known: {list(_KEYS)}")
    out = copy.deepcopy(setting)
    tool, server = out.get("tool"), out.get("server")
    if tool is not None:
        try:
            integrations.check_tool_name(tool)
        except Invalid as e:
            raise Invalid(f"test_management.tool must be one of {list(integrations.tools(CATEGORY))} or the name of "
                          f"another test-management tool: {e}") from None
    if server is not None:
        if tool is None:
            raise Invalid("set test_management.tool before test_management.server")
        ids = _server_ids(tool)
        if server not in ids:
            raise Invalid(f"test_management.server '{server}' is not a known {tool} server; known or saved custom: "
                          f"{ids}. If the project already uses it, this machine has no mapping for it yet: run "
                          f"/assay:setup test-management")
    for key in ("project", "folder_root"):
        if out.get(key) is not None and (not isinstance(out[key], str) or not out[key].strip()):
            raise Invalid(f"test_management.{key} must be a non-empty string")
    evidence = out.get("evidence") or {}
    if not isinstance(evidence, dict):
        raise Invalid("test_management.evidence must be a mapping: passed, failed, video")
    for key, value in evidence.items():
        if key not in EVIDENCE_CHOICES:
            raise Invalid(f"unknown test_management.evidence.{key}; known: {list(EVIDENCE_CHOICES)}")
        if value is not None and value not in EVIDENCE_CHOICES[key]:
            raise Invalid(f"test_management.evidence.{key} must be one of {list(EVIDENCE_CHOICES[key])}, not '{value}'")
    out["evidence"] = {**EVIDENCE_DEFAULT, **{k: v for k, v in evidence.items() if v is not None}}
    statuses = out.get("statuses")
    if statuses is not None:
        if not isinstance(statuses, dict):
            raise Invalid(f"test_management.statuses must be a mapping of {list(STATUS_KEYS)} to the tool's status names")
        for key, value in statuses.items():
            if key not in STATUS_KEYS:
                raise Invalid(f"unknown test_management.statuses.{key}; known: {list(STATUS_KEYS)}")
            if not isinstance(value, str) or not value.strip():
                raise Invalid(f"test_management.statuses.{key} must be a non-empty status name")
    if complete:
        missing = [k for k in ("tool", "server", "project") if not out.get(k)]
        if missing:
            raise Invalid(f"test_management is missing {missing}")
        if not integrations.is_catalog_tool(out["tool"]):  # Assay knows no status names for a tool outside the catalog
            missing = [f"test_management.statuses.{k}" for k in OTHER_TOOL_STATUSES if not (statuses or {}).get(k)]
            if missing:
                raise Invalid(f"{out['tool']} is not a catalog tool, so its result status names are needed: {missing}")
    return out


def coerce_value(path: str, raw: str):
    """The CLI value of a `test_management.*` setting. Single values stay text, because `none` is a real evidence choice
    (and project keys can be digits); only `null` clears one. Whole mappings (`test_management`, `.evidence`, `.statuses`)
    are JSON, as everywhere else."""
    from assay.cli._common import coerce

    if path in ("test_management", "test_management.evidence", "test_management.statuses"):
        return coerce(raw)
    return None if raw.strip().lower() == "null" else raw


def check_setting(path: str, value, settings: dict) -> None:
    """Refuse a `test_management.*` project setting that publishing would reject later (checked on the result of the
    change, so a tool change that leaves an unknown server is refused too)."""
    from assay.cli._common import set_dotted

    candidate = set_dotted(copy.deepcopy(settings), path, value).get("test_management")
    if candidate:
        validate(candidate)


def resolve(settings: dict | None) -> dict | None:
    """The validated, default-filled setting of a project; None when the project has none."""
    raw = (settings or {}).get("test_management")
    return validate(raw) if raw else None
