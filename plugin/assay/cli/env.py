"""Environment rules: team rules in the project (environments.<env>.rules), personal rules in local config."""
import copy

from assay import apps, config, env_checkins, env_rules
from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key
from assay.errors import Invalid, NotFound


def _environments(svc, key: str) -> dict:
    return (svc.get_project(key).settings or {}).get("environments") or {}


def _env_entry(envs: dict, key: str, env: str) -> dict:
    if env not in envs:
        raise NotFound(f"environment '{env}' is not set for {key}; known: {', '.join(sorted(envs)) or 'none'}")
    value = envs[env]
    return dict(value) if isinstance(value, dict) else {"url": value}


def team_rules(svc, key: str, env: str) -> list[dict]:
    return list(_env_entry(_environments(svc, key), key, env).get("rules") or [])


def load_rules(project: str, env: str, svc=None) -> list[dict]:
    """Team and personal rules of an environment, merged and validated (env_rules.merge)."""
    svc = svc or backend()
    return env_rules.merge(team_rules(svc, project, env), config.local_env_rules(project, env))


def _rule_from(args) -> dict:
    scope = {k: v for k, v in (("kinds", args.kinds), ("areas", args.areas), ("roles", args.roles)) if v}
    rule = {"id": args.id, "when": args.when, "do": args.do, "for": scope}
    if args.undo is not None:
        rule["undo"] = args.undo
    if args.ci is not None:
        rule["ci"] = args.ci
    return env_rules.validate(rule)


def _level(args) -> str:
    if args.local == (args.base_version is not None):
        raise Invalid("say where the rule goes: --local (only you) or --base-version N (the project, for the team)")
    return "personal" if args.local else "team"


def _save_team(svc, key: str, env: str, rules: list[dict], base_version: int) -> None:
    settings = copy.deepcopy(svc.get_project(key).settings or {})
    envs = settings.setdefault("environments", {})
    entry = _env_entry(envs, key, env)
    if rules:
        entry["rules"] = rules
    else:
        entry.pop("rules", None)
    envs[env] = entry
    svc.update_project_settings(key, base_version, settings)


@command("env", "rules", help="The rules of an environment that apply to this work: before steps in order, while rules",
         args=[arg("env"), arg("--kind", choices=list(env_rules.KINDS)), arg("--area", action="append", default=[]),
               arg("--role", action="append", default=[]), PROJECT_ARG])
def rules(args):
    key = project_key(args)
    merged = env_rules.applicable(load_rules(key, args.env), args.kind, args.area, args.role)
    return {"environment": args.env, "before": env_rules.before_order(merged), "while": env_rules.while_rules(merged),
            "checked_in": env_checkins.current(key, args.env)}


@command("env", "rule-add", help="Add a rule to an environment (--local: only you; --base-version: the team)",
         args=[arg("env"), arg("--id", required=True), arg("--when", required=True, choices=list(env_rules.WHEN)),
               arg("--do", required=True), arg("--undo"), arg("--ci", choices=["auto"]),
               arg("--kind", action="append", dest="kinds", choices=list(env_rules.KINDS)),
               arg("--area", action="append", dest="areas"), arg("--role", action="append", dest="roles"),
               arg("--local", action="store_true"), arg("--base-version", type=int), PROJECT_ARG])
def rule_add(args):
    svc, key, level = backend(), project_key(args), _level(args)
    rule = _rule_from(args)
    team = team_rules(svc, key, args.env)
    personal = config.local_env_rules(key, args.env)
    if any(r.get("id") == rule["id"] for r in (team if level == "team" else personal)):
        raise Invalid(f"environment {args.env} already has a rule {rule['id']}", code="rule_id_taken")
    if level == "team":
        env_rules.merge(team + [rule], personal)
        _save_team(svc, key, args.env, team + [rule], args.base_version)
    else:
        env_rules.merge(team, personal + [rule])
        config.set_local_env_rules(key, args.env, personal + [rule])
    return {"rule": {**rule, "level": level}}


@command("env", "rule-remove", help="Remove a rule from an environment (--local or --base-version as when added)",
         args=[arg("env"), arg("id"), arg("--local", action="store_true"), arg("--base-version", type=int),
               PROJECT_ARG])
def rule_remove(args):
    svc, key, level = backend(), project_key(args), _level(args)
    current = team_rules(svc, key, args.env) if level == "team" else config.local_env_rules(key, args.env)
    kept = [r for r in current if r.get("id") != args.id]
    if len(kept) == len(current):
        raise NotFound(f"environment {args.env} has no {level} rule {args.id}")
    if level == "team":
        _save_team(svc, key, args.env, kept, args.base_version)
    else:
        _env_entry(_environments(svc, key), key, args.env)
        config.set_local_env_rules(key, args.env, kept)
    return {"removed": args.id}


def require(project: str, env: str, kind: str, areas, svc=None) -> None:
    """The gate for `run start` and `explore start`: refuses while an applicable before rule is not checked in. An
    environment the project does not list has no rules (the service decides whether it may be used)."""
    svc = svc or backend()
    if env not in _environments(svc, project):
        return
    env_checkins.require(project, env, kind, areas, load_rules(project, env, svc))


@command("env", "checkin", help="Record before rules of an environment as carried out (lasts 12 hours)",
         args=[arg("env"), arg("--done", action="append", required=True), PROJECT_ARG])
def checkin(args):
    key = project_key(args)
    return {"checkin": env_checkins.checkin(key, args.env, args.done, load_rules(key, args.env))}


@command("env", "checkout", help="Record undo steps as carried out; lists those still pending",
         args=[arg("env"), arg("--undone", action="append", default=[]), PROJECT_ARG])
def checkout(args):
    return env_checkins.checkout(project_key(args), args.env, args.undone)


@command("env", "status", help="Environments you are checked in to, with undo steps still pending",
         args=[arg("--all", action="store_true", help="every project, not only the active one"), PROJECT_ARG])
def status(args):
    return {"checkins": env_checkins.status(None if args.all else project_key(args))}


@command("env", "app-set", help="Set an app's address in an environment: --url for a web app, --build (and --server) "
         "for a desktop app", args=[arg("env"), arg("app"), arg("--url"), arg("--build"), arg("--server"),
                                    arg("--base-version", type=int, required=True), PROJECT_ARG])
def app_set(args):
    svc, key = backend(), project_key(args)
    settings = copy.deepcopy(svc.get_project(key).settings or {})
    known = apps.apps_of(settings)
    if args.app not in known:
        raise NotFound(f"the project has no app {args.app}; known: {', '.join(known)}")
    kind = known[args.app]["kind"]
    if kind == "web" and (not args.url or args.build or args.server):
        raise Invalid(f"{args.app} is a web app: give --url")
    if kind == "desktop" and (not args.build or args.url):
        raise Invalid(f"{args.app} is a desktop app: give --build (path or version) and, if it needs one, --server")
    envs = settings.setdefault("environments", {})
    entry = _env_entry(envs, key, args.env)
    if args.app == apps.default_app(settings) and kind == "web":
        entry["url"] = args.url
    else:
        value = {"url": args.url} if kind == "web" else {k: v for k, v in (("build", args.build),
                                                                           ("server", args.server)) if v}
        entry.setdefault("apps", {})[args.app] = value
    envs[args.env] = entry
    svc.update_project_settings(key, args.base_version, settings)
    return show_env(svc, key, args.env)


def show_env(svc, key: str, env: str) -> dict:
    settings = svc.get_project(key).settings or {}
    entry = _env_entry(settings.get("environments") or {}, key, env)
    default = apps.default_app(settings)
    per_app = {default: {"url": entry["url"]}} if entry.get("url") else {}
    per_app.update(entry.get("apps") or {})
    return {"environment": env, "url": entry.get("url"), "exploration": entry.get("exploration"), "apps": per_app}


@command("env", "show", help="An environment: its url and each app's address", args=[arg("env"), PROJECT_ARG])
def show(args):
    return show_env(backend(), project_key(args), args.env)
