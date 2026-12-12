"""The integration catalog: the MCP servers Assay knows for test-management tools and trackers.

The data lives in catalog.yml. A server maps contract operations to its own tool names; an operation it does not
map is not available through it."""
from __future__ import annotations

import copy
import re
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
    # list_projects is the contract's one read operation: its tool may (and should) be a read tool, as in save_custom.
    mapped_writes = {t for op, t in tools.items() if op != "list_projects"}
    overlap = set(read_tools) & (set(write_tools) | set(other_write) | mapped_writes)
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


# --- detection, "Other" servers and the capability report ----------------------------------------------------------

def _tokens(name: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return [t for t in re.split(r"[^A-Za-z0-9]+", spaced.lower()) if t]


def _bare(name: str) -> str:
    """The tool's own name: `mcp__server__create_test` is `create_test`."""
    return name.rsplit("__", 1)[-1] if name.startswith("mcp__") else name


_CREATE = {"create", "add", "new", "make"}
_ANY_TEST = {"test", "tests", "case", "cases", "testcase", "testcases"}
_OTHER_THINGS = {"step", "steps", "set", "sets", "plan", "plans", "execution", "executions", "run", "runs", "cycle",
                 "result", "results", "folder", "suite", "suites", "requirement", "requirements"}
_DIRECTION = {"to", "into", "from", "in", "of"}
_RESULTS = {"result", "results", "report", "reports", "file", "files", "junit", "xml", "testng", "cucumber",
            "execution", "executions", "run", "runs"}
# operation -> (verbs, nouns, forbidden tokens, at least one of these tokens must be present)
_RULES: dict[str, tuple[set, set, set, set]] = {
    "upload_results_file": ({"upload", "import"}, _RESULTS, {"feature", "evidence", "screenshot", "attachment"}, set()),
    "attach_evidence": ({"attach", "upload", "add"}, {"evidence", "attachment", "attachments", "screenshot",
                                                       "screenshots"}, {"result", "results", "import"}, set()),
    "add_to_set": ({"add", "assign", "include", "move"}, {"set", "sets", "suite", "suites"}, {"create", "remove"},
                   {"to", "into"}),
    "add_to_plan": ({"add", "assign", "include", "move"}, {"plan", "plans"}, {"create", "remove"}, {"to", "into"}),
    "add_steps": ({"add", "create", "set", "replace", "write"}, {"step", "steps"}, _DIRECTION | {"edit"}, set()),
    "create_test": (_CREATE, _ANY_TEST, _OTHER_THINGS | _DIRECTION | {"feature"}, set()),
    "update_test": ({"update", "edit", "modify", "patch"}, _ANY_TEST, _OTHER_THINGS | {"lifecycle", "type"}, set()),
    "mark_obsolete": ({"obsolete", "archive", "deprecate", "retire"}, set(), {"project", "set", "plan"}, set()),
    "create_set": (_CREATE, {"set", "suite", "collection"}, _DIRECTION | {"step", "run", "plan", "execution"}, set()),
    "create_plan": (_CREATE, {"plan"}, _DIRECTION | {"step", "run", "set"}, set()),
    # mutate_run (create or update by an action argument) is how some servers start a run
    "create_execution": (_CREATE | {"start", "mutate"}, {"execution", "run", "cycle"},
                         _DIRECTION | {"result", "results"}, set()),
    "report_results": ({"report", "submit", "record", "post", "update", "add"}, {"result", "results"},
                       {"file", "import", "upload", "create", "list", "get", "attachment", "attachments"}, set()),
    "link_requirement": ({"link", "add", "associate"}, {"requirement", "requirements", "coverage"}, {"get", "list"},
                         set()),
    "list_projects": ({"list", "get", "search", "find", "query", "fetch"}, {"project", "projects"},
                      {"create", "update"}, set()),
}
# Assay's results files name tests by case/test id: among result tools, one keyed by case wins (add_results_for_cases
# over add_results, which takes the run's own test ids).
_PREFER = {"report_results": _ANY_TEST}
_PATH_WORDS = ("path", "file", "filename")
_EXACT_PATH_KEYS = {"path", "file_path", "filepath"}
_EVIDENCE_OPS = ("upload_results_file", "attach_evidence")
_READ_VERBS = {"get", "list", "search", "find", "read", "query", "fetch"}
# a name that starts like a read but also names a change (get_or_create_test) stays gated
_WRITE_WORDS = {"create", "add", "update", "delete", "remove", "set", "import", "upload", "edit", "modify", "move",
                "execute", "post", "submit", "attach", "link", "assign", "mark", "archive", "publish", "send",
                "write", "save", "start", "trigger", "or", "and", "then", "clone", "copy", "sync", "apply", "replace"}


def _fits(op: str, name: str) -> bool:
    verbs, nouns, forbidden, needs = _RULES[op]
    toks = _tokens(name)
    if not toks or not set(toks) & verbs or (nouns and not set(toks) & nouns):
        return False
    return not set(toks) & forbidden and (not needs or bool(needs & set(toks)))


def _takes_path(schema) -> bool | None:
    """True only for a property named exactly path / file_path / filepath; False when the known schema has no
    file-ish property at all; None (not verified) when the schema is unknown or its only file-ish properties are
    something else (file, file_content, ...)."""
    if not isinstance(schema, dict) or not schema:
        return None
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else schema
    keys = [str(k).lower() for k in props]
    if any(k in _EXACT_PATH_KEYS for k in keys):
        return True
    if any(w in k for k in keys for w in _PATH_WORDS):
        return None
    return False


def _is_read_name(name: str) -> bool:
    toks = _tokens(_bare(name))
    return bool(toks) and toks[0] in _READ_VERBS and not set(toks[1:]) & _WRITE_WORDS


def map_other(category: str, server_name: str, tool_names: list[str], schemas: dict | None = None) -> dict:
    """Propose how an unlisted ("Other") server's tools serve the contract, by name.

    Capabilities come only from what mapped; a file-upload operation maps only when the tool's argument schema
    (if known) takes a path, and is `unverified` when no schema is known. read_tools is deliberately narrow: only
    names that plainly read (get_, list_, search_, find_, read_, query_, fetch_); every other tool stays gated as a
    write. The proposal is a starting point: setup shows it with the schemas and saves what the user approves."""
    _category(category)
    names = sorted({_bare(str(n)) for n in tool_names if str(n).strip()})
    schemas = {_bare(k): v for k, v in (schemas or {}).items()}
    mapping: dict[str, str] = {}
    notes: list[str] = []
    used: set[str] = set()
    for op in _RULES:
        if op not in CONTRACTS[category]:
            continue
        candidates = [n for n in names if n not in used and _fits(op, n)]
        if op in ("upload_results_file", "attach_evidence"):
            usable = []
            for n in candidates:
                if _takes_path(schemas.get(n)) is False:
                    notes.append(f"{n}: takes content, not a file path; not used for {op}")
                else:
                    usable.append(n)
            candidates = usable
        if candidates:
            prefer = _PREFER.get(op, set())
            pick = min(candidates, key=lambda n: (not set(_tokens(n)) & prefer, len(_tokens(n)), n))
            mapping[op] = pick
            used.add(pick)
    order = {op: i for i, op in enumerate(CONTRACTS[category])}
    mapping = dict(sorted(mapping.items(), key=lambda kv: order[kv[0]]))
    capabilities = {}
    for op, tool in mapping.items():
        unverified = op in ("upload_results_file", "attach_evidence") and _takes_path(schemas.get(tool)) is None
        capabilities[op] = {"unverified": True} if unverified else {}
    return {"category": category, "server": server_name, "mapping": mapping, "capabilities": capabilities,
            "read_tools": [n for n in names if _is_read_name(n)],
            "unmapped_tools": [n for n in names if n not in used], "notes": notes,
            "report": capability_report(capabilities)}


def capability_report(capabilities: dict) -> str:
    """'tests ✓ sets ✓ plans ✓ executions ✓ evidence ✓'; ✗ for what the server lacks, ? for what is unverified."""
    def mark(*ops: str) -> str:
        have = [capabilities[o] for o in ops if o in capabilities]
        if not have:
            return "✗"
        return "✓" if any(not c.get("unverified") for c in have) else "?"

    return (f"tests {mark('create_test')} sets {mark('create_set')} plans {mark('create_plan')} "
            f"executions {mark('create_execution')} evidence {mark('upload_results_file', 'attach_evidence')}")


def custom(category: str) -> dict:
    """The custom ("Other") servers saved in this machine's Assay config: {server_name: entry}."""
    from assay import config

    _category(category)
    entries = ((config.load().get("integrations") or {}).get("custom") or {}).get(category) or {}
    return copy.deepcopy(entries) if isinstance(entries, dict) else {}


def save_custom(category: str, tool: str, server_name: str, mapping: dict, read_tools: list[str] | None = None,
                unverified: list[str] | None = None, verified: list[str] | None = None) -> dict:
    """Save an "Other" server's mapping in the local Assay config (integrations.custom), never in a project:
    project settings live in the database and may be shared by a team.

    Evidence operations (upload_results_file, attach_evidence) are saved unverified unless listed in `verified`
    (the caller confirmed the tool's schema takes a path); `unverified` flags any other operation too."""
    from assay import config

    known = list(_category(category))
    if not tool or not server_name:
        raise Invalid("a custom integration needs a tool name and a server name")
    if tool not in known:
        raise Invalid(f"a custom {category} server is for one of the tools {known}, not '{tool}'")
    unknown = set(mapping) - set(CONTRACTS[category])
    if unknown:
        raise Invalid(f"operations not in the {category} contract: {sorted(unknown)}")
    if not all(isinstance(v, str) and v for v in mapping.values()):
        raise Invalid("every mapped operation needs a tool name")
    mapped = {op: _bare(t) for op, t in mapping.items()}
    reads = sorted({_bare(r) for r in read_tools or ()})
    bad = [r for r in reads if not _is_read_name(r)]
    if bad:
        raise Invalid(f"not plainly read tools (get_, list_, search_, find_, read_, query_, fetch_), they stay gated: "
                      f"{bad}")
    clash = [r for r in reads if any(t == r and op != "list_projects" for op, t in mapped.items())]
    if clash:
        raise Invalid(f"read_tools overlap mapped operations: {clash}")
    evidence_unconfirmed = {op for op in _EVIDENCE_OPS if op in mapped} - set(verified or ())
    notverified = sorted((set(unverified or ()) | evidence_unconfirmed) & set(mapped))
    cfg = config.load()
    node = cfg.setdefault("integrations", {}).setdefault("custom", {}).setdefault(category, {})
    node[server_name] = {"tool": tool, "tools": mapped, "read_tools": reads, "unverified": notverified}
    config.save(cfg)
    return node[server_name]


def detect(category: str) -> list[dict]:
    """The catalog and custom servers that are configured in Claude Code, with what each can do.

    One entry per server: {tool, server_id, level, server (the configured name), capabilities, report}."""
    from assay import plugin_config

    configured = plugin_config._mcp_servers()
    out = []
    for hit in match(category, configured):
        hints = [h.lower() for h in next(s for s in servers(category, hit["tool"])
                                         if s["id"] == hit["server_id"])["recognise"]]
        name = next(n for n, where in configured if any(h in f"{n} {where}".lower() for h in hints))
        out.append({**hit, "server": name, "report": capability_report(hit["capabilities"])})
    names = {n for n, _ in configured}
    customs = {k: v for k, v in custom(category).items() if k in names and isinstance(v, dict)}
    # the mapping the user approved for a configured server replaces a `known` (unverified) catalog hit for that same
    # server, as in the gate (gate_servers); a `recommended` hit stays
    out = [f for f in out if not (f["server"] in customs and f["level"] == "known")]
    for server_name, entry in custom(category).items():
        if server_name in names:
            caps = {op: ({"unverified": True} if op in entry.get("unverified", ()) else {})
                    for op in entry.get("tools", {})}
            out.append({"tool": entry.get("tool"), "server_id": server_name, "level": "custom", "server": server_name,
                        "capabilities": caps, "report": capability_report(caps)})
    return out


# --- the publish gate's rule (tm.operation.classify runs exactly this) ------------------------------------------------
# Only test-management servers are gated. The PreToolUse hook runs on Python 3.9: keep this part to 3.9 syntax.

def _gate_norm(s: str) -> str:
    return re.sub(r"[^a-z0-9_-]", "_", s.lower())


def gate_servers(server: str) -> tuple[list[tuple[str, list[str]]], bool]:
    """The recognised test-management servers that the server part of `mcp__<server>__<tool>` is, as (id, read
    tools), and whether the custom list could not be read (fully or in part).

    Matched: catalog servers by recognise hint; configured servers detected under another name; custom entries by
    name (the server part is the name, or ends with `_<name>`). A custom entry is matched by its name first and
    parsed second: a malformed value counts as matched with no reads, and its read_tools keep only plainly-read names
    (`_is_read_name`, the save-custom rule). When nothing matched, a catalog tool whose name the server part merely
    contains gives one match with no reads. Raises when the catalog cannot be read.

    A custom entry saved under exactly this server's name is the mapping the user approved for it at setup: it
    replaces catalog matches of level `known` (unverified, often empty maps). A `recommended` catalog match always
    stays, so a custom entry can never widen a verified server's reads."""
    snorm = _gate_norm(server)
    matched: list[tuple[str, list[str]]] = []
    known_ids: set[str] = set()
    broad: list[str] = []
    for tool, spec in tools("test_management").items():
        tool_hints = {_gate_norm(tool), _gate_norm(tool).split("-")[0].split("_")[0]}
        tool_hit = any(h and len(h) >= 4 and h in snorm for h in tool_hints)
        for s in spec["servers"]:
            if s["level"] == "known":
                known_ids.add(s["id"])
            if any(h and h in snorm for h in (_gate_norm(r) for r in s["recognise"])):
                matched.append((s["id"], list(s["read_tools"])))
            elif tool_hit:
                broad.append(s["id"])
    try:
        for found in detect("test_management"):  # a configured server named something else
            if _gate_norm(found["server"]) == snorm:
                for s in servers("test_management", found["tool"]):
                    if s["id"] == found["server_id"]:
                        matched.append((s["id"], list(s["read_tools"])))
    except Exception:
        pass  # name matching above still applies
    catalog_matches = len(matched)
    exact_custom = False
    custom_failed = False
    try:
        entries = list(custom("test_management").items())
    except Exception:
        entries, custom_failed = [], True
    for name, entry in entries:
        try:
            n = _gate_norm(str(name))
        except Exception:
            custom_failed = True
            continue
        if not (snorm == n or snorm.endswith("_" + n)):
            continue
        try:
            listed = entry.get("read_tools") or []
            if not isinstance(listed, list) or not all(isinstance(r, str) for r in listed):
                raise ValueError("read_tools is not a list of names")
            reads = [_bare(r) for r in listed if _is_read_name(r)]
        except Exception:  # matched by name, unreadable value: a test-management server with no known reads
            reads, custom_failed = [], True
            matched.append((str(name), reads))
            continue
        exact_custom = exact_custom or snorm == n
        matched.append((str(name), reads))
    if exact_custom:
        matched = [m for i, m in enumerate(matched) if i >= catalog_matches or m[0] not in known_ids]
    if not matched and broad:
        matched = [(broad[0], [])]  # recognised only by name: nothing is known to be a read
    return matched, custom_failed


def is_read_tool(tool_name: str, matched: list[tuple[str, list[str]]]) -> bool:
    """The gate's read rule: a tool of a recognised test-management server is a read only when EVERY server it
    matched (gate_servers) lists it as a read. Reads are never pooled across servers: one server's read list cannot
    open another server's write. Nothing matched, or any matched server not listing it: not a read."""
    bare = _bare(tool_name)
    return bool(matched) and all(bare in reads for _id, reads in matched)


def status_line(setting: dict) -> str:
    """The `assay setup check` line for a project's test_management setting."""
    tool = setting.get("tool") or "?"
    wanted = setting.get("server")
    for found in detect("test_management"):
        if found["tool"] == tool and wanted in (None, found["server_id"], found["server"]):
            return f"{tool} via {found['server']} ({found['report']})"
    return f"{tool} via {wanted or 'no server chosen'} (not detected in Claude Code: run /assay:setup test-management)"
