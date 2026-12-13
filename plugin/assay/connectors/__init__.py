"""Tracker connectors and the story operations built on them."""
from __future__ import annotations

from assay import config, secrets, trackers
from assay.trackers.keys import KeyContext, KeyFormat
from assay.connectors.base import Issue, TrackerConnector
from assay.errors import Invalid, NotApproved, NotFound
from assay.models import Project, Source


def for_project(project: Project) -> TrackerConnector:
    from assay.trackers import active

    tracker = active.with_local(project.key, project.settings).get("tracker") or {}
    kind = tracker.get("type")
    if not kind:
        raise Invalid(f"project {project.key} has no tracker; set tracker.type, tracker.base_url and tracker.token_alias")
    if tracker.get("access") == "mcp":
        raise Invalid(f"project {project.key} reads its {kind} tracker through the tracker's MCP server, not a token: "
                      "read the story with the tracker's MCP tools, save it with `assay story snapshot KEY "
                      "--title T --url U --content-file F`, and write comments with the MCP tools after the "
                      "user approves (gate tracker_write)")
    ttype = trackers.get(kind)
    if not ttype.api:
        raise Invalid(f"{ttype.label} has no API connector in Assay; set tracker.access to mcp")
    base_url = tracker.get("base_url") or ttype.default_base_url  # gitlab.com for GitLab; None for the others
    if not base_url:
        raise Invalid(f"project {project.key}: set tracker.base_url")
    tracker = {**tracker, "base_url": base_url}
    alias = tracker.get("token_alias") or ttype.default_token_alias
    token = secrets.provider().get(alias)
    if not token:
        raise Invalid(f"no {ttype.label} token stored; set the token with: assay secret set {alias}")
    # bugs.type lives at the top level (settings.bugs); an older tracker.bugs is kept when there is none (R19)
    bugs = (project.settings or {}).get("bugs") or tracker.get("bugs")
    extra = {"project_key": project.key, "bugs": bugs} if kind in ("azure", "gitlab") else {}
    return ttype.make_connector({**tracker, "token_alias": alias, **extra}, token)


def key_format(project: Project) -> KeyFormat:
    """The issue key format of the project's tracker (the Jira/YouTrack format without a known tracker)."""
    from assay.trackers import active

    ttype = trackers.for_settings(project.settings)
    active.remember_settings(project.key, project.settings)
    return ttype.keys if ttype else trackers.DEFAULT_KEYS


def key_context(project: Project, kind: str = "text", repo: str | None = None,
                repo_host: str | None = None) -> KeyContext:
    """How keys are read for a project: `kind`, `repo` and the repo's code host from the caller, the default
    repository and the tracker URL from the project's tracker settings."""
    return trackers.context_for_settings(project.settings, kind, repo, repo_host)


def normalise_key(project: Project, raw: str, ctx: KeyContext | None = None) -> str:
    """The tracker issue key behind what the user typed; raises when it is not one."""
    ttype = trackers.for_settings(project.settings)
    if ttype is None:
        return raw.strip()
    raw = raw.strip()
    example = getattr(ttype.keys, "example", None)
    try:
        key = ttype.keys.parse(raw, ctx if ctx is not None else key_context(project))
    except Exception:  # a format that raises on user input: say what a key looks like
        raise Invalid(f"'{raw}' is not a {ttype.label} key (expected {example or 'PROJ-123'})") from None
    if key is None and getattr(ttype.keys, "passthrough_unparsed", False):
        return raw
    if key is None:
        hint = ""  # a format without an example keeps main's wording
        if example and getattr(ttype.keys, "path_keys", False):  # a short #n needs the project
            hint = f" (expected {example}, or #123 with tracker.default_repo set)"
        elif example:
            hint = f" (expected {example})"
        raise Invalid(f"{raw!r} is not a {ttype.label} issue key{hint}")
    return key


def fetch_story(svc, project: str, key: str, connector: TrackerConnector) -> tuple[Issue, Source]:
    issue = connector.fetch_issue(key)
    meta = {k: v for k, v in issue.to_dict().items() if k != "raw"}
    src = svc.add_source(project, "issue_snapshot", f"{issue.key}: {issue.title}", issue.snapshot_markdown(),
                         issue.url, meta)
    return issue, src


MAX_ARTICLES = 200


def fetch_articles(svc, project: str, article_id: str, connector, children: bool = False) -> dict:
    """Store tracker knowledge base articles as document sources; unchanged ones are not stored again."""
    import hashlib

    if not hasattr(connector, "fetch_article"):
        raise Invalid("this tracker connector cannot read knowledge base articles; export them and use assay kb ingest")
    ingested, unchanged, queue, seen = [], [], [article_id], set()
    while queue and len(seen) < MAX_ARTICLES:
        aid = queue.pop(0)
        if aid in seen:
            continue
        seen.add(aid)
        art = connector.fetch_article(aid)
        text = f"# {art['title']}\n\n{art['content']}".rstrip() + "\n"
        sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
        prior = [s for s in svc.find_sources(project, art["url"]) if s.metadata.get("sha256") == sha]
        if prior:
            src, bucket = prior[-1], unchanged
        else:
            src = svc.add_source(project, "document", art["title"], text, art["url"],
                                 {"sha256": sha, "article": art["id"]})
            bucket = ingested
        bucket.append({"article": art["id"], "source_id": str(src.id), "title": art["title"]})
        if children:
            queue.extend(art["children"])
    return {"ingested": ingested, "unchanged": unchanged, "truncated": bool(queue)}


def _require_gate(svc, key: str, project: str | None = None) -> None:
    try:
        gates = svc.gate_status(key, project, kind="story")
    except NotFound:
        gates = {}
    if "tracker_write" not in gates:
        raise NotApproved(f"writing to {key} needs the user's approval first: assay gate approve {key} tracker_write")


def post_comment(svc, key: str, text: str, connector: TrackerConnector, project: str | None = None) -> str:
    if not text.strip():
        raise Invalid("comment text is empty")
    _require_gate(svc, key, project)
    return connector.add_comment(key, text)


def add_tag(svc, key: str, tag: str, connector: TrackerConnector, project: str | None = None) -> None:
    _require_gate(svc, key, project)
    connector.add_tag(key, tag)


def issue_url(project: Project, key: str) -> str | None:
    """The web address of a tracker issue (no network): YouTrack /issue/KEY, Jira /browse/KEY. None without a
    tracker URL."""
    tracker = (project.settings or {}).get("tracker") or {}
    ttype = trackers.for_settings(project.settings)
    base = str(tracker.get("base_url") or (ttype.default_base_url if ttype else "") or "").rstrip("/")
    if not base or not key:
        return None
    fmt = ttype.keys if ttype else trackers.get("youtrack").keys  # no known tracker: the /issue/KEY form
    return fmt.url(base, key)


def summary_lookup(project: Project):
    """`key -> issue summary` for linking a tracker issue by hand. Any failure (no tracker, no token, no network, no
    such issue) raises, and the caller falls back to the key."""
    return lambda key: for_project(project).fetch_issue(key).title
