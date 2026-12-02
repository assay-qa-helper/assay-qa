"""YouTrack REST connector (permanent token)."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

import httpx

from assay.connectors.base import Issue, IssueSummary
from assay.errors import Invalid, NotFound, QAError, Unavailable

ISSUE_FIELDS = ("idReadable,summary,description,customFields(name,value(name,text,presentation)),"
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


def _field_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return " ".join(_field_text(v) for v in value)
    if isinstance(value, dict):
        return str(value.get("text") or value.get("presentation") or value.get("name") or "")
    return str(value)


def _command_value(value: str) -> str:
    value = str(value).strip()
    if not value or "{" in value or "}" in value:
        raise Invalid(f"YouTrack command value {value!r} is empty or contains braces")
    return "{" + value + "}" if " " in value else value


def build_command(fields: dict, links) -> str:
    """A YouTrack command like `Type Bug Priority {Very High} relates to ACME-12` (field names as in the project)."""
    parts = [f"{name} {_command_value(value)}" for name, value in fields.items()]
    parts += [f"{link_type} {key}" for link_type, key in links]
    return " ".join(parts)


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

    ARTICLE_FIELDS = "idReadable,summary,content,updated,childArticles(idReadable,summary)"

    def fetch_article(self, article_id: str) -> dict:
        """A knowledge base article: {id, title, content, url, children}."""
        raw = self._request("GET", f"/api/articles/{article_id}", f"article {article_id}",
                            params={"fields": self.ARTICLE_FIELDS})
        aid = raw.get("idReadable") or article_id
        return {"id": aid, "title": raw.get("summary") or aid, "content": raw.get("content") or "",
                "url": f"{self.base_url}/articles/{aid}",
                "children": [c["idReadable"] for c in raw.get("childArticles") or [] if c.get("idReadable")]}

    def field_changes(self, key: str) -> list[dict]:
        """Branches and pull requests people typed into the issue's own fields (tracker.fields.branch and
        tracker.fields.pull_request name them)."""
        names = [(self.fields.get("branch"), "branch"), (self.fields.get("pull_request"), "pull_request")]
        names = [(n, kind) for n, kind in names if n]
        if not names:
            return []
        raw = self._request("GET", f"/api/issues/{key}", f"issue {key}",
                            params={"fields": "idReadable,customFields(name,value(name,text,presentation))"})
        custom = {cf.get("name"): cf.get("value") for cf in raw.get("customFields") or []}
        out = []
        for field, kind in names:
            for token in re.split(r"[\s,;]+", _field_text(custom.get(field))):
                token = token.strip("<>()[]")
                if not token:
                    continue
                if re.match(r"https?://", token):
                    is_pr = bool(re.search(r"/(pull|pull-requests|merge_requests)/\d+", token))
                    out.append({"kind": "pull_request" if is_pr else "link", "url": token,
                                "found_by": f"tracker_field:{field}"})
                else:
                    out.append({"kind": "branch", "branch": token, "found_by": f"tracker_field:{field}"})
        return out

    VCS_FIELDS = "id,$type,date,author(login,name),text,version,urls,state,idReadable,title,url,state(id,name)"

    def linked_changes(self, key: str) -> list[dict]:
        """Commits and pull requests linked to the issue by YouTrack's VCS integration (detached ones skipped)."""
        rows = self._request("GET", f"/api/issues/{key}/vcsChanges", f"issue {key}",
                             params={"fields": self.VCS_FIELDS}) or []
        out = []
        for r in rows:
            author = (r.get("author") or {}).get("login") or (r.get("author") or {}).get("name")
            if r.get("$type") == "PullRequest":
                state = r.get("state")
                out.append({"kind": "pull_request", "id": r.get("idReadable") or r.get("id"), "title": r.get("title"),
                            "url": r.get("url"), "state": state.get("id") if isinstance(state, dict) else state,
                            "author": author, "date": r.get("date")})
            elif r.get("state") != 2:  # 2 = detached from the issue
                out.append({"kind": "commit", "commit": r.get("version"), "message": r.get("text"),
                            "urls": r.get("urls") or [], "author": author, "date": r.get("date")})
        return out

    def create_issue(self, project: str, summary: str, description: str, fields: dict | None = None,
                     links=(), attachments=()) -> str:
        """Create an issue, set its fields and links with one command, attach files. Returns its key."""
        attachments = [Path(a) for a in attachments or ()]
        missing = [str(a) for a in attachments if not a.is_file()]
        if missing:
            raise Invalid(f"attachment(s) not found: {', '.join(missing)}; nothing was created")
        found = [p for p in self._request("GET", "/api/admin/projects", "projects",
                                          params={"fields": "id,shortName", "query": project}) or []
                 if p.get("shortName") == project]
        if not found:
            raise NotFound(f"YouTrack project {project} not found or not visible to this token")
        key = self._request("POST", "/api/issues", "new issue", params={"fields": "idReadable"},
                            json={"project": {"id": found[0]["id"]}, "summary": summary,
                                  "description": description})["idReadable"]
        command = build_command(fields or {}, links)
        if command:
            try:
                self._request("POST", "/api/commands", f"command on {key}",
                              json={"query": command, "issues": [{"idReadable": key}]})
            except QAError as exc:
                raise QAError(f"{key} was created, but setting its fields failed ({exc.message}); "
                              f"command was: {command}", code="unavailable") from exc
        for path in attachments:
            try:
                with path.open("rb") as fh:
                    self._request("POST", f"/api/issues/{key}/attachments", f"attachment {path.name}",
                                  params={"fields": "id,name"}, files={"file": (path.name, fh)})
            except (QAError, OSError) as exc:
                raise QAError(f"{key} was created, but attaching {path.name} failed "
                              f"({getattr(exc, 'message', None) or exc}); attach it by hand or retry the upload only",
                              code="unavailable") from exc
        return key

    def add_comment(self, key: str, text: str) -> str:
        return self._request("POST", f"/api/issues/{key}/comments", f"issue {key}",
                             params={"fields": "id"}, json={"text": text}).get("id")

    def add_tag(self, key: str, tag: str) -> None:
        found = [t for t in self._request("GET", "/api/tags", "tags", params={"query": tag, "fields": "id,name"})
                 if t.get("name") == tag]
        tag_id = found[0]["id"] if found else self._request("POST", "/api/tags", "tag", params={"fields": "id,name"},
                                                            json={"name": tag})["id"]
        self._request("POST", f"/api/issues/{key}/tags", f"issue {key}", params={"fields": "id"}, json={"id": tag_id})
