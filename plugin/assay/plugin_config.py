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
import shutil
import subprocess
import time
from pathlib import Path

from assay import paths, procs, trackers
from assay.errors import Invalid

PREFIX = "CLAUDE_PLUGIN_OPTION_"
SUPPORTED_TRACKERS = trackers.names()
# Trackers Assay can call itself with a token; the others work only through their MCP server.
API_TRACKERS = trackers.api_names()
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
        stored = secrets.provider().get(tracker)
        if stored and stored != opts["tracker_token"]:
            stash_token(tracker, opts["tracker_token"])  # a different token is never written over the saved one
        else:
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


def option_defaults() -> dict:
    """{option: its default in the install form}, for the options that have one."""
    try:
        fields = json.loads((PLUGIN_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["userConfig"]
    except (OSError, ValueError, KeyError):
        return {}
    return {k: str(v["default"]) for k, v in fields.items() if isinstance(v, dict) and v.get("default") is not None}


def merged_options(opts: dict, saved: dict) -> dict:
    """The install answers to use when Claude Code's form gave `opts` and Assay has `saved` ones from before.

    Claude Code's form can come up empty although Assay still has the answers (a reinstall, another marketplace
    name). Someone who then fills in one field means to change that field. So a form that leaves out answers Assay
    has is laid over them: the fields it gives win, the others keep their saved values, and a field that only
    repeats the form's default is not an answer (Claude Code fills defaults in by itself). A form that answers
    every saved field replaces them, as it always did; so does any form when nothing is saved."""
    if not opts or not saved or all(k in opts for k in saved):
        return dict(opts)
    defaults = option_defaults()
    out = dict(saved)
    out.update({k: v for k, v in opts.items() if not (k in saved and defaults.get(k) == v)})
    return out


def current_options(env) -> dict:
    """The install answers: from the hook's environment when there (laid over the kept ones when the form gave only
    some), else the ones the session-start hook kept."""
    saved = saved_options()
    given = read_options(env)
    return merged_options(given, saved) if given else saved


# --- the tracker's MCP server ------------------------------------------------------------------

def _server_where(spec: dict) -> str:
    """Where a server runs: its url, else its command with its arguments (`npx -y @azure-devops/mcp acme`), so a
    package named only in the arguments recognises the server whatever it is called."""
    if spec.get("url"):
        return str(spec["url"])
    args = spec.get("args")
    parts = [spec.get("command") or ""] + (list(args) if isinstance(args, list) else [])
    return " ".join(str(p) for p in parts if p is not None and str(p)).strip()


# path -> ((mtime_ns, size), parsed JSON or None): ~/.claude.json is often megabytes and the hooks read the server list
# on every MCP call, so each source file is parsed at most once per change.
_JSON_CACHE: dict = {}


def _parse_json_file(f: Path):
    """The file's JSON, or None when it cannot be read or parsed."""
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _cached_json(f: Path):
    """The file's JSON (None when missing or unreadable), parsed again only when its (path, mtime_ns, size) changed."""
    try:
        st = f.stat()
    except OSError:
        _JSON_CACHE.pop(str(f), None)
        return None
    key = (st.st_mtime_ns, st.st_size)
    hit = _JSON_CACHE.get(str(f))
    if hit is not None and hit[0] == key:
        return hit[1]
    data = _parse_json_file(f)
    _JSON_CACHE[str(f)] = (key, data)
    return data


def _mcp_servers() -> list[tuple[str, str]]:
    """(name, url, or command and arguments) of every MCP server Claude Code knows: user and project scope in
    ~/.claude.json, the current folder's .mcp.json, and installed plugins (by name)."""
    out = []

    def collect(servers):
        if isinstance(servers, dict):
            for name, spec in servers.items():
                spec = spec if isinstance(spec, dict) else {}
                out.append((str(name), _server_where(spec)))

    for f in (Path.home() / ".claude.json", Path.cwd() / ".mcp.json"):
        data = _cached_json(f)
        if not isinstance(data, dict):
            continue
        collect(data.get("mcpServers"))
        for proj in (data.get("projects") or {}).values() if isinstance(data.get("projects"), dict) else []:
            if isinstance(proj, dict):
                collect(proj.get("mcpServers"))
    installed = _cached_json(Path.home() / ".claude" / "plugins" / "installed_plugins.json")
    if isinstance(installed, dict):
        plugins = installed.get("plugins", installed)
        if isinstance(plugins, (dict, list)):
            out.extend((str(name), "plugin") for name in plugins)
    return out


def tracker_mcp_available(tracker: str) -> bool:
    try:
        hints = trackers.get(tracker).mcp_hints
    except Invalid:
        hints = ()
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


# --- reinstalling keeps existing data and asks before changing it ------------------------------------
# Install answers that differ from settings already stored are not applied silently: `apply` records them as pending
# changes (names only, never a secret value) and applies what is new or the same. `reuse` then keeps or replaces them.

def _pending_file() -> Path:
    return paths.home() / "state" / "pending-changes.json"


def _stash_alias(tracker: str) -> str:
    return f"pending-{tracker}-token"


def stash_token(tracker: str, token: str) -> None:
    """Hold a token that differs from the saved one in the secrets store (never in pending_changes) until the user
    chooses keep or replace."""
    from assay import secrets

    secrets.provider().set(_stash_alias(tracker), token)


def pending_changes() -> list[dict]:
    try:
        data = json.loads(_pending_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    changes = data.get("changes") if isinstance(data, dict) else None
    return changes if isinstance(changes, list) else []


def _write_pending(changes: list[dict]) -> None:
    f = _pending_file()
    if not changes:
        _clear_pending()  # nothing pending: a stashed token the user never chose goes too
        return
    f.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"changes": changes}, fh, indent=2)
    os.chmod(f, 0o600)


def _clear_pending() -> None:
    from assay import secrets

    _pending_file().unlink(missing_ok=True)
    prov = secrets.provider()
    for tracker in SUPPORTED_TRACKERS:
        prov.delete(_stash_alias(tracker))


def existing_install(svc) -> dict | None:
    """What a reinstall found: {projects: [{key, tests, runs}], config_from, database}, or None on a fresh install."""
    from assay import config

    projects = svc.list_projects(include_archived=True)
    if not projects:
        return None
    counts = {}
    with svc.db.connect() as conn:
        for p in projects:
            tests = conn.execute("select count(*) as n from tests where project_id = %s", (p.id,)).fetchone()["n"]
            runs = conn.execute("""select count(*) as n from runs r join test_versions v on v.id = r.test_version_id
                                   join tests t on t.id = v.test_id where t.project_id = %s""", (p.id,)).fetchone()["n"]
            counts[p.key] = (tests, runs)
    url = config.load().get("database_url")
    database = config.split_database_password(url)[0] if url else f"local database in {paths.pg_dir()}"
    cfg_file = paths.config_file()
    return {"projects": [{"key": p.key, "tests": counts[p.key][0], "runs": counts[p.key][1]} for p in projects],
            "config_from": str(cfg_file) if cfg_file.exists() else None, "database": database}


def pending_message(svc) -> str | None:
    """The SessionStart sentence when install answers wait for a decision (exact wording)."""
    if not pending_changes():
        return None
    projects = svc.list_projects(include_archived=True)
    keys = ", ".join(p.key for p in projects)
    return (f"Assay found your existing data ({len(projects)} project(s): {keys}). Some install answers differ from "
            "your saved settings; run /assay:setup to keep or replace them.")


def read_environments(text: str) -> list[tuple]:
    """The "Test environments" answer, part by part and in order, without refusing the whole answer over one part:
    ("env", name, url) for a good `name=url`, ("bare", url) for a URL with no name in front, ("bad", message) for
    anything else. `apply` decides what a bare URL means; a part that cannot be used is left out and named."""
    parts = []
    for part in (p.strip() for p in (text or "").split(",")):
        if not part:
            continue
        if re.match(r"^https?://", part) and not re.match(r"^[A-Za-z0-9_-]{1,40}\s*=", part):
            parts.append(("bare", part))
            continue
        try:
            (name, url), = parse_environments(part).items()
            parts.append(("env", name, url))
        except Invalid as exc:
            parts.append(("bad", f"{exc.message}; it was left out"))
    return parts


def apply(opts: dict, backend_factory, replace: bool = False) -> dict:
    """Copy install-form settings into Assay. Returns {"applied": [...], "missing": [...]} (never values), plus
    "pending" (field names) when answers differ from settings already stored: those wait for `setup reuse`
    unless replace is true, and "problems" (sentences for the user) for parts of the "Test environments" answer that
    could not be used: they are left out and the other answers still go in, so one of them does not fail the
    install step on every session."""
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
    env_parts = read_environments(opts.get("environments") or "")
    envs = {p[1]: p[2] for p in env_parts if p[0] == "env"}
    applied, missing, pending = [], [], []

    def env_problems(known: dict) -> list[str]:
        """What to tell the user about the parts left out. A bare URL the project already has as an environment is
        that environment: nothing to say."""
        have = {(v.get("url") if isinstance(v, dict) else v or "").rstrip("/") for v in (known or {}).values()}
        out = []
        for part in env_parts:
            if part[0] == "bad":
                out.append(part[1])
            elif part[0] == "bare" and part[1].rstrip("/") not in have:
                out.append(f"environments: '{part[1]}' has no name, so it was left out; write it as "
                           f"name={part[1]} (for example dev1={part[1]})")
        return out

    problems: list[str] = []
    cfg = config.load()

    def conflict(field, saved, new, project=None, secret=False) -> bool:
        """True (and recorded) when a saved value differs from the answer and must wait for the user's choice."""
        if replace or saved in (None, "", {}) or saved == new:
            return False
        entry = {"field": field, "secret": secret}
        if project:
            entry["project"] = project
        if not secret:
            entry.update(saved=str(saved), new=str(new))
        pending.append(entry)
        return True

    def done():
        if not replace:
            _write_pending(pending)
        out = {"applied": applied, "missing": missing}
        if problems:
            out["problems"] = problems
        if pending:
            out["pending"] = [p["field"] for p in pending]
        return out

    if opts.get("database_url"):
        saved_url = cfg.get("database_url")
        new_url = config.split_database_password(opts["database_url"])[0]
        if not conflict("database_url", saved_url, new_url, secret=True):
            config.set_value("database_url", opts["database_url"])
            applied.append("database_url")
    if opts.get("browser_driver"):
        if not conflict("browser_driver", cfg.get("browser_driver"), opts["browser_driver"].lower()):
            config.set_value("browser_driver", opts["browser_driver"].lower())
            applied.append("browser_driver")
    alias = tracker
    token = opts.get("tracker_token")
    if replace and not token:
        token = secrets.provider().get(_stash_alias(tracker))
    if access == "api" and not token and not secrets.provider().get(alias) and tracker_mcp_available(tracker):
        # No token, but Claude Code already reaches the tracker through its MCP server: use that, ask for nothing.
        access = "mcp"
        applied.append("tracker_access=mcp")
    if token:
        if not conflict("tracker_token", secrets.provider().get(alias), token, secret=True):
            secrets.provider().set(alias, token)
            applied.append("tracker_token")
        else:
            stash_token(tracker, token)
    elif access == "api" and not secrets.provider().get(alias):
        missing.append("tracker_token")
    key = (opts.get("project_key") or "").upper()
    if not key:
        missing.append("project_key")
        return done()
    tracker_settings = {"type": tracker, "access": access}
    if opts.get("tracker_url"):
        tracker_settings["base_url"] = opts["tracker_url"].rstrip("/")
    if access == "api":
        tracker_settings["token_alias"] = alias
    if opts.get("tracker_email"):
        tracker_settings["email"] = opts["tracker_email"]
    if opts.get("tracker_project"):
        tracker_settings["project"] = opts["tracker_project"]  # the Azure DevOps team project
    if opts.get("tracker_repo"):
        tracker_settings["default_repo"] = opts["tracker_repo"]  # the GitLab default project, group/project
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
        problems.extend(env_problems({}))
    else:
        settings = dict(project.settings or {})
        saved_tracker = settings.get("tracker") or {}
        merged = dict(saved_tracker)
        type_differs = False
        for name, field in (("type", "tracker"), ("base_url", "tracker_url"), ("email", "tracker_email"),
                            ("project", "tracker_project"), ("default_repo", "tracker_repo")):
            if name in tracker_settings:
                if conflict(field, saved_tracker.get(name), tracker_settings[name], project=key):
                    type_differs = type_differs or name == "type"
                else:
                    merged[name] = tracker_settings[name]
        merged["access"] = tracker_settings["access"]
        if "token_alias" in tracker_settings and not type_differs:
            merged["token_alias"] = tracker_settings["token_alias"]
        settings["tracker"] = merged
        if envs:
            saved_envs = dict(settings.get("environments") or {})
            for name, url in envs.items():
                old = saved_envs.get(name)
                old_url = old.get("url") if isinstance(old, dict) else old
                if conflict(f"environments.{name}", old_url, url, project=key):
                    continue
                saved_envs[name] = {**old, "url": url} if isinstance(old, dict) else url
            settings["environments"] = saved_envs
        problems.extend(env_problems(settings.get("environments")))
        svc.update_project_settings(key, project.settings_version, settings)
        applied.append("project")
    stored_settings = svc.get_project(key).settings or {}
    from assay.trackers import active

    active.remember_settings(key, stored_settings)  # the hooks read the tracker from this record
    stored_tracker = stored_settings.get("tracker") or {}
    if (access == "api" and not stored_tracker.get("base_url")
            and not (tracker in trackers.names() and trackers.get(tracker).default_base_url)):  # GitLab: gitlab.com
        missing.append("tracker_url")
    if (access == "api" and tracker in trackers.names() and trackers.get(tracker).needs_email
            and not stored_tracker.get("email")
            and re.match(r"^https?://[^/]+\.atlassian\.net(/|$)", stored_tracker.get("base_url") or "")):
        missing.append("tracker_email")  # Jira Cloud API tokens go with the account's email
    if not conflict("active_project", cfg.get("active_project"), key):
        config.set_value("active_project", key)
    return done()


def backup_settings(svc) -> Path:
    """Copy config.yml, secrets.yml and every project's settings to ~/.assay/backups/<timestamp>/ (mode 0700/0600)."""
    import shutil

    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = paths.home() / "backups" / stamp
    n = 1
    while target.exists():
        n += 1
        target = paths.home() / "backups" / f"{stamp}-{n}"
    target.mkdir(parents=True, mode=0o700)
    for src in (paths.config_file(), paths.secrets_file()):
        if src.exists():
            dest = target / src.name
            shutil.copy2(src, dest)
            os.chmod(dest, 0o600)
    dest = target / "projects.json"
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({p.key: {"name": p.name, "settings_version": p.settings_version, "settings": p.settings}
                   for p in svc.list_projects(include_archived=True)}, fh, indent=2, sort_keys=True)
    return target


def reuse(mode: str, env, backend_factory) -> dict:
    """Decide the pending install answers: 'keep' drops them, 'replace' applies them after a backup."""
    changes = pending_changes()
    if not changes:
        raise Invalid("there are no pending install changes")
    opts = current_options(env)
    if mode == "keep":
        _clear_pending()
        if opts:
            remember_options(opts)
        return {"kept": [c["field"] for c in changes]}
    if not opts:
        raise Invalid("the install answers are not available to apply; set them with /plugin configure assay@assay")
    backup = backup_settings(backend_factory())
    result = apply(opts, backend_factory, replace=True)
    remember_options(opts)
    _clear_pending()
    return {"replaced": [c["field"] for c in changes], "backup": str(backup), **result}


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
    if os.environ.get("ASSAY_CI") == "1":  # CI runs the plugin from its checkout; `assay ci prepare` did the setup
        return False
    if not paths.venv_python().exists():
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


def _setup_shell() -> str:
    """A POSIX shell for bin/assay-setup: on Windows Git's bash or sh, never System32\\bash.exe (that one starts WSL,
    a different system)."""
    for name in ("bash", "sh"):
        found = shutil.which(name)
        if found and "system32" not in found.lower().replace("/", "\\"):
            return found
    return "/bin/sh"


def _spawn_setup(log: Path) -> None:
    with open(log, "ab") as out:
        subprocess.Popen([_setup_shell(), str(PLUGIN_ROOT / "bin" / "assay-setup")], stdout=out, stderr=out,
                         stdin=subprocess.DEVNULL, env=dict(os.environ, CLAUDE_PLUGIN_ROOT=str(PLUGIN_ROOT)),
                         **procs.detached())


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
