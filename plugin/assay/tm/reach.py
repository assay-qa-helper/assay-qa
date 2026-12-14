"""Reaching the project's test-management tool from Assay's own code, through the MCP server the user already set up.

`test_management.server` names a server of the integration catalog (or a custom one). Its entry is looked up in
Claude Code's configuration and the server is started (or connected to) the same way. No credentials are stored or
asked for: what the entry gives is all Assay uses. Two outcomes:

- **direct**: Assay starts or reaches the server itself and reads it in code;
- **carried**: it cannot (no entry on this machine, settings only Claude Code can fill in, a login only the host
  holds, or the server does not start) — an agent then makes the same read calls and hands the answers to Assay.

Assay's code only ever calls the server's read tools (`ReadOnlyClient`)."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from assay import integrations
from assay.errors import Invalid, Unavailable
from assay.mcp_client import McpClient, McpResult

CATEGORY = "test_management"
# The servers Assay has a reader for (assay.tm.readers): server id -> reader name.
READER_SERVERS = {"xray-cloud-plugin": "xray-cloud", "uarlouski-testrail-mcp-server": "testrail",
                  "lucius-mcp": "allure-testops"}
# Tools the catalog keeps gated for agents because one of their arguments makes them write (TestRail's get_cases can
# write an output_file). Assay's own reader may call them, never with those arguments: {server: {tool: (argument…)}}.
READER_ONLY_TOOLS = {"uarlouski-testrail-mcp-server": {"get_cases": ("output_file",)}}
# Read tools of a server the catalog has not confirmed for agents (level "known": every tool of it stays gated for
# them). Assay's own reader calls exactly these, seen in the server's tools/list and tried on 2026-12-14.
READER_TOOLS = {"lucius-mcp": ("list_test_cases", "get_test_case_details", "list_test_suites",
                               "get_test_suite_contents")}
_VAR = re.compile(r"\$\{([^}]+)\}")


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _catalog_server(server_id: str) -> dict | None:
    for tool in integrations.tools(CATEGORY):
        for s in integrations.servers(CATEGORY, tool):
            if s["id"] == server_id:
                return s
    return None


def read_tools(server_id: str) -> list[str]:
    """The tools Assay may call on this server: the catalog's (or the saved custom mapping's) read allow-list."""
    s = _catalog_server(server_id)
    if s:
        return list(dict.fromkeys([*(s.get("read_tools") or []), *READER_TOOLS.get(server_id, ())]))
    entry = integrations.custom(CATEGORY).get(server_id) or {}
    return list(entry.get("read_tools") or [])


def _hints(server_id: str) -> list[str]:
    s = _catalog_server(server_id)
    return [_norm(h) for h in (s.get("recognise") if s else None) or [server_id]] + [_norm(server_id)]


def _matches(name: str, hints: list[str]) -> bool:
    """A configured server is the catalog's server only by its exact name (or, for a plugin's server, the plugin's
    exact name): a name that merely contains a hint is someone else's server."""
    n = _norm(name)
    return any(h and (n == h or (h.startswith("plugin-") and n.startswith(h + "-"))) for h in hints)


def _load(path: Path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _project_approvals() -> tuple[set, set, bool]:
    """What Claude Code recorded about this repository's own `.mcp.json` servers: (approved, refused, all approved).
    A server from a repository is never started unless the user approved it there."""
    approved, refused, every = set(), set(), False
    user = _load(Path.home() / ".claude.json") or {}
    here = (user.get("projects") or {}).get(str(Path.cwd())) or {}
    for data in (here, _load(Path.cwd() / ".claude" / "settings.local.json") or {},
                 _load(Path.cwd() / ".claude" / "settings.json") or {},
                 _load(Path.home() / ".claude" / "settings.json") or {}):
        approved |= {n for n in data.get("enabledMcpjsonServers") or [] if isinstance(n, str)}
        refused |= {n for n in data.get("disabledMcpjsonServers") or [] if isinstance(n, str)}
        every = every or data.get("enableAllProjectMcpServers") is True
    return approved, refused, every


def _tiers() -> list[list[tuple[str, dict, str, str | None]]]:
    """The configured servers, most trusted place first: the user's own entries (for this project, then for every
    project), the plugins the user installed, and last the repository's `.mcp.json` — only the servers of it that
    Claude Code has approved. Each item: (server name, entry, where it was found, plugin root)."""
    def items(servers, where, root=None, prefix=""):
        return [(prefix + name, entry, where, root) for name, entry in
                (servers.items() if isinstance(servers, dict) else ()) if isinstance(entry, dict)]

    user_file = Path.home() / ".claude.json"
    user = _load(user_file) or {}
    here = (user.get("projects") or {}).get(str(Path.cwd())) or {}
    tiers = [items(here.get("mcpServers"), f"{user_file} (this project)"), items(user.get("mcpServers"), str(user_file))]

    plugins = []
    installed = (_load(Path.home() / ".claude" / "plugins" / "installed_plugins.json") or {}).get("plugins") or {}
    switched = (_load(Path.home() / ".claude" / "settings.json") or {}).get("enabledPlugins") or {}
    for ident, installs in installed.items() if isinstance(installed, dict) else ():
        if switched.get(ident) is False:
            continue  # installed but switched off
        for inst in installs if isinstance(installs, list) else [installs]:
            root = Path(str((inst or {}).get("installPath") or ""))
            if not root.is_dir():
                continue
            plugin = str(ident).split("@", 1)[0]
            for f in (root / ".mcp.json", root / ".claude-plugin" / "plugin.json"):
                plugins += items((_load(f) or {}).get("mcpServers"), str(f), str(root), f"plugin_{plugin}_")
    tiers.append(plugins)

    approved, refused, every = _project_approvals()
    repo = Path.cwd() / ".mcp.json"
    tiers.append([i for i in items((_load(repo) or {}).get("mcpServers"), str(repo))
                  if i[0] not in refused and (every or i[0] in approved)])
    return tiers


def _unapproved(server_id: str) -> list[str]:
    """Names of matching servers in the repository's `.mcp.json` that Claude Code has not approved."""
    hints = _hints(server_id)
    approved, refused, every = _project_approvals()
    servers = (_load(Path.cwd() / ".mcp.json") or {}).get("mcpServers") or {}
    return [n for n in servers if _matches(n, hints) and (n in refused or not (every or n in approved))]


def child_environment(entry_env: dict | None = None) -> dict:
    """The environment a started server gets: this process's, as Claude Code itself passes it on (servers read their
    login from it), without Assay's own variables, plus the entry's."""
    base = {k: v for k, v in os.environ.items() if not k.upper().startswith("ASSAY_")}
    return {**base, **(entry_env or {})}


def _expand(value, root: str | None, unfilled: list[str]):
    if isinstance(value, list):
        return [_expand(v, root, unfilled) for v in value]
    if isinstance(value, dict):
        return {k: _expand(v, root, unfilled) for k, v in value.items()}
    if not isinstance(value, str):
        return value

    def fill(m):
        name = m.group(1)
        if name == "CLAUDE_PLUGIN_ROOT" and root:
            return root
        if name == "HOME":
            return str(Path.home())
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) and name in os.environ:
            return os.environ[name]
        unfilled.append(name)
        return m.group(0)

    return _VAR.sub(fill, value)


def find_server_entry(server_id: str) -> dict | None:
    """The Claude Code configuration entry of the server: {name, where, type, command, args, env, url, headers,
    unfilled}. `unfilled` lists the ${…} values Assay cannot fill in (Claude Code fills them from its own settings).
    The most trusted place that has it wins; two matching entries in one place are refused, never guessed."""
    hints = _hints(server_id)
    for tier in _tiers():
        found = [c for c in tier if _matches(c[0], hints)]
        if len(found) > 1:
            raise Unavailable(f"more than one configured server matches {server_id}: "
                              f"{', '.join(sorted(c[0] for c in found))}; remove or rename one", code="mcp_unreachable")
        if not found:
            continue
        name, entry, where, root = found[0]
        unfilled: list[str] = []
        kind = entry.get("type") or ("http" if entry.get("url") and not entry.get("command") else "stdio")
        return {"name": name, "where": where, "type": kind, "root": root,
                "command": _expand(entry.get("command"), root, unfilled),
                "args": _expand(entry.get("args") or [], root, unfilled),
                "env": _expand(entry.get("env") or {}, root, unfilled),
                "url": _expand(entry.get("url"), root, unfilled),
                "headers": _expand(entry.get("headers") or {}, root, unfilled), "unfilled": unfilled}
    return None


def _setting(settings) -> dict:
    tm = (settings or {}).get("test_management") or {}
    return tm if tm.get("tool") and tm.get("server") else {}


def _client_for(entry: dict, timeout: float) -> McpClient:
    if entry["unfilled"]:
        raise Unavailable("the server's settings are filled in by Claude Code "
                          f"({', '.join(sorted(set(entry['unfilled'])))}); Assay cannot start it alone",
                          code="mcp_unreachable")
    if entry["type"] in ("http", "sse", "streamable-http"):
        if not entry["headers"]:
            raise Unavailable("the server is signed in through Claude Code (no key in its entry); only Claude Code "
                              "can call it", code="mcp_unreachable")
        return McpClient.http(entry["url"], entry["headers"], timeout)
    if not entry["command"]:
        raise Unavailable("the server's entry has no command to start", code="mcp_unreachable")
    return McpClient.stdio([entry["command"], *entry["args"]], child_environment(entry["env"]), entry["root"],
                           timeout, inherit_environment=False)


class ReadOnlyClient:
    """An MCP client that calls only the server's read tools: anything else is refused before it is sent."""

    def __init__(self, client: McpClient, server_id: str):
        self._client, self.server_id, self._reads = client, server_id, set(read_tools(server_id))
        self._guarded = READER_ONLY_TOOLS.get(server_id, {})

    def __enter__(self) -> "ReadOnlyClient":
        self._client.__enter__()
        return self

    def __exit__(self, *exc) -> None:
        self._client.__exit__(*exc)

    def list_tools(self) -> list[dict]:
        return self._client.list_tools()

    def call(self, tool: str, arguments: dict | None = None) -> McpResult:
        if tool in self._guarded:
            used = [a for a in self._guarded[tool] if (arguments or {}).get(a) is not None]
            if used:
                raise Invalid(f"{tool} with {', '.join(used)} writes a file: Assay's code only reads",
                              code="tm_write_refused")
        elif tool not in self._reads:
            raise Invalid(f"{tool} is not a read tool of {self.server_id}: Assay's code only reads the "
                          "test-management tool; writes go through the publish operation", code="tm_write_refused")
        return self._client.call(tool, arguments)


def open_reader_client(settings, timeout: float = 60.0) -> ReadOnlyClient:
    """A read-only client for the project's test-management server, not yet started (use it in `with`)."""
    tm = _setting(settings)
    if not tm:
        raise Unavailable("the project has no test-management tool configured (assay:setup)", code="mcp_unreachable")
    entry = find_server_entry(tm["server"])
    if entry is None:
        waiting = _unapproved(tm["server"])
        if waiting:
            raise Unavailable(f"{', '.join(waiting)} is defined in this repository's .mcp.json and not approved in "
                              "Claude Code; Assay starts a repository's server only after you approved it there",
                              code="mcp_unreachable")
        raise Unavailable(f"no entry for {tm['server']} in Claude Code's configuration on this machine",
                          code="mcp_unreachable")
    client = ReadOnlyClient(_client_for(entry, timeout), tm["server"])
    client.started = {"name": entry["name"], "where": entry["where"],
                      "command": " ".join([str(entry["command"]), *map(str, entry["args"])]) if entry["command"]
                      else entry["url"]}
    return client


def reach(settings, with_tools: bool = False, timeout: float = 60.0) -> dict:
    """Can Assay read the project's test-management tool itself? {way: direct | carried | none, server, reason,
    tools, reader, missing_read_tools}. Never raises for an unreachable server: that is the answer `carried`."""
    tm = _setting(settings)
    if not tm:
        return {"way": "none", "server": None, "reader": None, "tools": 0,
                "reason": "no test-management tool is configured for this project (assay:setup)"}
    server = tm["server"]
    reader = READER_SERVERS.get(server)
    out = {"way": "carried", "server": server, "tool": tm["tool"], "reader": reader, "tools": 0, "reason": ""}
    notes = [] if reader else ["no reader for this server yet: its tests cannot be imported until its read tools "
                               "are confirmed"]
    try:
        with open_reader_client(settings, timeout) as client:
            tools = client.list_tools()
            out["started"] = client.started  # exactly what Assay started, for the user to see
    except Unavailable as e:
        from assay.service.anomalies import redact_anomaly_text  # what a server prints may hold its credentials

        out["reason"] = "; ".join([redact_anomaly_text(e.message), *notes])
        return out
    names = {t.get("name") for t in tools}
    out.update(way="direct", tools=len(tools), missing_read_tools=sorted(set(read_tools(server)) - names),
               reason="; ".join(["Assay starts the server itself and reads it in code", *notes]))
    if with_tools:
        out["tool_list"] = [{"name": t.get("name"), "description": (t.get("description") or "")[:200],
                             "inputSchema": t.get("inputSchema")} for t in tools]
    return out
