"""Shared Azure DevOps REST plumbing: one authenticated client, error rules that never leak the token,
continuation-token pagination, and the one table of API versions."""
from __future__ import annotations

from collections.abc import Iterator
from urllib.parse import urlparse

import httpx

from assay.errors import NotFound, Unavailable

# GA endpoints use "default"; preview endpoints carry their own pin.
API_VERSIONS = {"default": "7.0", "comments": "7.0-preview.3", "properties": "7.0-preview.1",
                "connection": "7.0-preview"}


def _parts(url: str):
    parsed = urlparse(url if "//" in url else f"https://{url}")
    return parsed, [p for p in parsed.path.split("/") if p]


def is_services(url: str) -> bool:
    """True for Azure DevOps Services (dev.azure.com and *.visualstudio.com), false for Server."""
    host = _parts(url)[0].netloc.lower().split(":")[0]
    return host == "dev.azure.com" or host.endswith(".visualstudio.com")


def org_url(url: str) -> str:
    """Normalise a URL under an organization (Services) or collection (Server) to the organization or collection URL."""
    parsed, parts = _parts(url)
    root = f"{parsed.scheme}://{parsed.netloc}"
    if is_services(url):
        if parsed.netloc.lower().split(":")[0] == "dev.azure.com":
            return f"{root}/{parts[0]}" if parts else root
        return root
    # Server: the path is [virtual dir/]collection[/project/_area/...]. Without a `_` segment the whole path is the
    # collection URL (System.CollectionUri, a pasted collection URL). With one, the `_` segment and what follows are
    # cut, then the project before it when at least two segments remain.
    area = next((i for i, part in enumerate(parts) if part.startswith("_")), None)
    head = list(parts) if area is None else list(parts[:area])
    if area is not None and len(head) >= 2:
        head = head[:-1]
    return root + "".join(f"/{p}" for p in head)


class AzureAPI:
    def __init__(self, base_url: str, token: str, bearer: bool = False,
                 transport: httpx.BaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        if bearer:
            auth = {"Authorization": f"Bearer {token}"}
            self._client = httpx.Client(transport=transport, timeout=30, headers=auth)
        else:
            self._client = httpx.Client(transport=transport, timeout=30, auth=httpx.BasicAuth("", token))

    def _url(self, path_or_url: str) -> str:
        if path_or_url.startswith(("http://", "https://")):
            return path_or_url
        return f"{self.base_url}/{path_or_url.lstrip('/')}"

    def _send(self, method: str, path_or_url: str, allow: tuple[int, ...] = (), api: str = "default",
              need: str | None = None, **kwargs) -> httpx.Response:
        # Errors name the method, path and HTTP status only: never the request headers (the token).
        url = self._url(path_or_url)
        params = {"api-version": API_VERSIONS[api], **(kwargs.pop("params", None) or {})}
        try:
            response = self._client.request(method, url, params=params, **kwargs)
        except httpx.HTTPError as exc:
            raise Unavailable(f"Azure DevOps is unreachable ({type(exc).__name__}) for {method} "
                              f"{urlparse(url).path}") from None
        status = response.status_code
        if status in allow or (status < 400 and status != 203 and not 300 <= status < 400):
            return response
        path = response.request.url.path
        # A 203 sign-in page or a 3xx redirect to the sign-in is Azure's usual answer to a bad or expired token.
        if status in (401, 403) or status == 203 or 300 <= status < 400:
            hint = need or "check the token's scopes"
            raise Unavailable(f"Azure DevOps refused the request ({status}): {hint}")
        if status == 404:
            raise NotFound(f"Azure DevOps has no {path}")
        raise Unavailable(f"Azure DevOps returned HTTP {status} for {method} {path}")

    def get(self, path: str, api: str = "default", need: str | None = None, **params) -> dict:
        return self._json(self._send("GET", path, api=api, need=need, params=params), need)

    @staticmethod
    def _json(response: httpx.Response, need: str | None) -> dict:
        try:
            body = response.json()
        except ValueError:
            # A 200 HTML page (the sign-in page) instead of JSON.
            hint = need or "check the token's scopes"
            raise Unavailable(f"Azure DevOps refused the request ({response.status_code}): {hint}") from None
        return body

    def paged(self, path: str, api: str = "default", need: str | None = None, **params) -> Iterator[dict]:
        params = dict(params)
        while True:
            response = self._send("GET", path, api=api, need=need, params=params)
            yield from self._json(response, need).get("value") or []
            token = response.headers.get("x-ms-continuationtoken")
            if not token:
                return
            params["continuationToken"] = token
