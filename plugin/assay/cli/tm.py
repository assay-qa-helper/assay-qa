from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key

_KINDS = ["test", "set", "plan", "execution"]


@command("tm", "link", help="Record which test-management tool key an Assay test, set, plan or execution was published as "
                            "(republishing updates the link; --version records a published test version)",
         args=[PROJECT_ARG, arg("--tool", required=True, help="integration tool name, e.g. xray, testrail"),
               arg("--kind", required=True, choices=_KINDS), arg("--assay", required=True, help="the Assay key"),
               arg("--tool-key", required=True, help="the key in the tool"),
               arg("--version", type=int, help="the test version published (tests only)")])
def link(args):
    return {"link": backend().tm_link(project_key(args), args.tool, args.kind, args.assay, args.tool_key, args.version)}


_FORMATS = {  # format -> (integration tool name of the links, default limit in MB, writer name)
    "xray-json": ("xray", 25, "write_xray_json"),  # the plugin's import tool takes up to 25 MB
    "testrail": ("testrail", 25, "write_testrail"),
    "allure": ("allure-testops", 25, "write_allure"),
}


@command("tm", "results", help="Write one execution as the results file of a test-management tool, with evidence "
                               "per policy; the MCP server uploads the file by path (evidence over the limit is "
                               "left out and named in the item's comment)",
         args=[arg("--execution", required=True, help="the Assay execution key"),
               arg("--format", required=True, choices=list(_FORMATS)),
               arg("--out", required=True, help="the file to write (a directory for allure)"),
               arg("--limit-mb", type=float, help="size limit in MB (default 25)")])
def results_cmd(args):
    from pathlib import Path

    from assay.tm import results

    tool, default_mb, writer = _FORMATS[args.format]
    svc = backend()
    items = results.collect(svc, args.execution, results.EVIDENCE_DEFAULT, tool=tool)
    limit = int((args.limit_mb if args.limit_mb is not None else default_mb) * 1024 * 1024)
    return getattr(results, writer)(items, Path(args.out), limit)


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
