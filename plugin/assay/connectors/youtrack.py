"""YouTrack REST connector (permanent token)."""
from __future__ import annotations

from datetime import datetime, timezone

import httpx

from assay.connectors.base import Issue, IssueSummary
from assay.errors import NotFound, QAError, Unavailable

ISSUE_FIELDS = ("idReadable,summary,description,customFields(name,value(name)),"
                "comments(author(login),created,text),links(direction,linkType(name),issues(idReadable)),"
                "attachments(name,url)")
DEFAULT_FIELDS = {"status": "State", "sprint": "Sprint", "fix_versions": "Fix versions"}


def _names(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [v.get("name") for v in value if isinstance(v, dict) and v.get("name")]
    if isinstance(value, dict):
        return [value["name"]] if value.get("name") else []
    return [str(value)]


class YouTrackConnector:
    def __init__(self, base_url: str, token: str, fields: dict | None = None,
                 transport: httpx.BaseTransport | None = None, token_alias: str | None = None):
        self.base_url = base_url.rstrip("/")
        self.fields = {**DEFAULT_FIELDS, **(fields or {})}
        self.token_alias = token_alias
        self.client = httpx.Client(base_url=self.base_url, timeout=20.0, transport=transport,
                                   headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})

    def _request(self, method: str, path: str, what: str, **kw):
        try:
            resp = self.client.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise Unavailable(f"YouTrack unreachable at {self.base_url}: {exc}") from exc
        if resp.status_code in (401, 403):
            alias = f" (alias {self.token_alias})" if self.token_alias else ""
            raise Unavailable(f"YouTrack rejected the token{alias}")
        if resp.status_code == 404:
            raise NotFound(f"{what} not found in YouTrack")
        if resp.status_code >= 400:
            raise QAError(f"YouTrack returned HTTP {resp.status_code} for {what}", code="unavailable")
        hint = f" (redirect to {resp.headers.get('location')})" if 300 <= resp.status_code < 400 else ""
        try:
            if hint:
                raise ValueError("redirect")
            return resp.json()
        except ValueError as exc:
            raise Unavailable(f"YouTrack at {self.base_url} did not return JSON{hint}; check tracker.base_url "
                              "and that the token is valid") from exc

    def fetch_issue(self, key: str) -> Issue:
        raw = self._request("GET", f"/api/issues/{key}", f"issue {key}", params={"fields": ISSUE_FIELDS})
        custom = {cf.get("name"): cf.get("value") for cf in raw.get("customFields") or []}
        status = _names(custom.get(self.fields["status"]))
        sprint = _names(custom.get(self.fields["sprint"]))
        comments = [{"author": (c.get("author") or {}).get("login") or "unknown",
                     "created": datetime.fromtimestamp(c["created"] / 1000, timezone.utc).isoformat() if c.get("created") else None,
                     "text": c.get("text") or ""} for c in raw.get("comments") or []]
        links = [{"type": (l.get("linkType") or {}).get("name"), "key": i.get("idReadable")}
                 for l in raw.get("links") or [] for i in l.get("issues") or []]
        attachments = [{"name": a.get("name"), "url": self.base_url + a["url"] if (a.get("url") or "").startswith("/") else a.get("url")}
                       for a in raw.get("attachments") or []]
        return Issue(raw.get("idReadable") or key, raw.get("summary") or "", raw.get("description") or "",
                     status[0] if status else None, sprint[-1] if sprint else None,
                     _names(custom.get(self.fields["fix_versions"])), comments, links, attachments,
                     f"{self.base_url}/issue/{raw.get('idReadable') or key}", raw)

    def search(self, query: str, limit: int = 20) -> list[IssueSummary]:
        rows = self._request("GET", "/api/issues", "search",
                             params={"query": query, "$top": limit, "fields": "idReadable,summary"})
        return [IssueSummary(r["idReadable"], r.get("summary") or "") for r in rows]

    def add_comment(self, key: str, text: str) -> str:
        return self._request("POST", f"/api/issues/{key}/comments", f"issue {key}",
                             params={"fields": "id"}, json={"text": text}).get("id")

    def add_tag(self, key: str, tag: str) -> None:
        found = [t for t in self._request("GET", "/api/tags", "tags", params={"query": tag, "fields": "id,name"})
                 if t.get("name") == tag]
        tag_id = found[0]["id"] if found else self._request("POST", "/api/tags", "tag", params={"fields": "id,name"},
                                                            json={"name": tag})["id"]
        self._request("POST", f"/api/issues/{key}/tags", f"issue {key}", params={"fields": "id"}, json={"id": tag_id})
