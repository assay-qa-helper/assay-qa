"""Claude Code hooks: session-start, user-prompt-submit, pre-tool-use.

Runs on Python 3.9 with only the stdlib and vendored PyYAML, so a missing venv still yields a
clear answer. The service is imported lazily through backend_factory; if that fails, gated calls
are blocked (fail closed) and everything else is allowed. PreToolUse deny = exit 2 + stderr.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from assay import dispatch
from assay._yaml import yaml

REGISTERED_AGENTS = {"test-reviewer": "test-reviewer", "explorer": "explorer", "tech-analyst": "tech-analyst"}
MARKER_AGENTS = {"test-reviewer", "explorer", "test-executor", "tech-analyst"}  # names of dispatch templates
FILE_WRITE_TOOLS = {"Write", "Edit", "NotebookEdit", "MultiEdit"}
ISSUE_KEY = re.compile(r"\b[A-Z][A-Z0-9]{1,15}-\d+\b")
POLICY_FILE = Path(__file__).resolve().parent / "policy" / "gates.yml"
SETUP_MSG = "Assay's database is unavailable ({reason}). Run /assay:setup, then retry."


@dataclass
class Decision:
    allow: bool
    message: str | None = None


def load_policy(path: Path | None = None) -> dict:
    raw = yaml.safe_load((path or POLICY_FILE).read_text(encoding="utf-8")) or {}
    groups = {k: list(v or []) for k, v in (raw.get("tool_groups") or {}).items()}
    patterns = dict(raw.get("bash_patterns") or {})

    def tools(items):
        out = []
        for it in items or []:
            out.extend(groups.get(it[1:], []) if str(it).startswith("$") else [it])
        return out

    def bash(items):
        return [patterns.get(it[1:], it) if str(it).startswith("$") else it for it in items or []]

    profiles = {}
    for name, block in (raw.get("profiles") or {}).items():
        block = block or {}
        profiles[name] = {
            "deny_tools": tools(block.get("deny_tools")),
            "deny_bash": bash(block.get("deny_bash")),
            "require": [{**r, "tools": tools(r.get("tools"))} for r in block.get("require") or []],
        }
    return {"groups": groups, "patterns": patterns, "profiles": profiles}


def effective_rules(policy: dict, profile: str) -> dict:
    empty = {"deny_tools": [], "deny_bash": [], "require": []}
    base = policy["profiles"].get(profile) or empty
    if profile == "main":
        return base
    common = policy["profiles"].get("_subagent") or empty
    return {k: [*common.get(k, []), *base.get(k, [])] for k in empty}


def resolve_profile(payload: dict) -> str:
    if not payload.get("agent_id"):
        return "main"
    agent_type = str(payload.get("agent_type") or "").rsplit(":", 1)[-1]
    if agent_type in REGISTERED_AGENTS:
        return REGISTERED_AGENTS[agent_type]
    marker = dispatch.read_marker()
    if marker and marker.get("agent") in MARKER_AGENTS:
        return str(marker["agent"])
    return "subagent-unknown"


def _tool_input(payload: dict) -> dict:
    ti = payload.get("tool_input")
    if not isinstance(ti, dict):
        return {}
    inner = ti.get("inputs")
    if isinstance(inner, dict) and isinstance(ti.get("name"), str):
        return {**inner, "_operation": ti["name"]}
    return ti


def tool_names(payload: dict) -> list[str]:
    """The tool name plus, for executeRead/Write wrappers, the wrapped operation as mcp__<server>__<op>."""
    tool = str(payload.get("tool_name") or "")
    names = [tool]
    ti = payload.get("tool_input")
    if isinstance(ti, dict) and tool.endswith(("executeRead", "executeWrite", "executeDestructive")) \
            and isinstance(ti.get("name"), str):
        names.append(tool.rsplit("__", 1)[0] + "__" + ti["name"])
    return names


def _matches(names: list[str], patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(n, p) for n in names for p in patterns)


def issue_key(payload: dict) -> str | None:
    def walk(v: Any):
        if isinstance(v, str):
            m = ISSUE_KEY.search(v)
            return m.group(0) if m else None
        if isinstance(v, dict):
            for k in ("issueId", "issueIdOrKey", "issueKey", "issue", "key", "id"):
                if k in v:
                    found = walk(v[k])
                    if found:
                        return found
            for x in v.values():
                found = walk(x)
                if found:
                    return found
        if isinstance(v, list):
            for x in v:
                found = walk(x)
                if found:
                    return found
        return None
    return walk(_tool_input(payload))


READ_TOOLS = {"Read", "Grep", "Glob"}
RAW_READERS = re.compile(r"\b(cat|head|tail|less|more|grep|egrep|rg|ag|jq|sed|awk|python[0-9.]*|node|ruby|perl|base64|"
                         r"xxd|od|strings|cp|mv|tar|zip|curl|scp|rsync|open)\b")
STATE_LOAD = re.compile(r"^\s*\S*playwright-cli\b[^|;&<>`$]*\sstate-load\s+\S+\s*$")


def _protected(paths_mod) -> list[Path]:
    return [paths_mod.secrets_file().expanduser().resolve(), paths_mod.browser_state_dir().expanduser().resolve(),
            paths_mod.ui_state_file().expanduser().resolve()]


def _touches_protected(target: Path, home: Path, protected: list[Path]) -> bool:
    for p in protected:
        if target == p or p in target.parents:
            return True  # the secret itself or inside it
        if target in p.parents and (target == home or home in target.parents):
            return True  # a folder of Assay's home that contains it (a recursive search would reach it)
    return False


def _qa_home_access(tool: str, ti: dict, profile: str = "") -> str | None:
    """Subagents may not write Assay's own files (config, marker, secrets), nor read secrets or saved
    browser sessions by any means. The tech analyst may write only to temporary folders."""
    from assay import paths

    home = paths.home().expanduser().resolve()
    protected = _protected(paths)
    if tool == "Bash":
        command = str(ti.get("command") or "")
        if "/net/" in command and RAW_READERS.search(command):
            return "raw network captures hold secrets until `assay run network` redacts them; agents never read them."
        if ("state/browser" in command or "secrets.yml" in command) and not STATE_LOAD.match(command):
            return "secrets and saved browser sessions are never readable by agents; the browser driver loads them itself."
        if not STATE_LOAD.match(command) and _touches_state(command, paths):
            return "Assay's state folder (UI control secret, saved browser sessions) is reserved for the main session."
        if re.search(r"\b(grep|rg|ag|ack|find|tar|zip|rsync|cp)\b[^|;&]*(\.assay\b|ASSAY_HOME)", command):
            return "searching or copying Assay's home folder is reserved for the main session."
        return None
    if tool not in FILE_WRITE_TOOLS and tool not in READ_TOOLS:
        return None
    raw = ti.get("file_path") or ti.get("notebook_path") or ti.get("path")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        target = Path(raw).expanduser().resolve()
    except OSError:
        return None
    if tool in READ_TOOLS:
        tmp = paths.tmp_dir().expanduser().resolve()
        if (tmp in target.parents) and "net" in target.relative_to(tmp).parts:
            return "raw network captures hold secrets until `assay run network` redacts them; agents never read them."
        if _touches_protected(target, home, protected):
            return "secrets and saved browser sessions are never readable by agents; the browser driver loads them itself."
        return None
    if profile == "tech-analyst":
        import tempfile

        allowed = [paths.tmp_dir().expanduser().resolve(), Path(tempfile.gettempdir()).resolve(),
                   Path("/tmp").resolve(), Path("/private/tmp")]
        if not any(target == a or a in target.parents for a in allowed):
            return "the tech analyst writes only to temporary files (~/.assay/tmp); it never changes repositories."
        return None
    if target == home or home in target.parents:
        return f"Assay's own files under {home} are written only through assay commands from the main session."
    return None


UI_MSG = "the Assay UI is for the person, not for agents"
HOST_PORT = re.compile(r"(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9_.-]+):(\d{1,10})(?!\d)")


def _ui_port() -> int | None:
    """The running UI's port from ui.json, or None when no UI is recorded."""
    from assay import paths

    try:
        port = json.loads(paths.ui_state_file().read_text(encoding="utf-8")).get("port")
    except (OSError, ValueError, AttributeError):
        return None
    return port if isinstance(port, int) and not isinstance(port, bool) else None


def _strings(v: Any):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for k, x in v.items():
            yield str(k)
            yield from _strings(x)
    elif isinstance(v, (list, tuple)):
        for x in v:
            yield from _strings(x)


def _loopback(host: str) -> bool:
    """Any spelling a browser or HTTP client would take to this machine: localhost (with a trailing dot or as a
    *.localhost name), loopback or unspecified IPv4/IPv6, and the short, integer and hex IPv4 forms (127.1,
    2130706433, 0x7f000001, 0)."""
    import ipaddress
    import socket

    h = host.strip("[]").rstrip(".").lower()
    if h == "localhost" or h.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        try:
            ip = ipaddress.IPv4Address(socket.inet_aton(h))
        except (OSError, ValueError):
            return False
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    return ip.is_loopback or ip.is_unspecified


def _names_ui(ti: Any) -> bool:
    """Any string in the tool input naming <loopback host>:<ui port>, whatever the tool."""
    port = _ui_port()
    if port is None:
        return False
    for text in _strings(ti):
        for m in HOST_PORT.finditer(text):
            if int(m.group(2)) == port and _loopback(m.group(1)):
                return True
    return False


STATE_NAME = "state"
HOME_REF = re.compile(r"(?<![\w-])\.assay(?![\w-])|\$\{?ASSAY_HOME\}?")
SPLIT = re.compile(r"[\s/;|&()<>=]+")


def _braces(word: str) -> list:
    m = re.search(r"\{([^{}]*)\}", word)
    if not m:
        return [word]
    out = []
    for alt in m.group(1).split(","):
        out.extend(_braces(word[:m.start()] + alt + word[m.end():]))
    return out


def _could_be_state(word: str, top_level: bool) -> bool:
    """True when a path component may name Assay's state folder: literally, through a glob or brace pattern, or
    (right below Assay's home) through a variable, a command substitution or `..`."""
    word = re.sub(r"[\\'\"]", "", word)
    if top_level and (not word or "$" in word or "`" in word or word in ("..", ".")):
        return True
    if word == "..":
        return True
    for alt in _braces(word):
        if alt == STATE_NAME:
            return True
        if any(c in alt for c in "*?[") and alt.strip("*?") and fnmatch.fnmatchcase(STATE_NAME, alt):
            return True
        if top_level and any(c in alt for c in "*?[") and fnmatch.fnmatchcase(STATE_NAME, alt):
            return True
    return False


def _touches_state(command: str, paths_mod) -> bool:
    """A command that may reach ~/.assay/state (ui.json with the UI's control secret, saved browser sessions,
    the agent marker), in any spelling a shell would expand."""
    home_spellings = {str(paths_mod.home()), str(paths_mod.home().expanduser().resolve())}
    refs = [m.end() for m in HOME_REF.finditer(command)]
    for h in home_spellings:
        start = command.find(h)
        while start != -1:
            refs.append(start + len(h))
            start = command.find(h, start + 1)
    if not refs:
        return False
    for end in refs:
        rest = command[end:]
        if rest.startswith("/"):
            top = SPLIT.split(rest[1:], maxsplit=1)[0]
            if _could_be_state(top, top_level=True):
                return True
    return any(_could_be_state(w, top_level=False) for w in SPLIT.split(command) if w)


def pre_tool_use(payload: dict, policy: dict, backend_factory: Callable[[], Any]) -> Decision:
    tool = str(payload.get("tool_name") or "")
    profile = resolve_profile(payload)
    rules = effective_rules(policy, profile)
    names = tool_names(payload)

    def deny(why: str) -> Decision:
        return Decision(False, f"[assay gate] profile={profile} tool={tool}: {why}")

    if _names_ui(payload.get("tool_input")):  # any tool, every profile, the main session included
        return deny(UI_MSG)
    if profile != "main":
        denied = _qa_home_access(tool, _tool_input(payload), profile)
        if denied:
            return deny(denied)
    if _matches(names, rules["deny_tools"]):
        return deny(f"this tool is not available to the {profile} agent; return the request to the main session.")
    if tool == "Bash":
        command = str(_tool_input(payload).get("command") or "")
        for pat in rules["deny_bash"]:
            if re.search(pat, command):
                return deny(f"this command is reserved for the main session (pattern {pat}).")

    applicable = [r for r in rules["require"] if _matches(names, r.get("tools") or [])]
    if not applicable:
        return Decision(True)
    try:
        svc = backend_factory()
    except Exception as exc:  # no venv, missing deps, database down: fail closed for gated calls only
        reason = getattr(exc, "message", None) or str(exc) or type(exc).__name__
        return deny(SETUP_MSG.format(reason=reason))
    key = issue_key(payload)
    if profile != "main":
        key = key or (dispatch.read_marker() or {}).get("key")
    for rule in applicable:
        if rule.get("predicate") != "gate_present":
            return deny(f"policy names unknown predicate '{rule.get('predicate')}'")
        gate = str(rule.get("gate"))
        message = str(rule.get("message") or f"gate {gate} required").replace("{key}", key or "<STORY-KEY>")
        if not key and profile == "main":
            continue  # not a write to a story Assay knows about
        if not key:
            return deny(message + " (no story key found in the tool input)")
        try:
            gates = svc.gate_status(key)
        except Exception as exc:
            if getattr(exc, "code", None) == "not_found":
                if profile == "main":
                    continue  # no QA session for this issue: unrelated tracker work is not gated
                return deny(message + f" (no QA session for {key})")
            return deny(SETUP_MSG.format(reason=getattr(exc, "message", None) or str(exc)))
        if gate not in gates:
            return deny(message)
    return Decision(True)


def _default_backend():
    from assay import config
    from assay.backend import get_backend

    return get_backend(config.load())


def session_start(env=None) -> str:
    from assay import plugin_config

    env = os.environ if env is None else env
    if plugin_config.bootstrap_needed():
        failure = plugin_config.last_failure()
        if failure and not plugin_config.setup_running():
            return (f"Assay: the automatic install failed: {failure} Tell the user what to fix, then run "
                    f"/assay:setup. Log: {plugin_config.setup_log()}")
        return "Assay: " + plugin_config.start_bootstrap()
    notes = []
    opts = plugin_config.read_options(env)
    if opts and plugin_config.options_changed(opts):
        try:
            out = plugin_config.apply(opts, _default_backend)
            plugin_config.remember_options(opts)
            if out["missing"]:
                notes.append("install settings still missing: " + ", ".join(out["missing"])
                             + " (run /assay:setup or /plugin configure assay@assay)")
        except Exception as exc:  # report, never block the session
            notes.append("could not apply install settings: " + (getattr(exc, "message", None) or str(exc)))
    return _status_line() + "".join("; " + n for n in notes)


def _status_line() -> str:
    try:
        from assay import config

        cfg = config.load()
        project, driver = cfg.get("active_project") or "none", cfg.get("browser_driver")
        svc = _default_backend()
        if cfg.get("active_project"):
            settings = svc.get_project(cfg["active_project"]).settings
            driver = driver or settings.get("browser_driver")
        db = "ok"
    except Exception as exc:
        db = "unavailable: " + (getattr(exc, "message", None) or str(exc) or type(exc).__name__)
        project = locals().get("project", "none")
        driver = locals().get("driver")
    return f"Assay: project {project}, browser driver {driver or 'unset'}, database {db}"


def user_prompt_submit(payload: dict) -> str:
    prompt = str(payload.get("prompt") or "").strip()
    m = ISSUE_KEY.match(prompt)
    if m and len(prompt.split()) <= 6:
        return (f"SYSTEM: '{m.group(0)}' looks like a story key. Invoke the assay:orchestrator skill "
                "to handle it.")
    return ""


def main(argv: list[str]) -> int:
    event = argv[0] if argv else ""
    try:
        payload = json.load(sys.stdin) if event in ("pre-tool-use", "user-prompt-submit") else {}
    except (json.JSONDecodeError, ValueError):
        payload = {}
    if event == "pre-tool-use":
        try:
            decision = pre_tool_use(payload, load_policy(), _default_backend)
        except Exception as exc:  # a broken hook must not silently open a gate
            sys.stderr.write(f"[assay gate] hook error: {exc}\n")
            return 2
        if not decision.allow:
            sys.stderr.write((decision.message or "[assay gate] denied") + "\n")
            return 2
        return 0
    if event == "session-start":
        print(session_start())
        return 0
    if event == "user-prompt-submit":
        out = user_prompt_submit(payload)
        if out:
            print(out)
        return 0
    sys.stderr.write(f"unknown hook event '{event}'\n")
    return 1
