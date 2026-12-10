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

    def _send(self, method: str, url: str, **kwargs) -> httpx.Response:
        # Errors name the method, path and HTTP status only: never the request headers (the token).
        try:
            response = self._client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise Unavailable(f"GitHub is unreachable ({type(exc).__name__}) for {method} {url}") from None
        if response.status_code >= 400:
            raise Unavailable(f"GitHub returned HTTP {response.status_code} for {method} {response.request.url.path}")
        return response

    def _comments(self, pr: int):
        url = f"/repos/{self.repo}/issues/{pr}/comments"
        params = {"per_page": 100}
        while url:
            response = self._send("GET", url, params=params)
            yield from response.json()
            url = response.links.get("next", {}).get("url")
            params = None

    def upsert(self, pr: int, body: str, marker: str) -> str:
        """Edit the first bot comment carrying `marker`, else create one; the comment's URL."""
        for found in self._comments(pr):
            if marker in (found.get("body") or "") and (found.get("user") or {}).get("type") == "Bot":
                response = self._send("PATCH", f"/repos/{self.repo}/issues/comments/{found['id']}", json={"body": body})
                break
        else:
            response = self._send("POST", f"/repos/{self.repo}/issues/{pr}/comments", json={"body": body})
        return response.json()["html_url"]
