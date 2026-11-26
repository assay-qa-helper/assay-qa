"""Per-user configuration (config.yml) and local secrets (secrets.yml, mode 0600)."""
from __future__ import annotations

import copy
import os
import re
from typing import Any

from assay._yaml import yaml

from assay import paths
from assay.errors import Invalid

DEFAULTS: dict[str, Any] = {
    "mode": "solo",
    "user": {"name": None, "email": None},
    "active_project": None,
    "browser_driver": None,
    "database_url": None,
}
ALLOWED: dict[str, tuple | None] = {
    "mode": ("solo",),
    "user.name": None,
    "user.email": None,
    "active_project": None,
    "browser_driver": ("mcp", "cli", None),
    "database_url": None,
}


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
    return cfg


def save(cfg: dict) -> None:
    path = paths.config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), encoding="utf-8")


def _coerce(value: str | None):
    if value is None or value.lower() in ("null", "none", ""):
        return None
    return value


def set_value(dotted: str, value: str | None) -> dict:
    if dotted not in ALLOWED:
        raise Invalid(f"unknown setting '{dotted}'; allowed: {', '.join(ALLOWED)}")
    v = _coerce(value)
    choices = ALLOWED[dotted]
    if choices is not None and v not in choices:
        raise Invalid(f"{dotted} must be one of {[c for c in choices if c is not None]}")
    cfg = load()
    parts = dotted.split(".")
    node = cfg
    for p in parts[:-1]:
        node = node.setdefault(p, {})
    node[parts[-1]] = v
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


def secret_aliases() -> list[str]:
    return sorted(_read_yaml(paths.secrets_file()))


def set_secret(alias: str, value: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", alias):
        raise Invalid("secret alias may contain letters, digits, '.', '_' and '-'")
    path = paths.secrets_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = _read_yaml(path)
    data[alias] = value
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(yaml.safe_dump(data, allow_unicode=True))
    os.chmod(path, 0o600)
