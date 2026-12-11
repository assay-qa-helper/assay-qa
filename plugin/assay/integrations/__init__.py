"""The integration catalog: the MCP servers Assay knows for test-management tools and trackers.

The data lives in catalog.yml. A server maps contract operations to its own tool names; an operation it does not
map is not available through it."""
from __future__ import annotations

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
    if unverified - set(contract):
        raise Invalid(f"{where}: unverified operations not in the contract: {sorted(unverified - set(contract))}")
    write_tools = list(raw.get("write_tools") or ())
    if set(write_tools) - set(tools.values()):
        raise Invalid(f"{where}: write_tools must be mapped tools")
    capabilities = {op: ({"unverified": True} if op in unverified else {}) for op in tools}
    for op in unverified:
        capabilities[op] = {"unverified": True}
    return {
        "id": raw["id"], "label": raw.get("label") or raw["id"], "level": raw["level"],
        "official": bool(raw.get("official")), "install": raw["install"],
        "recognise": [str(r) for r in raw["recognise"]], "capabilities": capabilities, "tools": tools,
        "write_tools": write_tools, "other_write_tools": list(raw.get("other_write_tools") or ()),
        "read_tools": list(raw.get("read_tools") or ()), "upload": dict(raw.get("upload") or {}),
        "limits": {"upload_bytes": (raw.get("limits") or {}).get("upload_bytes")},
    }


@lru_cache(maxsize=1)
def catalog() -> dict:
    """The validated catalog: {category: {tool: {label, servers: [server, ...]}}}."""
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
    cat = catalog().get(category)
    if cat is None:
        raise Invalid(f"unknown integration category '{category}' (known: {', '.join(CONTRACTS)})")
    return cat


def tools(category: str) -> dict[str, dict]:
    return _category(category)


def servers(category: str, tool: str) -> list[dict]:
    spec = _category(category).get(tool)
    if spec is None:
        raise Invalid(f"unknown {category} tool '{tool}' (known: {', '.join(_category(category))})")
    return spec["servers"]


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
