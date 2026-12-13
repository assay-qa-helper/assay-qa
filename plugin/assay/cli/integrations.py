import json
from pathlib import Path

from assay import integrations
from assay.cli import arg, command
from assay.errors import Invalid

CATEGORY = arg("--category", default="test_management", help="integration category (test_management or trackers)")


def _json(text: str, what: str):
    try:
        return json.loads(text)
    except ValueError:
        raise Invalid(f"{what} must be valid JSON") from None


def _tools_file(path: str, whole_objects: bool = False) -> tuple[list[str], dict]:
    """Tool names and schemas from a JSON list of names or {name, inputSchema[, annotations]} objects (or an object
    with such a `tools` list). A schema is the input schema, or (whole_objects) the tool object itself."""
    try:
        data = _json(Path(path).read_text(encoding="utf-8"), "the tools file")
    except OSError as exc:
        raise Invalid(f"cannot read {path}: {exc.strerror}") from None
    if isinstance(data, dict):
        data = data.get("tools")
    if not isinstance(data, list):
        raise Invalid("the tools file must hold a JSON list of tool names (or {name, inputSchema} objects)")
    names, schemas = [], {}
    for item in data:
        if isinstance(item, str):
            names.append(item)
        elif isinstance(item, dict) and isinstance(item.get("name"), str):
            names.append(item["name"])
            if whole_objects:
                schemas[item["name"]] = item
            else:
                schema = item.get("inputSchema") or item.get("input_schema")
                if schema:
                    schemas[item["name"]] = schema
        else:
            raise Invalid("each tool is a name or an object with a name")
    return names, schemas


@command("integrations", "detect", help="List the known MCP servers configured in Claude Code, with their capabilities",
         args=[CATEGORY])
def detect(args):
    return {"category": args.category, "servers": integrations.detect(args.category)}


@command("integrations", "map-other",
         help="Propose how an unlisted MCP server's tools map to the contract (--tools-file: JSON list of tool names "
              "or {name, inputSchema} objects; for trackers also their annotations)",
         args=[CATEGORY, arg("--server", required=True), arg("--tools-file", required=True)])
def map_other(args):
    names, schemas = _tools_file(args.tools_file, whole_objects=args.category == "trackers")
    return integrations.map_other(args.category, args.server, names, schemas)


@command("integrations", "compare",
         help="Compare a connected server's tool names with the catalog entry's verified map (--tools-file: JSON "
              "list of tool names or {name, ...} objects); a difference means mapping it the Other way",
         args=[CATEGORY, arg("--server", required=True, help="the catalog server id, e.g. azure-devops-mcp"),
               arg("--tools-file", required=True)])
def compare(args):
    names, _schemas = _tools_file(args.tools_file)
    return integrations.compare_tools(args.category, args.server, names)


@command("integrations", "save-custom",
         help="Save an approved Other-server mapping in the local Assay config (never in the shared project)",
         args=[CATEGORY, arg("--tool", required=True,
                             help="the tool it serves: xray-cloud, testrail, allure-testops or a tool outside the catalog (qase); for trackers "
                                  "azure (the trackers with a catalog map; Jira and YouTrack keep their own rules)"),
               arg("--server", required=True), arg("--mapping", required=True, help="JSON {operation: tool name}"),
               arg("--read-tools", default="[]", help="JSON list of tools that only read"),
               arg("--unverified", default="[]", help="JSON list of mapped operations that are not verified"),
               arg("--verified", default="[]",
                   help="JSON list of evidence operations (upload_results_file, attach_evidence) whose schema was "
                        "confirmed to take a file path; evidence operations are unverified otherwise"),
               arg("--read-actions", default="{}", help="trackers: JSON {tool: [actions that only read]}"),
               arg("--key-args", default="{}", help="trackers: JSON {tool: [work item id argument paths]}"),
               arg("--create-tools", default="{}",
                   help="trackers: JSON {tool: [creating actions]} ([] for every action)"),
               arg("--scope-tools", default="[]", help="trackers: JSON list of writes that are not tracker writes"),
               arg("--tools-file", help="trackers: the server's tool list (as for compare); refused when it matches "
                                        "a verified map, which needs no custom mapping")])
def save_custom(args):
    mapping, reads, unverified, verified = (_json(args.mapping, "--mapping"), _json(args.read_tools, "--read-tools"),
                                            _json(args.unverified, "--unverified"), _json(args.verified, "--verified"))
    if (not isinstance(mapping, dict) or not isinstance(reads, list) or not isinstance(unverified, list)
            or not isinstance(verified, list)):
        raise Invalid("--mapping is a JSON object; --read-tools, --unverified and --verified are JSON lists")
    read_actions, key_args, create_tools, scope_tools = (
        _json(args.read_actions, "--read-actions"), _json(args.key_args, "--key-args"),
        _json(args.create_tools, "--create-tools"), _json(args.scope_tools, "--scope-tools"))
    if (not isinstance(read_actions, dict) or not isinstance(key_args, dict) or not isinstance(create_tools, dict)
            or not isinstance(scope_tools, list)):
        raise Invalid("--read-actions, --key-args and --create-tools are JSON objects; --scope-tools is a JSON list")
    offered = _tools_file(args.tools_file)[0] if args.tools_file else None
    return {"saved": integrations.save_custom(args.category, args.tool, args.server, mapping, reads, unverified,
                                              verified, read_actions=read_actions, key_args=key_args,
                                              create_tools=create_tools, scope_tools=scope_tools,
                                              offered_tools=offered),
            "where": "local Assay config (integrations.custom)"}
