import sys

from assay import config, secrets
from assay.cli import arg, command
from assay.errors import Invalid


@command("config", "show", help="Show the effective per-user configuration")
def show(args):
    return {"config": config.load()}


@command("config", "set", help="Set a per-user setting (e.g. user.name, browser_driver)",
         args=[arg("key"), arg("value")])
def set_(args):
    return {"config": config.set_value(args.key, args.value)}


@command("secret", "set", help="Store a secret under an alias; the value is read from stdin",
         args=[arg("alias")])
def secret_set(args):
    value = sys.stdin.readline().rstrip("\n")
    if not value:
        raise Invalid("no secret value on stdin")
    secrets.provider().set(args.alias, value)
    return {"alias": args.alias}


@command("secret", "list", help="List stored secret aliases (never values)")
def secret_list(args):
    return {"aliases": secrets.provider().aliases()}


@command("secret", "status", help="Show whether a secret is stored under an alias (never the value)",
         args=[arg("alias")])
def secret_status(args):
    present = secrets.provider().get(args.alias) is not None
    return {"alias": args.alias, "status": "present" if present else "missing"}


@command("secret", "forget", help="Delete the secret stored under an alias", args=[arg("alias")])
def secret_forget(args):
    prov = secrets.provider()
    existed = prov.get(args.alias) is not None
    prov.delete(args.alias)
    return {"alias": args.alias, "forgotten": existed}
