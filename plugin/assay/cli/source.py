from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key, read_text


@command("source", "add", help="Store an immutable source (document, observation, interview answer, ...)",
         args=[PROJECT_ARG, arg("--kind", required=True), arg("--title", required=True),
               arg("--origin", required=True), arg("--content-file", required=True), arg("--agent-run", help="the agent run this record comes from (subagents only)")])
def add(args):
    if args.kind == "tm_snapshot":
        from assay.errors import Invalid

        raise Invalid("a tm_snapshot is what the test-management tool answered: only assay tm import writes one")
    src = backend().add_source(project_key(args), args.kind, args.title, read_text(args.content_file), args.origin,
                                  agent_run_id=args.agent_run)
    return {"source": src.to_dict()}


@command("source", "show", help="Show a source verbatim", args=[arg("id")])
def show(args):
    return {"source": backend().get_source(args.id).to_dict()}


@command("kb", "search", help="Full-text search over sources and current knowledge",
         args=[arg("query"), PROJECT_ARG, arg("--limit", type=int, default=20)])
def search(args):
    return {"hits": [h.to_dict() for h in backend().search(project_key(args), args.query, args.limit)]}


@command("source", "find", help="Find sources by exact origin, oldest first (e.g. code-analysis:KEY); the last one is the newest",
         args=[PROJECT_ARG, arg("--origin", required=True)])
def find(args):
    return {"sources": [s.to_dict() for s in backend().find_sources(project_key(args), args.origin)]}
