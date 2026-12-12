"""Helpers shared by command groups."""
from __future__ import annotations

import sys
from pathlib import Path

from assay import config
from assay.backend import get_backend
from assay.cli import arg
from assay.errors import Invalid, NotFound

PROJECT_ARG = arg("--project", default=None, help="project key (default: active project)")


BACKENDS: list = []  # the services this command created; the CLI reads their alias_hits after the handler runs


def backend():
    svc = get_backend(config.load())
    BACKENDS.append(svc)
    return svc


def project_key(args) -> str:
    given = getattr(args, "project", None)
    if given:
        return given
    key = config.load().get("active_project")
    if not key:
        raise Invalid("no project given and no active project; run: assay project use KEY")
    try:
        backend().get_project(key)
    except NotFound:
        raise Invalid(f"active project {key} does not exist in this database; "
                      "choose one with: assay project use KEY") from None
    return key


def read_text(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    p = Path(path)
    if not p.is_file():
        raise Invalid(f"file not found: {path}")
    return p.read_bytes().decode("utf-8")  # byte-exact: no newline translation, so a hash of the file matches the body


def coerce(value: str):
    """CLI values: true/false/null/integers and JSON objects or lists become JSON types; the rest stays a string."""
    stripped = value.strip()
    if stripped[:1] in ("{", "["):
        import json

        try:
            return json.loads(stripped)
        except json.JSONDecodeError as exc:
            from assay.errors import Invalid

            raise Invalid(f"'{value}' looks like JSON but is not valid: {exc.msg}") from exc
    low = value.lower()
    if low in ("true", "false"):
        return low == "true"
    if low in ("null", "none"):
        return None
    if value.lstrip("-").isdigit():
        return int(value)
    return value


def set_dotted(d: dict, dotted: str, value) -> dict:
    node = d
    parts = dotted.split(".")
    for p in parts[:-1]:
        nxt = node.get(p)
        if not isinstance(nxt, dict):
            nxt = node[p] = {}
        node = nxt
    if value is None:
        node.pop(parts[-1], None)
    else:
        node[parts[-1]] = value
    return d
