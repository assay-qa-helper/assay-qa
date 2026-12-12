"""Azure Boards connector: work items over the Azure DevOps REST API (Services and Server).

Keys are work item ids ("4521"). Auth and error rules live in `assay.vendors.azure.AzureAPI`."""
from __future__ import annotations

import html
import json
import re
from pathlib import Path
from urllib.parse import quote, unquote

import httpx

from assay.branches import changes_from_field
from assay.connectors.base import Issue, IssueSummary
from assay.docconvert import html_to_text
from assay.errors import Invalid, NotFound, PartiallyCreated, QAError
from assay.vendors.azure import AzureAPI, org_url

TYPE_FIELDS = ("type", "work item type", "workitemtype", "system.workitemtype")
PATCH = {"Content-Type": "application/json-patch+json"}
ARTIFACT = re.compile(r"^vstfs:///Git/(Commit|PullRequestId|Ref)/(.+)$", re.I)
LINK_TYPES = {"related": "System.LinkTypes.Related", "relates": "System.LinkTypes.Related",
              "relates to": "System.LinkTypes.Related", "parent": "System.LinkTypes.Hierarchy-Reverse",
              "child": "System.LinkTypes.Hierarchy-Forward", "duplicate": "System.LinkTypes.Duplicate-Forward",
              "blocks": "System.LinkTypes.Dependency-Forward", "predecessor": "System.LinkTypes.Dependency-Reverse",
              "successor": "System.LinkTypes.Dependency-Forward"}
MAX_BATCH = 200
WIQL_HINT = re.compile(r"\s*select\b.+\bfrom\s+workitems\b", re.I | re.S)


def _text(value) -> str:
    """HTML field value as plain text."""
    if not value:
        return ""
    text, _ = html_to_text(str(value))
    # each <p>, <div>, <br> is one line break (the converter separates blocks by a blank line)
    return re.sub(r"\n{2,}", "\n", text).strip()


def _to_html(text: str) -> str:
    """Plain text for an HTML field: the text is escaped and its line breaks kept."""
    return html.escape(text or "", quote=False).replace("\r\n", "\n").replace("\n", "<br>")


SYSTEM_FILLED = {"System.AreaId", "System.IterationId", "System.AreaPath", "System.IterationPath", "System.State",
                 "System.Reason", "System.TeamProject", "System.WorkItemType", "System.CreatedBy",
                 "System.CreatedDate", "System.ChangedBy", "System.ChangedDate", "System.Id", "System.Rev"}
PROCESS_TYPES = {"adcc42ab-9882-485e-a3ed-7678f01f66bc": "Agile", "6b724908-ef14-45cf-84f8-768b5384da45": "Scrum",
                 "27450541-8e31-4150-9947-dc59f998fc01": "CMMI", "b8a3a935-7e91-48b8-a94c-606d37c3e9f2": "Basic"}


def _must_fill(field: dict) -> bool:
    """Required of the person creating the item: always required, with no default, and not set by Azure itself."""
    return (bool(field.get("alwaysRequired")) and field.get("defaultValue") in (None, "")
            and field.get("referenceName") not in SYSTEM_FILLED)


def _id(key: str) -> str:
    key = str(key).strip().lstrip("#")
    if not re.fullmatch(r"[0-9]+", key):
        raise Invalid(f"{key!r} is not an Azure Boards work item id (expected e.g. 4521)")
    return key


def _tail_id(url: str) -> str:
    return (url or "").rstrip("/").rsplit("/", 1)[-1]


class AzureBoardsConnector:
    def __init__(self, base_url: str, token: str, project: str | None, fields: dict | None = None,
                 bugs: dict | None = None, token_alias: str | None = "azure",
                 transport: httpx.BaseTransport | None = None, bearer: bool = False):
        if not project:
            raise Invalid("set tracker.project (the Azure DevOps team project)")
        self.project = project
        self.org = org_url(base_url)
        self.fields = {k: v for k, v in (fields or {}).items() if v}
        self.bugs = {k: v for k, v in (bugs or {}).items() if v}
        self.token_alias = token_alias
        self.api = AzureAPI(self.org, token, bearer=bearer, transport=transport)
        self._need = (f"check the token's scopes (Work Items: Read & write) and tracker.base_url"
                      f"{f' (alias {token_alias})' if token_alias else ''}")

    # --- helpers --------------------------------------------------------------------------------

    @property
    def _proj(self) -> str:
        return quote(self.project, safe="")

    def _item(self, wid: str, expand: bool = False) -> dict:
        params = {"$expand": "relations"} if expand else {}
        try:
            return self.api.get(f"_apis/wit/workitems/{wid}", need=self._need, **params)
        except NotFound:
            raise NotFound(f"work item {wid} not found in Azure Boards") from None

    def _patch(self, wid: str, ops: list[dict], what: str | None = None) -> dict:
        resp = self.api._send("PATCH", f"_apis/wit/workitems/{wid}", allow=(400,), need=self._need,
                              content=json.dumps(ops), headers=PATCH)
        if resp.status_code == 400:
            raise Invalid(f"Azure DevOps refused {what or 'the update'}: {self._message(resp)}")
        return self.api._json(resp, self._need)

    @staticmethod
    def _message(resp: httpx.Response) -> str:
        try:
            body = resp.json()
        except ValueError:
            return "HTTP 400"
        return (body.get("message") if isinstance(body, dict) else None) or "HTTP 400"

    # --- reading --------------------------------------------------------------------------------

    def fetch_issue(self, key: str) -> Issue:
        wid = _id(key)
        raw = self._item(wid, expand=True)
        f = raw.get("fields") or {}
        body = _text(f.get("System.Description"))
        for label, ref in (("Repro steps", "Microsoft.VSTS.TCM.ReproSteps"), ("System info", "Microsoft.VSTS.TCM.SystemInfo"),
                           ("Acceptance criteria", "Microsoft.VSTS.Common.AcceptanceCriteria")):
            extra = _text(f.get(ref))
            if extra:
                body = f"{body}\n\n{label}:\n{extra}".lstrip("\n")
        comments, token = [], None
        while True:
            params = {"continuationToken": token} if token else {}
            try:
                page = self.api.get(f"{self._proj}/_apis/wit/workItems/{wid}/comments", api="comments",
                                    need=self._need, **params)
            except NotFound:
                page = {}
            for c in page.get("comments") or []:
                comments.append({"author": (c.get("createdBy") or {}).get("displayName") or "unknown",
                                 "created": c.get("createdDate"), "text": _text(c.get("text"))})
            token = page.get("continuationToken")
            if not token:
                break
        links, attachments = [], []
        for rel in raw.get("relations") or []:
            kind, attrs = rel.get("rel"), rel.get("attributes") or {}
            if kind == "AttachedFile":
                attachments.append({"name": attrs.get("name"), "url": rel.get("url")})
            elif kind == "ArtifactLink":
                continue  # branches, commits and pull requests: see linked_changes
            elif kind == "Hyperlink":
                links.append({"type": "Hyperlink", "key": rel.get("url")})
            else:
                links.append({"type": attrs.get("name") or kind, "key": _tail_id(rel.get("url"))})
        iteration = str(f.get("System.IterationPath") or "")
        sprint = iteration.split("\\")[-1] if "\\" in iteration else ""  # the root iteration is no sprint
        url = ((raw.get("_links") or {}).get("html") or {}).get("href") or f"{self.org}/_workitems/edit/{wid}"
        return Issue(str(raw.get("id") or wid), f.get("System.Title") or "", body, f.get("System.State"),
                     sprint, [], comments, links, attachments, url, raw)

    def search(self, query: str, limit: int = 20) -> list[IssueSummary]:
        """Text starting with SELECT is WIQL, sent as it is; other text matches titles (and the id for digits)."""
        query = query.strip()
        limit = max(1, min(int(limit), MAX_BATCH))
        if WIQL_HINT.match(query):
            wiql = query
        else:
            safe = query.replace("'", "''")
            by_id = f" OR [System.Id] = {query}" if re.fullmatch(r"[0-9]+", query) else ""
            wiql = (f"SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project AND "
                    f"([System.Title] CONTAINS '{safe}'{by_id})")
        resp = self.api._send("POST", f"{self._proj}/_apis/wit/wiql", allow=(400,), need=self._need,
                              params={"$top": limit}, json={"query": wiql})
        if resp.status_code == 400:
            raise Invalid(f"Azure DevOps refused the query: {self._message(resp)}")
        ids = [w["id"] for w in (self.api._json(resp, self._need).get("workItems") or []) if w.get("id")][:limit]
        if not ids:
            return []
        batch = self.api._send("POST", "_apis/wit/workitemsbatch", need=self._need,
                               json={"ids": ids, "fields": ["System.Id", "System.Title"]})
        titles = {i["id"]: (i.get("fields") or {}).get("System.Title") or ""
                  for i in self.api._json(batch, self._need).get("value") or []}
        return [IssueSummary(str(i), titles[i]) for i in ids if i in titles]

    # --- branches and pull requests ----------------------------------------------------------------

    def field_changes(self, key: str) -> list[dict]:
        """Branches and pull requests people typed into the work item's own fields (tracker.fields.branch and
        tracker.fields.pull_request hold field names or reference names)."""
        wanted = [n for n in (self.fields.get("branch"), self.fields.get("pull_request")) if n]
        if not wanted:
            return []
        known = self.api.get("_apis/wit/fields", need=self._need).get("value") or []
        out, ids = [], {}
        for name in wanted:
            found = ([f for f in known if f.get("referenceName") == name] or
                     [f for f in known if f.get("name") == name] or
                     [f for f in known if str(f.get("name") or "").lower() == name.lower()
                      or str(f.get("referenceName") or "").lower() == name.lower()])
            if found:
                ids[name] = [f["referenceName"] for f in found]
            else:
                out.append({"kind": "search_failed", "found_by": f"tracker_field:{name}",
                            "reason": f"Azure Boards has no field named {name!r}; check tracker.fields"})
        if not ids:
            return out
        values = self._item(_id(key)).get("fields") or {}
        for name, refs in ids.items():
            text = " ".join(re.sub(r'(?is)<a\s[^>]*href="([^"]+)"[^>]*>.*?</a>', r" \1 ", str(values.get(r) or ""))
                            for r in refs)
            out += changes_from_field(name, _text(text) if "<" in text else text)
        return out

    def linked_changes(self, key: str) -> list[dict]:
        """Commits, pull requests and branches linked to the work item (ArtifactLink relations)."""
        relations = self._item(_id(key), expand=True).get("relations") or []
        repos: dict[str, str] | None = None
        out = []
        for rel in relations:
            m = ARTIFACT.match(rel.get("url") or "") if rel.get("rel") == "ArtifactLink" else None
            if not m:
                continue
            parts = unquote(m.group(2)).split("/", 2)
            if len(parts) != 3:
                continue
            _, repo_id, ref = parts
            kind = {"commit": "commit", "pullrequestid": "pull_request", "ref": "branch"}[m.group(1).lower()]
            if kind == "branch":
                if not ref.startswith("GB"):
                    continue  # a tag
                ref = ref[2:]
            if repos is None:
                repos = self._repo_names()
            repo = repos.get(repo_id.lower(), repo_id)
            base = f"{self.org}/{self._proj}/_git/{quote(repo, safe='')}"
            # the keys Jira's linked_changes returns (unknown values are None); `story changes` adds found_by
            if kind == "branch":
                out.append({"kind": "branch", "branch": ref, "repo": repo,
                            "url": f"{base}?version=GB{quote(ref, safe='')}"})
            elif kind == "pull_request":
                out.append({"kind": "pull_request", "id": ref, "title": None, "url": f"{base}/pullrequest/{ref}",
                            "state": None, "head_branch": None, "base_branch": None, "repo": repo,
                            "author": None, "date": None})
            else:
                out.append({"kind": "commit", "commit": ref, "message": None, "urls": [f"{base}/commit/{ref}"],
                            "repo": repo, "author": None, "date": None})
        return out

    def _repo_names(self) -> dict[str, str]:
        try:
            return {str(r["id"]).lower(): r["name"]
                    for r in self.api.paged(f"{self._proj}/_apis/git/repositories", need=self._need)}
        except QAError:
            return {}  # the GUID stands in for the name

    # --- bugs ---------------------------------------------------------------------------------------

    def _type_fields(self, issue_type: str) -> list[dict]:
        try:
            return list(self.api.paged(f"{self._proj}/_apis/wit/workitemtypes/{quote(issue_type, safe='')}/fields",
                                       need=self._need, **{"$expand": "all"}))
        except NotFound:
            raise Invalid(f"{self.project} has no work item type {issue_type!r}; set bugs.type "
                          "(the Basic process uses Issue)") from None

    def bug_fields(self, project: str | None = None, issue_type: str | None = None) -> list[dict]:
        """The fields of the work item type: {id, name, required, type, allowed}. The Azure project is
        tracker.project (the `project` argument is the Assay-side key and is not used)."""
        issue_type = issue_type or self.bugs.get("type") or "Bug"
        return [{"id": f.get("referenceName"), "name": f.get("name"), "required": _must_fill(f),
                 "type": f.get("type"), "allowed": f.get("allowedValues") or None}
                for f in self._type_fields(issue_type)]

    def create_issue(self, project: str | None, summary: str, description: str, fields: dict | None = None,
                     links=(), attachments=()) -> str:
        """Create a work item with its fields, then link it and attach files. Returns its id."""
        attachments = [Path(a) for a in attachments or ()]
        missing = [str(a) for a in attachments if not a.is_file()]
        if missing:
            raise Invalid(f"attachment(s) not found: {', '.join(missing)}; nothing was created")
        fields = dict(fields or {})
        issue_type = self.bugs.get("type") or "Bug"
        for name in list(fields):
            if name.strip().lower() in TYPE_FIELDS:
                issue_type = str(fields.pop(name))
        known = self._type_fields(issue_type)
        refs = {f["referenceName"] for f in known}
        body_field = "Microsoft.VSTS.TCM.ReproSteps" if "Microsoft.VSTS.TCM.ReproSteps" in refs else "System.Description"
        values = {"System.Title": summary, body_field: _to_html(description)}
        for ref, setting in (("System.AreaPath", "area_path"), ("System.IterationPath", "iteration_path")):
            if self.bugs.get(setting):
                values[ref] = self.bugs[setting]
        for name, value in fields.items():
            match = ([f for f in known if f["referenceName"] == name] or [f for f in known if f.get("name") == name] or
                     [f for f in known if name.lower() in (str(f.get("name")).lower(), f["referenceName"].lower())])
            if not match:
                names = ", ".join(str(f.get("name")) for f in known)
                raise Invalid(f"{issue_type} has no field named {name!r}; fields: {names}. Nothing was created.")
            values[match[0]["referenceName"]] = value
        ops = [{"op": "add", "path": f"/fields/{ref}", "value": value} for ref, value in values.items()]
        resp = self.api._send("POST", f"{self._proj}/_apis/wit/workitems/${quote(issue_type, safe='')}",
                              allow=(400,), need=self._need, content=json.dumps(ops), headers=PATCH)
        if resp.status_code == 400:
            raise Invalid(f"Azure DevOps refused the new {issue_type}: {self._message(resp)}. Nothing was created. "
                          f"`assay bug fields --type {issue_type}` lists its fields")
        wid = str(self.api._json(resp, self._need).get("id"))
        problems = []  # every later step is tried; what failed is reported together
        for link_type, target in links or ():
            rel = LINK_TYPES.get(str(link_type).strip().lower(), str(link_type))
            try:
                self._patch(wid, [{"op": "add", "path": "/relations/-", "value": {
                    "rel": rel, "url": f"{self.org}/_apis/wit/workItems/{_id(target)}"}}])
            except QAError as exc:
                problems.append(f"linking it to {target} ({link_type}) failed ({exc.message}; use Related, Parent, "
                                "Child, Blocks or a full link type name)")
        for path in attachments:
            try:
                upload = self.api._send("POST", "_apis/wit/attachments", need=self._need,
                                        params={"fileName": path.name}, content=path.read_bytes(),
                                        headers={"Content-Type": "application/octet-stream"})
                url = self.api._json(upload, self._need).get("url")
                self._patch(wid, [{"op": "add", "path": "/relations/-", "value": {
                    "rel": "AttachedFile", "url": url, "attributes": {"comment": path.name}}}])
            except (QAError, OSError) as exc:
                problems.append(f"attaching {path.name} failed ({getattr(exc, 'message', None) or exc})")
        if problems:
            raise PartiallyCreated(wid, problems)
        return wid

    # --- writing --------------------------------------------------------------------------------

    def add_comment(self, key: str, text: str) -> str:
        wid = _id(key)
        resp = self.api._send("POST", f"{self._proj}/_apis/wit/workItems/{wid}/comments", api="comments",
                              need=self._need, json={"text": _to_html(text)})
        return str(self.api._json(resp, self._need).get("id"))

    def add_tag(self, key: str, tag: str) -> None:
        tag = str(tag).strip()
        if not tag or ";" in tag:
            raise Invalid(f"Azure Boards tags cannot be empty or contain ';': {tag!r}")
        wid = _id(key)
        current = [t.strip() for t in str((self._item(wid).get("fields") or {}).get("System.Tags") or "").split(";")
                   if t.strip()]
        if tag.lower() in (t.lower() for t in current):
            return
        self._patch(wid, [{"op": "add", "path": "/fields/System.Tags", "value": "; ".join(current + [tag])}],
                    f"tagging {wid}")

    def has_type(self, name: str) -> bool:
        """Whether the project has a work item type of this name (also true on processes inherited from Basic)."""
        try:
            self.api.get(f"{self._proj}/_apis/wit/workitemtypes/{quote(name, safe='')}", need=self._need)
        except NotFound:
            return False
        return True

    def process_name(self) -> str:
        """The project's process template, for example "Basic", "Agile", "Scrum" or "CMMI"."""
        # the properties endpoint takes a project id; the projects endpoint accepts a name
        project_id = self.api.get(f"_apis/projects/{self._proj}", need=self._need).get("id") or self._proj
        body = self.api.get(f"_apis/projects/{quote(str(project_id), safe='')}/properties", api="properties",
                            need=self._need,
                            keys="System.CurrentProcessTemplateId,System.ProcessTemplateType,System.Process Template")
        props = {p.get("name"): str(p.get("value") or "") for p in body.get("value") or []}
        # "System.Process Template" can be stale; the process itself knows its name (also when inherited)
        process_id = props.get("System.CurrentProcessTemplateId")
        if process_id:
            try:
                name = self.api.get(f"_apis/process/processes/{quote(process_id, safe='')}", need=self._need).get("name")
                if name:
                    return str(name)
            except QAError:
                pass
        return PROCESS_TYPES.get(props.get("System.ProcessTemplateType", "").lower()) or props.get(
            "System.Process Template", "")
