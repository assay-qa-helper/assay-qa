from assay import config, connectors, repo_paths
from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key, read_text
from assay.errors import Invalid


def _ctx(args):
    """Backend, project key and connector; args.key (when the command has one) becomes the tracker's own key form."""
    svc = backend()
    key = project_key(args)
    project = svc.get_project(key)
    if getattr(args, "key", None) is not None:
        args.key = connectors.normalise_key(project, args.key)
    return svc, key, connectors.for_project(project)


def _repo_host(project, repo: str):
    """The code host of `repo`: the `host` of the project's code.repos entry with that remote (GitHub when the entry
    names none), else this CI run's host (ASSAY_CI=1), else None (unknown)."""
    import json
    import os
    from urllib.parse import unquote

    from assay import ci

    want = unquote(repo).strip().lower()
    for entry in (((project.settings or {}).get("code") or {}).get("repos") or {}).values():
        if isinstance(entry, dict) and unquote(str(entry.get("remote") or "")).strip().lower() == want:
            return entry.get("host") or "github"
    if os.environ.get("ASSAY_CI") == "1":
        try:
            state = json.loads(ci.state_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = None
        if isinstance(state, dict):
            return state.get("host") or "github"  # a GitHub run's state names no host
    return None


@command("story", "keys", help="Tracker issue keys found in a text file, in text order, with the form to write "
                                 "each in (display, e.g. #1234 for Azure Boards) and its web address (urls; null "
                                 "without a tracker URL)",
         args=[arg("--text-file", required=True), arg("--repo"),
               arg("--host", help="the code host of --repo (github, azure, gitlab); default: the host of the "
                                  "project's repository with that remote, else this CI run's host"),
               PROJECT_ARG])
def keys(args):
    svc = backend()
    project = svc.get_project(project_key(args))
    host = (getattr(args, "host", None) or _repo_host(project, args.repo)) if args.repo else None
    ctx = connectors.key_context(project, kind="pr" if args.repo else "text", repo=args.repo, repo_host=host)
    fmt = connectors.key_format(project)
    found = []
    for m in fmt.find(read_text(args.text_file), ctx):
        if m.key not in found:
            found.append(m.key)
    return {"keys": found, "display": [fmt.display(k) for k in found],
            "urls": [connectors.issue_url(project, k) for k in found]}


@command("story", "fetch", help="Fetch a story from the tracker and store a snapshot source",
         args=[arg("key"), PROJECT_ARG])
def fetch(args):
    svc, project, conn = _ctx(args)
    issue, src = connectors.fetch_story(svc, project, args.key, conn)
    data = issue.to_dict()
    data.pop("raw", None)
    return {"issue": data, "source_id": str(src.id)}


@command("story", "process",
         help="Azure Boards: the project's process and whether it has the Bug type (bugs.type Issue when not)",
         args=[PROJECT_ARG])
def process(args):
    _, _, conn = _ctx(args)
    if not (hasattr(conn, "process_name") and hasattr(conn, "has_type")):
        raise Invalid("only Azure Boards trackers have a process (Basic, Agile, Scrum, CMMI)")
    has_bug = conn.has_type("Bug")  # by the type, not the name: a process inherited from Basic has no Bug either
    return {"process": conn.process_name(), "has_bug_type": has_bug, "bugs_type": "Bug" if has_bug else "Issue"}


@command("story", "search", help="Search the tracker", args=[arg("query"), PROJECT_ARG, arg("--limit", type=int, default=20)])
def search(args):
    _, _, conn = _ctx(args)
    return {"issues": [i.to_dict() for i in conn.search(args.query, args.limit)]}


@command("story", "comment", help="Post a comment (needs gate tracker_write)",
         args=[arg("key"), PROJECT_ARG, arg("--body-file", required=True)])
def comment(args):
    svc, project, conn = _ctx(args)
    return {"comment_id": connectors.post_comment(svc, args.key, read_text(args.body_file), conn, project)}


@command("story", "tag", help="Tag a story (needs gate tracker_write)", args=[arg("key"), arg("tag"), PROJECT_ARG])
def tag(args):
    svc, project, conn = _ctx(args)
    connectors.add_tag(svc, args.key, args.tag, conn, project)
    return {"tagged": args.tag}


@command("story", "snapshot", help="Store a story read through the tracker's MCP server as a snapshot source",
         args=[arg("key"), arg("--title", required=True), arg("--url", required=True),
               arg("--content-file", required=True), PROJECT_ARG])
def snapshot(args):
    svc = backend()
    key = project_key(args)
    story_key = connectors.normalise_key(svc.get_project(key), args.key)
    src = svc.add_source(key, "issue_snapshot", args.title, read_text(args.content_file), args.url,
                         {"key": story_key, "via": "mcp"})
    return {"source_id": str(src.id)}


def _other_hosts(key: str, settings: dict, repos: dict) -> dict:
    """`make()` arguments for each non-GitHub code host the repos use, from the tracker (same vendor) or the
    `code_hosts.<host>` block, else this CI run's host URL and token."""
    from assay import ci, code_hosts
    from assay.trackers import active

    names = {(r or {}).get("host") for r in (repos or {}).values()} - {None, "github"}
    if not names:
        return {}
    local = active.with_local(key, settings)
    conns = {n: ci.with_run_host(n, code_hosts.host_connection(n, local)) for n in sorted(names)
             if n in code_hosts.names()}
    return {n: c for n, c in conns.items() if c.get("api")}


@command("story", "changes", help="Branches and pull requests of a story: tracker links, the story's branch/PR fields, "
                                    "and a search of the project's repos for the story key",
         args=[arg("key"), PROJECT_ARG, arg("--no-search", action="store_true", help="skip the repo search")])
def changes(args):
    from assay import branches

    svc = backend()
    key = project_key(args)
    project = svc.get_project(key)
    args.key = connectors.normalise_key(project, args.key)
    settings = project.settings or {}
    tracker = settings.get("tracker") or {}
    found, notes = [], []
    if tracker.get("access") == "mcp":
        notes.append("tracker read through MCP: read the story's branch and pull request fields and development "
                     "links with the tracker's MCP tools")
    elif tracker.get("type"):
        conn = connectors.for_project(project)
        if hasattr(conn, "linked_changes"):
            found += [dict(c, found_by=c.get("found_by", "tracker_vcs")) for c in conn.linked_changes(args.key)]
        if hasattr(conn, "field_changes"):
            found += conn.field_changes(args.key)
        if not (tracker.get("fields") or {}).get("branch") and not (tracker.get("fields") or {}).get("pull_request"):
            notes.append("no branch or pull request field configured (tracker.fields.branch, "
                         "tracker.fields.pull_request)")
    repos = repo_paths.effective_repos(settings, config.load())
    if args.no_search:
        pass
    elif repos:
        from assay.vendors.github import api_base, configured_web_host

        found += branches.search_repos(args.key, repos, keys=connectors.key_format(project),
                                       github_api=api_base(configured_web_host(settings)),
                                       hosts=_other_hosts(project.key, settings, repos))
    else:
        notes.append("no code repos configured, so no branch search (code.repos.<name>.path)")
    result = {"changes": found, "note": "; ".join(notes) or None,
              "candidates": "branches and pull requests found by name or by a field are candidates: confirm them "
                            "with the user before analysing"}
    if repos and not args.no_search:
        result["fetched"] = branches.fetch_times(repos)
    return result
