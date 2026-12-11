"""The integration catalog: the MCP servers Assay knows for test-management tools and trackers.

The data lives in catalog.yml. A server maps contract operations to its own tool names; an operation it does not
map is not available through it."""
from __future__ import annotations

import copy
from functools import lru_cache
from pathlib import Path

from assay import _yaml
from assay.errors import Invalid

CONTRACTS: dict[str, tuple[str, ...]] = {
    "test_management": ("create_test", "update_test", "add_steps", "mark_obsolete", "create_set", "add_to_set",
                        "create_plan", "add_to_plan", "create_execution", "report_results", "upload_results_file",
                        "attach_evidence", "link_requirement", "list_projects"),
    "trackers": (),
}
_LEVELS = ("recommended", "known")


def _names(value, where: str, field: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise Invalid(f"{where}: {field} must be a list of tool names")
    return list(value)


def _server(category: str, tool: str, raw: dict) -> dict:
    where = f"integration catalog {category}/{tool}/{raw.get('id')}"
    contract = CONTRACTS[category]
    if raw.get("level") not in _LEVELS:
        raise Invalid(f"{where}: level must be recommended or known")
    if not raw.get("recognise") or not raw.get("install"):
        raise Invalid(f"{where}: needs recognise and install")
    tools = dict(raw.get("tools") or {})
    unknown = set(tools) - set(contract)
    if unknown:
        raise Invalid(f"{where}: operations not in the {category} contract: {sorted(unknown)}")
    unverified = set(raw.get("unverified") or ())
    if unverified - set(tools):
        raise Invalid(f"{where}: unverified operations must be mapped: {sorted(unverified - set(tools))}")
    write_tools = list(raw.get("write_tools") or ())
    if set(write_tools) - set(tools.values()):
        raise Invalid(f"{where}: write_tools must be mapped tools")
    other_write = _names(raw.get("other_write_tools"), where, "other_write_tools")
    read_tools = _names(raw.get("read_tools"), where, "read_tools")
    overlap = set(read_tools) & (set(write_tools) | set(other_write) | set(tools.values()))
    if overlap:
        raise Invalid(f"{where}: read_tools overlap write or mapped tools: {sorted(overlap)}")
    capabilities = {op: ({"unverified": True} if op in unverified else {}) for op in tools}
    return {
        "id": raw["id"], "label": raw.get("label") or raw["id"], "level": raw["level"],
        "official": bool(raw.get("official")), "install": raw["install"],
        "recognise": [str(r) for r in raw["recognise"]], "capabilities": capabilities, "tools": tools,
        "write_tools": write_tools, "other_write_tools": other_write,
        "read_tools": read_tools, "upload": dict(raw.get("upload") or {}),
        "limits": {"upload_bytes": (raw.get("limits") or {}).get("upload_bytes")},
    }


def catalog() -> dict:
    """The validated catalog: {category: {tool: {label, servers: [server, ...]}}} (a copy; change it freely)."""
    return copy.deepcopy(_catalog())


@lru_cache(maxsize=1)
def _catalog() -> dict:
    raw = _yaml.yaml.safe_load((Path(__file__).parent / "catalog.yml").read_text(encoding="utf-8")) or {}
    out: dict[str, dict] = {}
    for category in CONTRACTS:
        out[category] = {}
        for tool, spec in (raw.get(category) or {}).items():
            out[category][tool] = {
                "label": spec.get("label") or tool,
                "servers": [_server(category, tool, s) for s in spec.get("servers") or ()],
            }
    return out


def _category(category: str) -> dict:
    cat = _catalog().get(category)
    if cat is None:
        raise Invalid(f"unknown integration category '{category}' (known: {', '.join(CONTRACTS)})")
    return cat


def tools(category: str) -> dict[str, dict]:
    return copy.deepcopy(_category(category))


def servers(category: str, tool: str) -> list[dict]:
    spec = _category(category).get(tool)
    if spec is None:
        raise Invalid(f"unknown {category} tool '{tool}' (known: {', '.join(_category(category))})")
    return copy.deepcopy(spec["servers"])


def gated_servers(category: str) -> list[dict]:
    """Servers whose tools the publish gate guards: every tool is a write unless is_read_tool says otherwise.
    Only test-management servers are gated."""
    if category != "test_management":
        _category(category)
        return []
    return [s for spec in _catalog()[category].values() for s in copy.deepcopy(spec["servers"])]


def is_read_tool(category: str, server_id: str, tool_name: str) -> bool:
    """True only when the server lists the tool as a read; an unknown server or tool is not a read."""
    return any(tool_name in s["read_tools"] for spec in _category(category).values()
               for s in spec["servers"] if s["id"] == server_id)


def recognise_hints(category: str, tool: str) -> tuple[str, ...]:
    """Every recognise hint of every server of a tool, in catalog order, without repeats."""
    return tuple(dict.fromkeys(h for s in servers(category, tool) for h in s["recognise"]))


def match(category: str, configured: list[tuple[str, str]]) -> list[dict]:
    """The catalog servers found among configured MCP servers ((name, url or command) pairs)."""
    found = []
    for tool, spec in _category(category).items():
        for s in spec["servers"]:
            hints = [h.lower() for h in s["recognise"]]
            if any(h in f"{name} {where}".lower() for name, where in configured for h in hints):
                found.append({"tool": tool, "server_id": s["id"], "level": s["level"],
                              "capabilities": s["capabilities"]})
    return found
