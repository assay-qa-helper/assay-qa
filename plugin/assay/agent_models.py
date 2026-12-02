"""Which model and thinking effort each Assay subagent runs on: recommended defaults from the agent
files, overridden per project and per tester, plus the fallback attempts to try when a model is refused."""
from __future__ import annotations

from pathlib import Path

from assay.errors import Invalid

MODELS = ("sonnet", "opus", "haiku", "fable")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
STEP_DOWN = {"fable": "opus", "opus": "sonnet"}
AGENTS_DIR = Path(__file__).resolve().parent.parent / "agents"


def defaults(agent: str) -> dict:
    from assay._yaml import yaml

    path = AGENTS_DIR / f"{agent}.md"
    if not path.is_file():
        raise Invalid(f"no agent file for '{agent}'")
    _, front, _ = path.read_text(encoding="utf-8").split("---", 2)
    meta = yaml.safe_load(front) or {}
    return {"model": meta.get("model"), "effort": meta.get("effort")}


def _level(agent: str, agents: dict | None) -> dict:
    value = (agents or {}).get(agent)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise Invalid(f"agents.{agent} must be a mapping; set agents.{agent}.model or agents.{agent}.effort")
    return value


def resolve(agent: str, project_agents: dict | None, personal_agents: dict | None) -> dict:
    out = defaults(agent)
    for level in (_level(agent, project_agents), _level(agent, personal_agents)):
        out.update({k: level[k] for k in ("model", "effort") if level.get(k) is not None})
    if out["model"] not in MODELS:
        raise Invalid(f"agents.{agent}.model must be one of {list(MODELS)}, not '{out['model']}'")
    if out["effort"] is not None and out["effort"] not in EFFORTS:
        raise Invalid(f"agents.{agent}.effort must be one of {list(EFFORTS)}, not '{out['effort']}'")
    return out


def attempts(agent: str, model: str, effort: str | None) -> list[dict]:
    out, m = [], model
    while m:
        out.append({"subagent_type": f"assay:{agent}", "model": m, "effort": effort})
        m = STEP_DOWN.get(m)
    out.append({"subagent_type": "general-purpose", "model": None, "effort": effort})
    return out
