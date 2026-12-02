"""Jira REST connector (API v2: one code path for Jira Cloud and Jira Server / Data Center).

Auth: with an email, HTTP Basic `email:token` (Jira Cloud API token); without, `Bearer <token>`
(Server / Data Center personal access token)."""
from __future__ import annotations

import base64
import re

import httpx

from assay.connectors.base import Issue, IssueSummary
from assay.errors import Invalid, NotFound, QAError, Unavailable

DEFAULT_FIELDS = {"sprint": "Sprint"}
JQL_HINT = re.compile(r"[=~]|\border\s+by\b|\b(in|is)\s*\(|\bis\s+(not\s+)?empty\b", re.I)
LEGACY_SPRINT_NAME = re.compile(r"[\[,]name=([^,\]]*)")


def _sprint_names(value) -> list[str]:
    """Cloud: [{"name": ...}]; old Server/DC: ["com.atlassian.greenhopper...[id=1,name=Sprint 7,...]"]."""
    if value is None:
        return []
    items = value if isinstance(value, list) else [value]
    out = []
    for item in items:
        if isinstance(item, dict) and item.get("name"):
            out.append(str(item["name"]))
        elif isinstance(item, str):
            m = LEGACY_SPRINT_NAME.search(item)
            out.append(m.group(1) if m else item)
    return out


def _jira_message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return ""
    if not isinstance(body, dict):
        return ""
    parts = [str(m) for m in body.get("errorMessages") or []]
    parts += [f"{k}: {v}" for k, v in (body.get("errors") or {}).items()]
    return "; ".join(parts)


class JiraConnector:
    def __init__(self, base_url: str, token: str, email: str | None = None, fields: dict | None = None,
                 transport: httpx.BaseTransport | None = None, token_alias: str | None = None):
        self.base_url = base_url.rstrip("/")
        self.fields = {**DEFAULT_FIELDS, **{k: v for k, v in (fields or {}).items() if v}}
        self.token_alias = token_alias
        if email:
            auth = "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()
        else:
            auth = f"Bearer {token}"
        self.client = httpx.Client(base_url=self.base_url, timeout=20.0, transport=transport,
                                   headers={"Authorization": auth, "Accept": "application/json"})

    # --- transport ------------------------------------------------------------------------------

    def _send(self, method: str, path: str, **kw) -> httpx.Response:
        try:
            return self.client.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise Unavailable(f"Jira unreachable at {self.base_url}: {type(exc).__name__}") from exc

    def _check(self, resp: httpx.Response, what: str):
        if resp.status_code in (401, 403):
            alias = f" (alias {self.token_alias})" if self.token_alias else ""
            raise Unavailable(f"Jira rejected the token{alias}")
        if resp.status_code == 404:
            raise NotFound(f"{what} not found in Jira")
        if resp.status_code >= 400:
            detail = _jira_message(resp)
            raise QAError(f"Jira returned HTTP {resp.status_code} for {what}" + (f": {detail}" if detail else ""),
                          code="unavailable")
        if 300 <= resp.status_code < 400:
            raise Unavailable(f"Jira at {self.base_url} did not return JSON (redirect to "
                              f"{resp.headers.get('location')}); check tracker.base_url and that the token is valid")
        if resp.status_code == 204 or not resp.content:
            return None
        try:
            return resp.json()
        except ValueError as exc:
            raise Unavailable(f"Jira at {self.base_url} did not return JSON; check tracker.base_url and that "
                              "the token is valid") from exc

    def _request(self, method: str, path: str, what: str, **kw):
        return self._check(self._send(method, path, **kw), what)

    # --- reading --------------------------------------------------------------------------------

    def _field_id(self, names: dict, display: str | None) -> str | None:
        if not display:
            return None
        for fid, name in (names or {}).items():
            if name == display:
                return fid
        return None

    def fetch_issue(self, key: str) -> Issue:
        raw = self._request("GET", f"/rest/api/2/issue/{key}", f"issue {key}",
                            params={"expand": "names", "fields": "*all"})
        f = raw.get("fields") or {}
        names = raw.get("names") or {}
        sprint_id = self._field_id(names, self.fields.get("sprint"))
        sprints = _sprint_names(f.get(sprint_id)) if sprint_id else []
        comments = [{"author": (c.get("author") or {}).get("displayName") or (c.get("author") or {}).get("name")
                     or "unknown", "created": c.get("created"), "text": c.get("body") or ""}
                    for c in (f.get("comment") or {}).get("comments") or []]
        links = []
        for link in f.get("issuelinks") or []:
            t = link.get("type") or {}
            if link.get("outwardIssue"):
                links.append({"type": t.get("outward") or t.get("name"), "key": link["outwardIssue"].get("key")})
            elif link.get("inwardIssue"):
                links.append({"type": t.get("inward") or t.get("name"), "key": link["inwardIssue"].get("key")})
        links += [{"type": "subtask", "key": s.get("key")} for s in f.get("subtasks") or []]
        attachments = [{"name": a.get("filename"), "url": a.get("content")} for a in f.get("attachment") or []]
        real_key = raw.get("key") or key
        return Issue(real_key, f.get("summary") or "", f.get("description") or "",
                     (f.get("status") or {}).get("name"), sprints[-1] if sprints else None,
                     [v.get("name") for v in f.get("fixVersions") or [] if v.get("name")],
                     comments, links, attachments, f"{self.base_url}/browse/{real_key}", raw)

    def search(self, query: str, limit: int = 20) -> list[IssueSummary]:
        """Free text becomes `text ~ "…"`; anything that looks like JQL is sent as it is."""
        if JQL_HINT.search(query):
            jql = query
        else:
            escaped = query.replace("\\", "\\\\").replace('"', '\\"')
            jql = f'text ~ "{escaped}" ORDER BY updated DESC'
        params = {"jql": jql, "maxResults": limit, "fields": "summary"}
        resp = self._send("GET", "/rest/api/2/search/jql", params=params)  # Jira Cloud
        if resp.status_code in (404, 410):
            resp = self._send("GET", "/rest/api/2/search", params=params)  # Jira Server / Data Center
        body = self._check(resp, "search") or {}
        return [IssueSummary(i["key"], (i.get("fields") or {}).get("summary") or "") for i in body.get("issues") or []]

    # --- writing --------------------------------------------------------------------------------

    def add_comment(self, key: str, text: str) -> str:
        return (self._request("POST", f"/rest/api/2/issue/{key}/comment", f"issue {key}",
                              json={"body": text}) or {}).get("id")

    def add_tag(self, key: str, tag: str) -> None:
        tag = str(tag).strip()
        if not tag or re.search(r"\s", tag):
            suggestion = re.sub(r"\s+", "-", tag) or "qa-reviewed"
            raise Invalid(f"Jira labels cannot be empty or contain spaces: {tag!r}; use e.g. {suggestion!r}")
        self._request("PUT", f"/rest/api/2/issue/{key}", f"issue {key}",
                      json={"update": {"labels": [{"add": tag}]}})
