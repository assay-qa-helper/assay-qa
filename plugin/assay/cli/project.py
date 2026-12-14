import copy

from assay import config, repo_paths
from assay.cli import arg, command
from assay.cli._common import backend, coerce, set_dotted


@command("project", "create", help="Create a project", args=[arg("key"), arg("--name", required=True)])
def create(args):
    project = backend().create_project(args.key, args.name, {})
    _remember_tracker(project)
    return {"project": project.to_dict()}


def _remember_tracker(project) -> None:
    """Keep the hooks' record of the project's tracker current. Never raises."""
    from assay.trackers import active

    active.remember_settings(project.key, project.settings)


@command("project", "show", help="Show a project (default: active project)", args=[arg("key", nargs="?")])
def show(args):
    key = args.key or config.load().get("active_project")
    svc = backend()
    if not key:
        return {"projects": [p.to_dict() for p in svc.list_projects()]}
    project = svc.get_project(key).to_dict()
    repos = repo_paths.effective_repos(project.get("settings") or {}, config.load())
    if repos:
        project["settings"] = {**project["settings"], "code": {**(project["settings"].get("code") or {}), "repos": repos}}
    return {"project": project}


@command("project", "list", help="List projects (archived ones only with --archived)",
         args=[arg("--archived", action="store_true", help="include archived projects")])
def list_(args):
    return {"projects": [p.to_dict() for p in backend().list_projects(include_archived=args.archived)]}


@command("project", "archive", help="Make a project read-only for everyone; reads and backup still work "
                                    "(user decision, main session only)",
         args=[arg("key"), arg("--note", required=True, help="why it is archived (shown in every refusal)")])
def archive(args):
    return {"project": backend().archive_project(args.key, args.note).to_dict()}


@command("project", "unarchive", help="Make an archived project writable again (user decision, main session only)",
         args=[arg("key")])
def unarchive(args):
    return {"project": backend().unarchive_project(args.key).to_dict()}


def _refuse_orphaning_links(svc, key: str, before: dict, after: dict) -> None:
    """Changing test_management.tool hides every link recorded under the old tool name; the next publish would create
    every test again. Refused while such links exist (`assay tm unlink` removes them first, if that is really meant)."""
    from assay.errors import Invalid

    old = ((before or {}).get("test_management") or {}).get("tool")
    new = ((after or {}).get("test_management") or {}).get("tool")
    if old and new != old:
        links = svc.tm_links(key, tool=old)
        if links:
            raise Invalid(f"{key} has {len(links)} test-management link(s) under the tool '{old}': changing "
                          f"test_management.tool to '{new}' would hide them and the next publish would create every "
                          f"item again. Keep '{old}' (setup on another machine reuses it).")


@command("project", "set", help="Set a project setting, e.g. tracker.base_url or browser_driver",
         args=[arg("key"), arg("path"), arg("value"), arg("--base-version", type=int, required=True)])
def set_(args):
    svc = backend()
    current = svc.get_project(args.key)
    if args.path == "agents" or args.path.startswith("agents."):
        from assay import agent_models

        agent_models.check_setting(args.path, coerce(args.value))
    value = coerce(args.value)
    if args.path == "exploration" or args.path.startswith("exploration."):
        from assay.service.exploration import check_slow_setting

        check_slow_setting(args.path, value)
    if args.path == "test_management" or args.path.startswith("test_management."):
        from assay.tm import settings as tm_settings

        value = tm_settings.coerce_value(args.path, args.value)
        tm_settings.check_setting(args.path, value, current.settings)
    settings = set_dotted(copy.deepcopy(current.settings), args.path, value)
    if args.path == "test_management" or args.path.startswith("test_management."):
        _refuse_orphaning_links(svc, args.key, current.settings, settings)
    project = svc.update_project_settings(args.key, args.base_version, settings)
    if args.path == "tracker" or args.path.startswith("tracker."):
        _remember_tracker(project)
    if args.path == "test_management" or args.path.startswith("test_management."):
        from assay import integrations

        integrations.remember_tm_server(project.settings)  # the publish gate knows this server from now on
    return {"project": project.to_dict()}


@command("project", "use", help="Make a project the active one", args=[arg("key")])
def use(args):
    project = backend().get_project(args.key)
    config.set_value("active_project", args.key)
    try:
        from assay import connectors

        connectors.key_format(project)  # remembers the project's tracker type for the hooks
    except Exception:  # noqa: BLE001  (a project without a tracker still works)
        pass
    from assay import integrations

    integrations.remember_tm_server(project.settings)  # the publish gate knows the project's server on this machine
    return {"active_project": args.key}


@command("project", "reset", help="Forget what exploration produced (areas, places visited, app-map knowledge, story-less "
                                  "tests and their runs). Without --yes it only shows what would be deleted.",
         args=[arg("key"), arg("--exploration", action="store_true", required=True),
               arg("--yes", action="store_true", help="really delete (user decision, main session only)")])
def reset(args):
    return backend().reset_project_exploration(args.key, confirm=args.yes)
