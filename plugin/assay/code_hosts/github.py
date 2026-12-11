"""The GitHub code host: pull requests read over REST, searched with `gh` or GraphQL, commented on in place."""
from __future__ import annotations

import json
import re
import subprocess
from itertools import islice

from assay.code_hosts import HostType, PullRequest, register
from assay.connectors import github_comments
from assay.errors import Invalid, Unavailable
from assay.vendors.github import GitHubAPI

TIMEOUT = 30  # the same as branches.TIMEOUT: the `gh pr list` call is the one branches makes
MAX_FILES = 3000  # GitHub lists at most 3000 files of a pull request
MAX_COMMITS = 250  # and at most 250 commits

_PR_URL = re.compile(r"^https?://(?P<host>[^/]+)/(?P<o>[^/]+)/(?P<r>[^/]+)/pull/(?P<n>\d+)(?:[/?#].*)?$")

_SEARCH = """query($q: String!) {
  search(query: $q, type: ISSUE, first: 50) {
    nodes { ... on PullRequest { number title headRefName baseRefName state url } }
  }
}"""


def parse_url(text: str) -> tuple[str, str, int] | None:
    m = _PR_URL.match(text or "")
    if not m:
        return None
    return m["host"], f"{m['o']}/{m['r']}", int(m["n"])


def _row(node: dict) -> dict:
    return {"number": node.get("number"), "title": node.get("title"), "head_branch": node.get("headRefName"),
            "base_branch": node.get("baseRefName"), "state": node.get("state"), "url": node.get("url")}


class GitHubHost:
    name = "github"

    def __init__(self, token: str | None, api: str = "https://api.github.com", transport=None,
                 gh: str | None = None):
        self.token = token
        self.api = api.rstrip("/")
        self.transport = transport
        self.gh = gh
        self._client: GitHubAPI | None = None

    def _http(self) -> GitHubAPI:
        # One client for every repo: calls pass the repo and build /repos/{repo}/... paths themselves.
        if self._client is None:
            self._client = GitHubAPI(self.token or "", "", api=self.api, transport=self.transport)
        return self._client

    def pull_request(self, repo: str, number: int) -> PullRequest:
        http = self._http()
        path = f"/repos/{repo}/pulls/{number}"
        pr = http._send("GET", path).json()
        files = [{"path": f.get("filename"), "additions": f.get("additions"), "deletions": f.get("deletions")}
                 for f in islice(http._paged(f"{path}/files"), MAX_FILES)]
        commits = [{"oid": c.get("sha"), "messageHeadline": ((c.get("commit") or {}).get("message") or "").split("\n")[0]}
                   for c in islice(http._paged(f"{path}/commits"), MAX_COMMITS)]
        base, head = pr.get("base") or {}, pr.get("head") or {}
        return PullRequest(
            number=pr.get("number"), title=pr.get("title") or "", body=pr.get("body") or "",
            url=pr.get("html_url") or "", state="MERGED" if pr.get("merged_at") else (pr.get("state") or "").upper(),
            draft=bool(pr.get("draft")), base_ref=base.get("ref") or "", head_ref=head.get("ref") or "",
            base_sha=base.get("sha") or "", head_sha=head.get("sha") or "", files=files, commits=commits)

    def diff(self, repo: str, number: int) -> str:
        response = self._http()._send("GET", f"/repos/{repo}/pulls/{number}", allow=(406, 422),
                                      headers={"Accept": "application/vnd.github.diff"})
        if response.status_code in (406, 422):
            raise Invalid("GitHub will not return a diff this large; diff the clone instead: "
                          "git -C <path> diff <base>...<head>")
        return response.text

    def search_pull_requests(self, repo: str, text: str) -> list[dict]:
        if self.gh:
            return self._search_gh(repo, text)
        if self.token:
            data = self._http().graphql(_SEARCH, {"q": f"repo:{repo} is:pr {text}"})
            nodes = ((data.get("search") or {}).get("nodes")) or []
            return [_row(n) for n in nodes if n and n.get("number") is not None]
        return []

    def _search_gh(self, repo: str, text: str) -> list[dict]:
        # The same call branches._pull_requests makes.
        try:
            out = subprocess.run([self.gh, "pr", "list", "--repo", repo, "--state", "all", "--search", text,
                                  "--limit", "50", "--json", "number,title,headRefName,baseRefName,state,url"],
                                 capture_output=True, text=True, timeout=TIMEOUT)
            rows = json.loads(out.stdout) if out.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired, ValueError):
            rows = None
        if not isinstance(rows, list):
            raise Unavailable("gh pr list failed; check `gh auth status`")
        return [_row(r) for r in rows]

    def comment_client(self, repo: str):
        # Looked up through the module at call time, so a test may replace the class.
        return github_comments.GitHubComments(self.token, repo, api=self.api, transport=self.transport)

    def upsert_comment(self, repo: str, number: int, body: str, marker: str) -> str:
        return self.comment_client(repo).upsert(number, body, marker)


register(HostType("github", "GitHub", "#", ("GITHUB_TOKEN", "GH_TOKEN"), make=GitHubHost, parse_url=parse_url))
