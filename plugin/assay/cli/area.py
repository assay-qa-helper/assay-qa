from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key


@command("area", "propose", help="Propose a feature area (a named part of the app)",
         args=[arg("name"), PROJECT_ARG, arg("--description", default=""), arg("--parent")])
def propose(args):
    return {"area": backend().propose_area(project_key(args), args.name, args.description, args.parent).to_dict()}


@command("area", "revise", help="New revision of an area (name, description, parent); a confirmed area becomes proposed",
         args=[arg("key"), arg("--base-version", type=int, required=True), arg("--name"), arg("--description"),
               arg("--parent")])
def revise(args):
    a = backend().revise_area(args.key, args.base_version, name=args.name, description=args.description,
                              parent=args.parent)
    return {"area": a.to_dict()}


@command("area", "confirm", help="Confirm a proposed area (user decision)",
         args=[arg("key"), arg("--base-version", type=int, required=True)])
def confirm(args):
    return {"area": backend().confirm_area(args.key, args.base_version).to_dict()}


@command("area", "policy", help="Set an area's action policy: look | submit_safe | all (user decision)",
         args=[arg("key"), arg("--policy", required=True), arg("--base-version", type=int, required=True)])
def policy(args):
    return {"area": backend().set_area_action_policy(args.key, args.base_version, args.policy).to_dict()}


@command("area", "show", help="Show an area", args=[arg("key")])
def show(args):
    return {"area": backend().get_area(args.key).to_dict()}


def _tree(areas):
    """Depth-first order, children under their parent, with `depth`; an area whose parent is hidden counts as a root."""
    by_parent: dict = {}
    keys = {a.key for a in areas}
    for a in areas:
        by_parent.setdefault(a.parent_key if a.parent_key in keys else None, []).append(a)
    out = []

    def walk(parent, depth):
        for a in by_parent.get(parent, []):
            out.append({**a.to_dict(), "parent": a.parent_key, "depth": depth})
            walk(a.key, depth + 1)
    walk(None, 0)
    return out


@command("area", "list", help="List areas (retired ones with --include-retired; --tree nests children under parents)",
         args=[PROJECT_ARG, arg("--status"), arg("--tree", action="store_true"),
               arg("--include-retired", action="store_true")])
def list_(args):
    areas = backend().list_areas(project_key(args), args.status, include_retired=args.include_retired)
    return {"areas": _tree(areas) if args.tree else [a.to_dict() for a in areas]}


@command("area", "retire", help="Retire an area with no live child areas; its tests stay in it",
         args=[arg("key"), arg("--base-version", type=int, required=True)])
def retire(args):
    return {"area": backend().retire_area(args.key, args.base_version).to_dict()}


@command("area", "merge", help="Merge an area into another: tests, pages, frontier and child areas move; the source retires",
         args=[arg("key"), arg("--into", required=True), arg("--base-version", type=int, required=True)])
def merge(args):
    return {"area": backend().merge_area(args.key, args.into, args.base_version).to_dict()}


@command("area", "suggest", help="Suggest that a test belongs in an area (existing key, or --new NAME); a person decides",
         args=[arg("test"), arg("area", nargs="?"), arg("--new", dest="new_name"), arg("--reason", required=True)])
def suggest(args):
    return {"suggestion": backend().suggest_area(args.test, args.area, args.new_name, args.reason).to_dict()}


@command("area", "suggestions", help="List area suggestions (default: open)",
         args=[PROJECT_ARG, arg("--status", default="open", choices=["open", "accepted", "dismissed", "all"])])
def suggestions(args):
    return {"suggestions": [s.to_dict() for s in backend().list_area_suggestions(project_key(args), args.status)]}


@command("area", "accept", help="Accept an area suggestion: adds the test to the area", args=[arg("id"), arg("--note")])
def accept(args):
    return {"suggestion": backend().accept_area_suggestion(args.id, args.note).to_dict()}


@command("area", "dismiss", help="Dismiss an area suggestion", args=[arg("id"), arg("--note")])
def dismiss(args):
    return {"suggestion": backend().dismiss_area_suggestion(args.id, args.note).to_dict()}
