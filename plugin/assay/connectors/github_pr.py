"""Read-only GitHub pull request reader: the discussion, who wrote it, and what they may do."""
from __future__ import annotations

from assay.connectors.github_api import GitHubAPI

_EDITORS_QUERY = (
    "query($ids: [ID!]!) { nodes(ids: $ids) { "
    "... on IssueComment { id editor { login } } "
    "... on PullRequestReviewComment { id editor { login } } "
    "... on PullRequestReview { id editor { login } } } }")


class GitHubPR(GitHubAPI):
    def pull(self, pr: int) -> dict:
        data = self._send("GET", f"/repos/{self.repo}/pulls/{pr}").json()
        head, base = data.get("head") or {}, data.get("base") or {}
        return {"head_sha": head.get("sha"), "head_repo": (head.get("repo") or {}).get("full_name"),
                "base_repo": (base.get("repo") or {}).get("full_name"), "draft": bool(data.get("draft"))}

    def issue_comments(self, pr: int) -> list[dict]:
        return list(self._paged(f"/repos/{self.repo}/issues/{pr}/comments"))

    def review_comments(self, pr: int) -> list[dict]:
        return list(self._paged(f"/repos/{self.repo}/pulls/{pr}/comments"))

    def reviews(self, pr: int) -> list[dict]:
        return list(self._paged(f"/repos/{self.repo}/pulls/{pr}/reviews"))

    def commits_since(self, base_sha: str, head_sha: str) -> list[dict]:
        """Commits after `base_sha` up to `head_sha`; [] when the base is gone (force-push)."""
        response = self._send("GET", f"/repos/{self.repo}/compare/{base_sha}...{head_sha}", allow=(404,))
        if response.status_code >= 400:
            return []
        return [{"sha": c["sha"], "message": (c.get("commit") or {}).get("message", "")}
                for c in response.json().get("commits", [])]

    def permission(self, login: str) -> str | None:
        response = self._send("GET", f"/repos/{self.repo}/collaborators/{login}/permission", allow=(403, 404))
        if response.status_code >= 400:
            return None
        return response.json().get("permission")

    def team_members(self, org: str, slug: str) -> set[str] | None:
        url = f"/orgs/{org}/teams/{slug}/members"
        response = self._send("GET", url, allow=(403, 404))
        if response.status_code >= 400:
            return None
        members = {m["login"] for m in response.json()}
        while (url := response.links.get("next", {}).get("url")):
            response = self._send("GET", url)
            members |= {m["login"] for m in response.json()}
        return members

    def editors(self, node_ids: list[str]) -> dict[str, str | None]:
        """node id -> login of the last editor (None: never edited). {} when GraphQL cannot answer."""
        out: dict[str, str | None] = {}
        for i in range(0, len(node_ids), 100):
            response = self._send("POST", "/graphql", allow=tuple(range(400, 600)), json={
                "query": _EDITORS_QUERY, "variables": {"ids": node_ids[i:i + 100]}})
            body = response.json() if response.status_code < 400 else {}
            if response.status_code >= 400 or body.get("errors") or not body.get("data"):
                return {}
            for node in body["data"].get("nodes") or []:
                if node and node.get("id"):
                    out[node["id"]] = (node.get("editor") or {}).get("login")
        return out

    def react(self, comment_id: int, content: str, review_comment: bool = False) -> None:
        kind = "pulls" if review_comment else "issues"
        self._send("POST", f"/repos/{self.repo}/{kind}/comments/{comment_id}/reactions",
                   allow=(403, 404), json={"content": content})
