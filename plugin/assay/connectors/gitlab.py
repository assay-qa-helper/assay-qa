"""GitLab issues connector over REST v4. Keys are `group/project#n` with the project path lower-cased; the project
always comes from the key. Auth, paging and error rules live in `assay.vendors.gitlab.GitLabAPI`."""
from __future__ import annotations

import re
from pathlib import Path

import httpx

from assay.connectors.base import Issue, IssueSummary
from assay.errors import Invalid, NotFound, PartiallyCreated, QAError
from assay.vendors.gitlab import GitLabAPI, project_id

KEY = re.compile(r"^([^\s#]+/[^\s#]+)#([0-9]+)$")
UPLOAD = re.compile(r"/uploads/([0-9a-f]{32})/([^\s)\]\"'<>]+)")
STATUS_LABEL = re.compile(r"^(?:workflow|status)::(.+)$", re.I)
LINK_TYPES = {"relates": "relates_to", "relates to": "relates_to", "relates_to": "relates_to",
              "related": "relates_to", "blocks": "blocks", "is blocked by": "is_blocked_by",
              "blocked by": "is_blocked_by", "is_blocked_by": "is_blocked_by"}
FIELD_NAMES = {"labels": "labels", "label": "labels", "milestone": "milestone", "milestone_id": "milestone",
               "assignee": "assignee", "assignee_id": "assignee"}


def _split(key: str) -> tuple[str, int]:
    """`Acme/Notes#5` -> (`acme/notes`, 5)."""
    m = KEY.match(str(key).strip())
    if not m:
        raise Invalid(f"{key!r} is not a GitLab issue key (expected group/project#123)")
    return m.group(1).lower(), int(m.group(2))


def _key(item: dict) -> str:
    """The stored key of an issue as GitLab returns it."""
    full = ((item.get("references") or {}).get("full")) or ""
    path, n = _split(full)
    return f"{path}#{n}"


def _names(value) -> list[str]:
    if not value:
        return []
    items = value.split(",") if isinstance(value, str) else value
    return [str(v).strip() for v in items if str(v).strip()]


class GitLabIssuesConnector:
    def __init__(self, base_url: str | None, token: str, default_repo: str | None = None, repos=(),
                 group: str | None = None, bugs: dict | None = None, token_alias: str | None = "gitlab",
                 transport: httpx.BaseTransport | None = None):
        self.default_repo = (default_repo or "").strip().lower() or None
        self.repos = [str(r).strip().lower() for r in repos or () if str(r).strip()]
        self.group = (group or "").strip() or None
        self.bugs = {k: v for k, v in (bugs or {}).items() if v}
        self.token_alias = token_alias
        self.api = GitLabAPI(base_url, token, transport=transport)

    # --- reading --------------------------------------------------------------------------------

    def _issue(self, path: str, iid: int) -> dict:
        try:
            return self.api.get(f"projects/{project_id(path)}/issues/{iid}")
        except NotFound:
            raise NotFound(f"issue {path}#{iid} not found in GitLab") from None

    def fetch_issue(self, key: str) -> Issue:
        path, iid = _split(key)
        raw = self._issue(path, iid)
        base = f"projects/{project_id(path)}/issues/{iid}"
        comments = [{"author": (n.get("author") or {}).get("name") or (n.get("author") or {}).get("username")
                     or "unknown", "created": n.get("created_at"), "text": n.get("body") or ""}
                    for n in self.api.paged(f"{base}/notes", activity_filter="only_comments", sort="asc")
                    if not n.get("system")]
        links = [{"type": link.get("link_type"), "key": _key(link)} for link in self.api.paged(f"{base}/links")]
        attachments = [{"name": name, "url": f"projects/{project_id(path)}/uploads/{secret}/{name}"}
                       for secret, name in UPLOAD.findall(raw.get("description") or "")]
        state = raw.get("state")
        status = {"opened": "Open", "closed": "Closed"}.get(state, str(state or "").capitalize()) or None
        for label in raw.get("labels") or []:
            m = STATUS_LABEL.match(str(label))
            if m and status:
                status += f" · {m.group(1)}"
        milestone = (raw.get("milestone") or {}).get("title")
        sprint = (raw.get("iteration") or {}).get("title") or milestone
        return Issue(_key(raw), raw.get("title") or "", raw.get("description") or "", status, sprint,
                     [milestone] if milestone else [], comments, links, attachments, raw.get("web_url") or "", raw)

    def search(self, query: str, limit: int = 20) -> list[IssueSummary]:
        query = query.strip()
        limit = max(1, int(limit))
        out: dict[str, IssueSummary] = {}

        def add(item: dict):
            key = _key(item)
            out.setdefault(key, IssueSummary(key, item.get("title") or ""))

        if re.fullmatch(r"[0-9]+", query) and self.default_repo:
            try:
                add(self._issue(self.default_repo, int(query)))
            except NotFound:
                pass
        if self.group:
            places = [f"groups/{project_id(self.group)}/issues"]
        else:
            repos = list(dict.fromkeys([r for r in [self.default_repo, *self.repos] if r]))
            places = [f"projects/{project_id(r)}/issues" for r in repos]
        for place in places:
            for item in self.api.paged(place, limit=limit, search=query, **{"in": "title,description"}):
                add(item)
        return list(out.values())[:limit]

    # --- branches and pull requests ----------------------------------------------------------------

    def field_changes(self, key: str) -> list[dict]:
        return []

    def linked_changes(self, key: str) -> list[dict]:
        """Merge requests GitLab relates to the issue, or that close it."""
        path, iid = _split(key)
        base = f"projects/{project_id(path)}/issues/{iid}"
        out, seen = [], set()
        for suffix in ("related_merge_requests", "closed_by"):
            for mr in self.api.paged(f"{base}/{suffix}"):
                repo = str((mr.get("references") or {}).get("full") or "").rsplit("!", 1)[0]
                if (repo.lower(), mr.get("iid")) in seen:
                    continue
                seen.add((repo.lower(), mr.get("iid")))
                out.append({"kind": "pr", "repo": repo, "ref": mr.get("iid"), "url": mr.get("web_url"),
                            "found_by": "tracker_link"})
        return out

    # --- bugs ---------------------------------------------------------------------------------------

    def _bug_project(self, project: str | None) -> str:
        """The GitLab project to file in: a project path given by the caller, else bugs.project, else
        tracker.default_repo (the caller's Assay project key is not a GitLab path)."""
        if project and "/" in str(project):
            return str(project).strip().lower()
        chosen = str(self.bugs.get("project") or "").strip().lower() or self.default_repo
        if not chosen:
            raise Invalid("set bugs.project or tracker.default_repo")
        return chosen

    def bug_fields(self, project: str | None = None, issue_type: str | None = None) -> list[dict]:
        """What an issue can carry: {id, name, required, type, allowed}. GitLab has one issue type, so
        `issue_type` is not used."""
        pid = project_id(self._bug_project(project))
        labels = [str(label["name"]) for label in self.api.paged(f"projects/{pid}/labels")]
        milestones = [str(m["title"]) for m in self.api.paged(f"projects/{pid}/milestones", state="active")]
        return [{"id": "title", "name": "Title", "required": True, "type": "string", "allowed": None},
                {"id": "description", "name": "Description", "required": False, "type": "string", "allowed": None},
                {"id": "labels", "name": "Labels", "required": False, "type": "array of label", "allowed": labels},
                {"id": "milestone", "name": "Milestone", "required": False, "type": "milestone",
                 "allowed": milestones},
                {"id": "assignee", "name": "Assignee", "required": False, "type": "user", "allowed": None}]

    def _milestone_id(self, pid: str, value) -> int:
        for m in self.api.paged(f"projects/{pid}/milestones", state="active"):
            if str(m.get("title")).lower() == str(value).strip().lower():
                return m["id"]
        if re.fullmatch(r"[0-9]+", str(value).strip()):
            return int(value)
        raise Invalid(f"no active milestone {value!r}; `assay bug fields` lists them. Nothing was created.")

    def _user_id(self, value) -> int:
        text = str(value).strip().lstrip("@")
        if re.fullmatch(r"[0-9]+", text):
            return int(text)
        users = self.api.get("users", username=text)
        if not users:
            raise Invalid(f"no GitLab user {text!r}. Nothing was created.")
        return users[0]["id"]

    def create_issue(self, project: str | None, summary: str, description: str, fields: dict | None = None,
                     links=(), attachments=()) -> str:
        """Create an issue, then link it. Returns its key (`group/project#n`)."""
        attachments = [Path(a) for a in attachments or ()]
        missing = [str(a) for a in attachments if not a.is_file()]
        if missing:
            raise Invalid(f"attachment(s) not found: {', '.join(missing)}; nothing was created")
        path = self._bug_project(project)
        pid = project_id(path)
        values: dict = {}
        for name, value in (fields or {}).items():
            field = FIELD_NAMES.get(str(name).strip().lower())
            if not field:
                raise Invalid(f"GitLab issues have no field named {name!r}; fields: labels, milestone, assignee. "
                              "Nothing was created.")
            values[field] = value
        labels = list(dict.fromkeys(_names(self.bugs.get("labels")) + _names(values.get("labels"))))
        body = {"title": summary, "description": description or ""}
        if labels:
            body["labels"] = ",".join(labels)
        if values.get("milestone"):
            body["milestone_id"] = self._milestone_id(pid, values["milestone"])
        if values.get("assignee"):
            body["assignee_id"] = self._user_id(values["assignee"])
        for file in attachments:  # the markdown GitLab returns goes into the description
            upload = self.api.post(f"projects/{pid}/uploads", files={"file": (file.name, file.read_bytes())})
            body["description"] = f"{body['description']}\n\n{upload['markdown']}".strip()
        created = self.api.post(f"projects/{pid}/issues", json=body)
        iid = created["iid"]
        key = f"{path}#{iid}"
        problems = []
        for link_type, target in links or ():
            kind = LINK_TYPES.get(str(link_type).strip().lower(), "relates_to")
            try:
                target_path, target_iid = _split(target)
                self.api.post(f"projects/{pid}/issues/{iid}/links",
                              json={"target_project_id": target_path, "target_issue_iid": target_iid,
                                    "link_type": kind})
            except QAError as exc:
                problems.append(f"linking it to {target} ({link_type}) failed ({exc.message}; use relates, blocks "
                                "or is blocked by, and a key like group/project#123)")
        if problems:
            raise PartiallyCreated(key, problems)
        return key

    # --- writing --------------------------------------------------------------------------------

    def add_comment(self, key: str, text: str) -> str:
        path, iid = _split(key)
        note = self.api.post(f"projects/{project_id(path)}/issues/{iid}/notes", json={"body": text})
        return str(note.get("id"))

    def add_tag(self, key: str, tag: str) -> None:
        tag = str(tag).strip()
        if not tag or "," in tag:
            raise Invalid(f"GitLab labels cannot be empty or contain ',': {tag!r}")
        path, iid = _split(key)
        if tag.lower() in (str(label).lower() for label in self._issue(path, iid).get("labels") or []):
            return
        self.api.put(f"projects/{project_id(path)}/issues/{iid}", json={"add_labels": tag})
