"""Shared GitHub REST plumbing: one authenticated client, error rules that never leak the token, pagination."""
from __future__ import annotations

from collections.abc import Iterator

import httpx

from assay.errors import Unavailable

_DEFAULT_API = "https://api.github.com"


def api_base(web_host: str | None) -> str:
    """The REST API base for a GitHub web host (github.com, or a GitHub Enterprise Server host)."""
    if web_host in (None, "github.com", "www.github.com"):
        return _DEFAULT_API
    return f"https://{web_host}/api/v3"


def configured_web_host(settings: dict | None) -> str | None:
    """The web host a project's `code_hosts.github.base_url` names (`https://api.github.com` means github.com;
    `https://<host>[/api/v3]` a GitHub Enterprise host), else None."""
    from urllib.parse import urlparse

    base_url = ((((settings or {}).get("code_hosts") or {}).get("github")) or {}).get("base_url")
    if not base_url:
        return None
    host = urlparse(base_url if "//" in base_url else f"https://{base_url}").netloc.lower()
    return "github.com" if host == "api.github.com" else (host or None)


def graphql_url(api: str) -> str:
    """The GraphQL endpoint that belongs to a REST API base."""
    api = api.rstrip("/")
    if api.endswith("/api/v3"):
        return api[: -len("/v3")] + "/graphql"
    return api + "/graphql"


class GitHubAPI:
    def __init__(self, token: str, repo: str, api: str = _DEFAULT_API,
                 transport: httpx.BaseTransport | None = None):
        self.repo = repo
        self.api = api.rstrip("/")
        self._client = httpx.Client(
            base_url=self.api, transport=transport, timeout=30,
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

    def graphql(self, query: str, variables: dict) -> dict:
        response = self._send("POST", graphql_url(self.api), json={"query": query, "variables": variables})
        try:
            body = response.json()
        except ValueError:
            raise Unavailable("GitHub GraphQL returned no data") from None
        if not isinstance(body, dict):
            raise Unavailable("GitHub GraphQL returned no data")
        if body.get("errors"):
            raise Unavailable("GitHub GraphQL returned errors")
        if body.get("data") is None:
            raise Unavailable("GitHub GraphQL returned no data")
        return body["data"]
