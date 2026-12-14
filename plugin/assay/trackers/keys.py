"""Issue key formats: how a tracker's keys look in text, URLs and branch names."""
from __future__ import annotations

import re
import shlex
from urllib.parse import quote, unquote, urlsplit
from dataclasses import dataclass
from typing import Literal, Protocol

from assay.shell_forms import cli_name, command_words, join_continuations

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
    base_url: str | None = None  # the tracker's URL (tracker.base_url), for formats whose issue URLs name a host
    repo_host: str | None = None  # the code host of `repo` (kind "pr"): a short #n is that host's own item elsewhere


@dataclass(frozen=True)
class KeyMatch:
    start: int
    raw: str  # the text as written
    key: str  # the normalised key


class KeyFormat(Protocol):
    example: str  # what a key looks like, for messages

    def find(self, text: str, ctx: KeyContext = KeyContext()) -> list[KeyMatch]: ...
    def at_start(self, text: str) -> str | None: ...
    def parse(self, raw: str, ctx: KeyContext = KeyContext()) -> str | None: ...
    def display(self, key: str) -> str: ...
    def url(self, base_url: str, key: str) -> str: ...
    def from_url(self, url: str, ctx: KeyContext = KeyContext()) -> str | None: ...
    def branch_pattern(self, key: str) -> re.Pattern: ...
    def commit_needle(self, key: str) -> str: ...
    def commit_pattern(self, key: str, repo_host: str | None = None, repo: str | None = None) -> re.Pattern: ...
    def cli_key(self, command: str, ctx: KeyContext = KeyContext()) -> str | None: ...


class JiraStyleKeys:
    """PROJ-123 keys, as Jira and YouTrack write them."""

    passthrough_unparsed = True  # what parse() cannot read is passed on as typed, as before key formats existed
    example = "PROJ-123"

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

    def from_url(self, url: str, ctx: KeyContext = KeyContext()) -> str | None:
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

    example = "#1234"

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

    def from_url(self, url: str, ctx: KeyContext = KeyContext()) -> str | None:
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


# GitLab: a project path (two or more segments) and an issue number; ASCII digits only, as for Azure.
_GL_SEG = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
_GL_PATH = rf"{_GL_SEG}(?:/{_GL_SEG})+"
_GL_PATH_RE = re.compile(_GL_PATH)
_GL_KEY_RE = re.compile(rf"({_GL_PATH})#([0-9]{{1,9}})")
_GL_FIND_RE = re.compile(rf"(?<![\w./-])({_GL_PATH})#([0-9]{{1,9}})(?!\w)")
_GL_AT_START_RE = re.compile(rf"({_GL_PATH})#([0-9]{{1,9}})(?!\w)")
_GL_SHORT_RE = re.compile(r"(?<![\w#&/])#([0-9]{1,9})(?!\w)")
_GL_BARE_RE = re.compile(r"#?([0-9]{1,9})")
_GL_PROMPT_RE = re.compile(r"(?:(?:story|issue|bug|item|analy[sz]e|groom|test|review)\s+)?#?([0-9]{1,9})", re.I)
_GL_ISSUE_PATH_RE = re.compile(rf"/({_GL_PATH})/-/(?:issues|work_items)/([0-9]{{1,9}})/?")
_GL_FOREIGN_PATH_RE = re.compile(rf"/{_GL_PATH}/-/(?:merge_requests|epics)/[0-9]+/?")
_GL_GROUP_ITEM_RE = re.compile(rf"/groups/{_GL_SEG}(?:/{_GL_SEG})*/-/work_items/[0-9]+/?")
_GL_WRITE_VERBS = frozenset(("note", "comment", "update", "close", "reopen", "open", "delete", "del"))
# the glab issue|incident|work-items flags that take a value (-m is --message on note, --milestone on update; -F is
# --output on work-items: a value either way)
_GL_CLI_VALUE_FLAGS = frozenset(("-m", "--message", "-t", "--title", "-d", "--description", "-l", "--label", "-u",
                                 "--unlabel", "-a", "--assignee", "--milestone", "-w", "--weight", "--due-date",
                                 "--attach", "--description-file", "--estimate", "--spend", "--duedate", "--startdate",
                                 "--iteration", "--parent", "--status", "--jq", "-F", "--output", "-T", "--type"))
# the commands whose verbs write to an issue (`glab work-items` is GitLab's experimental command for the same items)
_GL_ISSUE_COMMANDS = ("issue", "incident", "work-items")
# glab api: the flags that take a value, and those among them that add a field or a body (a POST unless -X says)
_GL_API_VALUE_FLAGS = frozenset(("-X", "--method", "-f", "--raw-field", "-F", "--field", "--form", "--input", "-H",
                                 "--header", "--hostname", "--output", "--placeholder"))
_GL_API_BODY_FLAGS = frozenset(("-f", "--raw-field", "-F", "--field", "--form", "--input"))
_GL_API_ISSUE_RE = re.compile(r"projects/([^/]+)/issues(?:/([^/]+))?(?:/.*)?")
_GL_API_MUTATION_RE = re.compile(r"(?=.*mutation)(?=.*(?:workitem|issue|note))", re.I | re.S)
_GL_ENV_ASSIGN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
# a redirection (`2>&1`, `>/dev/null`, `>>log`, `<in`, `&>out`) and its target, where a word may start
_GL_REDIRECT_RE = re.compile(r"\d*(?:&>>|&>|>>|>&|<&|>\||<>|>|<)[ \t]*(?:[^\s;&|()<>'\"]+)?")


def _gl_strip_redirections(command: str) -> str:
    """The line with its redirections outside quotes blanked, so `close 12 2>&1` names issue 12 only (as the shell
    reads `12>x`, the digits right before the operator are a file descriptor, not a word)."""
    out, i, quote = [], 0, None
    while i < len(command):
        ch = command[i]
        if quote:
            if ch == "\\" and quote == '"' and i + 1 < len(command):
                out.append(command[i:i + 2])
                i += 2
                continue
            if ch == quote:
                quote = None
            out.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < len(command):
            out.append(command[i:i + 2])
            i += 2
            continue
        if ch in "'\"":
            quote = ch
            out.append(ch)
            i += 1
            continue
        at_word_start = i == 0 or command[i - 1] in " \t\n;&|()"
        m = _GL_REDIRECT_RE.match(command, i) if at_word_start else None
        if m and m.group() and not re.fullmatch(r"\d+", m.group()) and not re.fullmatch(r"&&?", m.group()):
            out.append(" ")
            i = m.end()
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _gl_segments(command: str):
    """The glab invocations of a shell line, each as its words after `glab` (split as the shell would, at `;`, `&`,
    `|` and newlines outside quotes); None when the line cannot be split (an unbalanced quote). A glab run after an
    environment assignment (`GITLAB_REPO=x glab …`) is given as None in the list: its project cannot be read."""
    segments = _gl_split(command)
    if segments is None:
        return None
    out = []
    for words in segments:
        at = next((i for i, w in enumerate(words) if cli_name(w) == "glab"), None)  # GLAB, glab.exe, /x/glab too
        if at is None:
            continue
        # an assignment can point glab elsewhere, and xargs adds words from its input: neither can be read
        unreadable = any(_GL_ENV_ASSIGN_RE.match(w) or cli_name(w) == "xargs" for w in words[:at])
        out.append(None if unreadable else words[at + 1:])
    return out


def _gl_glab_runs(command: str) -> int:
    """How many simple commands of the line the splitter sees running glab: glab is their command word (after
    assignments and wrappers), not an argument (`echo glab …`)."""
    return sum(any(cli_name(w) == "glab" for w in command_words(shlex.join(words)))
               for words in _gl_split(command) or [])


def _gl_split(command: str):
    """The simple commands of a shell line, each as its words (split as the shell would); None when the line cannot
    be split (an unbalanced quote)."""
    lex = shlex.shlex(_gl_strip_redirections(join_continuations(command)).replace("\n", ";"), posix=True,
                      punctuation_chars=";&|()<>")
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        tokens = list(lex)
    except ValueError:
        return None
    segments, current = [], []
    for tok in tokens + [";"]:
        if tok and set(tok) <= set(";&|()<>"):
            if current:
                segments.append(current)
            current = []
        else:
            current.append(tok)
    return segments


def _gl_mentions_write(words) -> bool:
    """Coarse, as the gate's pattern: `issue` or `incident`, then a write verb anywhere after it (or a glab run whose
    words cannot be read)."""
    if words is None:
        return True
    at = next((i for i, w in enumerate(words) if w in _GL_ISSUE_COMMANDS), None)
    return at is not None and any(w in _GL_WRITE_VERBS for w in words[at + 1:])


def _gl_parse(words):
    """(verb, repo flag values, issue arguments) of `glab [flags] issue|incident|work-items [flags] VERB [args]`, or
    None when the words are not that command or name a group's work item (`-g`/`--group`). Flags may come anywhere;
    the listed value flags take the next word; `--flag=v` is one word; any other flag takes no value; after `--` every
    word is an argument."""
    if words is None:
        return None
    repo_flags, positional = [], []
    i, plain = 0, False
    while i < len(words):
        tok = words[i]
        i += 1
        if plain or not tok.startswith("-") or tok == "-":
            positional.append(tok)
        elif tok == "--":
            plain = True
        elif tok in ("-g", "--group") or tok.startswith("--group=") or re.match(r"-g[^-]", tok):
            return None
        elif tok in ("-R", "--repo"):
            repo_flags.append(words[i] if i < len(words) else "")
            i += 1
        elif tok.startswith("--repo="):
            repo_flags.append(tok[len("--repo="):])
        elif tok.startswith("-R"):
            repo_flags.append(tok[2:].lstrip("="))  # -Rvalue (pflag's glued shorthand), -R=value
        elif tok in _GL_CLI_VALUE_FLAGS:
            i += 1
        # any other flag (and --flag=value) takes no further word
    if len(positional) < 2 or positional[0] not in _GL_ISSUE_COMMANDS:
        return None
    issues = [t for t in positional[2:] if re.match(r"https?://", t, re.I) or _GL_BARE_RE.fullmatch(t)]
    return positional[1], repo_flags, issues


def _gl_api_write(words):
    """What a `glab api` run does to issues: None when the words are not `glab api`; ("none", None, None) when the call
    writes to no issue (a read: no -X/--method and no field or body flag, or an explicit GET; a merge request,
    pipeline or other write); ("issue", project, iid) for a write under `projects/<project>/issues/<iid>` (project
    decoded, both as written); ("create", project, None) for a POST to `projects/<project>/issues`; ("unreadable",
    None, None) for a GraphQL mutation that names work items, issues or notes, or an issue endpoint it cannot read."""
    if words is None:
        return None
    method, body, positional, fields = None, False, [], []
    i, plain = 0, False
    while i < len(words):
        tok = words[i]
        i += 1
        if plain or not tok.startswith("-") or tok == "-":
            positional.append(tok)
            continue
        if tok == "--":
            plain = True
            continue
        if tok.startswith("--"):
            name, eq, value = tok.partition("=")
            flags = [(name, eq, value)]
        else:  # a short-flag cluster, as pflag reads it: -i, -iX, -XPOST, -X=PUT, -fbody=x, -if body=x
            flags = []
            for at in range(1, len(tok)):
                name = "-" + tok[at]
                if name in _GL_API_VALUE_FLAGS:  # takes the rest of the cluster, or else the next word
                    rest = tok[at + 1:]
                    flags.append((name, "=" if rest else "", rest[1:] if rest.startswith("=") else rest))
                    break
                flags.append((name, "", ""))
        for name, eq, value in flags:
            if name in _GL_API_VALUE_FLAGS and not eq:
                value = words[i] if i < len(words) else ""
                i += 1
            if name in ("-X", "--method"):
                method = value.upper()
            elif name in _GL_API_BODY_FLAGS:
                body = True
                fields.append(value)
    if not positional or positional[0] != "api":
        return None
    none = ("none", None, None)
    endpoint = positional[1] if len(positional) > 1 else ""
    if method is None:
        method = "POST" if body else "GET"
    if method not in ("POST", "PUT", "PATCH", "DELETE"):
        return none
    if re.fullmatch(r"/*(?:api/)?graphql/*", endpoint, re.I):
        return ("unreadable", None, None) if _GL_API_MUTATION_RE.match("\n".join(fields)) else none
    path = endpoint
    if re.match(r"https?://", path, re.I):
        try:
            path = urlsplit(path).path
        except ValueError:
            return ("unreadable", None, None)
    path = re.sub(r"^/*(?:api/v4/)?", "", path.split("?", 1)[0].split("#", 1)[0])
    m = _GL_API_ISSUE_RE.fullmatch(path)
    if not m:
        return none
    project = unquote(m.group(1))
    if m.group(2) is None:
        return ("create", project, None) if method == "POST" else ("unreadable", None, None)
    return ("issue", project, m.group(2))
_GL_IID_FIELDS = ("iid", "issue_iid", "work_item_iid", "noteable_iid")
_GL_PROJECT_FIELDS = ("project_id", "id", "project", "project_path")
_NEVER = re.compile(r"(?!)")


def _gitlab_root(url: str | None) -> str:
    """`assay.vendors.gitlab.instance_url`, kept here because the hook reads URLs without httpx (a test pins that
    the two agree)."""
    url = (url or "").strip()
    return url.rstrip("/") if url else "https://gitlab.com"


def _gl_key(path: str | None, number: str) -> str | None:
    """`group/project#n` with the path lower-cased and n as an integer; None when the path is not a project path."""
    if not path or not _GL_PATH_RE.fullmatch(path):
        return None
    return path.lower() + "#" + str(int(number))


def _gl_cli_repo(value: str) -> str | None:
    """A glab `-R` value as a project path: `group/project`, `HOST/group/project` (a dotted first segment of three or
    more is the host) or `https://host/group/project`; None when it is none of these."""
    scp = re.fullmatch(r"[\w.-]+@[\w.-]+:(?!//)(.+)", value)  # git@host:group/project.git
    if scp:
        value = scp.group(1).strip("/")
        value = value[:-4] if value.endswith(".git") else value
    elif re.match(r"(?:https?|ssh|git)://", value, re.I):
        try:
            value = urlsplit(value).path
        except ValueError:
            return None
        value = value.strip("/")
        value = value[:-4] if value.endswith(".git") else value
    else:
        segments = value.split("/")
        if len(segments) >= 3 and "." in segments[0]:
            value = "/".join(segments[1:])
    return value if _GL_PATH_RE.fullmatch(value) else None


def _gl_rest(url: str, ctx: KeyContext) -> str | None:
    """The URL's path after the tracker's root (host compared case-insensitively, scheme ignored), or None when the
    URL is not on the tracker's instance."""
    try:
        got, root = urlsplit(url.strip()), urlsplit(_gitlab_root(ctx.base_url))
    except ValueError:
        return None
    if got.scheme.lower() not in ("http", "https") or not got.netloc or got.netloc.lower() != root.netloc.lower():
        return None
    prefix = root.path.rstrip("/")
    if not got.path.startswith(prefix + "/"):
        return None
    return got.path[len(prefix):]


class GitLabKeys:
    """GitLab issues: `group/sub/project#n`, stored with the project path lower-cased and n without leading zeros. A
    short `#n` is read only where the project is known (a PR's repository, or tracker.default_repo)."""

    example = "group/project#123"
    path_keys = True  # a key holds the project path, so its URL does too
    unreadable_hint = "pass project_id as the project path (group/project), not its numeric ID"

    @staticmethod
    def _short_repo(ctx: KeyContext) -> str | None:
        return ctx.repo if ctx.kind == "pr" else ctx.default_repo

    def find(self, text: str, ctx: KeyContext = KeyContext()) -> list[KeyMatch]:
        urls = [(m.start(), m.end(), m.group()) for m in _URL_RE.finditer(text)]

        def in_url(i: int) -> bool:
            return any(s <= i < e for s, e, _ in urls)

        out: list[KeyMatch] = []
        for m in _GL_FIND_RE.finditer(text):
            key = _gl_key(m.group(1), m.group(2))
            if key and not in_url(m.start()):
                out.append(KeyMatch(m.start(), m.group(), key))
        for start, _, raw in urls:
            key = self.from_url(raw.rstrip(".,;:"), ctx)
            if key:
                out.append(KeyMatch(start, raw, key))
        if ctx.kind == "pr" and ctx.repo_host == "gitlab":  # #n on GitHub or Azure is that host's own item
            for m in _GL_SHORT_RE.finditer(text):
                key = _gl_key(ctx.repo, m.group(1))
                if key and not in_url(m.start()):
                    out.append(KeyMatch(m.start(), m.group(), key))
        elif ctx.kind == "prompt":
            stripped = text.strip()
            bare = _GL_PROMPT_RE.fullmatch(stripped)
            key = _gl_key(ctx.default_repo, bare.group(1)) if bare else None
            if key:
                offset = len(text) - len(text.lstrip())
                out.append(KeyMatch(offset + bare.start(1), bare.group(1), key))
        assay = [a.span() for a in ASSAY_KEY_RE.finditer(text)]
        out = [k for k in out if not any(s <= k.start < e for s, e in assay)]
        return sorted(out, key=lambda k: k.start)

    def at_start(self, text: str) -> str | None:
        m = _GL_AT_START_RE.match(text.strip())
        return _gl_key(m.group(1), m.group(2)) if m else None

    def parse(self, raw: str, ctx: KeyContext = KeyContext()) -> str | None:
        s = raw.strip()
        if re.match(r"https?://", s, re.I):
            return self.from_url(s, ctx)
        m = _GL_KEY_RE.fullmatch(s)
        if m:
            return _gl_key(m.group(1), m.group(2))
        m = _GL_BARE_RE.fullmatch(s)
        return _gl_key(self._short_repo(ctx), m.group(1)) if m else None

    def display(self, key: str) -> str:
        return key

    def url(self, base_url: str | None, key: str) -> str:
        from assay.vendors.gitlab import instance_url  # local: the hook imports this module without httpx

        path, _, n = key.rpartition("#")
        return (instance_url(base_url) + "/" + "/".join(quote(p, safe="") for p in path.split("/"))
                + "/-/issues/" + quote(n, safe=""))

    def from_url(self, url: str, ctx: KeyContext = KeyContext()) -> str | None:
        """An issue or work item URL on the tracker's instance -> its key; anything else (another host, a merge
        request, the pre-`/-/` form) -> None."""
        rest = _gl_rest(url, ctx)
        if not rest or rest.split("/")[1].lower() == "groups":  # /groups/... is a group's page (its work items are epics)
            return None
        m = _GL_ISSUE_PATH_RE.fullmatch(rest)
        return _gl_key(m.group(1), m.group(2)) if m else None

    def foreign_url(self, url: str, ctx: KeyContext = KeyContext()) -> bool:
        """True only for a URL on the tracker's instance that names something other than an issue: a merge request,
        an epic, or a project or group page."""
        rest = _gl_rest(url, ctx)
        if not rest:
            return False
        if _GL_FOREIGN_PATH_RE.fullmatch(rest) or _GL_GROUP_ITEM_RE.fullmatch(rest):
            return True
        segments = [s.lower() for s in rest.split("/") if s]
        return bool(segments) and not {"-", "issues", "work_items"} & set(segments)

    def key_project(self, key: str) -> str:
        """The project path of a key: `group/sub/project` of `group/sub/project#5`."""
        return key.rpartition("#")[0]

    def in_repo(self, key: str, remote: str) -> bool:
        return unquote(remote or "").lower() == self.key_project(key)

    def branch_pattern(self, key: str) -> re.Pattern:
        """GitLab's "create branch from issue" names: `12-fix-login` (not `112-x`, not `feature/12`)."""
        return re.compile(rf"^{re.escape(key.rpartition('#')[2])}-")

    def commit_needle(self, key: str) -> str:
        return "#" + key.rpartition("#")[2]

    def commit_pattern(self, key: str, repo_host: str | None = None, repo: str | None = None) -> re.Pattern:
        """`group/project#n` in any case, never #n0; a plain #n only in a commit of that project's own repository on
        GitLab (elsewhere #n is another project's issue). A text that is not a GitLab key matches nothing."""
        path, sep, n = key.rpartition("#")
        if not sep or not _GL_PATH_RE.fullmatch(path) or not re.fullmatch(r"[0-9]+", n):
            return _NEVER
        full = rf"(?<![\w./-]){re.escape(path)}#{n}(?![0-9])"
        if repo_host == "gitlab" and repo and self.in_repo(key, repo):
            return re.compile(rf"{full}|(?<![\w&/])#{n}(?![0-9])", re.I)
        return re.compile(full, re.I)

    def cli_key(self, command: str, ctx: KeyContext = KeyContext()) -> str | None:
        """The issue a `glab issue|incident|work-items note|update|close|reopen|delete <n>` command line writes to, in
        the project of `-R`/`--repo` or else tracker.default_repo; an issue URL in place of <n> is read as a URL. A
        `glab api` write to `projects/<group%2Fproject>/issues/<n>[/…]` names that issue (a numeric project ID or a
        `:fullpath`/`:id` placeholder names none). The line is split as the shell would (quoted values stay one word,
        continued lines are joined); flags may come anywhere after `glab`, which may be written `GLAB`, `glab.exe` or
        with a path. None unless exactly one glab issue write is in the line and it names exactly one issue (a line
        with no write, a `view`, gives the issue it shows the same way)."""
        segments = _gl_segments(command)
        if segments is None:  # an unbalanced quote: never guess
            return None
        if sum(cli_name(w) == "glab" for w in command_words(command)) > _gl_glab_runs(command):
            # a glab run the splitter cannot see (`gl$'a'b`, a Windows path): never another one's issue, nor a glab
            # word in another command's arguments (`echo glab issue view 12; gl$'a'b issue close 13`)
            return None
        writes = []  # ("api", what glab api does) or ("cli", the words of an issue command that may write)
        for s in segments:
            api = _gl_api_write(s)
            if api is not None:
                if api[0] != "none":  # an api read, or an api write to no issue, is not an issue write
                    writes.append(("api", api))
            elif _gl_mentions_write(s):
                writes.append(("cli", s))
        if len(writes) > 1:
            return None
        if writes and writes[0][0] == "api":
            what, project, iid = writes[0][1]
            if what != "issue" or not re.fullmatch(r"[0-9]{1,9}", iid):
                return None  # a create, a GraphQL mutation, a placeholder or anything else unreadable
            return _gl_key(project, iid)  # None for a numeric project ID or a :fullpath/:id placeholder
        parsed = _gl_parse(writes[0][1]) if writes else None
        if writes and (parsed is None or parsed[0] not in _GL_WRITE_VERBS):
            return None
        if not writes:  # no write anywhere: a single `glab issue view <n>`
            views = [p for p in (_gl_parse(s) for s in segments) if p and p[0] == "view"]
            if len(views) != 1:
                return None
            parsed = views[0]
        _verb, repo_flags, issues = parsed
        if len(issues) != 1:
            return None
        if re.match(r"https?://", issues[0], re.I):
            return self.from_url(issues[0], ctx)
        number = _GL_BARE_RE.fullmatch(issues[0])
        # a repo flag that cannot be read names no key: never the default repository in its place (the last one wins)
        repo = _gl_cli_repo(repo_flags[-1]) if repo_flags else ctx.default_repo
        return _gl_key(repo, number.group(1))

    def walk_keys(self, tool_input: dict, ctx: KeyContext = KeyContext(), text: bool = True) -> tuple[list[str], bool]:
        """The keys a tool input names (for tools no map describes) and whether it names an issue it cannot read: an
        issue iid with a numeric or missing project is unreadable; one beside a group_id alone names no issue.
        text=False reads only the iid-style arguments with their project, not keys in free text."""
        keys: list[str] = []
        unreadable = False
        iid = next((tool_input[f] for f in _GL_IID_FIELDS if tool_input.get(f) is not None), None)
        if iid is not None:
            number = str(iid) if isinstance(iid, (int, str)) and not isinstance(iid, bool) else ""
            project = next((tool_input[f] for f in _GL_PROJECT_FIELDS if tool_input.get(f) not in (None, "")), None)
            if not re.fullmatch(r"[0-9]{1,9}", number):
                unreadable = True
            elif project is None and tool_input.get("group_id") not in (None, ""):
                pass  # a group's work item: not a project issue
            else:
                path = project if project is not None else ctx.default_repo
                key = _gl_key(path, number) if isinstance(path, str) else None
                if key:
                    keys.append(key)
                else:
                    unreadable = True

        def strings(value):
            if isinstance(value, str):
                yield value
            elif isinstance(value, dict):
                for v in value.values():
                    yield from strings(v)
            elif isinstance(value, (list, tuple)):
                for v in value:
                    yield from strings(v)

        if text:
            for value in strings(tool_input):
                keys.extend(m.key for m in self.find(value, ctx))
        return list(dict.fromkeys(keys)), unreadable


def slug(key: str) -> str:
    """A key as a safe file or folder name."""
    return re.sub(r"[^A-Za-z0-9_-]+", "-", key).strip("-")
