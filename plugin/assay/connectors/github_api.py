"""Shared GitHub REST plumbing: one authenticated client, error rules that never leak the token, pagination."""
from __future__ import annotations

from collections.abc import Iterator

import httpx

from assay.errors import Unavailable


class GitHubAPI:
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

    def _paged(self, url: str, params: dict | None = None) -> Iterator[dict]:
        params = {"per_page": 100, **(params or {})}
        while url:
            response = self._send("GET", url, params=params)
            yield from response.json()
            url = response.links.get("next", {}).get("url")
            params = None
