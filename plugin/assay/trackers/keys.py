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


# ASCII digits only ([0-9], not \d: \d also reads other scripts' digits); ids are kept as az and the REST API read
# them, as an integer (04521 is 4521).
_AZ_REF_RE = re.compile(r"(?<![\w#&/])(?:AB)?#([0-9]{1,9})(?!\w)", re.I)
_AZ_AT_START_RE = re.compile(r"(?:AB)?#([0-9]{1,9})(?!\w)", re.I)
_AZ_PARSE_RE = re.compile(r"(?:AB#|#)?([0-9]{1,9})", re.I)
_AZ_BARE_RE = re.compile(r"(?:(?:story|item|bug|work item|analy[sz]e|groom|test|review)\s+#?)?([0-9]{1,9})", re.I)
_AZ_WORKITEM_RE = re.compile(r"/_workitems/edit/([0-9]+)(?=[/?#]|$)")
_AZ_CLI_RE = re.compile(r"\baz\s+boards\s+work-item\s+(?:update|show|delete|relation\s+(?:add|remove|show))\b"
                        r"[^|;&\n]*?\s--id(?:=|\s+)[\"']?([0-9]{1,9})\b")
_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")


def _az_id(digits: str) -> str:
    """A work item id as az and the REST API read it: the integer (04521 is 4521)."""
    return str(int(digits))


class AzureKeys:
    """Azure Boards work items: numeric ids, written #4521 or AB#4521, stored as the digits (no leading zeros)."""

    def find(self, text: str, ctx: KeyContext = KeyContext()) -> list[KeyMatch]:
        out: list[KeyMatch] = []
        for m in _AZ_REF_RE.finditer(text):
            out.append(KeyMatch(m.start(), m.group(), _az_id(m.group(1))))
        for m in _URL_RE.finditer(text):
            key = self.from_url(m.group().rstrip(".,;:"))
            if key:
                out.append(KeyMatch(m.start(), m.group(), key))
        if ctx.kind == "prompt" and not out:
            bare = _AZ_BARE_RE.fullmatch(text.strip())
            if bare:
                out.append(KeyMatch(text.find(bare.group(1)), bare.group(1), _az_id(bare.group(1))))
        assay = [a.span() for a in ASSAY_KEY_RE.finditer(text)]
        out = [k for k in out if not any(s <= k.start < e for s, e in assay)]
        return sorted(out, key=lambda k: k.start)

    def at_start(self, text: str) -> str | None:
        m = _AZ_AT_START_RE.match(text.strip())
        return _az_id(m.group(1)) if m else None

    def parse(self, raw: str, ctx: KeyContext = KeyContext()) -> str | None:
        s = raw.strip()
        if re.match(r"https?://", s, re.I):
            return self.from_url(s)
        m = _AZ_PARSE_RE.fullmatch(s)
        return _az_id(m.group(1)) if m else None

    def display(self, key: str) -> str:
        return "#" + key

    def url(self, base_url: str, key: str) -> str:
        from assay.vendors.azure import org_url  # local: the hook imports this module without httpx

        return org_url(base_url) + "/_workitems/edit/" + quote(key, safe="")

    def from_url(self, url: str) -> str | None:
        m = _AZ_WORKITEM_RE.search(url)
        return _az_id(m.group(1)) if m else None

    def branch_pattern(self, key: str) -> re.Pattern:
        """AB#4521, or 4521 as a whole segment or token bounded by / _ - (feature/4521-login, not feature/45210)."""
        n = re.escape(key)
        return re.compile(rf"(?<![\w#])AB#{n}(?!\d)|(?<![^/_\-]){n}(?![^/_\-])", re.I)

    def commit_needle(self, key: str) -> str:
        return "#" + key

    def commit_pattern(self, key: str, repo_host: str | None = None, repo: str | None = None) -> re.Pattern:
        """AB#n always; a plain #n only in an Azure Repos repository (elsewhere #n is that host's own issue)."""
        n = re.escape(key)
        if repo_host == "azure":
            return re.compile(rf"(?<![\w&/])(?:AB)?#{n}(?!\d)", re.I)
        return re.compile(rf"(?<![A-Za-z0-9])AB#{n}(?!\d)", re.I)

    def cli_key(self, command: str, ctx: KeyContext = KeyContext()) -> str | None:
        m = _AZ_CLI_RE.search(command)
        return _az_id(m.group(1)) if m else None


def slug(key: str) -> str:
    """A key as a safe file or folder name."""
    return re.sub(r"[^A-Za-z0-9_-]+", "-", key).strip("-")
