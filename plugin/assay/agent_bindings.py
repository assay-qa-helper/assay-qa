"""Local binding files: which Claude subagent id belongs to which agent run (mode 0600, under ASSAY_HOME)."""
from __future__ import annotations

import hashlib
import json
import os

from assay import paths


def _file(claude_agent_id: str):
    return paths.agent_bindings_dir() / (hashlib.sha256(claude_agent_id.encode()).hexdigest()[:32] + ".json")


def write(claude_agent_id: str, data: dict) -> None:
    path = _file(claude_agent_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(json.dumps(data, indent=2))
    os.chmod(path, 0o600)


def read(claude_agent_id: str) -> dict | None:
    try:
        data = json.loads(_file(claude_agent_id).read_text())
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def remove_for_run(agent_run_id: str) -> int:
    removed = 0
    d = paths.agent_bindings_dir()
    if not d.is_dir():
        return 0
    for f in d.glob("*.json"):
        try:
            if json.loads(f.read_text()).get("agent_run_id") == agent_run_id:
                f.unlink()
                removed += 1
        except (OSError, json.JSONDecodeError):
            continue
    return removed
