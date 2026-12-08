from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key
from assay.errors import Invalid


@command("ref", "add", help="Link two records: FROM REL TO, each kind:id[@version][#step] (ids or keys like ACME-T3)",
         args=[arg("from_"), arg("rel"), arg("to"), PROJECT_ARG, arg("--note")])
def add(args):
    svc, project = backend(), project_key(args)
    if args.from_.count(":") > 1:
        raise Invalid("the relation goes in REL, not on FROM")
    src, _ = svc.parse_ref(project, args.from_)
    dst, _ = svc.parse_ref(project, args.to)
    return {"ref": svc.add_ref(project, src, args.rel, dst, args.note)}


@command("ref", "list", help="Links of a record, from the refs table and the older link tables",
         args=[arg("kind"), arg("id"), PROJECT_ARG, arg("--direction", choices=["from", "to", "both"], default="both")])
def list_(args):
    svc, project = backend(), project_key(args)
    target, _ = svc.parse_ref(project, f"{args.kind}:{args.id}")
    out = {}
    if args.direction in ("from", "both"):
        out["from"] = svc.refs_from(target.kind, target.id)
    if args.direction in ("to", "both"):
        out["to"] = svc.refs_to(target.kind, target.id)
    return out


@command("ref", "check", help="List refs whose target no longer exists", args=[PROJECT_ARG])
def check(args):
    dangling = backend().dangling_refs(project_key(args))
    return {"dangling": dangling, "count": len(dangling)}
