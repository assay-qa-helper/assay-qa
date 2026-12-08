"""Use a stored secret without ever showing it: fill a browser field, or run a command with it in its environment.
The value goes from Assay's own process to the child; nothing here prints it, and child output is scrubbed."""
from __future__ import annotations

import os
import re
import subprocess

from assay import secrets
from assay.errors import Invalid

DRIVER = "playwright-cli"


def _key(alias: str, field: str | None) -> str:
    return f"{alias}.{field}" if field else alias


def value_for(alias: str, field: str | None) -> str:
    key = _key(alias, field)
    value = secrets.provider().get(key)
    if not value:
        raise Invalid(f"`{key}` is not set on this machine; record the step: assay run step <run_id> <n> "
                      f"--status missing_prerequisite --credential {alias} --reason \"…\"",
                      code="missing_credential")
    return value


def fill(alias: str, field: str | None, target: str, session: str) -> dict:
    value = value_for(alias, field)
    try:
        proc = subprocess.run([DRIVER, f"-s={session}", "fill", target, value],
                              capture_output=True, timeout=60)
    except FileNotFoundError:
        raise Invalid(f"{DRIVER} is not installed or not on PATH") from None
    except subprocess.TimeoutExpired:
        raise Invalid(f"{DRIVER} timed out filling {target}") from None
    if proc.returncode != 0:  # its output is discarded: it may echo the value
        raise Invalid(f"{DRIVER} could not fill {target} (exit {proc.returncode})")
    return {"alias": alias, "field": field, "target": target, "filled": True}


def _var(alias: str, field: str | None) -> str:
    return re.sub("[^A-Z0-9]", "_", _key(alias, field).replace(".", "_").upper())


def run_with_env(alias: str, command: list[str]) -> dict:
    if not command:
        raise Invalid("no command to run; use: assay secret env <alias> -- <command…>")
    prov = secrets.provider()
    prefix = f"{alias}."
    fields = [k[len(prefix):] for k in sorted(prov.aliases()) if k.startswith(prefix)]
    keys = [(alias, f) for f in fields] if fields else [(alias, None)]
    env = dict(os.environ)
    names = []
    for a, f in keys:
        name = _var(a, f)
        env[name] = value_for(a, f)
        names.append(name)
    try:
        proc = subprocess.run(command, env=env, capture_output=True, text=True, errors="replace")
    except FileNotFoundError:
        raise Invalid(f"command not found: {command[0]}") from None
    values = secrets.known_values()
    return {"exit_code": proc.returncode, "stdout": secrets.scrub(proc.stdout, values),
            "stderr": secrets.scrub(proc.stderr, values), "variables": names}
