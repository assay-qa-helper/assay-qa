"""The integration catalog: the MCP servers Assay knows for test-management tools and trackers.

The data lives in catalog.yml. A server maps contract operations to its own tool names; an operation it does not
map is not available through it."""
from __future__ import annotations

import copy
import dataclasses
import json
import re
from functools import lru_cache
from pathlib import Path

from assay import _yaml
from assay.errors import Invalid

CONTRACTS: dict[str, tuple[str, ...]] = {
    "test_management": ("create_test", "update_test", "add_steps", "mark_obsolete", "create_set", "add_to_set",
                        "create_plan", "add_to_plan", "create_execution", "report_results", "upload_results_file",
                        "attach_evidence", "link_requirement", "list_projects"),
    "trackers": ("fetch_issue", "search", "add_comment", "add_tag", "create_issue", "list_projects"),
}
_LEVELS = ("recommended", "known")
# operations that only read: their tool may (and should) be a read tool
_READ_OPS = ("list_projects", "fetch_issue", "search")
# a key path: `name`, `name[]` (a list of ids), `name[].field`, or `name~` (a space-separated string of ids)
_KEY_PATH = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\[\](\.[A-Za-z_][A-Za-z0-9_]*)?|~)?$")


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
    # read operations (list_projects; a tracker's fetch_issue and search) may (and should) map to read tools
    mapped_writes = {t for op, t in tools.items() if op not in _READ_OPS}
    overlap = set(read_tools) & (set(write_tools) | set(other_write) | mapped_writes)
    if overlap:
        raise Invalid(f"{where}: read_tools overlap write or mapped tools: {sorted(overlap)}")
    capabilities = {op: ({"unverified": True} if op in unverified else {}) for op in tools}
    out = {
        "id": raw["id"], "label": raw.get("label") or raw["id"], "level": raw["level"],
        "official": bool(raw.get("official")), "install": raw["install"],
        "recognise": [str(r) for r in raw["recognise"]], "capabilities": capabilities, "tools": tools,
        "write_tools": write_tools, "other_write_tools": other_write,
        "read_tools": read_tools, "upload": dict(raw.get("upload") or {}),
        "limits": {"upload_bytes": (raw.get("limits") or {}).get("upload_bytes")},
    }
    if category == "trackers":
        out.update(_tracker_map(where, raw, read_tools))
        # tools the server still serves but no longer lists (compare_tools never calls them missing)
        out["unlisted_tools"] = _names(raw.get("unlisted_tools"), where, "unlisted_tools")
        for key in ("verified_version", "verified_min"):
            value = raw.get(key)
            if value is not None and not isinstance(value, str):
                raise Invalid(f"{where}: {key} must be a version string")
            out[key] = value
    return out


def _actions(value, where: str, field: str) -> dict[str, list[str]]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(
            isinstance(k, str) and k and isinstance(v, list) and all(isinstance(a, str) and a for a in v)
            for k, v in value.items()):
        raise Invalid(f"{where}: {field} must map tool names to lists of names")
    return {k: list(v) for k, v in value.items()}


_ARG_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_KEY_MAPPINGS = ({"project", "iid"}, {"project", "iid", "group"}, {"url"})
_KEY_MAPPING_MSG = "key_args entries must be a path or {project, iid[, group]} or {url}"


def _key_mapping_ok(entry: dict) -> bool:
    """A key_args mapping entry: {project, iid[, group]} or {url}, each value an argument name (`iid` may also be
    `name[]`, a list of iids)."""
    if set(entry) not in _KEY_MAPPINGS:
        return False
    for field, value in entry.items():
        if not isinstance(value, str):
            return False
        name = value[:-2] if field == "iid" and value.endswith("[]") else value
        if not _ARG_NAME.match(name):
            return False
    return True


def _key_args(value, where: str) -> dict:
    """key_args: tool -> [entry, ...], each entry a key path (text) or a mapping (_key_mapping_ok)."""
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(isinstance(k, str) and k and isinstance(v, list)
                                              for k, v in value.items()):
        raise Invalid(f"{where}: key_args must map tool names to lists of names")
    out: dict = {}
    for tool, entries in value.items():
        for entry in entries:
            if isinstance(entry, str) and entry:
                continue
            if not (isinstance(entry, dict) and _key_mapping_ok(entry)):
                raise Invalid(f"{where}: {_KEY_MAPPING_MSG}: {tool}: {entry!r}")
        out[tool] = [dict(e) if isinstance(e, dict) else e for e in entries]
    return out


def _tracker_map(where: str, raw: dict, read_tools: list[str]) -> dict:
    """A tracker entry's map: read_actions, key_args, create_tools and scope_tools, validated.

    A tool is a read (read_tools), or reads for some actions (read_actions), or a write: a key write (key_args), a
    create (create_tools) or a scope tool. A read_actions tool may carry keys and creates for its other actions only.
    A scope tool may carry key_args too: it is a key write when they name a work item (as a create is), never a
    create. `tool_list_fixture` (tests only) is the server's real tool list: every key and create tool must be in it
    or in `unlisted_tools` (tools a server still serves but no longer lists)."""
    read_actions = _actions(raw.get("read_actions"), where, "read_actions")
    key_args = _key_args(raw.get("key_args"), where)
    create_tools = _actions(raw.get("create_tools"), where, "create_tools")
    scope_tools = _names(raw.get("scope_tools"), where, "scope_tools")
    bad_paths = sorted(p for paths in key_args.values() for p in paths if isinstance(p, str)
                       and not _KEY_PATH.match(p))
    if bad_paths:
        raise Invalid(f"{where}: key_args paths must be name, name[], name[].field or name~: {bad_paths}")
    overlap = set(read_tools) & (set(read_actions) | set(key_args) | set(create_tools) | set(scope_tools))
    if overlap:
        raise Invalid(f"{where}: read_tools overlap read_actions or write tools: {sorted(overlap)}")
    overlap = set(scope_tools) & set(create_tools)
    if overlap:
        raise Invalid(f"{where}: scope_tools overlap create tools: {sorted(overlap)}")
    for tool, actions in create_tools.items():
        if tool in read_actions and (not actions or set(actions) & set(read_actions[tool])):
            raise Invalid(f"{where}: {tool} creates with an action it lists as a read")
    listed = raw.get("tool_list_fixture")
    if listed is not None:
        unlisted = raw.get("unlisted_tools") or ()
        unknown = sorted((set(key_args) | set(create_tools)) - set(listed) - set(unlisted))
        if unknown:
            raise Invalid(f"{where}: key or create tools the server does not have: {unknown}")
    return {"read_actions": read_actions, "key_args": key_args, "create_tools": create_tools,
            "scope_tools": scope_tools}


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


_TOOL_NAME = re.compile(r"^[a-z][a-z0-9-]{1,39}$")
# words that mean a catalog tool inside an Other name (default: the key's first part)
_NEAR_MISS = {"allure-testops": ("allure", "testops", "tcm")}


def is_catalog_tool(name) -> bool:
    """A test-management tool Assay lists in its catalog (xray-cloud, testrail, allure-testops)."""
    return isinstance(name, str) and name in _category("test_management")


def check_tool_name(name) -> str:
    """A test-management tool's name: a catalog key, or a tool outside the catalog that the user named at setup
    (`qase`, `zephyr`: lowercase, 2-40 characters, letters, digits and dashes). A name that looks like a catalog tool
    (`xray`, `testrail-cloud`) is refused with the key to use, and a tracker's name is refused: a typo must not start a
    second, silent set of links."""
    if is_catalog_tool(name):
        return name
    if not isinstance(name, str) or not _TOOL_NAME.match(name):
        raise Invalid(f"a test-management tool name is lowercase letters, digits and dashes (2-40, starting with a "
                      f"letter), not '{name}'")
    if name in _category("trackers"):
        raise Invalid(f"'{name}' is a tracker, not a test-management tool")
    for key in _category("test_management"):
        if any(stem in name for stem in _NEAR_MISS.get(key, (key.split("-")[0],))):
            raise Invalid(f"'{name}' looks like {key}: use the tool name '{key}'")
    return name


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
_ISSUE = {"issue", "issues", "item", "items", "workitem", "workitems", "ticket", "tickets", "bug", "story"}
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
    # trackers
    "fetch_issue": ({"get", "fetch", "read", "view", "show"}, _ISSUE,
                    {"comment", "comments", "attachment", "attachments", "link", "links", "type", "types", "project",
                     "projects", "revision", "revisions", "list", "search", "query", "batch", "create", "update",
                     "delete"}, set()),
    "search": ({"search", "query", "find", "wiql", "jql"}, set(),
               {"project", "projects", "code", "wiki", "commit", "commits", "create", "update", "delete"}, set()),
    "add_comment": ({"add", "create", "post", "write"}, {"comment", "comments"}, {"list", "get", "delete", "remove"},
                    set()),
    "add_tag": ({"add", "set", "update", "apply"}, {"tag", "tags", "label", "labels"},
                {"list", "get", "remove", "delete"}, set()),
    "create_issue": (_CREATE, _ISSUE, {"comment", "link", "attachment", "child", "list", "get", "type", "or", "and",
                                       "update"}, set()),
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


def _is_read_name(name: str, prefixed: bool = True) -> bool:
    """A plainly read name: the read verb first (get_issue), or (`prefixed`) second after exactly one prefix token
    (core_list_projects); no other token names a change (get_or_create_test, core_create_project stay gated).

    Test-management callers pass prefixed=False: their rule (the verb first) is unchanged, so `run_query` stays
    gated there."""
    toks = _tokens(_bare(name))
    if toks and toks[0] in _READ_VERBS:
        return not set(toks[1:]) & _WRITE_WORDS
    return (prefixed and len(toks) >= 2 and toks[1] in _READ_VERBS and toks[0] not in _WRITE_WORDS
            and not set(toks[2:]) & _WRITE_WORDS)


def _is_read_action(action: str) -> bool:
    """An `action` argument value that only reads: the read verb first, no later token names a change."""
    toks = _tokens(str(action))
    return bool(toks) and toks[0] in _READ_VERBS and not set(toks[1:]) & _WRITE_WORDS


def map_other(category: str, server_name: str, tool_names: list[str], schemas: dict | None = None, *,
              tracker_type: str | None = None) -> dict:
    """Propose how an unlisted ("Other") server's tools serve the contract, by name.

    Capabilities come only from what mapped; a file-upload operation maps only when the tool's argument schema
    (if known) takes a path, and is `unverified` when no schema is known. read_tools is deliberately narrow: only
    names that plainly read (get_, list_, search_, find_, read_, query_, fetch_); every other tool stays gated as a
    write. The proposal is a starting point: setup shows it with the schemas and saves what the user approves.

    A tracker server's key arguments follow `tracker_type`'s key format (default: the active project's tracker)."""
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
    if category == "trackers":
        if tracker_type is None:
            from assay.trackers import active

            tracker_type = active.tracker_type()
        composite = tracker_type is not None and hasattr(_tracker_keys(tracker_type), "walk_keys")
        proposal = _propose_tracker_map(names, schemas, notes, composite=composite)
        return {"category": category, "server": server_name, "mapping": mapping, "capabilities": capabilities,
                **proposal, "unmapped_tools": [n for n in names if n not in used], "notes": notes,
                "report": tracker_report(capabilities)}
    return {"category": category, "server": server_name, "mapping": mapping, "capabilities": capabilities,
            "read_tools": [n for n in names if _is_read_name(n, prefixed=False)],
            "unmapped_tools": [n for n in names if n not in used], "notes": notes,
            "report": capability_report(capabilities)}


# argument names that carry a work item / issue id
_KEY_NAMES = ("id", "ids", "workItemId", "issueId", "issue_id", "issue_number", "iid", "issueIdOrKey", "issueKey",
              "parentId", "linkToId")


def _schema_parts(entry) -> tuple[dict, dict]:
    """(input schema properties, annotations) of a tool's schema entry: a tool object ({inputSchema, annotations})
    or its input schema alone."""
    if not isinstance(entry, dict):
        return {}, {}
    if any(k in entry for k in ("inputSchema", "input_schema", "annotations")):
        schema = entry.get("inputSchema") or entry.get("input_schema") or {}
        annotations = entry.get("annotations") if isinstance(entry.get("annotations"), dict) else {}
    else:
        schema, annotations = entry, {}
    props = schema.get("properties") if isinstance(schema, dict) else None
    return (props if isinstance(props, dict) else {}), annotations


def _is_array(prop) -> bool:
    kind = prop.get("type") if isinstance(prop, dict) else None
    return kind == "array" or (isinstance(kind, list) and "array" in kind)


def _key_paths(props: dict) -> list[str]:
    paths = []
    for name, prop in props.items():
        if name in _KEY_NAMES:
            paths.append(f"{name}[]" if _is_array(prop) else name)
        elif _is_array(prop) and isinstance(prop.get("items"), dict):
            inner = prop["items"].get("properties")
            if isinstance(inner, dict):
                paths.extend(f"{name}[].{k}" for k in inner if k in _KEY_NAMES)
    return paths


# issue creation only: these names (after at most one prefix token), or these action values on an issue tool
_CREATE_NAMES = (["create", "issue"], ["create", "work", "item"], ["create", "bug"], ["new", "issue"])
_CREATE_ACTIONS = ("create",)  # add_child changes the parent (parentId): a key write, not a create


def _is_issue_create_name(name: str) -> bool:
    toks = _tokens(name)
    return any(toks == c or toks[1:] == c for c in _CREATE_NAMES)


def _is_issue_tool(name: str) -> bool:
    toks = _tokens(name)
    pairs = set(zip(toks, toks[1:]))
    return bool({"issue", "issues", "wit", "workitem", "workitems"} & set(toks)) or ("work", "item") in pairs


# composite keys (a format with walk_keys, GitLab): the project argument and the issue-number argument, in preference
_PROJECT_ARGS = ("project_id", "id", "project", "project_path")
_IID_ARGS = ("iid", "issue_iid", "work_item_iid", "noteable_iid")


def _composite_key_args(props: dict) -> tuple[list, set]:
    """The mapping entries a schema's arguments give for a composite key format: {project, iid[, group]} for a
    project argument next to an iid one, {url} for a `url` argument; and the argument names they use."""
    entries: list = []
    used: set = set()
    project = next((p for p in _PROJECT_ARGS if p in props), None)
    iid = next((i for i in _IID_ARGS if i in props), None)
    if project and iid:
        entry = {"project": project, "iid": iid}
        if "group_id" in props:
            entry["group"] = "group_id"
        entries.append(entry)
        used |= set(entry.values())
    if "url" in props:
        entries.append({"url": "url"})
        used.add("url")
    return entries, used


def _propose_tracker_map(names: list[str], schemas: dict, notes: list[str], composite: bool = False) -> dict:
    """read_tools, read_actions, key_args, create_tools (and an empty scope_tools) proposed for a tracker server.

    A tool is a read only by the name and action rules: an `action` enum whose every value reads (on a plainly read
    name; any other name lists its read actions instead), or a plainly read name. A readOnlyHint annotation never
    makes a read on its own: it is noted and the tool stays gated. Writes get their id arguments as key paths.
    Creates are issue creation only: an issue-create name (create_issue, create_work_item, create_bug, new_issue,
    after at most one prefix), or the action value create on an issue tool (issue, work_item, wit); add_child
    writes the parent and stays a key write.
    With an action enum only the create actions are listed; [] (every action) only for an action-less tool.
    `composite` (a key format with walk_keys): a project argument next to an iid one gives {project, iid[, group]}
    and a `url` argument {url}; the arguments they use are not proposed as plain key paths as well."""
    reads: list[str] = []
    read_actions: dict[str, list[str]] = {}
    key_args: dict[str, list[str]] = {}
    create_tools: dict[str, list[str]] = {}
    for n in names:
        props, annotations = _schema_parts(schemas.get(n))
        enum = (props.get("action") or {}).get("enum") if isinstance(props.get("action"), dict) else None
        enum = [str(a) for a in enum] if isinstance(enum, list) else []
        read_values = [a for a in enum if _is_read_action(a)]
        if enum:
            if len(read_values) == len(enum) and _is_read_name(n):
                reads.append(n)
                continue
            if read_values:
                read_actions[n] = read_values
        elif _is_read_name(n):
            reads.append(n)
            continue
        if annotations.get("readOnlyHint") is True:
            notes.append(f"{n}: the server marks it read-only; kept gated")
        paths: list = _key_paths(props)
        if composite:
            entries, used = _composite_key_args(props)
            paths = entries + [p for p in paths if re.match(r"[A-Za-z_][A-Za-z0-9_]*", p).group() not in used]
        if paths:
            key_args[n] = paths
        if enum:
            if _is_issue_create_name(n) or _is_issue_tool(n):
                made = [a for a in enum if a in _CREATE_ACTIONS]
                if made:
                    create_tools[n] = made
        elif _is_issue_create_name(n):
            create_tools[n] = []
    return {"read_tools": reads, "read_actions": read_actions, "key_args": key_args, "create_tools": create_tools,
            "scope_tools": []}


def tracker_report(capabilities: dict) -> str:
    """'read ✓ comment ✓ tag ✓ create ✓' for a tracker server; ✗ for what it lacks, ? for what is unverified."""
    def mark(op: str) -> str:
        if op not in capabilities:
            return "✗"
        return "?" if capabilities[op].get("unverified") else "✓"

    return (f"read {mark('fetch_issue')} comment {mark('add_comment')} tag {mark('add_tag')} "
            f"create {mark('create_issue')}")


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
                unverified: list[str] | None = None, verified: list[str] | None = None, *,
                read_actions: dict | None = None, key_args: dict | None = None, create_tools: dict | None = None,
                scope_tools: list[str] | None = None, offered_tools: list[str] | None = None) -> dict:
    """Save an "Other" server's mapping in the local Assay config (integrations.custom), never in a project:
    project settings live in the database and may be shared by a team.

    Evidence operations (upload_results_file, attach_evidence) are saved unverified unless listed in `verified`
    (the caller confirmed the tool's schema takes a path); `unverified` flags any other operation too.

    A tracker server also saves its map (read_actions, key_args, create_tools, scope_tools), validated as a catalog
    entry's; each read action must plainly read (`_is_read_action`). Test-management servers take no map.

    `offered_tools` (a tracker server's tool names, as `compare` reads them) refuses the save when they match a
    catalog server's verified map: a custom entry under that server's name would only narrow its reads."""
    from assay import config

    tracker = category == "trackers"
    if not tracker and (read_actions or key_args or create_tools or scope_tools):
        raise Invalid(f"read_actions, key_args, create_tools and scope_tools are for trackers, not {category}")
    known = list(_category(category))
    if not tool or not server_name:
        raise Invalid("a custom integration needs a tool name and a server name")
    if tracker and tool not in known:
        raise Invalid(f"a custom {category} server is for one of the tools {known}, not '{tool}'")
    if not tracker:
        check_tool_name(tool)  # a catalog tool, or a tool outside the catalog named at setup
    if tracker and tool not in mapped_tracker_types():
        # the gate reads custom maps only for these types: any other entry would be saved and silently ignored
        raise Invalid(f"a custom tracker mapping is only for trackers with a catalog map "
                      f"({', '.join(mapped_tracker_types())}), not '{tool}': {tool} keeps its built-in rules")
    if tracker and offered_tools is not None:
        for s in _category(category)[tool]["servers"]:
            if s["tools"] and compare_tools(category, s["id"], offered_tools)["matches"]:
                raise Invalid(f"this server matches the verified map; no custom mapping needed ({s['id']})")
    unknown = set(mapping) - set(CONTRACTS[category])
    if unknown:
        raise Invalid(f"operations not in the {category} contract: {sorted(unknown)}")
    if not all(isinstance(v, str) and v for v in mapping.values()):
        raise Invalid("every mapped operation needs a tool name")
    mapped = {op: _bare(t) for op, t in mapping.items()}
    reads = sorted({_bare(r) for r in read_tools or ()})
    bad = [r for r in reads if not _is_read_name(r, prefixed=tracker)]
    if bad:
        raise Invalid(f"not plainly read tools (get_, list_, search_, find_, read_, query_, fetch_), they stay gated: "
                      f"{bad}")
    clash = [r for r in reads if any(t == r and op not in _READ_OPS for op, t in mapped.items())]
    if clash:
        raise Invalid(f"read_tools overlap mapped operations: {clash}")
    evidence_unconfirmed = {op for op in _EVIDENCE_OPS if op in mapped} - set(verified or ())
    notverified = sorted((set(unverified or ()) | evidence_unconfirmed) & set(mapped))
    entry = {"tool": tool, "tools": mapped, "read_tools": reads, "unverified": notverified}
    if tracker:
        where = f"custom trackers server '{server_name}'"

        def bare_keys(value, field):
            if value is not None and not isinstance(value, dict):
                raise Invalid(f"{where}: {field} must map tool names to lists of names")
            return {_bare(str(k)): v for k, v in (value or {}).items()}

        raw = {"read_actions": bare_keys(read_actions, "read_actions"), "key_args": bare_keys(key_args, "key_args"),
               "create_tools": bare_keys(create_tools, "create_tools"),
               "scope_tools": sorted({_bare(str(s)) for s in scope_tools or ()})}
        tmap = _tracker_map(where, raw, reads)
        not_read = sorted(f"{t}:{a}" for t, acts in tmap["read_actions"].items() for a in acts
                          if not _is_read_action(a))
        if not_read:
            raise Invalid(f"read actions that do not plainly read, they stay gated: {not_read}")
        entry.update(tmap)
    cfg = config.load()
    node = cfg.setdefault("integrations", {}).setdefault("custom", {}).setdefault(category, {})
    node[server_name] = entry
    config.save(cfg)
    return node[server_name]


def compare_tools(category: str, server_id: str, tool_names: list[str]) -> dict:
    """The connected server's tool names against every tool a catalog entry names (its map and its contract tools):
    {missing: named but not offered, extra: offered but not named, required_missing: contract tools not offered,
    matches}. It matches when every tool the entry's contract map names is offered. Other named tools may be absent
    (a server started with a domain filter omits whole domains): they are reported as missing and do not break the
    match. A newer server's extra tools are reported and stay unclassified, so the gate calls them writes. A missing
    contract tool means the map was not verified for this server version: setup maps it the "Other" way for the user
    to approve. The entry's `unlisted_tools` are never reported missing (the server serves them without listing
    them)."""
    entry = next((s for spec in _category(category).values() for s in spec["servers"] if s["id"] == server_id), None)
    if entry is None:
        raise Invalid(f"unknown {category} server '{server_id}'")
    named = set(entry["tools"].values()) | set(entry["read_tools"]) | set(entry["write_tools"])
    named |= set(entry["other_write_tools"])
    for key in ("read_actions", "key_args", "create_tools"):
        named |= set(entry.get(key) or {})
    named |= set(entry.get("scope_tools") or ())
    offered = {_bare(str(n)) for n in tool_names if str(n).strip()}
    # a tool the server serves without listing it (GitLab's superseded tools) is never missing from a live list
    unlisted = set(entry.get("unlisted_tools") or ())
    missing, extra = sorted(named - offered - unlisted), sorted(offered - named)
    required_missing = sorted(set(entry["tools"].values()) - offered)
    return {"missing": missing, "extra": extra, "required_missing": required_missing,
            "matches": not required_missing}


def detect(category: str) -> list[dict]:
    """The catalog and custom servers that are configured in Claude Code, with what each can do.

    One entry per server: {tool, server_id, level, server (the configured name), capabilities, report}; a tracker
    server also has its status line ('Azure Boards via azure-devops-mcp: read ✓ comment ✓ tag ✓ create ✓')."""
    from assay import plugin_config

    configured = plugin_config._mcp_servers()
    report = tracker_report if category == "trackers" else capability_report
    out = []
    for hit in match(category, configured):
        hints = [h.lower() for h in next(s for s in servers(category, hit["tool"])
                                         if s["id"] == hit["server_id"])["recognise"]]
        name = next(n for n, where in configured if any(h in f"{n} {where}".lower() for h in hints))
        out.append({**hit, "server": name, "report": report(hit["capabilities"])})
    names = {n for n, _ in configured}
    customs = {k: v for k, v in custom(category).items() if k in names and isinstance(v, dict)}
    # the mapping the user approved for a configured server replaces a `known` (unverified) catalog hit for that same
    # server, as in the gate (gate_servers); a `recommended` hit stays
    out = [f for f in out if not (f["server"] in customs and f["level"] == "known")]
    for server_name, entry in custom(category).items():
        if server_name in names:
            caps = {op: ({"unverified": True} if op in entry.get("unverified", ()) else {})
                    for op in entry.get("tools", {})}
            # the approved mapping itself: a custom server has no reference doc, so the publisher reads its tool names
            # (and the reads) here
            out.append({"tool": entry.get("tool"), "server_id": server_name, "level": "custom", "server": server_name,
                        "capabilities": caps, "report": report(caps), "tools": dict(entry.get("tools") or {}),
                        "read_tools": list(entry.get("read_tools") or [])})
    if category == "trackers":
        for found in out:
            label = (_category("trackers").get(found["tool"]) or {}).get("label") or found["tool"]
            found["status"] = f"{label} via {found['server_id']}: {found['report']}"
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
            if found.get("level") == "custom":
                continue  # custom entries are matched by name below (their tool may be outside the catalog)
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
            reads = [_bare(r) for r in listed if _is_read_name(r, prefixed=False)]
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
    if not matched:  # a project's server this machine has no mapping for (a teammate's machine): all tools gated
        try:
            for name in remembered_tm_servers():
                n = _gate_norm(name)
                if n and (snorm == n or snorm.endswith("_" + n)):
                    matched = [(name, [])]
                    break
        except Exception:
            custom_failed = True
    return matched, custom_failed


def _tm_servers_file():
    from assay import paths

    return paths.home() / "state" / "tm-servers.json"


def remembered_tm_servers() -> list:
    """The test-management servers this machine has seen in a project's settings (session start, setup check,
    `assay project set`). The publish gate treats each as a test-management server, all tools gated until a mapping
    exists here. Raises when the file is unreadable (the gate then fails closed)."""
    f = _tm_servers_file()
    if not f.exists():
        return []
    data = json.loads(f.read_text(encoding="utf-8"))
    return [str(s) for s in data.get("servers") or [] if isinstance(s, str) and s]


def remember_tm_server(settings) -> None:
    """Record the server a project's `test_management` setting names (see remembered_tm_servers). Never raises."""
    try:
        server = ((settings or {}).get("test_management") or {}).get("server")
        if not isinstance(server, str) or not server.strip():
            return
        try:
            known = remembered_tm_servers()
        except Exception:
            known = []
        if server in known:
            return
        f = _tm_servers_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps({"servers": known + [server]}), encoding="utf-8")
        tmp.replace(f)
    except Exception:
        return


def is_read_tool(tool_name: str, matched: list[tuple[str, list[str]]]) -> bool:
    """The gate's read rule: a tool of a recognised test-management server is a read only when EVERY server it
    matched (gate_servers) lists it as a read. Reads are never pooled across servers: one server's read list cannot
    open another server's write. Nothing matched, or any matched server not listing it: not a read."""
    bare = _bare(tool_name)
    return bool(matched) and all(bare in reads for _id, reads in matched)


# --- the tracker gate's rule (the PreToolUse hook, 3.9 syntax) --------------------------------------------------------
# A tracker MCP call is a read, a create, a scope write (not a tracker write) or a key write, by the catalog's tracker
# map. Only trackers whose catalog entry has a map are classified (azure, gitlab); Jira and YouTrack keep the glob
# rules.

_TRACKER_RANK = {"read": 0, "scope": 1, "create": 2, "write": 3}
_MAP_FIELDS = ("read_tools", "read_actions", "key_args", "create_tools", "scope_tools")
# argument names the key walk reads a bare number under (the hook's issue_key walk reads only key-shaped strings)
_ID_ARGS = ("issueid", "issueidorkey", "issuekey", "issue", "key", "id")
_ID_SUFFIXES = ("id", "ids", "identifier", "identifiers")
# the backstop for a mapped tool whose key_args found nothing (a renamed argument): bare ids under these names only
_LINK_PREFIXES = ("workitem", "parent", "linkto", "target", "source", "previous", "next")


def _id_like(low: str) -> bool:
    return low in _ID_ARGS or low.endswith(_ID_SUFFIXES)


def _work_item_id_like(low: str) -> bool:
    """An argument name that holds a work item id under a schema the map did not verify: `id`, `issueId`, ...,
    `workItemIdentifier`, `parentId`, `linkToId`; not `pullRequestId`, `repositoryId` or `projectId`."""
    return low in _ID_ARGS or (low.endswith(_ID_SUFFIXES) and ("workitem" in low or low.startswith(_LINK_PREFIXES)))


def mapped_tracker_types() -> list[str]:
    """The tracker types whose catalog entry has a map on some server (azure, gitlab), in catalog order."""
    return [kind for kind, spec in tools("trackers").items()
            if any(s.get(f) for s in spec["servers"] for f in _MAP_FIELDS)]


def _tracker_keys(tracker_type: str):
    try:
        from assay import trackers

        return trackers.get(tracker_type).keys
    except Exception:  # noqa: BLE001
        from assay.trackers import DEFAULT_KEYS

        return DEFAULT_KEYS


def _key_text(value) -> str | None:
    """An argument value as key text: text, an int, or a whole-number float (4521.0); None for anything else (bool,
    a fraction, a list, a mapping)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, float):
        if not value.is_integer():
            return None
        value = int(value)
    if not isinstance(value, (str, int)):
        return None
    return str(value).strip()


def _parse_key(fmt, value, ctx=None) -> str | None:
    """A key from an argument value: text the format parses ("#4521", " 4521 "), an int, or a whole-number float
    (4521.0). Anything else (bool, a fraction, a list, a mapping, junk text) is None. `ctx` (a KeyContext) tells
    the format the active project's default repository and tracker URL."""
    text = _key_text(value)
    if text is None:
        return None
    try:
        return fmt.parse(text) if ctx is None else fmt.parse(text, ctx)
    except Exception:  # noqa: BLE001
        return None


def _key_context(tracker_type: str):
    """The KeyContext of the active project's tracker (its default repository and URL), when that tracker is
    `tracker_type`; otherwise (no active project, another tracker, anything unreadable) an empty one. Never raises,
    never calls the database (the remembered entry)."""
    from assay.trackers.keys import KeyContext

    try:
        from assay.trackers import active

        found = active.entry()
    except Exception:  # noqa: BLE001
        found = None
    if not isinstance(found, dict) or found.get("type") != tracker_type:
        return KeyContext()
    return KeyContext(default_repo=found.get("default_repo") or None, base_url=found.get("base_url") or None)


def _format_walk(fmt, tool_input: dict, ctx, keys: list, text: bool = True, id_name=_id_like) -> bool:
    """The walk for keys over a whole input: the format's own walk_keys when it has one (its unreadable flag is
    returned), else _walk_keys (never unreadable). text=False reads no keys from free text, in either walk."""
    walk = getattr(fmt, "walk_keys", None)
    if walk is None:
        _walk_keys(tool_input, fmt, keys, text=text, id_name=id_name)
        return False
    try:
        found, unreadable = walk(tool_input, ctx, text=text)
    except Exception:  # noqa: BLE001  (a walk that fails cannot say which issue the call names)
        return True
    keys.extend(found)
    return bool(unreadable)


def _walk_keys(value, fmt, out: list, under_id: bool = False, text: bool = True, id_name=_id_like) -> None:
    """Every key in a tool input: key-shaped text anywhere (the format's find, as the hook's issue_key walk reads it;
    not with text=False), and a bare id under an id-like argument name (`id_name`: id, workItemId, ids, ...)."""
    if isinstance(value, dict):
        for k, v in value.items():
            _walk_keys(v, fmt, out, id_name(str(k).lower()), text, id_name)
    elif isinstance(value, list):
        for v in value:
            _walk_keys(v, fmt, out, under_id, text, id_name)
    elif isinstance(value, str):
        if text:
            try:
                out.extend(m.key for m in fmt.find(value))
            except Exception:  # noqa: BLE001
                pass
        if under_id:
            key = _parse_key(fmt, value)
            if key:
                out.append(key)
    elif under_id:
        key = _parse_key(fmt, value)
        if key:
            out.append(key)


_UNREADABLE = object()  # a value at a key path whose shape is wrong (not an object where `name[].field` needs one)


def _path_values(tool_input: dict, path: str) -> list:
    """The values a key_args path names: `name`, `name[]`, `name[].field`, `name~` (space- or comma-separated).
    Absent values (missing, None, empty text) are left out; a wrongly shaped one is _UNREADABLE."""
    name = re.match(r"[A-Za-z_][A-Za-z0-9_]*", path).group()
    rest = path[len(name):]
    value = tool_input.get(name)
    items = value if isinstance(value, list) else [] if value is None else [value]
    out: list = []
    for item in items:
        if rest.startswith("[]."):
            if item is None:
                continue
            out.append(item.get(rest[3:]) if isinstance(item, dict) else _UNREADABLE)
        elif rest == "~" and isinstance(item, str):
            out.extend(re.split(r"[\s,;]+", item))
        else:
            out.append(item)
    return [v for v in out if v is not None and not (isinstance(v, str) and not v.strip())]


def _present(value) -> bool:
    return value is not None and not (isinstance(value, str) and not value.strip())


def _composite_keys(fmt, tool_input: dict, spec: dict, ctx, out: list,
                    url_projects=None) -> tuple[bool, bool, bool, bool]:
    """A {project, iid[, group]} entry: a key per value at `iid`, in the project at `project`. Without a project
    (and without a group): in the project of the key the tool's {url} entry gave (`url_projects`: None when no url
    value is present; a url value that gave no key, or keys in several projects, leaves the iid unreadable), else in
    the default repository. Returns (whether a value was at `iid`, unreadable, whether it is a group's work item: a
    value at `iid` with a group and no project names a work item but no key, whether the unreadable value is the
    project's fault: a project that is not a project path, or none and no default repository)."""
    iids = _path_values(tool_input, spec["iid"])
    if not iids:
        return False, False, False, False
    project = tool_input.get(spec["project"])
    group = tool_input.get(spec["group"]) if "group" in spec else None
    if not _present(project) and _present(group):
        return True, False, True, False
    if _present(project) and not isinstance(project, str):
        return True, True, False, True  # a numeric project ID: no key can be read from it
    if _present(project):
        base = project.strip()
        wrong_project = not _parse_key(fmt, f"{base}#1", ctx)
    elif url_projects is not None:
        distinct = list(dict.fromkeys(url_projects))
        base = distinct[0] if len(distinct) == 1 else None
        wrong_project = False
    else:
        base = ""  # the default repository
        wrong_project = ctx is None or not getattr(ctx, "default_repo", None)
    unreadable = False
    for iid in iids:
        number = _key_text(iid)
        key = None
        if number and base is not None:
            key = _parse_key(fmt, f"{base}#{number}" if base else f"#{number}", ctx)
        if key:
            out.append(key)
        else:
            unreadable = True
    return True, unreadable, False, unreadable and wrong_project


def _url_keys(fmt, tool_input: dict, spec: dict, ctx, out: list) -> tuple[bool, bool]:
    """A {url} entry: a URL the format reads as a key; one that names something else on the tracker
    (`foreign_url`: a merge request, an epic, a project) names nothing; any other value is unreadable. Returns
    (whether a value was there, unreadable)."""
    values = _path_values(tool_input, spec["url"])
    unreadable = False
    foreign = getattr(fmt, "foreign_url", None)
    for value in values:
        key = _parse_key(fmt, value, ctx) if isinstance(value, str) else None
        if key:
            out.append(key)
            continue
        try:
            elsewhere = isinstance(value, str) and foreign is not None and bool(foreign(value.strip(), ctx))
        except Exception:  # noqa: BLE001
            elsewhere = False
        if not elsewhere:
            unreadable = True
    return bool(values), unreadable


def _entry_keys(entry: dict, bare: str, tool_input: dict, fmt, ctx=None) -> tuple[list[str], bool, bool, bool]:
    """The keys a server's key_args entries name in the input; whether a value there could not be read as a key (its
    call then names work items no one can check: the gate refuses it); whether the key_args entries named a work
    item (a key, an unreadable value, or a group's work item), which makes a create or a scope tool a key write; and
    whether an unreadable value is a composite entry's project's fault (the format's hint then applies).
    {url} entries are read first: a project-less iid of a composite entry follows the URL's project. A plain key
    path is read without the default repository (it names a whole key; a bare number there is no key).
    Without key_args for the tool: the walk (the format's walk_keys when it has one), naming nothing. When the
    key_args entries find no value at all (an argument renamed in a server version the map was not verified for):
    the format's walk_keys without text (its iid arguments with their project), or else the bare ids under
    work-item id-like argument names; never keys in free text."""
    paths = (entry.get("key_args") or {}).get(bare)
    out: list[str] = []
    if paths is None:
        return out, _format_walk(fmt, tool_input, ctx, out), False, False
    unreadable, seen, group_item, wrong_project = False, False, False, False
    url_projects = None  # the projects of the keys the {url} entries gave; None: no url value present
    key_project = getattr(fmt, "key_project", None)
    for path in paths:
        if isinstance(path, dict) and "url" in path:
            url_keys: list[str] = []
            found, bad = _url_keys(fmt, tool_input, path, ctx, url_keys)
            out.extend(url_keys)
            seen, unreadable = seen or found, unreadable or bad
            if found:
                url_projects = list(url_projects or [])
                for key in url_keys:
                    try:
                        url_projects.append(key_project(key) if key_project else None)
                    except Exception:  # noqa: BLE001
                        url_projects.append(None)
    if url_projects is not None and None in url_projects:
        url_projects = []  # a project no one can read: a project-less iid stays unreadable
    plain_ctx = dataclasses.replace(ctx, default_repo=None) if ctx is not None else None
    for path in paths:
        if isinstance(path, dict):
            if "url" in path:
                continue
            found, bad, group, project_fault = _composite_keys(fmt, tool_input, path, ctx, out, url_projects)
            group_item = group_item or group
            wrong_project = wrong_project or project_fault
            seen, unreadable = seen or found, unreadable or bad
            continue
        for value in _path_values(tool_input, path):
            seen = True
            key = None if value is _UNREADABLE else _parse_key(fmt, value, plain_ctx)
            if key:
                out.append(key)
            else:
                unreadable = True
    if not seen:
        bad = _format_walk(fmt, tool_input, ctx, out, text=False, id_name=_work_item_id_like)
        unreadable = unreadable or bad
    return out, unreadable, bool(out) or unreadable or group_item, wrong_project


def _entry_kind(entry: dict, bare: str, action) -> str:
    if bare in entry.get("read_tools", ()):
        return "read"
    if isinstance(action, str) and action in (entry.get("read_actions") or {}).get(bare, ()):
        return "read"
    creates = entry.get("create_tools") or {}
    if bare in creates and (not creates[bare] or (isinstance(action, str) and action in creates[bare])):
        return "create"
    if bare in entry.get("scope_tools", ()):
        return "scope"
    return "write"


def _entry_names(entry: dict, bare: str) -> bool:
    """Whether a map names the tool: its reads, read actions, key arguments, creates, scope tools or contract tools."""
    for field in _MAP_FIELDS + ("write_tools",):
        if bare in (entry.get(field) or ()):
            return True
    tools_map = entry.get("tools")
    return isinstance(tools_map, dict) and bare in tools_map.values()


_EMPTY_MAP = {"read_tools": [], "read_actions": {}, "key_args": {}, "create_tools": {}, "scope_tools": []}


def _custom_tracker_map(name: str, entry) -> dict:
    """A custom tracker entry's map, validated as save-custom validates it; reads keep only plainly-read names and
    actions. Raises when the value is malformed."""
    if not isinstance(entry, dict):
        raise ValueError("the entry is not a mapping")
    where = f"custom trackers server '{name}'"
    listed = _names(entry.get("read_tools"), where, "read_tools")
    reads = [_bare(r) for r in listed if _is_read_name(r, prefixed=True)]
    tmap = _tracker_map(where, {k: entry.get(k) for k in _MAP_FIELDS if k != "read_tools"}, reads)
    tmap["read_actions"] = {t: [a for a in acts if _is_read_action(a)] for t, acts in tmap["read_actions"].items()}
    return {**tmap, "read_tools": reads}


def _tracker_entries(server: str, tracker_type: str, by_name: bool = True) -> list[tuple[str, dict]]:
    """The tracker map entries the server part of `mcp__<server>__<tool>` is, for this tracker type, as (id, map).

    Recognised as gate_servers recognises test-management servers: catalog servers by recognise hint; configured
    servers detected under another name; custom entries for this tracker by name (exact, or ending with `_<name>`). A
    malformed custom entry counts as matched with an empty map (every tool a write). An exact custom entry replaces
    `known` catalog matches, never a `recommended` one. With nothing matched, a server part containing the tracker's
    name gives one match with an empty map (not with by_name=False: real recognition only). Raises when the catalog
    cannot be read."""
    snorm = _gate_norm(server)
    spec = tools("trackers").get(tracker_type)
    if spec is None:
        return []
    matched: list[tuple[str, dict]] = []
    known_ids = {s["id"] for s in spec["servers"] if s["level"] == "known"}
    for s in spec["servers"]:
        if any(h and h in snorm for h in (_gate_norm(r) for r in s["recognise"])):
            matched.append((s["id"], s))
    try:
        for found in detect("trackers"):  # a configured server named something else
            if found["tool"] == tracker_type and _gate_norm(found["server"]) == snorm:
                matched.extend((s["id"], s) for s in spec["servers"] if s["id"] == found["server_id"])
    except Exception:  # noqa: BLE001
        pass  # name matching above still applies
    catalog_matches = len(matched)
    exact_custom = False
    try:
        entries = list(custom("trackers").items())
    except Exception:  # noqa: BLE001
        entries = []
    for name, entry in entries:
        n = _gate_norm(str(name))
        if not (snorm == n or snorm.endswith("_" + n)):
            continue
        if isinstance(entry, dict) and entry.get("tool") != tracker_type:
            continue  # an entry for another tracker
        try:
            tmap = _custom_tracker_map(str(name), entry)
        except Exception:  # noqa: BLE001  (matched by name, unreadable value: nothing is known to be a read)
            matched.append((str(name), dict(_EMPTY_MAP)))
            continue
        exact_custom = exact_custom or snorm == n
        matched.append((str(name), tmap))
    if exact_custom:
        matched = [m for i, m in enumerate(matched) if i >= catalog_matches or m[0] not in known_ids]
    if by_name and not matched and len(tracker_type) >= 4 and _gate_norm(tracker_type) in snorm:
        matched = [(spec["servers"][0]["id"] if spec["servers"] else tracker_type, dict(_EMPTY_MAP))]
    return matched


def tracker_classify(tool_name: str, tool_input: dict, tracker_type: str, by_name: bool = True) -> dict:
    """{kind: read | create | scope | write | unrecognised, keys: [key, ...], server: id or None} for an MCP call.

    The kind comes from the maps of the tracker servers the call's server part matches (_tracker_entries), checked in
    order read (read_tools, or read_actions listing the call's `action`), create, scope, else write. A recommended
    entry decides only the tools it names (with any other match naming them too); other tools are decided by the
    other matches; when several decide, the strictest wins. Keys are the values at the key_args paths of every
    matched server, each read with the tracker's key format; a value there that is not a key (a fraction, a bool, a
    list, junk text) adds `unreadable: True` (the hook refuses such a write), with the format's `hint` only when a
    composite entry's project was the fault (not a project path, or none and no default repository). Mapping
    entries ({project, iid[, group]}, {url}) are read with the active project's default repository and tracker URL
    (_key_context). Paths that find no value fall back to the format's walk_keys, or else to bare ids
    under work-item id-like argument names; a server with no key_args for the tool gives the keys of a walk over the
    whole input (the format's walk_keys when it has one, its unreadable flag honoured). A create or a scope tool that
    names a work item at a key path (or an unreadable value there) is a write. When the catalog cannot be read, a
    server part containing the tracker's name is a write. by_name=False drops both name-contains fallbacks: only
    real recognition (recognise hints, detected servers, custom entries) counts."""
    if not tool_name.startswith("mcp__") or "__" not in tool_name[5:]:
        return {"kind": "unrecognised", "keys": [], "server": None}
    server = tool_name[5:].rsplit("__", 1)[0]
    bare = _bare(tool_name)
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    fmt = _tracker_keys(tracker_type)
    ctx = _key_context(tracker_type)
    try:
        matched = _tracker_entries(server, tracker_type, by_name)
    except Exception:  # noqa: BLE001  (the catalog cannot be read)
        if by_name and _gate_norm(tracker_type) in _gate_norm(server):
            keys: list[str] = []
            bad = _format_walk(fmt, tool_input, ctx, keys)
            return _classified("write", keys, None, bad, fmt)
        return {"kind": "unrecognised", "keys": [], "server": None}
    if not matched:
        return {"kind": "unrecognised", "keys": [], "server": None}
    action = tool_input.get("action")
    # R17: a recommended (verified) entry decides only the tools it names, together with any other entry naming them
    # (the strictest wins, so a custom entry never widens a verified tool). A tool no recommended entry names is
    # decided by the other matches (custom, known, malformed: a tool they do not name is a write); none: a write.
    named = [m for m in matched if m[1].get("level") == "recommended" and _entry_names(m[1], bare)]
    if named:
        voters = named + [m for m in matched if m[1].get("level") != "recommended" and _entry_names(m[1], bare)]
    else:
        voters = [m for m in matched if m[1].get("level") != "recommended"]
    if voters:
        kind, winner = "read", voters[0][0]
        for server_id, entry in voters:
            found = _entry_kind(entry, bare, action)
            if _TRACKER_RANK[found] > _TRACKER_RANK[kind]:
                kind, winner = found, server_id
    else:
        kind, winner = "write", matched[0][0]
    keys: list[str] = []
    unreadable, path_named, wrong_project = False, False, False
    for _server_id, entry in matched:
        entry_keys, bad, named_item, project_fault = _entry_keys(entry, bare, tool_input, fmt, ctx)
        keys.extend(entry_keys)
        unreadable = unreadable or bad
        path_named = path_named or named_item
        wrong_project = wrong_project or project_fault
    if kind in ("create", "scope") and path_named:
        # a create or a scope tool that also names a work item at a key path (parentId, work_item_iid, an issue URL)
        # writes that work item
        kind = "write"
    if kind == "read":
        return {"kind": kind, "keys": [], "server": winner}
    return _classified(kind, keys, winner, unreadable, fmt, wrong_project)


def _classified(kind: str, keys: list, server, unreadable: bool, fmt, wrong_project: bool = False) -> dict:
    """tracker_classify's result: `unreadable` only when set, with the format's `hint` (how to name the project so
    the issue can be read) only when a composite entry's project was the fault (`wrong_project`)."""
    out = {"kind": kind, "keys": list(dict.fromkeys(keys)), "server": server}
    if unreadable:
        out["unreadable"] = True
        hint = getattr(fmt, "unreadable_hint", None)
        if hint and wrong_project:
            out["hint"] = hint
    return out


def status_line(setting: dict, category: str = "test_management") -> str:
    """The `assay setup check` line for a project's test_management setting, or (category trackers) for its tracker
    setting ({type, server?}): 'Azure Boards via azure-devops-mcp: read ✓ comment ✓ tag ✓ create ✓'."""
    if category == "trackers":
        kind = setting.get("type") or "?"
        label = (_category("trackers").get(kind) or {}).get("label") or kind
        wanted = setting.get("server")
        for found in detect("trackers"):
            if found["tool"] == kind and wanted in (None, found["server_id"], found["server"]):
                return found["status"]
        return f"{label} via {wanted or 'no server chosen'}: not detected in Claude Code"
    tool = setting.get("tool") or "?"
    wanted = setting.get("server")
    note = ""
    if tool != "?" and not is_catalog_tool(tool):  # Assay knows no status names for a tool outside the catalog
        statuses = setting.get("statuses") if isinstance(setting.get("statuses"), dict) else {}
        missing = [k for k in ("pass", "fail", "blocked") if not statuses.get(k)]
        if missing:
            note = f"; statuses missing: {', '.join(missing)} (run /assay:setup test-management)"
    for found in detect("test_management"):
        if found["tool"] == tool and wanted in (None, found["server_id"], found["server"]):
            return f"{tool} via {found['server']} ({found['report']}){note}"
    return (f"{tool} via {wanted or 'no server chosen'} (not detected in Claude Code: run /assay:setup "
            f"test-management){note}")
