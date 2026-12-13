"""Apps of a project (assay app list/add/set/remove). Shared with the team: written to the project's settings."""
import copy

from assay import apps, config
from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key
from assay.errors import Invalid, NotFound


def _row(settings: dict, name: str, entry: dict) -> dict:
    return {"name": name, **entry, "effective_driver": apps.effective_driver(config.load(), settings, name),
            "default": name == apps.default_app(settings)}


def _save(svc, key: str, base_version: int, found: dict):
    """The updated project: its settings, and settings_version for the next --base-version."""
    settings = copy.deepcopy(svc.get_project(key).settings or {})
    settings["apps"] = found
    return svc.update_project_settings(key, base_version, settings)


@command("app", "list", help="Apps of the project (without any set: one app, web)", args=[PROJECT_ARG])
def list_(args):
    settings = backend().get_project(project_key(args)).settings or {}
    return {"apps": [_row(settings, n, a) for n, a in apps.apps_of(settings).items()]}


@command("app", "add", help="Add an app (a web app or a desktop client) to the project",
         args=[arg("name"), arg("--kind", required=True, choices=list(apps.KINDS)), arg("--driver"),
               arg("--description", default=""), arg("--base-version", type=int, required=True), PROJECT_ARG])
def add(args):
    svc, key = backend(), project_key(args)
    found = apps.apps_of(svc.get_project(key).settings)
    if args.name in found:
        raise Invalid(f"the project already has an app {args.name}")
    found[args.name] = apps.validate_app(args.name, {"kind": args.kind, "driver": args.driver,
                                                     "description": args.description})
    project = _save(svc, key, args.base_version, found)
    return {"app": _row(project.settings, args.name, found[args.name]), "settings_version": project.settings_version}


@command("app", "set", help="Change an app's driver or description",
         args=[arg("name"), arg("--driver"), arg("--description"), arg("--base-version", type=int, required=True),
               PROJECT_ARG])
def set_(args):
    svc, key = backend(), project_key(args)
    found = apps.apps_of(svc.get_project(key).settings)
    if args.name not in found:
        raise NotFound(f"the project has no app {args.name}; known: {', '.join(found)}")
    entry = dict(found[args.name])
    if args.driver is not None:
        entry["driver"] = None if args.driver.lower() in ("none", "null", "") else args.driver
    if args.description is not None:
        entry["description"] = args.description
    found[args.name] = apps.validate_app(args.name, entry)
    project = _save(svc, key, args.base_version, found)
    return {"app": _row(project.settings, args.name, found[args.name]), "settings_version": project.settings_version}


@command("app", "remove", help="Remove an app (refused while test steps name it, and for the last app)",
         args=[arg("name"), arg("--base-version", type=int, required=True), PROJECT_ARG])
def remove(args):
    svc, key = backend(), project_key(args)
    found = apps.apps_of(svc.get_project(key).settings)
    if args.name not in found:
        raise NotFound(f"the project has no app {args.name}")
    if len(found) == 1:
        raise Invalid("a project keeps at least one app")
    if args.name == apps.default_app({"apps": found}):
        raise Invalid(f"{args.name} is the default app: steps without an app act on it and each environment's url is "
                      "its address, so it cannot be removed")
    using = apps.tests_using_app(svc, key, args.name)
    if using:
        more = f" and {len(using) - 5} more" if len(using) > 5 else ""
        raise Invalid(f"test steps still act on {args.name}: {', '.join(using[:5])}{more}", code="app_in_use")
    del found[args.name]
    project = _save(svc, key, args.base_version, found)
    return {"removed": args.name, "settings_version": project.settings_version}
