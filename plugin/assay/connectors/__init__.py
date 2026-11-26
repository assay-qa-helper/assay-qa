"""Tracker connectors and the story operations built on them."""
from __future__ import annotations

from assay import config
from assay.connectors.base import Issue, TrackerConnector
from assay.errors import Invalid, NotApproved, NotFound
from assay.models import Project, Source


def for_project(project: Project) -> TrackerConnector:
    tracker = (project.settings or {}).get("tracker") or {}
    kind = tracker.get("type")
    if not kind:
        raise Invalid(f"project {project.key} has no tracker; set tracker.type, tracker.base_url and tracker.token_alias")
    if tracker.get("access") == "mcp":
        raise Invalid(f"project {project.key} reads its {kind} tracker through the tracker's MCP server, not a token: "
                      "read the story with the tracker's MCP tools, save it with `assay story snapshot KEY "
                      "--title T --url U --content-file F`, and write comments with the MCP tools after the "
                      "user approves (gate tracker_write)")
    if kind != "youtrack":
        raise Invalid(f"tracker type '{kind}' is not supported yet (supported: youtrack)")
    if not tracker.get("base_url"):
        raise Invalid(f"project {project.key}: set tracker.base_url")
    alias = tracker.get("token_alias") or "youtrack"
    token = config.secret(alias)
    if not token:
        raise Invalid(f"no YouTrack token stored; set the token with: assay secret set {alias}")
    from assay.connectors.youtrack import YouTrackConnector

    return YouTrackConnector(tracker["base_url"], token, tracker.get("fields"), token_alias=alias)


def fetch_story(svc, project: str, key: str, connector: TrackerConnector) -> tuple[Issue, Source]:
    issue = connector.fetch_issue(key)
    meta = {k: v for k, v in issue.to_dict().items() if k != "raw"}
    src = svc.add_source(project, "issue_snapshot", f"{issue.key}: {issue.title}", issue.snapshot_markdown(),
                         issue.url, meta)
    return issue, src


def _require_gate(svc, key: str) -> None:
    try:
        gates = svc.gate_status(key)
    except NotFound:
        gates = {}
    if "tracker_write" not in gates:
        raise NotApproved(f"writing to {key} needs the user's approval first: assay gate approve {key} tracker_write")


def post_comment(svc, key: str, text: str, connector: TrackerConnector) -> str:
    if not text.strip():
        raise Invalid("comment text is empty")
    _require_gate(svc, key)
    return connector.add_comment(key, text)


def add_tag(svc, key: str, tag: str, connector: TrackerConnector) -> None:
    _require_gate(svc, key)
    connector.add_tag(key, tag)
