"""The secrets file Playwright MCP reads, so the MCP driver can log in by itself.

Playwright MCP takes a dotenv file (`PLAYWRIGHT_MCP_SECRETS_FILE`, read once when the server starts). The agent types
a secret's NAME (`ASSAY_SECRET_ACME_PASSWORD`) and the MCP types the value; every text it returns and every snapshot
file it writes shows `<secret>NAME</secret>` instead of the value. Assay rewrites the file whenever secrets.yml
changes: it holds the fields of credentials (`alias.field`) except authenticator keys, never tracker tokens or the
database password. Same protection as secrets.yml (mode 0600, under ~/.assay).

The variable is set in the user's Claude Code settings (`env`), so the Playwright plugin's own start command is
unchanged. The file must always exist once the variable is set: Playwright MCP does not start without it.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from assay import paths

ENV = "PLAYWRIGHT_MCP_SECRETS_FILE"
FILE = "playwright-mcp-secrets.env"
# Playwright MCP's dotenv parser, as it ships (dotenv's LINE and quote handling).
_LINE = re.compile(r"(?:^|^)\s*(?:export\s+)?([\w.-]+)(?:\s*=\s*?|:\s+?)(\s*'(?:\\'|[^'])*'|\s*\"(?:\\\"|[^\"])*\""
                   r"|\s*`(?:\\`|[^`])*`|[^#\r\n]+)?\s*(?:#.*)?(?:$|$)", re.M)
_QUOTED = re.compile(r"^(['\"`])([\s\S]*)\1$", re.M)


def path() -> Path:
    return paths.home() / FILE


def name_of(alias: str, field: str) -> str:
    from assay import config

    return config._env_name(f"{alias}.{field}")


def parse(text: str) -> dict[str, str]:
    """What Playwright MCP reads from `text` (a port of its dotenv parser)."""
    out = {}
    for m in _LINE.finditer(text.replace("\r\n", "\n").replace("\r", "\n")):
        value = (m.group(2) or "").strip()
        quote = value[:1]
        value = _QUOTED.sub(r"\2", value)
        if quote == '"':
            value = value.replace("\\n", "\n").replace("\\r", "\r")
        out[m.group(1)] = value
    return out


def _line(name: str, value: str) -> str | None:
    """`NAME=<quoted value>` that reads back as exactly `value`, or None when no quoting does."""
    for q in ("'", "`", '"'):
        line = f"{name}={q}{value}{q}"
        if parse(line) == {name: value}:
            return line
    return None


def write(data: dict | None = None) -> dict:
    """Rewrite the file from secrets.yml (or `data`, its contents). {path, names, skipped}: skipped are aliases whose
    value no quoting can carry (newlines, or every quote character)."""
    from assay import config

    data = config._read_yaml(paths.secrets_file()) if data is None else data
    lines, names, skipped = [], [], []
    for alias in sorted(data):
        base, _, field = alias.rpartition(".")
        if not base or field == "totp" or data[alias] is None:
            continue
        name = config._env_name(alias)
        line = _line(name, str(data[alias]))
        if line is None:
            skipped.append(alias)
            continue
        lines.append(line)
        names.append(name)
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(FILE + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("".join(line + "\n" for line in lines))
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)
    return {"path": str(p), "names": names, "skipped": skipped}


def configured() -> bool:
    """True when this Claude Code session passes the variable, pointing at this file."""
    value = os.environ.get(ENV)
    if not value:
        return False
    try:
        return Path(value).expanduser().resolve() == path().resolve()
    except OSError:
        return False
