"""Environments' exploration flag, exploration safety settings, and explorations."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

from psycopg.types.json import Jsonb

from assay.errors import Invalid, NotApproved, NotFound
from assay.models import Exploration
from assay.service.base import ServiceBase

EXPLORATION_FLAGS = ("allowed", "disposable", "forbidden")
SAFE_ENV_NAME = re.compile(r"^(local|localhost|dev|develop|development|test|testing|qa|staging|stage|sandbox)([-_].*)?$",
                           re.IGNORECASE)
SAFETY_DEFAULTS = {"sso_origins": [], "exclude_paths": [], "action_policy": "look", "budget_minutes": 20,
                   "budget_entries": 40, "stale_days": 30}
# How long is "slow" for an explorer (project settings exploration.slow_page_ms / slow_action_ms), and the checks a
# driver may be unable to make (recorded when an exploration finishes, so silence is not read as "clean").
SLOW_DEFAULTS = {"slow_page_ms": 3000, "slow_action_ms": 2000}
UNCHECKED = ("console", "network", "timing")


def check_slow_setting(path: str, value) -> None:
    """Refuse a slow threshold that is not a whole number of milliseconds from 100."""
    name = path.rsplit(".", 1)[-1]
    values = value if path == "exploration" and isinstance(value, dict) else {name: value}
    for key, v in values.items():
        if key in SLOW_DEFAULTS and (isinstance(v, bool) or not isinstance(v, int) or v < 100):
            raise Invalid(f"exploration.{key} must be a whole number of milliseconds, 100 or more")

EXP_SELECT = """select e.*, p.key as project_key, su.name as started_by_name, au.name as approved_by_name,
                  ss.key as session_key,
                  coalesce((select json_agg(a.key order by a.seq) from areas a
                            where a.id::text in (select jsonb_array_elements_text(e.area_ids))), '[]'::json) as area_keys
                from explorations e join projects p on p.id = e.project_id join users su on su.id = e.started_by
                left join users au on au.id = e.approved_by left join sessions ss on ss.id = e.session_id"""


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise Invalid(f"'{url}' is not an http(s) URL")
    port = f":{parts.port}" if parts.port and parts.port not in (80, 443) else ""
    return f"{parts.scheme}://{parts.hostname.lower()}{port}"


def _exploration(r) -> Exploration:
    return Exploration(r["id"], r["project_key"], r["environment"], list(r["roles"]), list(r["area_keys"] or []),
                       r["budget_minutes"], r["budget_entries"], r["status"], dict(r["safety"]), dict(r["counts"]),
                       r["started_by_name"], r["approved_by_name"], r["approved_at"], r["created_at"], r["finished_at"], r.get("goal"), r.get("session_key"))


class ExplorationMixin(ServiceBase):
    @staticmethod
    def _default_exploration_flag(name: str) -> str:
        return "allowed" if SAFE_ENV_NAME.match(name or "") else "forbidden"

    def environment_info(self, project: str, name: str, app: str | None = None) -> dict:
        """The environment as the default app sees it (url, origin, exploration flag); with another `app`, that app's
        entry (environments.<name>.apps.<app>): url and origin for a web app, build (and server) for a desktop app."""
        from assay import apps as apps_mod

        settings = self.get_project(project).settings or {}
        if app is not None and (app != apps_mod.default_app(settings)
                                or apps_mod.apps_of(settings)[app]["kind"] != "web"):
            return self._app_environment_info(project, name, app, settings)
        envs = settings.get("environments") or {}
        if name not in envs:
            raise NotFound(f"environment '{name}' is not set for {project}; known: {', '.join(sorted(envs)) or 'none'}")
        value = envs[name]
        url, flag = (value.get("url"), value.get("exploration")) if isinstance(value, dict) else (value, None)
        if not url:
            raise Invalid(f"environment '{name}' has no url")
        flag = flag or self._default_exploration_flag(name)
        if flag not in EXPLORATION_FLAGS:
            raise Invalid(f"environment '{name}': exploration must be one of {list(EXPLORATION_FLAGS)}")
        return {"name": name, "url": url, "origin": origin_of(url), "exploration": flag}

    def _app_environment_info(self, project: str, name: str, app: str, settings: dict) -> dict:
        from assay import apps as apps_mod

        known = apps_mod.apps_of(settings)
        if app not in known:
            raise NotFound(f"the project has no app {app}; known: {', '.join(known)}")
        envs = settings.get("environments") or {}
        value = envs.get(name)
        entry = ((value.get("apps") or {}).get(app) if isinstance(value, dict) else None)
        if name not in envs or not isinstance(entry, dict):
            raise NotFound(f"environment '{name}' has no entry for app {app} (assay env app-set {name} {app} …)")
        flag = (value.get("exploration") if isinstance(value, dict) else None) or self._default_exploration_flag(name)
        info = {"name": name, "app": app, "exploration": flag}
        if known[app]["kind"] == "web":
            if not entry.get("url"):
                raise Invalid(f"environment '{name}': app {app} has no url")
            info.update(url=entry["url"], origin=origin_of(entry["url"]))
        else:
            info.update({k: entry[k] for k in ("build", "server") if entry.get(k)})
        return info

    def exploration_safety(self, project: str, environment: str) -> dict:
        settings = (self.get_project(project).settings or {}).get("exploration") or {}
        env = self.environment_info(project, environment)
        safety = {**SAFETY_DEFAULTS, **{k: v for k, v in settings.items() if k in SAFETY_DEFAULTS}}
        safety["allowed_origins"] = [env["origin"], *[origin_of(o) for o in settings.get("allowed_origins") or []]]
        safety["sso_origins"] = [origin_of(o) for o in safety["sso_origins"]]
        if safety["action_policy"] == "all":
            safety["action_policy"] = "submit_safe"  # `all` exists only per area, on disposable environments
        return safety

    def _exploration_areas(self, exp) -> dict:
        """{area key: the area that answers for it}: the exploration's areas, or every area of the project. Retired
        areas stay in (their pages can still be claimed and keep the area's own rules); a merged area answers with
        its target."""
        keys = exp.area_keys or [a.key for a in self.list_areas(exp.project_key, include_retired=True)]
        out = {}
        with self.db.connect() as conn:
            for key in keys:
                out[key] = self.get_area(self._live_area_key(conn, key))
        return out

    def effective_action_policies(self, exploration_id) -> dict:
        """Each area's action policy as it applies in this exploration: `all` only on a disposable environment."""
        exp = self.get_exploration(exploration_id)
        disposable = self.environment_info(exp.project_key, exp.environment)["exploration"] == "disposable"
        return {key: "submit_safe" if a.action_policy == "all" and not disposable else a.action_policy
                for key, a in self._exploration_areas(exp).items()}

    def effective_exclusions(self, exploration_id) -> dict:
        """Each area's exclusions for this exploration: `places` (absolute for its environment: never visit them or
        below them), `actions` (never perform them) and the list `as_written`."""
        from assay.service.frontier import classify_exclusions

        exp = self.get_exploration(exploration_id)
        url = self.environment_info(exp.project_key, exp.environment)["url"]
        return {key: classify_exclusions(a.exclusions, url) for key, a in self._exploration_areas(exp).items()}

    def _exp_row(self, conn, exploration_id, lock=False):
        eid = self._uuid(exploration_id, "exploration id")
        if lock:
            conn.execute("select id from explorations where id = %s for update", (eid,))
        row = conn.execute(EXP_SELECT + " where e.id = %s", (eid,)).fetchone()
        if not row:
            raise NotFound(f"exploration {eid} does not exist")
        return row

    def start_exploration(self, project: str, environment: str, roles: list[str], areas=(),
                          budget_minutes: int | None = None, budget_entries: int | None = None,
                          goal: str | None = None, story: str | None = None) -> Exploration:
        """`story` runs the exploration inside that story's session (reopened when closed); without it the
        exploration is a survey and opens a session of its own."""
        env = self.environment_info(project, environment)
        if env["exploration"] == "forbidden":
            raise NotApproved(f"environment {environment} is not open to exploration; mark it allowed or disposable "
                              f"first (environments.{environment}.exploration)")
        settings = self.get_project(project).settings or {}
        known = settings.get("roles") or {}
        if not roles:
            raise Invalid("an exploration needs at least one role")
        unknown = [r for r in roles if r not in known]
        if unknown:
            raise Invalid(f"unknown role(s): {', '.join(unknown)}; define them under roles.<name> first")
        safety = self.exploration_safety(project, environment)
        minutes = budget_minutes or safety["budget_minutes"]
        entries = budget_entries or safety["budget_entries"]
        if minutes <= 0 or entries <= 0:
            raise Invalid("an exploration budget must be positive")
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            area_ids = []
            for key in areas or ():
                key = self._live_area_key(conn, key, pid)  # a merged area resolves to its target
                try:
                    a = self._resolve_key(conn, "area", key, pid)
                except NotFound:
                    raise Invalid(f"area {key} is not an area of {project}") from None
                self._refuse_retired(conn, key)
                if str(a["id"]) not in area_ids:
                    area_ids.append(str(a["id"]))
            eid = conn.execute("""insert into explorations (project_id, environment, roles, area_ids, budget_minutes,
                                                            budget_entries, safety, started_by, goal)
                                  values (%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
                               (pid, environment, Jsonb(list(roles)), Jsonb(area_ids), minutes, entries, Jsonb(safety),
                                self.actor.id, (goal or "").strip() or None)).fetchone()["id"]
        # A survey is a session of its own; a story's exploration lives in the story's session. (Opened outside the
        # first transaction: it locks the project row.)
        if story:
            session = self.open_session(project, story.strip(), flow="story", mode="exploration")
        else:
            title = (goal or "").strip() or f"Exploration {environment} {datetime.now(timezone.utc):%Y-%m-%d}"
            session = self.open_session(project, str(eid), flow="exploration", mode="survey",
                                        subject_kind="exploration", new=True, title=title)
        with self.db.connect() as conn:
            conn.execute("update explorations set session_id = %s where id = %s", (session.id, eid))
            return _exploration(self._exp_row(conn, eid))

    def approve_exploration(self, exploration_id, note: str | None = None) -> Exploration:
        """The user's go-ahead for one exploration on one environment (gate `explore`)."""
        with self.db.connect() as conn:
            row = self._exp_row(conn, exploration_id, lock=True)
            if row["status"] == "finished":
                raise Invalid("this exploration is finished; start a new one")
            if row["status"] == "awaiting_approval":
                conn.execute("update explorations set status = 'active', approved_by = %s, approved_at = now() where id = %s",
                             (self.actor.id, row["id"]))
                conn.execute("insert into gate_approvals (exploration_id, gate, approver_id, note) values (%s,'explore',%s,%s)",
                             (row["id"], self.actor.id, note))
            return _exploration(self._exp_row(conn, row["id"]))

    def get_exploration(self, exploration_id) -> Exploration:
        with self.db.connect() as conn:
            return _exploration(self._exp_row(conn, exploration_id))

    def slow_thresholds(self, project: str) -> dict:
        """{"page_ms", "action_ms"}: how long a page or an action's result may take before the explorer notes it."""
        with self.db.connect() as conn:
            settings = (self._project_row(conn, project)["settings"] or {}).get("exploration") or {}
        out = {}
        for key, default in SLOW_DEFAULTS.items():
            value = settings.get(key, default)
            check_slow_setting(f"exploration.{key}", value)
            out[key.removeprefix("slow_")] = value
        return out

    def finish_exploration(self, exploration_id, counts: dict, unchecked=None) -> Exploration:
        """`unchecked`: the checks the driver could not make (console, network, timing); None leaves it unsaid."""
        counts = dict(counts or {})
        if unchecked is not None:
            unknown = [u for u in unchecked if u not in UNCHECKED]
            if unknown:
                raise Invalid(f"unchecked is any of console, network, timing; not {unknown}")
            counts["unchecked"] = sorted(set(unchecked))
        with self.db.connect() as conn:
            row = self._exp_row(conn, exploration_id, lock=True)
            if row["status"] == "finished":
                raise Invalid("this exploration is already finished")
            conn.execute("""update explorations set status = 'finished', finished_at = now(), counts = %s where id = %s""",
                         (Jsonb(dict(counts or {})), row["id"]))
            conn.execute("""update sessions set lifecycle = 'closed', closed_at = now(), updated_by = %s, updated_at = now(),
                            version = version + 1, state = jsonb_set(state, '{status}', '"done"')
                            where id = %s and lifecycle = 'open' and subject_kind = 'exploration'""",
                         (self.actor.id, row["session_id"]))  # a story's session outlives its explorations
            conn.execute("update frontier_entries set claimed_by = null, claimed_at = null where claimed_by = %s",
                         (row["id"],))
            return _exploration(self._exp_row(conn, row["id"]))

    def budget_left(self, exploration_id) -> dict:
        with self.db.connect() as conn:
            row = self._exp_row(conn, exploration_id)
            used = conn.execute("""select count(*) as n from frontier_entries
                                   where exploration_id = %s and status = 'explored'
                                      or claimed_by = %s""", (row["id"], row["id"])).fetchone()["n"]
        minutes = row["budget_minutes"]
        if row["approved_at"]:
            elapsed = (datetime.now(timezone.utc) - row["approved_at"]).total_seconds() / 60
            minutes = max(0, int(row["budget_minutes"] - elapsed))
        return {"minutes": minutes, "entries": max(0, row["budget_entries"] - used)}
