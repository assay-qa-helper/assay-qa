"""The publish operation: the short-lived window in which writes to a test-management MCP server are allowed.

The main session opens it (`assay tm approve --scope ...`) only after the user said yes; it ends after 30 minutes
or at `assay tm done`. The state lives in $ASSAY_HOME/state/tm-operation.json. A missing, expired, unreadable or
malformed file means no operation is open (fail closed).

The PreToolUse hook runs on Python 3.9: keep this module to the standard library and 3.9 syntax."""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

DEFAULT_MINUTES = 30
MAX_MINUTES = 240


def state_file() -> Path:
    from assay import paths

    return paths.home() / "state" / "tm-operation.json"


def open(scope: str, minutes: int = DEFAULT_MINUTES) -> dict:  # noqa: A001 (the plan's name)
    """Open (or renew) the publish operation; returns {scope, opened_at, expires_at, minutes}."""
    from assay.errors import Invalid

    scope = (scope or "").strip()
    if not scope:
        raise Invalid("a publish operation needs --scope: what the user approved publishing")
    if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= MAX_MINUTES:
        raise Invalid(f"--minutes must be between 1 and {MAX_MINUTES}")
    now = time.time()
    op = {"scope": scope, "opened_at": now, "expires_at": now + minutes * 60, "minutes": minutes}
    path = state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(op, f)
    os.replace(str(tmp), str(path))
    return dict(op)


def current():
    """The open operation, or None when there is none, it expired, or the file is unreadable or malformed."""
    try:
        op = json.loads(state_file().read_text(encoding="utf-8"))
        expires = op["expires_at"]
        if isinstance(expires, bool) or not isinstance(expires, (int, float)) or not expires == expires:
            return None
        now = time.time()
        if not isinstance(op.get("scope"), str) or now >= expires:
            return None
        opened = op.get("opened_at")
        limit = MAX_MINUTES * 60
        # a state file nobody wrote through `open` (a far-future or back-dated expiry) is not an operation
        if isinstance(opened, bool) or not isinstance(opened, (int, float)) or opened > now \
                or expires - opened > limit or expires > now + limit:
            return None
        return op
    except Exception:  # missing, corrupt, wrong shape: closed
        return None


def close() -> bool:
    """End the operation; True when one was open."""
    was_open = current() is not None
    try:
        state_file().unlink()
    except FileNotFoundError:
        pass
    return was_open


# --- which MCP tools the gate guards --------------------------------------------------------------------------------

_LOOKS_LIKE_TM = ("xray", "testrail", "allure", "testops", "tcm", "zephyr", "qase", "testmo", "practitest")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9_-]", "_", s.lower())


def _server_part(tool_name: str):
    """`mcp__<server>__<tool>` -> `<server>` (plugin servers are `plugin_<plugin>_<server>`); None if not MCP."""
    if not tool_name.startswith("mcp__") or "__" not in tool_name[5:]:
        return None
    return tool_name[5:].rsplit("__", 1)[0]


def classify(tool_name: str):
    """(gated, why) for an MCP tool call: gated is True when the tool belongs to a recognised test-management
    server and is not on that server's read_tools allow-list. Everything else about it (write_tools maps) is
    irrelevant: a tool not known to be a read is a write. A non-MCP tool, or an MCP tool of a server that is not
    a test-management server, is not gated. If the catalog or custom config cannot be read, a tool that looks like
    a test-management one (by its server name) is gated."""
    server = _server_part(tool_name)
    if server is None:
        return False, ""
    snorm = _norm(server)
    try:
        from assay import integrations

        bare = integrations._bare(tool_name)
        matched = []  # (server id, read tools) of the recognised servers this tool's server is
        broad = []  # servers of a test-management tool whose name the server part merely contains
        for tool, spec in integrations.tools("test_management").items():
            tool_hints = {_norm(tool), _norm(tool).split("-")[0].split("_")[0]}
            tool_hit = any(h and len(h) >= 4 and h in snorm for h in tool_hints)
            for s in spec["servers"]:
                hints = {_norm(h) for h in s["recognise"]}
                if any(h and h in snorm for h in hints):
                    matched.append((s["id"], s["read_tools"]))
                elif tool_hit:
                    broad.append((s["id"], s["read_tools"]))
        try:
            for found in integrations.detect("test_management"):  # a configured server named something else
                if _norm(found["server"]) == snorm:
                    for s in integrations.servers("test_management", found["tool"]):
                        if s["id"] == found["server_id"]:
                            matched.append((s["id"], s["read_tools"]))
        except Exception:
            pass  # name matching above still applies
        custom_failed = False
        try:
            entries = integrations.custom("test_management").items()
        except Exception:
            entries, custom_failed = [], True
        for name, entry in entries:
            try:  # one malformed entry is skipped, not fatal
                n = _norm(name)
                if snorm == n or snorm.endswith("_" + n):
                    matched.append((name, [integrations._bare(r) for r in entry.get("read_tools") or ()]))
            except Exception:
                custom_failed = True
        if custom_failed and not matched and not broad:  # nothing recognised and the custom list is unreliable
            looks = any(w in snorm for w in _LOOKS_LIKE_TM)
            return looks, "the custom integrations could not be read" if looks else ""
    except Exception:
        looks = any(w in snorm for w in _LOOKS_LIKE_TM)
        return looks, "the integration catalog could not be read" if looks else ""
    if not matched:
        matched = broad[:1] and [(broad[0][0], [])] or []  # recognised only by name: nothing is known to be a read
    if not matched:
        return False, ""
    if any(bare in reads for _id, reads in matched):
        return False, ""
    return True, matched[0][0]
