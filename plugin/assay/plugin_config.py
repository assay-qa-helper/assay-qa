"""Claude Code install-form settings (plugin userConfig) and the automatic first-start install.

Claude Code asks for the userConfig fields when the plugin is installed and passes them to hook
processes as CLAUDE_PLUGIN_OPTION_<KEY>. The SessionStart hook installs Assay's environment in the
background when it is missing or outdated, then copies the settings into Assay's config, secrets and
project. The bootstrap part runs on any python3 (it runs before the venv exists).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

from assay import paths
from assay.errors import Invalid

PREFIX = "CLAUDE_PLUGIN_OPTION_"
SUPPORTED_TRACKERS = ("youtrack", "jira")
# Trackers Assay can call itself with a token; the others work only through their MCP server.
API_TRACKERS = ("youtrack", "jira")
ACCESS_MODES = ("api", "mcp")
PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SETUP_LOCK_MAX_AGE = 15 * 60


def read_options(env) -> dict:
    out = {}
    for name, value in env.items():
        if name.startswith(PREFIX) and value is not None and str(value).strip():
            out[name[len(PREFIX):].lower()] = str(value).strip()
    return out


# --- install answers outside hooks ------------------------------------------------------------
# Claude Code hands the install answers only to hook processes. When the first install fails and is finished later
# (by /assay:setup through Bash), they would be gone, and setup would ask for everything again. So the session-start
# hook keeps them: the token goes to Assay's secrets store at once, everything else to a file only the user can read.
SECRET_OPTIONS = ("tracker_token",)


def _saved_file() -> Path:
    return paths.home() / "state" / "install-options.json"


def save_options(opts: dict) -> None:
    from assay import config, secrets

    tracker = (opts.get("tracker") or "youtrack").lower()
    if opts.get("tracker_token") and tracker in SUPPORTED_TRACKERS:
        secrets.provider().set(tracker, opts["tracker_token"])
    keep = {k: v for k, v in opts.items() if k not in SECRET_OPTIONS}
    f = _saved_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(keep, fh, indent=2, sort_keys=True)
    os.chmod(f, 0o600)


def saved_options() -> dict:
    f = _saved_file()
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: str(v) for k, v in data.items() if isinstance(k, str) and v is not None and str(v).strip()}


def current_options(env) -> dict:
    """The install answers: from the hook's environment when there, else the ones the session-start hook kept."""
    return read_options(env) or saved_options()


# --- the tracker's MCP server ------------------------------------------------------------------

def _mcp_servers() -> list[tuple[str, str]]:
    """(name, url or command) of every MCP server Claude Code knows: user and project scope in ~/.claude.json, the
    current folder's .mcp.json, and installed plugins (by name)."""
    out = []

    def collect(servers):
        if isinstance(servers, dict):
            for name, spec in servers.items():
                spec = spec if isinstance(spec, dict) else {}
                out.append((str(name), str(spec.get("url") or spec.get("command") or "")))

    for f in (Path.home() / ".claude.json", Path.cwd() / ".mcp.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        collect(data.get("mcpServers"))
        for proj in (data.get("projects") or {}).values() if isinstance(data.get("projects"), dict) else []:
            if isinstance(proj, dict):
                collect(proj.get("mcpServers"))
    try:
        installed = json.loads((Path.home() / ".claude" / "plugins" / "installed_plugins.json").read_text())
        plugins = installed.get("plugins", installed) if isinstance(installed, dict) else {}
        out.extend((str(name), "plugin") for name in plugins)
    except (OSError, ValueError, AttributeError):
        pass
    return out


TRACKER_MCP_HINTS = {"youtrack": ("youtrack",), "jira": ("atlassian", "jira")}


def tracker_mcp_available(tracker: str) -> bool:
    hints = TRACKER_MCP_HINTS.get(tracker, ())
    return any(h in name.lower() or h in where.lower() for name, where in _mcp_servers() for h in hints)


def parse_environments(text: str) -> dict:
    envs = {}
    for part in (p.strip() for p in text.split(",")):
        if not part:
            continue
        if "=" not in part:
            raise Invalid(f"environments: write each one as name=url, separated by commas (got '{part}')")
        name, url = (s.strip() for s in part.split("=", 1))
        if not re.match(r"^[A-Za-z0-9_-]{1,40}$", name):
            raise Invalid(f"environments: '{name}' is not a valid name (letters, digits, - and _)")
        if not re.match(r"^https?://", url):
            raise Invalid(f"environments: the url for '{name}' must start with http:// or https://")
        envs[name] = url
    return envs


def fingerprint(opts: dict) -> str:
    return hashlib.sha256(json.dumps(opts, sort_keys=True).encode()).hexdigest()


def _fingerprint_file() -> Path:
    return paths.home() / "state" / "plugin-config.sha256"


def apply(opts: dict, backend_factory) -> dict:
    """Copy install-form settings into Assay. Returns {"applied": [...], "missing": [...]} (never values)."""
    from assay import config, secrets

    tracker = (opts.get("tracker") or "youtrack").lower()
    if tracker not in SUPPORTED_TRACKERS:
        raise Invalid(f"tracker '{tracker}' is not supported (supported: {', '.join(SUPPORTED_TRACKERS)})")
    access = (opts.get("tracker_access") or "api").lower()
    if access not in ACCESS_MODES:
        raise Invalid(f"tracker access must be one of {list(ACCESS_MODES)}")
    if access == "api" and tracker not in API_TRACKERS:
        raise Invalid(f"{tracker.capitalize()} works through its MCP server for now; set tracker access to mcp "
                      "and connect the tracker's MCP server in Claude Code")
    envs = parse_environments(opts["environments"]) if opts.get("environments") else {}
    applied, missing = [], []
    if opts.get("database_url"):
        config.set_value("database_url", opts["database_url"])
        applied.append("database_url")
    if opts.get("browser_driver"):
        config.set_value("browser_driver", opts["browser_driver"].lower())
        applied.append("browser_driver")
    alias = tracker
    if access == "api" and not opts.get("tracker_token") and not secrets.provider().get(alias) \
            and tracker_mcp_available(tracker):
        # No token, but Claude Code already reaches the tracker through its MCP server: use that, ask for nothing.
        access = "mcp"
        applied.append("tracker_access=mcp")
    if opts.get("tracker_token"):
        secrets.provider().set(alias, opts["tracker_token"])
        applied.append("tracker_token")
    elif access == "api" and not secrets.provider().get(alias):
        missing.append("tracker_token")
    key = (opts.get("project_key") or "").upper()
    if not key:
        missing.append("project_key")
        return {"applied": applied, "missing": missing}
    tracker_settings = {"type": tracker, "access": access}
    if opts.get("tracker_url"):
        tracker_settings["base_url"] = opts["tracker_url"].rstrip("/")
    if access == "api":
        tracker_settings["token_alias"] = alias
    if opts.get("tracker_email"):
        tracker_settings["email"] = opts["tracker_email"]
    svc = backend_factory()
    from assay.errors import NotFound

    try:
        project = svc.get_project(key)
    except NotFound:
        settings = {"tracker": tracker_settings}
        if envs:
            settings["environments"] = envs
        svc.create_project(key, opts.get("project_name") or key, settings)
        applied.append("project")
    else:
        settings = dict(project.settings or {})
        settings["tracker"] = {**(settings.get("tracker") or {}), **tracker_settings}
        if envs:
            settings["environments"] = {**(settings.get("environments") or {}), **envs}
        svc.update_project_settings(key, project.settings_version, settings)
        applied.append("project")
    stored_tracker = (svc.get_project(key).settings or {}).get("tracker") or {}
    if access == "api" and not stored_tracker.get("base_url"):
        missing.append("tracker_url")
    if (access == "api" and tracker == "jira" and not stored_tracker.get("email")
            and re.match(r"^https?://[^/]+\.atlassian\.net(/|$)", stored_tracker.get("base_url") or "")):
        missing.append("tracker_email")  # Jira Cloud API tokens go with the account's email
    config.set_value("active_project", key)
    return {"applied": applied, "missing": missing}


def options_changed(opts: dict) -> bool:
    f = _fingerprint_file()
    return not f.exists() or f.read_text().strip() != fingerprint(opts)


def remember_options(opts: dict) -> None:
    f = _fingerprint_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(fingerprint(opts))


# --- automatic install -------------------------------------------------------------------------

def _stamp_file() -> Path:
    return paths.venv_dir() / ".assay-stamp"


def plugin_stamp() -> str:
    """Changes when Assay's version or dependencies change (the venv only supplies dependencies;
    bin/assay runs the plugin's own code first on PYTHONPATH)."""
    pyproject = PLUGIN_ROOT / "pyproject.toml"
    if pyproject.exists():
        data = pyproject.read_bytes()
    else:  # running from an installed package (tests in CI, or a plain pip install)
        from importlib import metadata

        dist = metadata.distribution("assay-qa")
        data = json.dumps([dist.version, sorted(dist.requires or [])]).encode()
    return hashlib.sha256(data).hexdigest()


def bootstrap_needed() -> bool:
    if not (paths.venv_dir() / "bin" / "python").exists():
        return True
    stamp = _stamp_file()
    return not stamp.exists() or stamp.read_text().strip() != plugin_stamp()


def write_stamp() -> None:
    _stamp_file().write_text(plugin_stamp())


def _lock_file() -> Path:
    return paths.home() / "state" / "setup.lock"


def setup_running() -> bool:
    lock = _lock_file()
    return lock.exists() and time.time() - lock.stat().st_mtime < SETUP_LOCK_MAX_AGE


def setup_log() -> Path:
    return paths.home() / "logs" / "setup.log"


def _spawn_setup(log: Path) -> None:
    with open(log, "ab") as out:
        subprocess.Popen(["/bin/sh", str(PLUGIN_ROOT / "bin" / "assay-setup")], stdout=out, stderr=out,
                         stdin=subprocess.DEVNULL, start_new_session=True, env=dict(os.environ))


def start_bootstrap() -> str:
    """Start the install in the background unless one is already running. Returns a message for Claude."""
    log = setup_log()
    if not setup_running():
        log.parent.mkdir(parents=True, exist_ok=True)
        _lock_file().parent.mkdir(parents=True, exist_ok=True)
        _lock_file().write_text(str(os.getpid()))
        _spawn_setup(log)
    return ("Assay is installing its environment in the background (Python packages and a local database; "
            f"about a minute the first time). Progress: {log}. Tell the user, and run "
            "`assay setup check` before using Assay.")


def _failed_file() -> Path:
    return paths.home() / "state" / "setup.failed"


def last_failure() -> str | None:
    f = _failed_file()
    return f.read_text().strip() or "the install failed" if f.exists() else None


def clear_failure() -> None:
    _failed_file().unlink(missing_ok=True)
