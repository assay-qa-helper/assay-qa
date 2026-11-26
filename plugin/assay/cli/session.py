from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, coerce, project_key, set_dotted
from assay.errors import Invalid


@command("session", "init", help="Start (or return) the working session for a story",
         args=[arg("key"), PROJECT_ARG, arg("--flow", required=True), arg("--mode", required=True)])
def init(args):
    return {"session": backend().open_session(project_key(args), args.key, args.flow, args.mode).to_dict()}


@command("session", "show", help="Show a story's session and its approved gates", args=[arg("key")])
def show(args):
    svc = backend()
    s = svc.get_session(args.key)
    return {"session": s.to_dict(), "gates": {k: v.to_dict() for k, v in svc.gate_status(args.key).items()}}


@command("session", "set", help="Update session state: dotted.path=value pairs (value null deletes)",
         args=[arg("key"), arg("--base-version", type=int, required=True), arg("pairs", nargs="+")])
def set_(args):
    changes: dict = {}
    for pair in args.pairs:
        if "=" not in pair:
            raise Invalid(f"expected dotted.path=value, got '{pair}'")
        path, value = pair.split("=", 1)
        v = coerce(value)
        if v is None:
            # explicit delete marker survives set_dotted
            node = changes
            parts = path.split(".")
            for p in parts[:-1]:
                node = node.setdefault(p, {})
            node[parts[-1]] = None
        else:
            set_dotted(changes, path, v)
    return {"session": backend().update_session(args.key, args.base_version, changes).to_dict()}


@command("session", "list", help="Sessions updated in the last N days", args=[PROJECT_ARG, arg("--days", type=int, default=14)])
def list_(args):
    return {"sessions": [s.to_dict() for s in backend().list_sessions(project_key(args), args.days)]}


@command("gate", "approve", help="Record the user's approval of a gate (main session only)",
         args=[arg("key"), arg("gate"), arg("--note")])
def approve(args):
    return {"gate": backend().approve_gate(args.key, args.gate, args.note).to_dict()}


@command("gate", "status", help="Approved gates for a story", args=[arg("key")])
def status(args):
    return {"gates": {k: v.to_dict() for k, v in backend().gate_status(args.key).items()}}


@command("gate", "clear", help="Withdraw a gate approval", args=[arg("key"), arg("gate")])
def clear(args):
    return {"cleared": backend().clear_gate(args.key, args.gate)}
