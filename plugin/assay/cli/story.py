from assay import connectors
from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key, read_text


def _ctx(args):
    svc = backend()
    key = project_key(args)
    return svc, key, connectors.for_project(svc.get_project(key))


@command("story", "fetch", help="Fetch a story from the tracker and store a snapshot source",
         args=[arg("key"), PROJECT_ARG])
def fetch(args):
    svc, project, conn = _ctx(args)
    issue, src = connectors.fetch_story(svc, project, args.key, conn)
    data = issue.to_dict()
    data.pop("raw", None)
    return {"issue": data, "source_id": str(src.id)}


@command("story", "search", help="Search the tracker", args=[arg("query"), PROJECT_ARG, arg("--limit", type=int, default=20)])
def search(args):
    _, _, conn = _ctx(args)
    return {"issues": [i.to_dict() for i in conn.search(args.query, args.limit)]}


@command("story", "comment", help="Post a comment (needs gate tracker_write)",
         args=[arg("key"), PROJECT_ARG, arg("--body-file", required=True)])
def comment(args):
    svc, _, conn = _ctx(args)
    return {"comment_id": connectors.post_comment(svc, args.key, read_text(args.body_file), conn)}


@command("story", "tag", help="Tag a story (needs gate tracker_write)", args=[arg("key"), arg("tag"), PROJECT_ARG])
def tag(args):
    svc, _, conn = _ctx(args)
    connectors.add_tag(svc, args.key, args.tag, conn)
    return {"tagged": args.tag}


@command("story", "snapshot", help="Store a story read through the tracker's MCP server as a snapshot source",
         args=[arg("key"), arg("--title", required=True), arg("--url", required=True),
               arg("--content-file", required=True), PROJECT_ARG])
def snapshot(args):
    svc = backend()
    src = svc.add_source(project_key(args), "issue_snapshot", args.title, read_text(args.content_file), args.url,
                         {"key": args.key, "via": "mcp"})
    return {"source_id": str(src.id)}


@command("story", "changes", help="Commits and pull requests the tracker links to a story (YouTrack VCS changes)",
         args=[arg("key"), PROJECT_ARG])
def changes(args):
    _, _, conn = _ctx(args)
    if not hasattr(conn, "linked_changes"):
        return {"changes": [], "note": "this tracker connector cannot list linked changes"}
    return {"changes": conn.linked_changes(args.key)}
