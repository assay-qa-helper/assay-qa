"""Issue key formats: how a tracker's keys look in text, URLs and branch names."""
from __future__ import annotations

import re
from urllib.parse import quote
from dataclasses import dataclass
from typing import Literal, Protocol

# An Assay key (PROJ-T1, PROJ-W3, ...) is never a tracker key.
ASSAY_KEY_RE = re.compile(r"\b[A-Z][A-Z0-9]{1,15}-[TASPEBWD]\d+\b")

_STRICT_KEY_RE = re.compile(r"\b[A-Z][A-Z0-9]{1,15}-\d+\b")
_PERMISSIVE_KEY_RE = re.compile(r"[A-Z][A-Z0-9_]*-\d+")
_ISSUE_PATH_RE = re.compile(r"/(?:browse|issue)/([A-Z][A-Z0-9_]*-\d+)(?:/|$)")


@dataclass(frozen=True)
class KeyContext:
    kind: Literal["prompt", "pr", "text"] = "text"
    repo: str | None = None
    default_repo: str | None = None


@dataclass(frozen=True)
class KeyMatch:
    start: int
    raw: str  # the text as written
    key: str  # the normalised key


class KeyFormat(Protocol):
    def find(self, text: str, ctx: KeyContext = KeyContext()) -> list[KeyMatch]: ...
    def at_start(self, text: str) -> str | None: ...
    def parse(self, raw: str, ctx: KeyContext = KeyContext()) -> str | None: ...
    def display(self, key: str) -> str: ...
    def url(self, base_url: str, key: str) -> str: ...
    def from_url(self, url: str) -> str | None: ...
    def branch_pattern(self, key: str) -> re.Pattern: ...
    def commit_needle(self, key: str) -> str: ...
    def commit_pattern(self, key: str, repo_host: str | None = None, repo: str | None = None) -> re.Pattern: ...
    def cli_key(self, command: str, ctx: KeyContext = KeyContext()) -> str | None: ...


class JiraStyleKeys:
    """PROJ-123 keys, as Jira and YouTrack write them."""

    passthrough_unparsed = True  # what parse() cannot read is passed on as typed, as before key formats existed

    def __init__(self, url_template: str):
        self.url_template = url_template

    def find(self, text: str, ctx: KeyContext = KeyContext()) -> list[KeyMatch]:
        return [KeyMatch(m.start(), m.group(), m.group()) for m in _STRICT_KEY_RE.finditer(text)]

    def at_start(self, text: str) -> str | None:
        m = _STRICT_KEY_RE.match(text.strip())
        return m.group() if m else None

    def parse(self, raw: str, ctx: KeyContext = KeyContext()) -> str | None:
        return raw if _PERMISSIVE_KEY_RE.fullmatch(raw) else None

    def prefix(self, text: str) -> str | None:
        """The key a text starts with, read permissively (ACME-12) -> ACME-12, MY_PROJ-3abc -> MY_PROJ-3). Optional:
        formats without it are read with find() at the start, then parse()."""
        m = _PERMISSIVE_KEY_RE.match(text)
        return m.group() if m else None

    def display(self, key: str) -> str:
        return key

    def url(self, base_url: str, key: str) -> str:
        return base_url.rstrip("/") + self.url_template.format(key=quote(key, safe=""))

    def from_url(self, url: str) -> str | None:
        m = _ISSUE_PATH_RE.search(url)
        return m.group(1) if m else None

    def branch_pattern(self, key: str) -> re.Pattern:
        """ACME-12 also matches acme-12 and ACME_12, but not ACME-123 or XACME-12."""
        project, _, number = key.partition("-")
        return re.compile(rf"(?<![A-Za-z0-9]){re.escape(project)}[-_ ]?{re.escape(number)}(?![0-9])", re.I)

    def commit_needle(self, key: str) -> str:
        """A fixed string every message the pattern matches contains (searched with -i -F before the pattern)."""
        return key

    def commit_pattern(self, key: str, repo_host: str | None = None, repo: str | None = None) -> re.Pattern:
        """The key as a whole word, any case: BAD-12 matches bad-12, never BAD-123 or XBAD-12."""
        return re.compile(rf"(?<![A-Za-z0-9]){re.escape(key)}(?![A-Za-z0-9])", re.I)

    def cli_key(self, command: str, ctx: KeyContext = KeyContext()) -> str | None:
        found = self.find(command, ctx)
        return found[0].key if found else None


def slug(key: str) -> str:
    """A key as a safe file or folder name."""
    return re.sub(r"[^A-Za-z0-9_-]+", "-", key).strip("-")
