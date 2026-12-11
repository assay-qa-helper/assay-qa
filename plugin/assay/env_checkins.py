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
    """Undo steps still open, last done first."""
    return [dict(u) for u in reversed(entry.get("open_undo") or []) if isinstance(u, dict)]


def _view(project: str, env: str, entry: dict) -> dict:
    return {"project": project, "env": env, "at": entry.get("at"), "stale": _stale(entry),
            "done": list(entry.get("done") or []), "pending": _pending(entry)}


def _entry(data: dict, project: str, env: str) -> dict | None:
    envs = data.get(project)
    entry = envs.get(env) if isinstance(envs, dict) else None
    return entry if isinstance(entry, dict) else None


def current(project: str, env: str) -> dict | None:
    entry = _entry(_read(), project, env)
    return _view(project, env, entry) if entry else None


def checkin(project: str, env: str, done_ids: list[str], rules: list[dict]) -> dict:
    """Record `before` rules as carried out. A stale check-in no longer counts for the gate, but its undo steps stay
    open until they are checked out."""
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
    entry = _entry(data, project, env) or {}
    done = [] if not entry or _stale(entry) else list(entry.get("done") or [])
    open_undo = [u for u in entry.get("open_undo") or [] if isinstance(u, dict)]
    for i in done_ids:
        if i not in done:
            done.append(i)
        if before[i].get("undo"):
            open_undo = [u for u in open_undo if u.get("id") != i] + [{"id": i, "undo": before[i]["undo"]}]
    entry = {"at": datetime.now(timezone.utc).isoformat(), "done": done, "open_undo": open_undo}
    if not isinstance(data.get(project), dict):
        data[project] = {}
    data[project][env] = entry
    _write(data)
    return _view(project, env, entry)


def checkout(project: str, env: str, undone_ids: list[str]) -> dict:
    """Record undo steps as carried out: they no longer count as done. The check-in ends once none is pending."""
    data = _read()
    entry = _entry(data, project, env)
    if not entry:
        raise NotFound(f"you are not checked in to {env}")
    pending_ids = {p["id"] for p in _pending(entry)}
    unknown = [i for i in undone_ids if i not in pending_ids]
    if unknown:
        raise Invalid(f"{unknown[0]} has no undo step pending in {env}")
    entry["open_undo"] = [u for u in entry.get("open_undo") or [] if u.get("id") not in undone_ids]
    entry["done"] = [i for i in entry.get("done") or [] if i not in undone_ids]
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
