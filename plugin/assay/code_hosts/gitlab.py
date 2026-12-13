"""The GitLab code host: merge requests read over REST (API v4), one note of ours edited in place, searched server-side."""
from __future__ import annotations

import re
import subprocess
from collections.abc import Iterator
from itertools import islice

from assay.code_hosts import HostType, PullRequest, pr_ref_part, register
from assay.code_hosts.azure import _clone_path
from assay.errors import Invalid, NotFound, Unavailable
from assay.vendors.gitlab import GitLabAPI, project_id

MAX_FILES = 3000
MAX_COMMITS = 250
MAX_SEARCH = 100
STATES = {"opened": "OPEN", "merged": "MERGED", "closed": "CLOSED", "locked": "CLOSED"}
STATUS_STATES = {"success": "success", "failure": "failed", "error": "failed", "pending": "pending"}
NEED = "the token needs the api scope and Reporter access or more on the project"

# <host>/<group>/<sub…>/<project>/-/merge_requests/<n>, then optionally /diffs, ?tab=… or #note_…
_MR_URL = re.compile(r"^https?://(?P<host>[^/]+)/(?P<path>[^?#]+?)/-/merge_requests/(?P<n>\d+)(?:[/?#].*)?$")
_ISSUE_KEY = re.compile(r"#(\d+)$")


def parse_url(text: str) -> tuple[str, str, int] | None:
    m = _MR_URL.match(text or "")
    if not m:
        return None
    repo = "/".join(pr_ref_part(part) for part in m["path"].split("/") if part)
    return m["host"], repo, int(m["n"])


def _counts(diff: str) -> tuple[int, int]:
    """Added and removed lines of one file's diff. GitLab's per-file diff has hunks only, no `+++`/`---` headers."""
    lines = (diff or "").split("\n")
    return (sum(1 for ln in lines if ln.startswith("+")), sum(1 for ln in lines if ln.startswith("-")))


def _row(mr: dict) -> dict:
    return {"number": mr.get("iid"), "title": mr.get("title"), "head_branch": mr.get("source_branch"),
            "base_branch": mr.get("target_branch"), "state": STATES.get(mr.get("state") or "", "OPEN"),
            "url": mr.get("web_url") or ""}


class GitLabHost:
    name = "gitlab"

    def __init__(self, token: str | None, api: str | None = None, transport=None, gh: str | None = None):
        self.token = token
        self.api = api
        self.transport = transport
        self._client: GitLabAPI | None = None

    def _http(self) -> GitLabAPI:
        if self._client is None:
            self._client = GitLabAPI(self.api, self.token or "", transport=self.transport)
        return self._client

    @staticmethod
    def _mr_path(repo: str, number: int) -> str:
        return f"projects/{project_id(repo)}/merge_requests/{number}"

    def _mr(self, repo: str, number: int) -> dict:
        return self._http().get(self._mr_path(repo, number))

    def pull_request(self, repo: str, number: int) -> PullRequest:
        http = self._http()
        path = self._mr_path(repo, number)
        mr = http.get(path)
        files = []
        for entry in http.paged(f"{path}/diffs", limit=MAX_FILES):  # never /changes: it is deprecated and truncated
            added, removed = _counts(entry.get("diff") or "")
            files.append({"path": entry.get("new_path") or entry.get("old_path") or "",
                          "additions": added, "deletions": removed})
        commits = [{"oid": c.get("id"), "messageHeadline": c.get("title") or (c.get("message") or "").split("\n")[0]}
                   for c in islice(http.paged(f"{path}/commits"), MAX_COMMITS)]
        refs = mr.get("diff_refs") or {}
        return PullRequest(
            number=mr.get("iid"), title=mr.get("title") or "", body=mr.get("description") or "",
            url=mr.get("web_url") or "", state=STATES.get(mr.get("state") or "", "OPEN"),
            draft=bool(mr.get("draft")), base_ref=mr.get("target_branch") or "", head_ref=mr.get("source_branch") or "",
            base_sha=refs.get("base_sha") or "", head_sha=refs.get("head_sha") or "", files=files, commits=commits)

    def is_fork(self, repo: str, number: int) -> bool:
        mr = self._mr(repo, number)
        return mr.get("source_project_id") != mr.get("target_project_id")

    def diff(self, repo: str, number: int) -> str:
        clone = _clone_path(repo)
        if clone:
            refs = self._mr(repo, number).get("diff_refs") or {}
            base, head = refs.get("base_sha"), refs.get("head_sha")
            if base and head:
                try:
                    out = subprocess.run(["git", "-C", clone, "diff", f"{base}...{head}"],
                                         capture_output=True, text=True, timeout=60)
                except (OSError, subprocess.TimeoutExpired):
                    out = None
                if out is not None and out.returncode == 0:
                    return out.stdout
        # No clone, or the clone lacks the commits: GitLab renders the unified diff itself.
        return self._http().raw(f"{self._mr_path(repo, number)}/raw_diffs").decode("utf-8", errors="replace")

    def search_pull_requests(self, repo: str, text: str) -> list[dict]:
        text = (text or "").strip()
        key = _ISSUE_KEY.search(text)
        needle = f"#{key.group(1)}" if key else text
        rows = self._http().paged(f"projects/{project_id(repo)}/merge_requests", limit=MAX_SEARCH,
                                  state="all", search=needle, **{"in": "title,description"})
        return [_row(mr) for mr in rows]

    def comment_client(self, repo: str) -> "GitLabNotes":
        return GitLabNotes(self._http(), repo)

    def upsert_comment(self, repo: str, number: int, body: str, marker: str) -> str:
        return self.comment_client(repo).upsert(number, body, marker)


class GitLabNotes:
    """Merge request notes: our own first note carrying the marker is edited in place."""

    def __init__(self, api: GitLabAPI, repo: str, pipeline_id: int | str | None = None):
        self.api = api
        self.repo = repo
        self.pipeline_id = pipeline_id
        self._me: dict | None = None
        self._pr: int | None = None  # the merge request last found or written: edit needs it
        self._web: dict[int, str] = {}

    def _project(self) -> str:
        return f"projects/{project_id(self.repo)}"

    def _notes(self, pr: int) -> str:
        return f"{self._project()}/merge_requests/{pr}/notes"

    def user(self) -> dict:
        """The token's user (read once)."""
        if self._me is None:
            self._me = self.api.get("user")
        return self._me

    def _web_url(self, pr: int) -> str:
        if pr not in self._web:
            try:
                self._web[pr] = self.api.get(f"{self._project()}/merge_requests/{pr}").get("web_url") or ""
            except (NotFound, Unavailable):
                self._web[pr] = ""
            if not self._web[pr]:
                root = self.api.base_url[: -len("/api/v4")]
                self._web[pr] = f"{root}/{self.repo}/-/merge_requests/{pr}"
        return self._web[pr]

    def url(self, pr: int, note_id=None) -> str:
        base = self._web_url(pr)
        return f"{base}#note_{note_id}" if note_id else base

    def find(self, pr: int, marker: str) -> dict | None:
        """Our first non-system note holding `marker`; GitLab stores bodies without `\\r` and trailing whitespace, so
        the marker is compared the same way. A note by another user is ignored."""
        self._pr = pr
        mine = self.user().get("id")
        wanted = marker.replace("\r", "").strip()
        for n in self.api.paged(self._notes(pr), order_by="created_at", sort="asc"):
            body = n.get("body") or ""
            if n.get("system") or (n.get("author") or {}).get("id") != mine:
                continue
            if wanted in body.replace("\r", ""):
                return {"id": n.get("id"), "body": body, "url": self.url(pr, n.get("id"))}
        return None

    def edit(self, comment_id, body: str) -> str:
        if self._pr is None:
            raise Invalid("edit follows find: the merge request is not known yet")
        self.api.put(f"{self._notes(self._pr)}/{comment_id}", json={"body": body})
        return self.url(self._pr, comment_id)

    def upsert(self, pr: int, body: str, marker: str) -> str:
        found = self.find(pr, marker)
        if found:
            return self.edit(found["id"], body)
        created = self.api.post(self._notes(pr), json={"body": body})
        return self.url(pr, (created or {}).get("id"))

    def commit_status(self, sha, state, context, description, target_url=None) -> bool:
        """A commit status on the merge request's head; False when the token may not set one."""
        body = {"state": STATUS_STATES.get(state, "failed"), "name": context, "description": description}
        if target_url:
            body["target_url"] = target_url
        if self.pipeline_id is not None:
            body["pipeline_id"] = self.pipeline_id
        response = self.api._send("POST", f"{self._project()}/statuses/{sha}", allow=(401, 403), json=body)
        return response.status_code < 400

    def discussions(self, pr: int) -> Iterator[dict]:
        yield from self.api.paged(f"{self._project()}/merge_requests/{pr}/discussions")

    def member_level(self, user_id) -> int | None:
        """The user's access level on the project, inherited included; None when unknown or the call is refused."""
        try:
            return self.api.get(f"{self._project()}/members/all/{user_id}").get("access_level")
        except (NotFound, Unavailable):
            return None


register(HostType("gitlab", "GitLab", "!", ("ASSAY_GITLAB_TOKEN",), make=GitLabHost, parse_url=parse_url))
