"""GitHub issue-comment client: one comment per pull request, edited in place."""
from __future__ import annotations

import httpx

from assay.errors import Unavailable


class GitHubComments:
    def __init__(self, token: str, repo: str, api: str = "https://api.github.com",
                 transport: httpx.BaseTransport | None = None):
        self.repo = repo
        self._client = httpx.Client(
            base_url=api.rstrip("/"), transport=transport, timeout=30,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28"})

    def _send(self, method: str, url: str, allow: tuple[int, ...] = (), **kwargs) -> httpx.Response:
        # Errors name the method, path and HTTP status only: never the request headers (the token).
        try:
            response = self._client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise Unavailable(f"GitHub is unreachable ({type(exc).__name__}) for {method} {url}") from None
        if response.status_code >= 400 and response.status_code not in allow:
            raise Unavailable(f"GitHub returned HTTP {response.status_code} for {method} {response.request.url.path}")
        return response

    def _login(self) -> str | None:
        """The token's own login (a personal access token or an app user token); None for the workflow's
        GITHUB_TOKEN, which may not call GET /user (403/404)."""
        response = self._send("GET", "/user", allow=(403, 404))
        if response.status_code >= 400:
            return None
        return (response.json() or {}).get("login") or None

    def _comments(self, pr: int):
        url = f"/repos/{self.repo}/issues/{pr}/comments"
        params = {"per_page": 100}
        while url:
            response = self._send("GET", url, params=params)
            yield from response.json()
            url = response.links.get("next", {}).get("url")
            params = None

    def upsert(self, pr: int, body: str, marker: str) -> str:
        """Edit the first comment carrying `marker` written by this token's user (by login when GET /user answers,
        else any Bot, as with GITHUB_TOKEN), else create one; the comment's URL."""
        login = self._login()

        def ours(user: dict) -> bool:
            return user.get("login") == login if login else user.get("type") == "Bot"

        for found in self._comments(pr):
            if marker in (found.get("body") or "") and ours(found.get("user") or {}):
                response = self._send("PATCH", f"/repos/{self.repo}/issues/comments/{found['id']}", json={"body": body})
                break
        else:
            response = self._send("POST", f"/repos/{self.repo}/issues/{pr}/comments", json={"body": body})
        return response.json()["html_url"]

    def check_run(self, sha: str, name: str, conclusion: str, title: str, summary: str) -> bool:
        """Create a completed check run on `sha`. False when the token may not (no `checks: write`: 403/404)."""
        response = self._send("POST", f"/repos/{self.repo}/check-runs", allow=(403, 404), json={
            "name": name, "head_sha": sha, "status": "completed", "conclusion": conclusion,
            "output": {"title": title, "summary": summary}})
        return response.status_code < 400
