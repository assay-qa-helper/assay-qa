import json
from pathlib import Path

from assay import integrations
from assay.cli import arg, command
from assay.errors import Invalid

CATEGORY = arg("--category", default="test_management", help="integration category (test_management)")


def _json(text: str, what: str):
    try:
        return json.loads(text)
    except ValueError:
        raise Invalid(f"{what} must be valid JSON") from None


@command("integrations", "detect", help="List the known MCP servers configured in Claude Code, with their capabilities",
         args=[CATEGORY])
def detect(args):
    return {"category": args.category, "servers": integrations.detect(args.category)}


@command("integrations", "map-other",
         help="Propose how an unlisted MCP server's tools map to the contract (--tools-file: JSON list of tool names "
              "or {name, inputSchema} objects)",
         args=[CATEGORY, arg("--server", required=True), arg("--tools-file", required=True)])
def map_other(args):
    try:
        data = _json(Path(args.tools_file).read_text(encoding="utf-8"), "the tools file")
    except OSError as exc:
        raise Invalid(f"cannot read {args.tools_file}: {exc.strerror}") from None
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
            schema = item.get("inputSchema") or item.get("input_schema")
            if schema:
                schemas[item["name"]] = schema
        else:
            raise Invalid("each tool is a name or an object with a name")
    return integrations.map_other(args.category, args.server, names, schemas)


@command("integrations", "save-custom",
         help="Save an approved Other-server mapping in the local Assay config (never in the shared project)",
         args=[CATEGORY, arg("--tool", required=True, help="the catalog tool it serves: xray-cloud, testrail or allure-testops"),
               arg("--server", required=True), arg("--mapping", required=True, help="JSON {operation: tool name}"),
               arg("--read-tools", default="[]", help="JSON list of tools that only read"),
               arg("--unverified", default="[]", help="JSON list of mapped operations that are not verified"),
               arg("--verified", default="[]",
                   help="JSON list of evidence operations (upload_results_file, attach_evidence) whose schema was "
                        "confirmed to take a file path; evidence operations are unverified otherwise")])
def save_custom(args):
    mapping, reads, unverified, verified = (_json(args.mapping, "--mapping"), _json(args.read_tools, "--read-tools"),
                                            _json(args.unverified, "--unverified"), _json(args.verified, "--verified"))
    if (not isinstance(mapping, dict) or not isinstance(reads, list) or not isinstance(unverified, list)
            or not isinstance(verified, list)):
        raise Invalid("--mapping is a JSON object; --read-tools, --unverified and --verified are JSON lists")
    return {"saved": integrations.save_custom(args.category, args.tool, args.server, mapping, reads, unverified,
                                              verified),
            "where": "local Assay config (integrations.custom)"}
