"""Dispatch prompts for the QA subagents. The marker functions are the legacy single active-agent marker:
only the one-time import of an old marker file still uses them (agent runs are database records now)."""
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


def clear_marker_for_run(agent_run_id: str) -> bool:
    """Delete the legacy marker once the agent run it was imported as is finished."""
    path = paths.marker_file()
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return False
    if isinstance(data, dict) and data.get("agent_run_id") == agent_run_id:
        return clear_marker()
    return False


# ---------------------------------------------------------------- prompts

TEMPLATES = Path(__file__).resolve().parent / "templates" / "dispatch"


def _template(agent: str, mode: str | None = None) -> tuple[dict, str]:
    from assay._yaml import yaml
    from assay.errors import Invalid

    path = TEMPLATES / f"{agent}.{mode}.md" if mode and mode.isalpha() else TEMPLATES / f"{agent}.md"
    if not path.is_file():
        path = TEMPLATES / f"{agent}.md"  # a mode without its own template uses the agent's
    if not path.is_file():
        known = sorted(p.stem for p in TEMPLATES.glob("*.md") if "." not in p.stem)
        raise Invalid(f"unknown agent '{agent}'; known: {known}")
    text = path.read_text(encoding="utf-8")
    _, front, body = text.split("---", 2)
    return yaml.safe_load(front) or {}, body.strip()


def build(agent: str, key: str, project: str, mode: str | None, params: dict,
          project_agents: dict | None = None, personal_agents: dict | None = None, *,
          agent_run_id: str, browser_session: str | None = None) -> dict:
    from assay import agent_models
    from assay.errors import Invalid

    meta, body = _template(agent, mode)
    missing = [p for p in meta.get("required_params") or [] if not params.get(p)]
    if missing:
        raise Invalid(f"{agent} needs --param for: {', '.join(missing)}")
    chosen = agent_models.resolve(agent, project_agents, personal_agents)
    attempts = agent_models.attempts(agent, chosen["model"], chosen["effort"])
    lines = [f"- project: {project}"]
    lines += [] if (agent, mode) == ("test-reviewer", "pairs") else [f"- story: {key}"]  # pairs mode has no story
    lines += [f"- agent run: {agent_run_id}"]
    lines += [f"- mode: {mode}"] if mode else []
    lines += [f"- browser session: {browser_session}"] if browser_session else []
    lines += [f"- {k}: {v}" for k, v in sorted(params.items())]
    prompt = (body.replace("{agent_run_id}", agent_run_id).replace("{key}", key).replace("{project}", project)
              .replace("{params_block}", "\n".join(lines)))
    return {"agent_run_id": agent_run_id, "subagent_type": attempts[0]["subagent_type"], "attempts": attempts,
            "description": str(meta.get("description", agent)).replace("{key}", key),
            "prompt": prompt, "next_line": str(meta.get("next_line", "")).replace("{key}", key)}
