"""Machines: where this user's drivers and browsers run (local config only; how apps are reached is the user's
business, never the project's). Stage 1 stores and lists them; only `local` drives anything yet."""
import re

from assay import config
from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, project_key
from assay.errors import Invalid, NotFound

NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
NEEDS = {"playwright-server": "endpoint", "cdp": "endpoint", "docker": None, "screen": "host", "runner": "host"}
KINDS = tuple(NEEDS)


@command("machine", "list", help="Your machines (local config): `local` and those you added")
def list_(args):
    return {"machines": [{"name": "local", "kind": "local", "builtin": True}]
            + [{"name": n, **m, "builtin": False} for n, m in sorted(config.machines().items())]}


@command("machine", "add", help="Add a machine: a Playwright server or browser in a VM (playwright-server, cdp), a "
         "Docker image, a remote screen (screen) or a runner",
         args=[arg("name"), arg("--kind", required=True), arg("--endpoint"), arg("--image"), arg("--network"),
               arg("--port", type=int, help="docker: the host port of its Playwright server (default 3000)"),
               arg("--host"), arg("--via", choices=["rdp", "vnc"])])
def add(args):
    if not NAME_RE.match(args.name) or args.name == "local":
        raise Invalid("machine name: lower-case letters, digits, '-' or '_', starting with a letter; not 'local'")
    if args.kind not in KINDS:
        raise Invalid(f"machine kind must be one of {list(KINDS)}")
    if NEEDS[args.kind] and not getattr(args, NEEDS[args.kind]):
        raise Invalid(f"a {args.kind} machine needs --{NEEDS[args.kind]}")
    if args.name in config.machines():
        raise Invalid(f"you already have a machine {args.name}")
    entry = {"kind": args.kind, **{k: getattr(args, k) for k in ("endpoint", "image", "network", "port", "host", "via")
                                   if getattr(args, k)}}
    config.set_machine(args.name, entry)
    return {"machine": {"name": args.name, **entry}}


@command("machine", "remove", help="Remove one of your machines (refused while an app uses it)", args=[arg("name")])
def remove(args):
    if args.name not in config.machines():
        raise NotFound(f"you have no machine {args.name}" + (" (local is built in)" if args.name == "local" else ""))
    uses = [f"{p}/{e}/{a}" for p, e, a, m in config.machine_uses() if m == args.name]
    if uses:
        raise Invalid(f"{args.name} is in use for {', '.join(uses)}; assay machine use local --env E --app A first")
    config.set_machine(args.name, None)
    return {"removed": args.name}


@command("machine", "use", help="Run an app of an environment on one of your machines (local resets)",
         args=[arg("name"), arg("--env", required=True), arg("--app", required=True), PROJECT_ARG])
def use(args):
    if args.name != "local" and args.name not in config.machines():
        raise NotFound(f"you have no machine {args.name}; see assay machine list")
    key = project_key(args)
    config.set_machine_for(key, args.env, args.app, args.name)
    return {"project": key, "environment": args.env, "app": args.app, "machine": args.name}


def _docker_machine(name: str) -> dict:
    machine = config.machines().get(name)
    if not machine:
        raise NotFound(f"you have no machine {name}")
    if machine.get("kind") != "docker":
        raise Invalid(f"{name} is a {machine.get('kind')} machine; only docker machines are started and stopped by Assay")
    return machine


@command("machine", "start", help="Start a docker machine's Playwright server (browser open also starts it)",
         args=[arg("name")])
def start(args):
    from assay import browser_sessions
    return {"machine": args.name, "endpoint": browser_sessions.ensure_container(args.name, _docker_machine(args.name))}


@command("machine", "stop", help="Stop a docker machine's container", args=[arg("name")])
def stop(args):
    from assay import browser_sessions
    _docker_machine(args.name)
    browser_sessions.stop_container(args.name)
    return {"machine": args.name, "stopped": True}
