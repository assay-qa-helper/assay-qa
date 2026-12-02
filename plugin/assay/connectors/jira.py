"""Jira REST connector (API v2: one code path for Jira Cloud and Jira Server / Data Center).

Auth: with an email, HTTP Basic `email:token` (Jira Cloud API token); without, `Bearer <token>`
(Server / Data Center personal access token)."""
from __future__ import annotations

import base64
import difflib
import re
from pathlib import Path

import httpx

from assay.branches import changes_from_field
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


def _field_text(value) -> str:
    """Text of a field value people typed: a string, a URL list, an option, or rich text (ADF-like nodes)."""
    if value is None:
        return ""
    if isinstance(value, list):
        return " ".join(_field_text(v) for v in value)
    if isinstance(value, dict):
        if value.get("type") == "hardBreak":
            return " "
        urls = [str(u) for u in [(value.get("attrs") or {}).get("url")] +
                [(m.get("attrs") or {}).get("href") for m in value.get("marks") or [] if isinstance(m, dict)] if u]
        if urls:  # inline cards and linked text: the URL is what matters
            return " ".join(urls)
        if "content" in value and isinstance(value["content"], list):
            return " ".join(_field_text(v) for v in value["content"])
        return str(value.get("text") or value.get("value") or value.get("name") or value.get("url") or "")
    return str(value)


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


TYPE_FIELDS = ("type", "issue type", "issuetype")


def _listify(value) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    return [value]


def _shape(field: dict, value):
    """A value as Jira's create API wants it, from the field's schema."""
    name = field.get("name") or field.get("id")
    schema = field.get("schema") or {}
    kind, items = schema.get("type"), schema.get("items")
    if isinstance(value, dict) or (isinstance(value, list) and value and all(isinstance(v, dict) for v in value)):
        return value  # already shaped by the caller
    if kind == "user" or items == "user":
        raise Invalid(f"{name} is a user field: give the person's account id as "
                      f'{{"{name}": {{"accountId": "…"}}}} (Server/DC: {{"name": "<username>"}})')
    if kind in ("priority", "issuetype", "version", "component", "resolution", "securitylevel"):
        return {"name": str(value)}
    if kind == "option" or kind == "option-with-child":
        return {"value": str(value)}
    if kind == "number":
        try:
            return float(value)
        except (TypeError, ValueError):
            raise Invalid(f"{name} needs a number, got {value!r}") from None
    if kind == "array":
        values = _listify(value)
        if items in ("option",):
            return [{"value": str(v)} for v in values]
        if items in ("version", "component"):
            return [{"name": str(v)} for v in values]
        return [str(v) for v in values]
    if kind == "string":
        return str(value)
    return value


class JiraConnector:
    def __init__(self, base_url: str, token: str, email: str | None = None, fields: dict | None = None,
                 transport: httpx.BaseTransport | None = None, token_alias: str | None = None):
        self.base_url = base_url.rstrip("/")
        self.fields = {**DEFAULT_FIELDS, **{k: v for k, v in (fields or {}).items() if v}}
        self.token_alias = token_alias
        self._fields_cache: list[dict] | None = None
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

    # --- branches and pull requests ----------------------------------------------------------------

    def _all_fields(self) -> list[dict]:
        if self._fields_cache is None:
            self._fields_cache = self._request("GET", "/rest/api/2/field", "field list") or []
        return self._fields_cache

    def _fields_named(self, display: str) -> list[dict]:
        """Fields with this id, else this exact name, else this name in any case (names can repeat:
        team-managed projects have their own fields)."""
        everything = self._all_fields()
        return ([f for f in everything if f.get("id") == display] or
                [f for f in everything if f.get("name") == display] or
                [f for f in everything if str(f.get("name") or "").lower() == display.lower()])

    def field_changes(self, key: str) -> list[dict]:
        """Branches and pull requests people typed into the issue's own fields (tracker.fields.branch and
        tracker.fields.pull_request hold their display names)."""
        wanted = [n for n in (self.fields.get("branch"), self.fields.get("pull_request")) if n]
        if not wanted:
            return []
        out, ids = [], {}
        for name in wanted:
            found = self._fields_named(name)
            if found:
                ids[name] = [f["id"] for f in found]
            else:
                out.append({"kind": "search_failed", "found_by": f"tracker_field:{name}",
                            "reason": f"Jira has no field named {name!r}; check tracker.fields"})
        if not ids:
            return out
        raw = self._request("GET", f"/rest/api/2/issue/{key}", f"issue {key}",
                            params={"fields": ",".join(dict.fromkeys(i for fids in ids.values() for i in fids))})
        values = raw.get("fields") or {}
        for name, fids in ids.items():
            out += changes_from_field(name, " ".join(_field_text(values.get(fid)) for fid in fids))
        return out

    DEV_TYPES = ("branch", "pullrequest", "repository")

    def linked_changes(self, key: str) -> list[dict]:
        """Branches, pull requests and commits from Jira's development panel (dev-status API: not documented
        by Atlassian but widely used; when it is missing, one search_failed entry is returned)."""
        issue_id = (self._request("GET", f"/rest/api/2/issue/{key}", f"issue {key}", params={"fields": "summary"})
                    or {}).get("id")

        def unavailable(status):
            return [{"kind": "search_failed", "found_by": "tracker_vcs",
                     "reason": f"Jira development information not available (HTTP {status})"}]

        resp = self._send("GET", "/rest/dev-status/latest/issue/summary", params={"issueId": issue_id})
        try:
            summary = (resp.json() or {}).get("summary") or {} if resp.status_code < 400 else None
        except ValueError:
            summary = None
        if summary is None:
            return unavailable(resp.status_code)
        out = []
        for data_type in self.DEV_TYPES:
            part = summary.get(data_type) or {}
            if not ((part.get("overall") or {}).get("count") or 0):
                continue
            for app in part.get("byInstanceType") or {}:
                resp = self._send("GET", "/rest/dev-status/latest/issue/detail",
                                  params={"issueId": issue_id, "applicationType": app, "dataType": data_type})
                try:
                    detail = resp.json() if resp.status_code < 400 else None
                except ValueError:
                    detail = None
                if detail is None:
                    return out + unavailable(resp.status_code)
                for d in detail.get("detail") or []:
                    out += self._dev_entries(data_type, d)
        return out

    @staticmethod
    def _dev_entries(data_type: str, d: dict) -> list[dict]:
        if data_type == "branch":
            return [{"kind": "branch", "branch": b.get("name"), "repo": (b.get("repository") or {}).get("name"),
                     "url": b.get("url")} for b in d.get("branches") or []]
        if data_type == "pullrequest":
            return [{"kind": "pull_request", "id": p.get("id"), "title": p.get("name"), "url": p.get("url"),
                     "state": p.get("status"), "head_branch": (p.get("source") or {}).get("branch"),
                     "base_branch": (p.get("destination") or {}).get("branch"), "repo": p.get("repositoryName"),
                     "author": (p.get("author") or {}).get("name"), "date": p.get("lastUpdate")}
                    for p in d.get("pullRequests") or []]
        return [{"kind": "commit", "commit": c.get("id"), "message": c.get("message"),
                 "urls": [c["url"]] if c.get("url") else [], "repo": r.get("name"),
                 "author": (c.get("author") or {}).get("name"), "date": c.get("authorTimestamp")}
                for r in d.get("repositories") or [] for c in r.get("commits") or []]

    # --- bugs ---------------------------------------------------------------------------------------

    def bug_fields(self, project: str, issue_type: str = "Bug") -> list[dict]:
        """The fields of the issue type's create screen: {id, name, required, type, allowed}."""
        types = self._paged(f"/rest/api/2/issue/createmeta/{project}/issuetypes", f"issue types of {project}")
        match = [t for t in types if t.get("name") == issue_type] or \
            [t for t in types if str(t.get("name") or "").lower() == issue_type.lower()]
        if not match:
            raise Invalid(f"{project} has no issue type {issue_type!r}; types: "
                          f"{', '.join(str(t.get('name')) for t in types)}")
        rows = self._paged(f"/rest/api/2/issue/createmeta/{project}/issuetypes/{match[0]['id']}",
                           f"fields of {issue_type} in {project}")
        out = []
        for r in rows:
            schema = r.get("schema") or {}
            kind = schema.get("type")
            if kind == "array" and schema.get("items"):
                kind = f"array of {schema['items']}"
            allowed = [a.get("name") or a.get("value") for a in r["allowedValues"]] if r.get("allowedValues") else None
            out.append({"id": r.get("fieldId") or r.get("key"), "name": r.get("name"),
                        "required": bool(r.get("required")), "type": kind, "allowed": allowed})
        return out

    def _paged(self, path: str, what: str) -> list[dict]:
        out, start = [], 0
        while True:
            page = self._request("GET", path, what, params={"startAt": start, "maxResults": 100}) or {}
            # Server/DC pages carry "values"; Jira Cloud names them "issueTypes" or "fields"
            values = page.get("values") or page.get("issueTypes") or page.get("fields") or []
            out += values
            start += len(values)
            if not values or start >= (page.get("total") or 0):
                return out

    def _resolve_fields(self, fields: dict, project: str, issue_type: str) -> dict:
        shaped, screen = {}, None
        for name, value in fields.items():
            found = self._fields_named(name)
            if len(found) > 1:  # same name on several fields: keep the one on this project's create screen
                if screen is None:
                    screen = {f["id"] for f in self.bug_fields(project, issue_type)}
                found = [f for f in found if f.get("id") in screen] or found
                if len(found) > 1:
                    raise Invalid(f"several Jira fields are named {name!r} ({', '.join(f['id'] for f in found)}); "
                                  "use the field id from `assay bug fields` as the name. Nothing was created.")
            field = found[0] if found else None
            if not field:
                names = [str(f.get("name")) for f in self._all_fields() if f.get("name")]
                close = difflib.get_close_matches(name, names, n=5, cutoff=0.6)
                hint = f"; did you mean {', '.join(close)}?" if close else "; `assay bug fields` lists the fields"
                raise Invalid(f"Jira has no field named {name!r}{hint} Nothing was created.")
            shaped[field["id"]] = _shape(field, value)
        return shaped

    def create_issue(self, project: str, summary: str, description: str, fields: dict | None = None,
                     links=(), attachments=()) -> str:
        """Create an issue with its fields, then link it and attach files. Returns its key."""
        attachments = [Path(a) for a in attachments or ()]
        missing = [str(a) for a in attachments if not a.is_file()]
        if missing:
            raise Invalid(f"attachment(s) not found: {', '.join(missing)}; nothing was created")
        fields = dict(fields or {})
        issue_type = "Bug"
        for name in list(fields):
            if name.strip().lower() in TYPE_FIELDS:
                issue_type = str(fields.pop(name))
        body = {"project": {"key": project}, "summary": summary, "description": description,
                "issuetype": {"name": issue_type}, **self._resolve_fields(fields, project, issue_type)}
        resp = self._send("POST", "/rest/api/2/issue", json={"fields": body})
        if resp.status_code == 400:
            raise Invalid(self._create_error(resp, issue_type))
        key = (self._check(resp, "new issue") or {}).get("key")
        problems = []  # every later step is tried; what failed is reported together
        for link_type, target in links or ():
            try:
                self._request("POST", "/rest/api/2/issueLink", f"link {link_type} {target}",
                              json={"type": {"name": link_type}, "inwardIssue": {"key": key},
                                    "outwardIssue": {"key": target}})
            except QAError as exc:
                problems.append(f"linking it to {target} ({link_type}) failed ({exc.message}; Jira link types are "
                                "named like Relates or Blocks)")
        for path in attachments:
            try:
                with path.open("rb") as fh:
                    self._request("POST", f"/rest/api/2/issue/{key}/attachments", f"attachment {path.name}",
                                  headers={"X-Atlassian-Token": "no-check"}, files={"file": (path.name, fh)})
            except (QAError, OSError) as exc:
                problems.append(f"attaching {path.name} failed ({getattr(exc, 'message', None) or exc})")
        if problems:
            raise QAError(f"{key} was created, but " + "; ".join(problems) +
                          ". Do only these by hand (or retry just them); everything else was done.", code="unavailable")
        return key

    def _create_error(self, resp: httpx.Response, issue_type: str) -> str:
        try:
            body = resp.json() or {}
        except ValueError:
            body = {}
        by_id = {}
        try:
            by_id = {f.get("id"): f.get("name") for f in self._all_fields()}
        except QAError:
            pass
        problems = [str(m) for m in body.get("errorMessages") or []]
        problems += [f"{by_id.get(fid) or fid}: {msg}" for fid, msg in (body.get("errors") or {}).items()]
        return (f"Jira refused the new {issue_type}: {'; '.join(problems) or 'HTTP 400'}. Nothing was created. "
                f"`assay bug fields --type {issue_type}` lists its required fields and allowed values")

    # --- Confluence pages (Cloud, same site) --------------------------------------------------------

    @staticmethod
    def _page_id(ref: str) -> str:
        ref = str(ref).strip()
        if ref.isdigit():
            return ref
        m = re.search(r"/pages/(\d+)(?:[/?#]|$)", ref) or re.search(r"[?&]pageId=(\d+)", ref)
        if not m:
            raise Invalid(f"{ref!r} is not a Confluence page id or page URL (…/pages/<page id>/…)")
        return m.group(1)

    def _page_request(self, path: str, what: str, **kw):
        try:
            return self._request("GET", path, what, **kw)
        except NotFound:
            raise NotFound(f"{what} not found; only Confluence Cloud pages on the same site as Jira "
                           f"({self.base_url}/wiki) can be read this way — export other pages and use "
                           "assay kb ingest") from None

    def fetch_article(self, ref: str) -> dict:
        """A Confluence page as a document: {id, title, content, url, children}."""
        from assay.docconvert import html_to_text

        page_id = self._page_id(ref)
        raw = self._page_request(f"/wiki/api/v2/pages/{page_id}", f"Confluence page {page_id}",
                                 params={"body-format": "storage"}) or {}
        html = ((raw.get("body") or {}).get("storage") or {}).get("value") or ""
        text, _ = html_to_text(html) if html else ("", None)
        webui = (raw.get("_links") or {}).get("webui")
        url = f"{self.base_url}/wiki{webui}" if webui else f"{self.base_url}/wiki/pages/viewpage.action?pageId={page_id}"
        children, path, pages = [], f"/wiki/api/v2/pages/{page_id}/children", 0
        while path and pages < 50:
            body = self._page_request(path, f"children of Confluence page {page_id}") or {}
            children += [str(c["id"]) for c in body.get("results") or [] if c.get("id")]
            nxt = (body.get("_links") or {}).get("next")
            path = nxt.removeprefix(self.base_url) if nxt else None
            pages += 1
        return {"id": str(raw.get("id") or page_id), "title": raw.get("title") or page_id, "content": text,
                "url": url, "children": children}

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
