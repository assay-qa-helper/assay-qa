"""Per-user configuration (config.yml) and local secrets (secrets.yml, mode 0600)."""
from __future__ import annotations

import copy
import os
import re
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from assay._yaml import yaml

from assay import paths
from assay.errors import Invalid

DEFAULTS: dict[str, Any] = {
    "mode": "solo",
    "user": {"name": None, "email": None},
    "active_project": None,
    "browser_driver": None,
    "database_url": None,
    "database_previous": None,
    "secrets": {"provider": "file"},
    "repo_paths": {},  # {"owner/name": "/this/machine/path"}: local folder for a repo, never stored in the project
    "environment_rules": {},  # {PROJECT: {env: [rules]}}: personal environment rules (assay env rule add --local)
    "machines": {},  # {name: {kind, endpoint|image|host, …}}: where this user's drivers run (assay machine add)
    "machine_for": {},  # {PROJECT: {env: {app: machine}}}: which machine an app runs on for this user
}
ALLOWED: dict[str, tuple | None] = {
    "mode": ("solo",),
    "user.name": None,
    "user.email": None,
    "active_project": None,
    "browser_driver": ("mcp", "cli", None),
    "database_url": None,
    "database_previous": None,  # the previous database_url, or the word "local"; written by `assay db use`
    "secrets.provider": ("file",),
    "ui.base_url": None,  # an http(s):// address, or None (checked in set_value)
}
for _agent in ("tech-analyst", "explorer", "test-reviewer", "test-executor"):
    ALLOWED[f"agents.{_agent}.model"] = ("sonnet", "opus", "haiku", "fable", None)
    ALLOWED[f"agents.{_agent}.effort"] = ("low", "medium", "high", "xhigh", "max", None)
ALLOWED["agents.stale_hours"] = None  # a positive number of hours (checked in set_value)


DB_PASSWORD_ALIAS = "database-password"


def split_database_password(url: str | None) -> tuple[str | None, str | None]:
    """Return the connection string without its password, and the password (None if it had none)."""
    if not url:
        return url, None
    if re.match(r"^postgres(?:ql)?://", url):
        parts = urlsplit(url)
        password = unquote(parts.password) if parts.password else None
        netloc = parts.netloc
        if password is not None:
            userinfo, host = netloc.rsplit("@", 1)
            netloc = f"{userinfo.split(':', 1)[0]}@{host}"
        query = parts.query
        pairs = parse_qsl(query, keep_blank_values=True)
        if any(k == "password" for k, _ in pairs):
            password = next(v for k, v in pairs if k == "password") or password
            query = urlencode([(k, v) for k, v in pairs if k != "password"])
        return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment)), password or None
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    try:
        params = conninfo_to_dict(url)
    except Exception as exc:  # psycopg raises ProgrammingError for unparsable strings
        raise Invalid("database_url is not a valid PostgreSQL connection string") from exc
    password = params.pop("password", None)
    return (make_conninfo(**params) if password else url), password or None


def _store_database_url(cfg: dict) -> bool:
    """Move a password found in database_url into secrets.yml. True when cfg changed."""
    url, password = split_database_password(cfg.get("database_url"))
    if password is None:
        return False
    set_secret(DB_PASSWORD_ALIAS, password)
    cfg["database_url"] = url
    return True


def _read_yaml(path) -> dict:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return data if isinstance(data, dict) else {}


def load() -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    data = _read_yaml(paths.config_file())
    for key, value in data.items():
        if isinstance(value, dict) and isinstance(cfg.get(key), dict):
            cfg[key].update(value)
        else:
            cfg[key] = value
    if _store_database_url(cfg):
        save(cfg)
    return cfg


def save(cfg: dict) -> None:
    path = paths.config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), encoding="utf-8")



def local_env_rules(project: str, env: str) -> list[dict]:
    """This user's personal rules for an environment of a project (never stored in the project)."""
    rules = ((load().get("environment_rules") or {}).get(project) or {}).get(env) or []
    return [r for r in rules if isinstance(r, dict)]


def set_local_env_rules(project: str, env: str, rules: list[dict]) -> None:
    cfg = load()
    per_project = cfg.setdefault("environment_rules", {}).setdefault(project, {})
    if rules:
        per_project[env] = rules
    else:
        per_project.pop(env, None)
        if not per_project:
            cfg["environment_rules"].pop(project, None)
    save(cfg)



def machines() -> dict:
    return {k: v for k, v in (load().get("machines") or {}).items() if isinstance(v, dict)}


def set_machine(name: str, entry: dict | None) -> None:
    cfg = load()
    found = cfg.setdefault("machines", {})
    if entry is None:
        found.pop(name, None)
    else:
        found[name] = entry
    save(cfg)


def machine_for(project: str, env: str, app: str) -> str:
    """The machine this user runs `app` of `env` on; `local` unless set."""
    per_project = (load().get("machine_for") or {}).get(project) or {}
    per_env = per_project.get(env) if isinstance(per_project, dict) else None
    name = per_env.get(app) if isinstance(per_env, dict) else None
    return name or "local"


def machine_uses() -> list[tuple[str, str, str, str]]:
    """(project, env, app, machine) for every machine assignment."""
    out = []
    for project, envs in (load().get("machine_for") or {}).items():
        for env, per_app in (envs or {}).items():
            out += [(project, env, app, m) for app, m in (per_app or {}).items()]
    return out


def set_machine_for(project: str, env: str, app: str, name: str | None) -> None:
    cfg = load()
    per_env = cfg.setdefault("machine_for", {}).setdefault(project, {}).setdefault(env, {})
    if name and name != "local":
        per_env[app] = name
    else:
        per_env.pop(app, None)
        if not per_env:
            cfg["machine_for"][project].pop(env, None)
        if not cfg["machine_for"][project]:
            cfg["machine_for"].pop(project, None)
    save(cfg)


def _coerce(value: str | None):
    if value is None or value.lower() in ("null", "none", ""):
        return None
    return value


def _positive_hours(dotted: str, value: str) -> float:
    import math

    try:
        hours = float(value)
    except (TypeError, ValueError):
        raise Invalid(f"{dotted} must be a positive number of hours, not '{value}'") from None
    if not math.isfinite(hours) or hours <= 0:
        raise Invalid(f"{dotted} must be a positive number of hours, not '{value}'")
    return hours


def set_value(dotted: str, value: str | None) -> dict:
    if dotted.startswith("repo_paths.") and len(dotted) > len("repo_paths."):
        cfg = load()  # the repo name (owner/name) may contain dots, so it is one key
        cfg.setdefault("repo_paths", {})[dotted[len("repo_paths."):]] = _coerce(value)
        save(cfg)
        return cfg
    if dotted not in ALLOWED:
        raise Invalid(f"unknown setting '{dotted}'; allowed: {', '.join(ALLOWED)}")
    v = _coerce(value)
    choices = ALLOWED[dotted]
    if choices is not None and v not in choices:
        raise Invalid(f"{dotted} must be one of {[c for c in choices if c is not None]}")
    if dotted == "ui.base_url" and v is not None:
        if not re.fullmatch(r"https?://\S+", v):
            raise Invalid(f"ui.base_url must start with http:// or https://, not '{v}'")
        v = v.rstrip("/")
    if dotted == "agents.stale_hours" and v is not None:
        v = _positive_hours(dotted, v)
    cfg = load()
    parts = dotted.split(".")
    node = cfg
    for p in parts[:-1]:
        node = node.setdefault(p, {})
    node[parts[-1]] = v
    if dotted == "database_url":
        _store_database_url(cfg)
        if v is None:
            delete_secret(DB_PASSWORD_ALIAS)
    save(cfg)
    return cfg


def _env_name(alias: str) -> str:
    return "ASSAY_SECRET_" + re.sub(r"[^A-Za-z0-9]", "_", alias).upper()


def secret(alias: str) -> str | None:
    env = os.environ.get(_env_name(alias))
    if env:
        return env
    value = _read_yaml(paths.secrets_file()).get(alias)
    return None if value is None else str(value)


def stored_secret(alias: str) -> str | None:
    """The value in secrets.yml, ignoring any ASSAY_SECRET_* override."""
    value = _read_yaml(paths.secrets_file()).get(alias)
    return None if value is None else str(value)


def secret_aliases() -> list[str]:
    return sorted(_read_yaml(paths.secrets_file()))


def _write_secrets(data: dict) -> None:
    path = paths.secrets_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(yaml.safe_dump(data, allow_unicode=True))
    os.chmod(path, 0o600)
    from assay import mcp_secrets

    mcp_secrets.write(data)  # Playwright MCP's copy of the credential fields follows every change


def delete_secret(alias: str) -> None:
    data = _read_yaml(paths.secrets_file())
    if alias in data:
        del data[alias]
        _write_secrets(data)


def set_secret(alias: str, value: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", alias):
        raise Invalid("secret alias may contain letters, digits, '.', '_' and '-'")
    data = _read_yaml(paths.secrets_file())
    data[alias] = value
    _write_secrets(data)
