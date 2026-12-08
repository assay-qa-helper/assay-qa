from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key
from assay.service.credentials import DEFAULT_FIELDS


def _row(c) -> dict:
    d = c.to_dict()
    d["set_commands"] = [f"! assay secret set {c.alias}.{f}" for f in c.fields if not c.set_here[f]]
    return d


@command("credential", "add", help="Register a credential alias (metadata only; set values with `assay secret set`)",
         args=[arg("alias"), arg("--type", required=True, choices=list(DEFAULT_FIELDS)), arg("--description", default=""),
               arg("--purpose", default=""), arg("--field", action="append", dest="fields"), PROJECT_ARG])
def add(args):
    c = backend().add_credential(project_key(args), args.alias, args.type, args.description, args.purpose, args.fields)
    return {"credential": _row(c)}


@command("credential", "list", help="List credential aliases and which fields are set on this machine",
         args=[PROJECT_ARG])
def list_(args):
    return {"credentials": [_row(c) for c in backend().list_credentials(project_key(args))]}


@command("credential", "remove", help="Remove a credential alias (local secret values stay)",
         args=[arg("alias"), PROJECT_ARG])
def remove(args):
    backend().remove_credential(project_key(args), args.alias)
    return {"removed": args.alias}
