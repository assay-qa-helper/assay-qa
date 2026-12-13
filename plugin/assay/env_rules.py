"""Environment rules: what has to happen before and while an environment is used (reserve it, connect the VPN, keep
out of the deploy window). Team rules live in the project, personal rules in local config; this module only checks,
merges, scopes and orders them. No I/O."""
from __future__ import annotations

import re

from assay.errors import Invalid

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
WHEN = ("before", "while")
KINDS = ("explore", "run", "trial")
SCOPES = ("kinds", "areas", "roles")


def validate(rule: dict) -> dict:
    """The rule, normalised (`for` always present). Raises Invalid naming the field that is wrong."""
    if not isinstance(rule, dict):
        raise Invalid("a rule is a mapping with id, when and do")
    rid = rule.get("id")
    if not isinstance(rid, str) or not ID_RE.match(rid):
        raise Invalid("rule id: lower-case letters, digits, '-' or '_', at most 64 characters (e.g. reserve)")
    when = rule.get("when")
    if when not in WHEN:
        raise Invalid(f"rule {rid}: when must be one of {list(WHEN)}")
    do = rule.get("do")
    if not isinstance(do, str) or not do.strip():
        raise Invalid(f"rule {rid}: do (what to do) must not be empty")
    undo = rule.get("undo")
    if undo is not None and (when != "before" or not isinstance(undo, str) or not undo.strip()):
        raise Invalid(f"rule {rid}: undo is a text, and only for before rules")
    ci = rule.get("ci")
    if ci is not None and (ci != "auto" or when != "before"):
        raise Invalid(f"rule {rid}: ci can only be 'auto', and only for before rules")
    scope = rule.get("for") or {}
    if not isinstance(scope, dict) or set(scope) - set(SCOPES):
        raise Invalid(f"rule {rid}: for may only set {list(SCOPES)}")
    for name, values in scope.items():
        if not isinstance(values, list) or not values or not all(isinstance(v, str) and v for v in values):
            raise Invalid(f"rule {rid}: for.{name} is a non-empty list")
    if set(scope.get("kinds", [])) - set(KINDS):
        raise Invalid(f"rule {rid}: for.kinds must be among {list(KINDS)}")
    if "roles" in scope and when != "while":
        raise Invalid(f"rule {rid}: for.roles only on while rules (a run does not know its roles up front)")
    out = {"id": rid, "when": when, "do": do.strip(), "for": {k: list(v) for k, v in scope.items()}}
    if undo is not None:
        out["undo"] = undo.strip()
    if ci is not None:
        out["ci"] = ci
    return out


def merge(team: list[dict], personal: list[dict]) -> list[dict]:
    """Team then personal rules, each validated and marked with its level. Personal rules add, never override."""
    levels = []
    for name, rules in (("team", team), ("personal", personal)):
        if not isinstance(rules, list):
            raise Invalid(f"the {name} rules of this environment must be a list (see assay env rules)")
        checked = [validate(r) for r in rules]
        ids = [r["id"] for r in checked]
        dup = next((i for i in ids if ids.count(i) > 1), None)
        if dup:
            raise Invalid(f"two {name} rules have the id {dup}", code="rule_id_taken")
        levels.append([{**r, "level": name} for r in checked])
    team_ids = {r["id"] for r in levels[0]}
    taken = [r["id"] for r in levels[1] if r["id"] in team_ids]
    if taken:
        raise Invalid(f"rule id {taken[0]} is a team rule; a personal rule cannot replace it, pick another id",
                      code="rule_id_taken")
    return levels[0] + levels[1]


def applicable(rules: list[dict], kind: str | None, areas=(), roles=()) -> list[dict]:
    """The rules that apply to this kind of work: every scope a rule sets must match. kind=None keeps all (listing)."""
    if kind is None:
        return list(rules)
    out = []
    for rule in rules:
        scope = rule.get("for") or {}
        if "kinds" in scope and kind not in scope["kinds"]:
            continue
        if "areas" in scope and not set(scope["areas"]) & set(areas or ()):
            continue
        if "roles" in scope and not set(scope["roles"]) & set(roles or ()):
            continue
        out.append(rule)
    return out


def before_order(rules: list[dict]) -> list[dict]:
    """Before rules in the order they are carried out: personal first (access), then team, each as listed."""
    before = [r for r in rules if r["when"] == "before"]
    return [r for r in before if r["level"] == "personal"] + [r for r in before if r["level"] == "team"]


def while_rules(rules: list[dict]) -> list[dict]:
    return [r for r in rules if r["when"] == "while"]


def undo_order(done_ids: list[str], rules: list[dict]) -> list[dict]:
    """The undo steps of the rules carried out, last done first. Rules no longer defined are skipped."""
    by_id = {r["id"]: r for r in rules}
    return [by_id[i] for i in reversed(done_ids) if i in by_id and by_id[i].get("undo")]
