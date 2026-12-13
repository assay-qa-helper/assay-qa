"""The code-host registry: where pull requests live, how their references look and how they are read and commented on."""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Callable, Protocol
from urllib.parse import quote, unquote

from assay.errors import Invalid


@dataclass(frozen=True)
class PrRef:
    host: str
    repo: str
    number: int

    @property
    def canonical(self) -> str:
        return format_pr_ref(self.host, self.repo, self.number)


@dataclass
class PullRequest:
    number: int
    title: str
    body: str
    url: str
    state: str  # "OPEN" | "CLOSED" | "MERGED"
    draft: bool
    base_ref: str
    head_ref: str
    base_sha: str
    head_sha: str
    files: list[dict]  # {"path", "additions", "deletions"}
    commits: list[dict]  # {"oid", "messageHeadline"}

    def to_dict(self) -> dict:
        """The pull request under `gh pr view --json` key names."""
        return {"number": self.number, "title": self.title, "body": self.body, "url": self.url,
                "state": self.state, "isDraft": self.draft, "baseRefName": self.base_ref,
                "headRefName": self.head_ref, "baseRefOid": self.base_sha, "headRefOid": self.head_sha,
                "files": self.files, "commits": self.commits}


class CommentClient(Protocol):
    def find(self, pr: int, marker: str) -> dict | None: ...

    def edit(self, comment_id, body: str) -> str: ...

    def upsert(self, pr: int, body: str, marker: str) -> str: ...

    def commit_status(self, sha, state, context, description, target_url=None) -> bool: ...


class CodeHost(Protocol):
    name: str

    def pull_request(self, repo: str, number: int) -> PullRequest: ...

    def diff(self, repo: str, number: int) -> str: ...

    def search_pull_requests(self, repo: str, text: str) -> list[dict]: ...

    def upsert_comment(self, repo: str, number: int, body: str, marker: str) -> str: ...

    def comment_client(self, repo: str) -> CommentClient: ...


@dataclass(frozen=True)
class HostType:
    name: str
    label: str
    ref_sep: str
    token_env: tuple[str, ...]
    make: Callable[..., CodeHost]  # keyword arguments: token, api, transport, gh
    parse_url: Callable[[str], tuple[str, str, int] | None]  # -> (web_host, repo, number)


_REGISTRY: dict[str, HostType] = {}

_SHORT_REF = re.compile(r"^(?P<repo>[^\s#!]+/[^\s#!]+)(?P<sep>[#!])(?P<n>\d+)$")
_BANG_REF = re.compile(r"^(?P<repo>[^\s#/][^#/\n]*(?:/[^#/\n]+)+)!(?P<n>\d+)$")  # a part may hold spaces (raw names)


def pr_ref_part(name: str) -> str:
    """One path part of a repo in a `!` reference: percent-encoded, and idempotent (an encoded part is unchanged)."""
    return quote(unquote(name), safe="-._~")


def register(t: HostType) -> None:
    _REGISTRY[t.name] = t


def unregister(name: str) -> None:
    """Remove a host type (for tests that register a fake one)."""
    _REGISTRY.pop(name, None)


def names() -> list[str]:
    return list(_REGISTRY)


def get(name: str) -> HostType:
    t = _REGISTRY.get(name)
    if t is None:
        raise Invalid(f"unknown code host '{name}' (known: {', '.join(names())})")
    return t


def format_pr_ref(host: str, repo: str, number: int) -> str:
    return f"{repo}{get(host).ref_sep}{number}"


def parse_pr_ref(text: str, default_host: str = "github") -> PrRef:
    """A pull request URL of any registered host, or owner/name#n (GitHub: exactly two path parts) or
    owner/name!n, also group/sub/name!n (the default host, when that host writes references with `!`)."""
    text = (text or "").strip()
    for t in _REGISTRY.values():
        parsed = t.parse_url(text)
        if parsed:
            _web_host, repo, number = parsed
            return PrRef(t.name, repo, number)
    m = _SHORT_REF.match(text)
    if m and m["sep"] == "#":
        if m["repo"].count("/") == 1:  # GitHub repos are owner/name, never deeper
            return PrRef("github", m["repo"], int(m["n"]))
        raise Invalid("not a pull request reference: expected a PR URL or owner/name#n")
    bang = _BANG_REF.match(text)
    if bang:
        default = _REGISTRY.get(default_host)
        if default is not None and default.ref_sep == "!":
            # Split on the LAST `!`; a `!` inside a name travels as %21.
            repo = "/".join(pr_ref_part(p.strip()) for p in bang["repo"].split("/"))
            return PrRef(default.name, repo, int(bang["n"]))
    raise Invalid("not a pull request reference: expected a PR URL or owner/name#n")


def token_from_env(host: str, env: Mapping[str, str]) -> str | None:
    """The first non-empty token variable the host reads."""
    for var in get(host).token_env:
        if env.get(var):
            return env[var]
    return None


def host_connection(name: str, settings: dict | None) -> dict:
    """`make()` keyword arguments (api, token, bearer) for a non-GitHub host from a project's settings: the tracker's
    base URL, token alias and bearer flag when the tracker is the same vendor, else the `code_hosts.<name>` block.
    The token is the secret stored under that alias. {} when neither names a base URL."""
    from assay import secrets

    settings = settings or {}
    tracker = settings.get("tracker") if isinstance(settings.get("tracker"), dict) else {}
    same = tracker.get("type") == name
    block = tracker if same else ((settings.get("code_hosts") or {}).get(name) or {})
    if name == "gitlab":
        # A GitLab tracker (or code_hosts.gitlab block) needs no base_url: gitlab.com is the default instance.
        if not isinstance(block, dict) or not (same or block):
            return {}
        from assay.vendors.gitlab import instance_url

        alias = block.get("token_alias") or (name if same else None)
        return {"api": instance_url(block.get("base_url")), "token": secrets.provider().get(alias) if alias else None}
    if not isinstance(block, dict) or not block.get("base_url"):
        return {}
    api = str(block["base_url"]).rstrip("/")
    if name == "azure":
        from assay.vendors.azure import org_url

        api = org_url(api)
    alias = block.get("token_alias") or (name if same else None)
    return {"api": api, "token": secrets.provider().get(alias) if alias else None,
            "bearer": bool(block.get("bearer"))}


# Azure and GitLab first, so their URLs are tried before GitHub's.
from assay.code_hosts import azure  # noqa: E402,F401  (registers the Azure Repos host)
from assay.code_hosts import gitlab  # noqa: E402,F401  (registers the GitLab host)
from assay.code_hosts import github  # noqa: E402,F401  (registers the GitHub host)
