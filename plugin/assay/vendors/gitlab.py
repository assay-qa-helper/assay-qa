"""Shared GitLab REST (API v4) plumbing: one authenticated client, error rules that never leak the token, and
`x-next-page` pagination."""
from __future__ import annotations

from collections.abc import Iterator
from urllib.parse import quote, unquote, urlparse

import httpx

from assay.errors import NotFound, Unavailable

DEFAULT_URL = "https://gitlab.com"


def instance_url(url: str | None) -> str:
    """The instance root from a setting or a CI variable, without a trailing slash; a relative URL root is kept."""
    url = (url or "").strip()
    return url.rstrip("/") if url else DEFAULT_URL


def project_id(path: str) -> str:
    """A project path as GitLab's API wants it in a URL (`acme/sub/notes` -> `acme%2Fsub%2Fnotes`), encoded once."""
    return quote(unquote(path), safe="")


class GitLabAPI:
    def __init__(self, base_url: str | None, token: str, transport: httpx.BaseTransport | None = None):
        self.base_url = instance_url(base_url) + "/api/v4"
        self._client = httpx.Client(transport=transport, timeout=30, headers={"PRIVATE-TOKEN": token})

    def _url(self, path: str) -> str:
        if path.startswith(("http://", "https://")):
            return path
        return f"{self.base_url}/{path.lstrip('/')}"

    def _send(self, method: str, path: str, allow: tuple[int, ...] = (), need: str | None = None,
              **kwargs) -> httpx.Response:
        # Errors name the method, path and HTTP status only: never the request headers (the token).
        url = self._url(path)
        try:
            response = self._client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise Unavailable(f"GitLab is unreachable ({type(exc).__name__}) for {method} "
                              f"{urlparse(url).path}") from None
        status = response.status_code
        if status in allow or status < 400:
            return response
        if status in (401, 403):
            hint = need or "check the token's scopes (api)"
            raise Unavailable(f"GitLab refused the request ({status}): {hint}")
        if status == 404:
            raise NotFound(f"GitLab has no {response.request.url.path}")
        if status == 429:
            wait = response.headers.get("Retry-After")
            raise Unavailable(f"GitLab rate limit reached; retry after {wait if wait else 'a few'} s")
        raise Unavailable(f"GitLab returned HTTP {status} for {method} {response.request.url.path}")

    @staticmethod
    def _json(response: httpx.Response):
        try:
            return response.json()
        except ValueError:
            raise Unavailable(f"GitLab returned a non-JSON answer ({response.status_code})") from None

    def get(self, path: str, **params):
        return self._json(self._send("GET", path, params=params))

    def post(self, path: str, json=None, **kwargs):
        return self._json(self._send("POST", path, json=json, **kwargs))

    def put(self, path: str, json=None):
        return self._json(self._send("PUT", path, json=json))

    def paged(self, path: str, limit: int | None = None, **params) -> Iterator[dict]:
        params = {"per_page": 100, **params}
        count = 0
        while True:
            response = self._send("GET", path, params=params)
            for item in self._json(response):
                if limit is not None and count >= limit:
                    return
                yield item
                count += 1
            nxt = response.headers.get("x-next-page")
            if not nxt or (limit is not None and count >= limit):
                return
            params["page"] = nxt

    def raw(self, path: str, **params) -> bytes:
        return self._send("GET", path, params=params).content
