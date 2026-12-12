"""The Azure Repos code host: pull requests read over REST, commented on in threads, searched client-side."""
from __future__ import annotations

import re
import subprocess
from itertools import islice
from urllib.parse import unquote

from assay.code_hosts import HostType, PullRequest, pr_ref_part, register
from assay.errors import Invalid, NotFound, Unavailable
from assay.vendors.azure import AzureAPI

MAX_FILES = 3000
MAX_COMMITS = 250
SEARCH_PAGE = 200
SEARCH_PAGES = 5
STATES = {"active": "OPEN", "completed": "MERGED", "abandoned": "CLOSED"}
STATUS_STATES = {"success": "succeeded", "failure": "failed", "pending": "pending", "error": "error"}
NEED = "the token needs the Code (read) scope; commenting needs Pull Request Threads (read & write)"

# <host>/<path…>/<project>/_git/<repo>/pullrequest/<n>: the path before the project is the organization (Services)
# or the virtual directory and collection (Server); the project is always the segment just before `_git`.
_PR_URL = re.compile(r"^https?://(?P<host>[^/]+)(?:/(?P<path>.+))?/_git/(?P<repo>[^/?#]+)/pullrequest/(?P<n>\d+)(?:[/?#].*)?$")


def parse_url(text: str) -> tuple[str, str, int] | None:
    m = _PR_URL.match(text or "")
    if not m:
        return None
    segments = [s for s in (m["path"] or "").split("/") if s]
    # Without a project segment (dev.azure.com/org/_git/Proj, org.visualstudio.com/_git/Proj) the project is the repo.
    needed = 2 if m["host"].lower().split(":")[0] == "dev.azure.com" else 1
    project = segments[-1] if len(segments) >= needed else m["repo"]
    # pr_ref_part decodes its argument once, so each raw segment is decoded exactly once.
    return m["host"], f"{pr_ref_part(project)}/{pr_ref_part(m['repo'])}", int(m["n"])


def _branch(ref: str | None) -> str:
    ref = ref or ""
    return ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref


def _split(repo: str) -> tuple[str, str]:
    project, _, name = repo.partition("/")
    if not project or not name:
        raise Invalid("an Azure Repos repository is written project/repo")
    return pr_ref_part(project), pr_ref_part(name)


def _clone_path(repo: str) -> str | None:
    """The local clone of `repo` from the machine's `repo_paths` (the CI run records its workspace there)."""
    from assay import config

    wanted = {repo.casefold(), unquote(repo).casefold()}
    for remote, path in ((config.load().get("repo_paths")) or {}).items():
        if remote.casefold() in wanted or unquote(remote).casefold() in wanted:
            return str(path)
    return None


def _row(pr: dict) -> dict:
    web = (pr.get("repository") or {}).get("webUrl") or ""
    return {"number": pr.get("pullRequestId"), "title": pr.get("title"),
            "head_branch": _branch(pr.get("sourceRefName")), "base_branch": _branch(pr.get("targetRefName")),
            "state": STATES.get(pr.get("status") or "", (pr.get("status") or "").upper()),
            "url": f"{web}/pullrequest/{pr.get('pullRequestId')}" if web else ""}


class AzureReposHost:
    name = "azure"

    def __init__(self, token: str | None, api: str | None = None, transport=None, gh: str | None = None,
                 bearer: bool = False):
        self.token = token
        self.api = (api or "").rstrip("/")
        self.transport = transport
        self.bearer = bearer
        self._client: AzureAPI | None = None

    def _http(self) -> AzureAPI:
        if not self.api:
            raise Invalid("Azure Repos needs the organization or collection URL: set tracker.base_url (an Azure Boards "
                          "tracker) or code_hosts.azure.base_url, or pass --host-url")
        if self._client is None:
            self._client = AzureAPI(self.api, self.token or "", bearer=self.bearer, transport=self.transport)
        return self._client

    def _prs(self, repo: str) -> str:
        project, name = _split(repo)
        return f"{project}/_apis/git/repositories/{name}/pullrequests"

    def pull_request(self, repo: str, number: int) -> PullRequest:
        http = self._http()
        path = f"{self._prs(repo)}/{number}"
        pr = http.get(path, need=NEED)
        iterations = list(http.paged(f"{path}/iterations", need=NEED))
        files = self._files(http, path, iterations[-1].get("id")) if iterations else []
        commits = [{"oid": c.get("commitId"), "messageHeadline": (c.get("comment") or "").split("\n")[0]}
                   for c in islice(http.paged(f"{path}/commits", need=NEED), MAX_COMMITS)]
        source, target = pr.get("lastMergeSourceCommit") or {}, pr.get("lastMergeTargetCommit") or {}
        web = (pr.get("repository") or {}).get("webUrl") or ""
        return PullRequest(
            number=pr.get("pullRequestId"), title=pr.get("title") or "", body=pr.get("description") or "",
            url=f"{web}/pullrequest/{number}" if web else "", state=STATES.get(pr.get("status") or "", "OPEN"),
            draft=bool(pr.get("isDraft")), base_ref=_branch(pr.get("targetRefName")),
            head_ref=_branch(pr.get("sourceRefName")), base_sha=target.get("commitId") or "",
            head_sha=source.get("commitId") or "", files=files, commits=commits)

    @staticmethod
    def _files(http: AzureAPI, path: str, iteration) -> list[dict]:
        files: list[dict] = []
        skip = 0
        while len(files) < MAX_FILES:
            body = http.get(f"{path}/iterations/{iteration}/changes", need=NEED, **{"$top": 1000, "$skip": skip})
            for entry in body.get("changeEntries") or []:
                item_path = ((entry.get("item") or {}).get("path") or "").lstrip("/")
                if item_path:  # Azure does not report line counts
                    files.append({"path": item_path, "additions": None, "deletions": None})
            skip = body.get("nextSkip") or 0
            if not skip:
                break
        return files[:MAX_FILES]

    def diff(self, repo: str, number: int) -> str:
        clone = _clone_path(repo)
        if not clone:
            raise Invalid("Azure Repos has no unified diff API: clone the repo (assay repo add) and retry")
        pr = self._http().get(f"{self._prs(repo)}/{number}", need=NEED)
        base = (pr.get("lastMergeTargetCommit") or {}).get("commitId")
        head = (pr.get("lastMergeSourceCommit") or {}).get("commitId")
        if not (base and head):
            raise Invalid("Azure Repos has not computed the pull request's merge commits yet; retry shortly")
        try:
            out = subprocess.run(["git", "-C", clone, "diff", f"{base}...{head}"],
                                 capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            raise Unavailable("git diff failed in the local clone") from None
        if out.returncode != 0:
            raise Invalid("git diff failed in the local clone: fetch the pull request's branches and retry")
        return out.stdout

    def search_pull_requests(self, repo: str, text: str) -> list[dict]:
        http = self._http()
        needle = (text or "").casefold()
        rows: list[dict] = []
        for page in range(SEARCH_PAGES):
            batch = http.get(self._prs(repo), need=NEED, **{"searchCriteria.status": "all", "$top": SEARCH_PAGE,
                                                            "$skip": page * SEARCH_PAGE}).get("value") or []
            rows += [_row(p) for p in batch
                     if needle in (p.get("title") or "").casefold()
                     or needle in _branch(p.get("sourceRefName")).casefold()]
            if len(batch) < SEARCH_PAGE:
                break
        return rows

    def comment_client(self, repo: str) -> "AzureThreads":
        return AzureThreads(self._http(), self.api, repo)

    def upsert_comment(self, repo: str, number: int, body: str, marker: str) -> str:
        return self.comment_client(repo).upsert(number, body, marker)


class AzureThreads:
    """Pull request comments as threads: the first comment of our own thread is edited in place."""

    def __init__(self, http: AzureAPI, api: str, repo: str):
        self.http = http
        self.api = api
        self.repo = repo
        self._me: str | None = None
        self._pr: int | None = None  # the pull request last found or written: edit and statuses need it

    def _path(self, pr: int) -> str:
        project, name = _split(self.repo)
        return f"{project}/_apis/git/repositories/{name}/pullrequests/{pr}"

    def _url(self, pr: int, thread_id=None) -> str:
        project, name = _split(self.repo)
        url = f"{self.api}/{project}/_git/{name}/pullrequest/{pr}"
        return f"{url}?discussionId={thread_id}" if thread_id else url

    def _identity(self) -> str | None:
        if not self._me:
            try:
                body = self.http.get("_apis/connectionData", api="connection", need=NEED)
            except (Unavailable, NotFound):
                body = {}
            self._me = ((body.get("authenticatedUser") or {}).get("id")) or ""
        if not self._me:
            raise Unavailable("could not read the pipeline identity; not posting to avoid a duplicate comment")
        return self._me

    def threads(self, pr: int) -> list[dict]:
        """The pull request's threads, as Azure returns them."""
        return list(self.http.paged(f"{self._path(pr)}/threads", need=NEED))

    def identity(self) -> str | None:
        """The token's identity id, or None when it cannot be read."""
        try:
            return self._identity()
        except Unavailable:
            return None

    def url(self, pr: int, thread_id=None) -> str:
        return self._url(pr, thread_id)

    def find(self, pr: int, marker: str) -> dict | None:
        """Our first thread whose first comment carries `marker`; a thread by another identity is ignored."""
        self._pr = pr
        me = self._identity()
        for t in self.http.paged(f"{self._path(pr)}/threads", need=NEED):
            comments = t.get("comments") or []
            first = comments[0] if comments else {}
            if (first.get("author") or {}).get("id") == me and marker in (first.get("content") or ""):
                return {"id": f"{t.get('id')}:{first.get('id')}", "body": first.get("content") or "",
                        "html_url": self._url(pr, t.get("id"))}
        return None

    def edit(self, comment_id, body: str) -> str:
        if self._pr is None:
            raise Invalid("edit follows find: the pull request is not known yet")
        thread_id, _, cid = str(comment_id).partition(":")
        self.http._send("PATCH", f"{self._path(self._pr)}/threads/{thread_id}/comments/{cid}",
                        need=NEED, json={"content": body})
        return self._url(self._pr, thread_id)

    def upsert(self, pr: int, body: str, marker: str) -> str:
        found = self.find(pr, marker)
        if found:
            return self.edit(found["id"], body)
        response = self.http._send("POST", f"{self._path(pr)}/threads", need=NEED, json={
            "comments": [{"parentCommentId": 0, "content": body, "commentType": "text"}], "status": "active"})
        return self._url(pr, (response.json() or {}).get("id"))

    def commit_status(self, sha, state, context, description, target_url=None) -> bool:
        """A pull request status (Azure has no commit statuses): False when the token may not, or no pull request
        is known yet."""
        if self._pr is None:
            return False
        body = {"state": STATUS_STATES.get(state, "error"), "description": (description or "")[:140],
                "context": {"name": context, "genre": "assay"}}
        if target_url and target_url.startswith("https://"):
            body["targetUrl"] = target_url
        response = self.http._send("POST", f"{self._path(self._pr)}/statuses", allow=(401, 403), json=body)
        return response.status_code < 400


register(HostType("azure", "Azure Repos", "!", ("SYSTEM_ACCESSTOKEN", "ASSAY_AZURE_TOKEN"),
                  make=AzureReposHost, parse_url=parse_url))
