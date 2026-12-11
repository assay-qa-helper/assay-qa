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


@command("tm", "links", help="List the test-management links: Assay key to tool key, with published versions",
         args=[PROJECT_ARG, arg("--tool"), arg("--kind", choices=_KINDS), arg("--assay", help="the Assay key")])
def links(args):
    return {"links": backend().tm_links(project_key(args), args.tool, args.kind, args.assay)}
