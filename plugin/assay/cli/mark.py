from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key, read_text
from assay.errors import Invalid


@command("mark", "list", help="List pair marks (possible duplicates and contradictions); open ones by default",
         args=[PROJECT_ARG, arg("--label", choices=["possible_duplicate", "possible_contradiction"]),
               arg("--status", default="open", choices=["open", "dismissed", "closed"]),
               arg("--kind", choices=["knowledge", "test"])])
def list_(args):
    return {"marks": backend().list_pair_marks(project_key(args), args.label, args.status, args.kind)}


@command("mark", "show", help="Show one pair mark", args=[arg("id")])
def show(args):
    return {"mark": backend().show_pair_mark(args.id)}


@command("mark", "dismiss", help="Dismiss a mark: not the same, or no conflict; the pair is never raised again (user decision)",
         args=[arg("id"), arg("--note", required=True, help="why")])
def dismiss(args):
    return {"mark": backend().dismiss_pair_mark(args.id, args.note)}


@command("mark", "close", help="Close a mark that was dealt with by other means (user decision)",
         args=[arg("id"), arg("--note", required=True, help="what was done")])
def close(args):
    return {"mark": backend().close_pair_mark(args.id, args.note)}


@command("mark", "relabel", help="Relabel a mark as a possible contradiction, with the reason",
         args=[arg("id"), arg("--contradiction", action="store_true", required=True,
                              help="the pair conflicts rather than repeats"),
               arg("--reason", help="how the two conflict, quoting both rules"),
               arg("--reason-file", help="read the reason from a UTF-8 file instead (safe for quotes and $ signs)"),
               arg("--agent-run", help="agent run id (subagents only)")])
def relabel(args):
    if args.reason and args.reason_file:
        raise Invalid("give only one of --reason and --reason-file, not both")
    if not (args.reason or args.reason_file):
        raise Invalid("a reason is needed: --reason TEXT or --reason-file PATH")
    reason = read_text(args.reason_file) if args.reason_file else args.reason
    return {"mark": backend().relabel_pair_mark(args.id, reason, agent_run_id=args.agent_run)}


@command("mark", "add", help="Mark two items as possible duplicates (user decision)",
         args=[arg("kind", choices=["knowledge", "test"]), arg("a", help="knowledge item id, or test key"),
               arg("b", help="knowledge item id, or test key"), PROJECT_ARG,
               arg("--note", required=True, help="why they look alike")])
def add(args):
    return {"mark": backend().add_pair_mark(project_key(args), args.kind, args.a, args.b, args.note)}
