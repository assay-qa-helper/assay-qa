"""Active-agent marker: which QA subagent is running, for which story (read by hooks)."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from assay import paths

MAX_AGE_HOURS = 6


def write_marker(agent: str, key: str, mode: str | None, agent_id: str | None = None) -> dict:
    data = {"agent": agent, "key": key, "mode": mode, "agent_id": agent_id,
            "since": datetime.now(timezone.utc).isoformat()}
    path = paths.marker_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2))
    return data


def read_marker(max_age_h: float = MAX_AGE_HOURS) -> dict | None:
    path = paths.marker_file()
    if not path.is_file() or time.time() - path.stat().st_mtime > max_age_h * 3600:
        return None
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return None
    return data if isinstance(data, dict) and data.get("agent") else None


def clear_marker() -> bool:
    path = paths.marker_file()
    if path.is_file():
        path.unlink()
        return True
    return False


# ---------------------------------------------------------------- prompts

TEMPLATES = Path(__file__).resolve().parent / "templates" / "dispatch"


def _template(agent: str) -> tuple[dict, str]:
    from assay._yaml import yaml
    from assay.errors import Invalid

    path = TEMPLATES / f"{agent}.md"
    if not path.is_file():
        known = sorted(p.stem for p in TEMPLATES.glob("*.md"))
        raise Invalid(f"unknown agent '{agent}'; known: {known}")
    text = path.read_text(encoding="utf-8")
    _, front, body = text.split("---", 2)
    return yaml.safe_load(front) or {}, body.strip()


def build(agent: str, key: str, project: str, mode: str | None, params: dict,
          project_agents: dict | None = None, personal_agents: dict | None = None) -> dict:
    from assay import agent_models
    from assay.errors import Conflict, Invalid

    meta, body = _template(agent)
    missing = [p for p in meta.get("required_params") or [] if not params.get(p)]
    if missing:
        raise Invalid(f"{agent} needs --param for: {', '.join(missing)}")
    chosen = agent_models.resolve(agent, project_agents, personal_agents)
    attempts = agent_models.attempts(agent, chosen["model"], chosen["effort"])
    active = read_marker()
    if active:
        raise Conflict(f"{active['agent']} is still running for {active['key']}; finish it with "
                       f"assay dispatch done {active['agent']} {active['key']} or assay dispatch abort")
    lines = [f"- project: {project}", f"- story: {key}"] + ([f"- mode: {mode}"] if mode else [])
    lines += [f"- {k}: {v}" for k, v in sorted(params.items())]
    prompt = body.replace("{key}", key).replace("{project}", project).replace("{params_block}", "\n".join(lines))
    write_marker(agent, key, mode)
    return {"subagent_type": attempts[0]["subagent_type"], "attempts": attempts,
            "description": str(meta.get("description", agent)).replace("{key}", key),
            "prompt": prompt, "next_line": str(meta.get("next_line", "")).replace("{key}", key)}
