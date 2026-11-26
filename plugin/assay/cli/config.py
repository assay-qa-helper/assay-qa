import sys

from assay import config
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
    config.set_secret(args.alias, value)
    return {"alias": args.alias}


@command("secret", "list", help="List stored secret aliases (never values)")
def secret_list(args):
    return {"aliases": config.secret_aliases()}
