from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key

_KINDS = ["test", "set", "plan", "execution"]


@command("tm", "link", help="Record which test-management tool key an Assay test, set, plan or execution was published as "
                            "(republishing updates the link; --version records a published test version)",
         args=[PROJECT_ARG, arg("--tool", required=True, help="xray-cloud, testrail, allure-testops, or the project's own test_management.tool"),
               arg("--kind", required=True, choices=_KINDS), arg("--assay", required=True, help="the Assay key"),
               arg("--tool-key", required=True, help="the key in the tool"),
               arg("--version", type=int, help="the test version published (tests only)")])
def link(args):
    return {"link": backend().tm_link(project_key(args), args.tool, args.kind, args.assay, args.tool_key, args.version)}


@command("tm", "unlink", help="Remove a wrong test-management link and its published versions (main session only)",
         args=[PROJECT_ARG, arg("--tool", required=True, help="xray-cloud, testrail, allure-testops, or the project's own test_management.tool"),
               arg("--kind", required=True, choices=_KINDS), arg("--assay", required=True, help="the Assay key")])
def unlink(args):
    return {"unlinked": backend().tm_unlink(project_key(args), args.tool, args.kind, args.assay)}


_FORMATS = {  # format -> (integration tool name of the links, default limit in MB, writer name)
    "xray-json": ("xray-cloud", 25, "write_xray_json"),  # the plugin's import tool takes up to 25 MB
    "testrail": ("testrail", 25, "write_testrail"),
    "allure": ("allure-testops", 25, "write_allure"),
    # a tool outside the catalog: the tool is the project's test_management.tool, its statuses are required
    "generic": (None, 25, "write_generic"),
}


@command("tm", "results", help="Write one execution as the results file of a test-management tool, with evidence "
                               "per policy; the MCP server uploads the file by path (evidence over the limit is "
                               "left out and named in the item's comment)",
         args=[arg("--execution", required=True, help="the Assay execution key"),
               arg("--format", required=True, choices=list(_FORMATS)),
               arg("--out", required=True, help="the file to write (a directory for allure)"),
               arg("--limit-mb", type=float, help="size limit in MB (default 25)"),
               arg("--no-evidence", action="store_true",
                   help="statuses only: no evidence and no size notes (the server cannot upload files by path)")])
def results_cmd(args):
    from pathlib import Path

    from assay.errors import Invalid
    from assay.tm import results
    from assay.tm import settings as tm_settings

    tool, default_mb, writer = _FORMATS[args.format]
    svc = backend()
    setting = tm_settings.resolve(svc.get_project(svc.get_execution(args.execution).project_key).settings)
    policy, statuses = results.EVIDENCE_DEFAULT, None
    if tool is None:  # generic: whatever tool this project publishes to
        tool = (setting or {}).get("tool")
        if not tool:
            raise Invalid("format generic writes results for the project's test-management tool: set "
                          "test_management.tool first (assay project set KEY test_management.tool <name>)")
    if setting:
        if setting.get("tool") not in (None, tool):
            raise Invalid(f"format {args.format} writes {tool} results, but the project's test_management.tool is "
                          f"{setting['tool']}")
        policy, statuses = setting["evidence"], setting.get("statuses") or None
    if args.no_evidence:
        policy = {"passed": "none", "failed": "none", "video": "never"}
    items = results.collect(svc, args.execution, policy, tool=tool)
    limit = int((args.limit_mb if args.limit_mb is not None else default_mb) * 1024 * 1024)
    if writer == "write_generic":
        return results.write_generic(items, Path(args.out), limit, statuses or {}, tool=tool)
    return getattr(results, writer)(items, Path(args.out), limit, statuses=statuses)


@command("tm", "links", help="List the test-management links: Assay key to tool key, with published versions",
         args=[PROJECT_ARG, arg("--tool"), arg("--kind", choices=_KINDS), arg("--assay", help="the Assay key")])
def links(args):
    return {"links": backend().tm_links(project_key(args), args.tool, args.kind, args.assay)}


def _status(op):
    if op is None:
        return {"open": False}
    import time

    return {"open": True, "scope": op["scope"], "expires_at": op["expires_at"],
            "minutes_left": max(0, int((op["expires_at"] - time.time()) // 60))}


@command("tm", "approve", help="Open the publish operation: writes to a test-management MCP server are allowed for "
                               "30 minutes (or until `assay tm done`). Main session only, after the user said yes",
         args=[arg("--scope", required=True, help="what the user approved publishing"),
               arg("--minutes", type=int, default=30, help="how long it stays open (default 30)")])
def approve(args):
    from assay.tm import operation

    operation.open(args.scope, args.minutes)
    return _status(operation.current())


@command("tm", "done", help="Close the publish operation")
def done(args):
    from assay.tm import operation

    return {"open": False, "was_open": operation.close()}


@command("tm", "status", help="Is a publish operation open, for what, and for how long")
def status(args):
    from assay.tm import operation

    return _status(operation.current())


@command("tm", "reach", help="Can Assay read the project's test-management tool itself? direct: it starts the MCP "
                             "server and reads it in code; carried: an agent makes the read calls and hands the "
                             "answers over. No token is asked for either way",
         args=[PROJECT_ARG, arg("--tools", action="store_true", help="also list the server's tools and their inputs")])
def reach_(args):
    from assay.tm import reach

    return reach.reach(backend().get_project(project_key(args)).settings, with_tools=args.tools)


@command("tm", "sync-show", help="The project's sync configuration: direction, source of truth, on or off, status "
                                 "and folder mappings, and whether it was set up yet",
         args=[PROJECT_ARG])
def sync_show(args):
    from assay.tm import settings as tm_settings

    return {"sync": tm_settings.sync_config(backend().get_project(project_key(args)).settings)}


@command("tm", "sync-set", help="Change one sync setting (user decision; main session only), e.g. direction from_tool, "
                                "source_of_truth ask, enabled true, statuses.Deprecated obsolete, folders./Shop ACME-A1",
         args=[arg("path"), arg("value"), PROJECT_ARG])
def sync_set(args):
    import copy

    from assay.cli._common import set_dotted
    from assay.tm import settings as tm_settings

    svc, key = backend(), project_key(args)
    project = svc.get_project(key)
    path = f"test_management.sync.{args.path}"
    value = tm_settings.coerce_value(path, args.value)
    tm_settings.check_setting(path, value, project.settings)
    settings = set_dotted(copy.deepcopy(project.settings), path, value)
    updated = svc.update_project_settings(key, project.settings_version, settings)
    return {"sync": tm_settings.sync_config(updated.settings)}

