"""Which `before` rules of an environment this user has carried out (a check-in), and which undo steps are still
open. Local state only (~/.assay/state/env-checkins.json): how an environment is reached is the user's business."""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta, timezone

from assay import env_rules, paths
from assay.errors import Invalid, NotApproved, NotFound

EXPIRY_HOURS = 12


def _file():
    return paths.home() / "state" / "env-checkins.json"


def _read() -> dict:
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(data: dict) -> None:
    f = _file()
    f.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=f.parent, prefix=".env-checkins-")
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump(data, out, indent=1)
    os.replace(tmp, f)


def _in_ci() -> bool:
    return os.environ.get("ASSAY_CI") == "1"


def _stale(entry: dict) -> bool:
    try:
        at = datetime.fromisoformat(entry["at"])
    except (KeyError, TypeError, ValueError):
        return True
    return datetime.now(timezone.utc) - at > timedelta(hours=EXPIRY_HOURS)


def _pending(entry: dict) -> list[dict]:
    undo, undone = entry.get("undo") or {}, set(entry.get("undone") or [])
    return [{"id": i, "undo": undo[i]} for i in reversed(entry.get("done") or []) if i in undo and i not in undone]


def _view(project: str, env: str, entry: dict) -> dict:
    return {"project": project, "env": env, "at": entry.get("at"), "stale": _stale(entry),
            "done": list(entry.get("done") or []), "pending": _pending(entry)}


def current(project: str, env: str) -> dict | None:
    entry = (_read().get(project) or {}).get(env)
    return _view(project, env, entry) if isinstance(entry, dict) else None


def checkin(project: str, env: str, done_ids: list[str], rules: list[dict]) -> dict:
    """Record `before` rules as carried out, adding to a live check-in (a stale one starts over)."""
    before = {r["id"]: r for r in rules if r["when"] == "before"}
    unknown = [i for i in done_ids if i not in before]
    if unknown:
        raise Invalid(f"{unknown[0]} is not a before rule of {env}; see assay env rules {env}")
    if _in_ci():
        manual = [i for i in done_ids if before[i].get("ci") != "auto"]
        if manual:
            raise Invalid(f"rule {manual[0]} of {env} needs a person; CI only carries out rules marked ci: auto",
                          code="env_rules_need_person")
    data = _read()
    entry = (data.get(project) or {}).get(env)
    if not isinstance(entry, dict) or _stale(entry):
        entry = {"done": [], "undo": {}, "undone": []}
    for i in done_ids:
        if i not in entry["done"]:
            entry["done"].append(i)
        if before[i].get("undo"):
            entry["undo"][i] = before[i]["undo"]
    entry["at"] = datetime.now(timezone.utc).isoformat()
    data.setdefault(project, {})[env] = entry
    _write(data)
    return _view(project, env, entry)


def checkout(project: str, env: str, undone_ids: list[str]) -> dict:
    """Record undo steps as carried out; the check-in ends once none is pending."""
    data = _read()
    entry = (data.get(project) or {}).get(env)
    if not isinstance(entry, dict):
        raise NotFound(f"you are not checked in to {env}")
    pending_ids = {p["id"] for p in _pending(entry)}
    unknown = [i for i in undone_ids if i not in pending_ids]
    if unknown:
        raise Invalid(f"{unknown[0]} has no undo step pending in {env}")
    entry.setdefault("undone", []).extend(undone_ids)
    pending = _pending(entry)
    if pending:
        data[project][env] = entry
    else:
        del data[project][env]
        if not data[project]:
            del data[project]
    _write(data)
    return {"pending": pending, "checked_out": not pending}


def status(project: str | None = None) -> list[dict]:
    out = []
    for proj, envs in sorted(_read().items()):
        if project and proj != project or not isinstance(envs, dict):
            continue
        out += [_view(proj, env, e) for env, e in sorted(envs.items()) if isinstance(e, dict)]
    return out


def require(project: str, env: str, kind: str, areas, rules: list[dict]) -> None:
    """Refuse the work while an applicable `before` rule is not checked in (a stale check-in counts as none)."""
    needed = env_rules.before_order(env_rules.applicable(rules, kind, areas))
    if not needed:
        return
    entry = current(project, env)
    done = set(entry["done"]) if entry and not entry["stale"] else set()
    missing = [r for r in needed if r["id"] not in done]
    if not missing:
        return
    steps = "; ".join(f"{r['id']}: {r['do']}" for r in missing)
    if _in_ci() and any(r.get("ci") != "auto" for r in missing):
        raise NotApproved(f"{env} has rules only a person can carry out, so it cannot be used in CI ({steps})",
                          code="env_rules_need_person")
    ids = " ".join(f"--done {r['id']}" for r in missing)
    raise NotApproved(f"{env} has rules to carry out first ({steps}); then: assay env checkin {env} {ids}",
                      code="env_rules_pending")
