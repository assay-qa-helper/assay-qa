"""GitHub issue-comment client: one comment per pull request, edited in place."""
from __future__ import annotations

from assay.connectors.github_api import GitHubAPI


class GitHubComments(GitHubAPI):
    def _login(self) -> str | None:
        """The token's own login (a personal access token or an app user token); None for the workflow's
        GITHUB_TOKEN, which may not call GET /user (403/404)."""
        response = self._send("GET", "/user", allow=(403, 404))
        if response.status_code >= 400:
            return None
        return (response.json() or {}).get("login") or None

    def _comments(self, pr: int):
        return self._paged(f"/repos/{self.repo}/issues/{pr}/comments")

    def login(self) -> str | None:
        """The token's own login; None for a token that may not call GET /user (the workflow's GITHUB_TOKEN)."""
        return self._login()

    def comments(self, pr: int) -> list[dict]:
        """Every conversation comment on the pull request, by anyone."""
        return list(self._comments(pr))

    def find(self, pr: int, marker: str) -> dict | None:
        """The first comment carrying `marker` written by this token's user (by login when GET /user answers, else
        any Bot, as with GITHUB_TOKEN); None when there is none."""
        return self.find_many(pr, [marker])[marker]

    def find_many(self, pr: int, markers: list[str]) -> dict[str, dict | None]:
        """`find` for several markers with one login lookup and one pass over the comments."""
        login = self._login()

        def ours(user: dict) -> bool:
            return user.get("login") == login if login else user.get("type") == "Bot"

        found: dict[str, dict | None] = dict.fromkeys(markers)
        for c in self._comments(pr):
            if not ours(c.get("user") or {}):
                continue
            for marker in markers:
                if found[marker] is None and marker in (c.get("body") or ""):
                    found[marker] = c
            if all(found.values()):
                break
        return found

    def edit(self, comment_id: int, body: str) -> str:
        return self._send("PATCH", f"/repos/{self.repo}/issues/comments/{comment_id}",
                          json={"body": body}).json()["html_url"]

    def upsert(self, pr: int, body: str, marker: str) -> str:
        """Edit our comment carrying `marker`, else create one; the comment's URL."""
        found = self.find(pr, marker)
        if found:
            return self.edit(found["id"], body)
        return self._send("POST", f"/repos/{self.repo}/issues/{pr}/comments", json={"body": body}).json()["html_url"]

    def check_run(self, sha: str, name: str, conclusion: str, title: str, summary: str) -> bool:
        """Create a completed check run on `sha`. False when the token may not (no `checks: write`: 403/404)."""
        response = self._send("POST", f"/repos/{self.repo}/check-runs", allow=(403, 404), json={
            "name": name, "head_sha": sha, "status": "completed", "conclusion": conclusion,
            "output": {"title": title, "summary": summary}})
        return response.status_code < 400

    def commit_status(self, sha: str, state: str, context: str, description: str, target_url: str | None = None) -> bool:
        """Set a commit status on `sha` (state: success | failure | pending | error). Shown as its own line in the pull
        request's checks, whatever the workflow runs on the commit. False when the token may not (403/404)."""
        body = {"state": state, "context": context, "description": description[:140]}
        if target_url and target_url.startswith("https://"):
            body["target_url"] = target_url
        response = self._send("POST", f"/repos/{self.repo}/statuses/{sha}", allow=(403, 404), json=body)
        return response.status_code < 400
