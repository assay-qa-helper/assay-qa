"""The built-in trackers. Connector classes are imported when a connector is made, not here, so the registry
loads without the connectors."""
from __future__ import annotations

from assay import integrations, trackers
from assay.trackers.keys import JiraStyleKeys


def _youtrack(tracker: dict, token: str):
    from assay.connectors.youtrack import YouTrackConnector

    return YouTrackConnector(tracker["base_url"], token, tracker.get("fields"),
                             token_alias=tracker.get("token_alias") or "youtrack")


def _jira(tracker: dict, token: str):
    from assay.connectors.jira import JiraConnector

    return JiraConnector(tracker["base_url"], token, email=tracker.get("email"), fields=tracker.get("fields"),
                         token_alias=tracker.get("token_alias") or "jira")


def _hints(tracker: str, own: tuple[str, ...]) -> tuple[str, ...]:
    """The tracker's own MCP hints plus the ones the integration catalog recognises for it."""
    return tuple(dict.fromkeys(own + integrations.recognise_hints("trackers", tracker)))


trackers.register(trackers.TrackerType(
    name="youtrack", label="YouTrack", default_token_alias="youtrack", default_base_url=None, needs_email=False,
    mcp_hints=_hints("youtrack", ("youtrack",)), keys=JiraStyleKeys("/issue/{key}"), make_connector=_youtrack))
trackers.register(trackers.TrackerType(
    name="jira", label="Jira", default_token_alias="jira", default_base_url=None, needs_email=True,
    mcp_hints=_hints("jira", ("atlassian", "jira")), keys=JiraStyleKeys("/browse/{key}"), make_connector=_jira))
