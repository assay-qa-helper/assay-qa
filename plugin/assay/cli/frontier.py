from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key


@command("frontier", "add", help="Add a place to explore (a URL or a named state); outside the scope it is off_limits",
         args=[arg("exploration_id"), arg("locator"), arg("--title", default=""), arg("--area")])
def add(args):
    out = backend().add_frontier(args.exploration_id, args.locator, args.title, args.area)
    return {"entries": [e.to_dict() for e in out]}


@command("frontier", "claim", help="Claim the next places to explore for an approved exploration (--area: only in these "
                                   "areas and their sub-areas)",
         args=[arg("exploration_id"), arg("--limit", type=int, default=1), arg("--area", action="append", default=[])])
def claim(args):
    return {"entries": [e.to_dict() for e in backend().claim_frontier(args.exploration_id, args.limit,
                                                                      areas=args.area or None)]}


@command("frontier", "mark", help="Mark a claimed place explored, linking the observation sources recorded there",
         args=[arg("entry_id"), arg("--exploration", required=True), arg("--source", action="append", default=[])])
def mark(args):
    return {"entry": backend().mark_explored(args.entry_id, args.exploration, args.source).to_dict()}


@command("frontier", "exclude", help="Never explore this place again (user decision)",
         args=[arg("entry_id"), arg("--reason", required=True)])
def exclude(args):
    return {"entry": backend().exclude_frontier(args.entry_id, args.reason).to_dict()}


@command("frontier", "stale", help="Mark an area's explored places for re-exploration", args=[arg("area")])
def stale(args):
    return {"marked": backend().mark_area_stale(args.area)}


@command("frontier", "list", help="List places to explore with their status",
         args=[PROJECT_ARG, arg("--area"), arg("--status")])
def list_(args):
    return {"entries": [e.to_dict() for e in backend().list_frontier(project_key(args), args.area, args.status)]}
