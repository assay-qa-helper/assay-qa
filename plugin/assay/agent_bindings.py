"""Local binding files: which Claude subagent id belongs to which agent run (mode 0600, under ASSAY_HOME)."""
from __future__ import annotations

import hashlib
import json
import os

from assay import paths


def _file(claude_agent_id: str):
    return paths.agent_bindings_dir() / (hashlib.sha256(claude_agent_id.encode()).hexdigest()[:32] + ".json")


def write(claude_agent_id: str, data: dict) -> None:
    """Atomic: a temp file (0600) in the same folder, then os.replace. The hook reads these files on every tool
    call, so a reader sees the old binding or the new one, never a partial file that would look unbound."""
    import tempfile

    path = _file(claude_agent_id)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".binding-", suffix=".tmp")  # mkstemp creates it 0600
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps(data, indent=2))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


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
