"""The exploration frontier: places to explore, per environment and role, with their status."""
from __future__ import annotations

import fnmatch
import re
from uuid import UUID
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from assay.errors import Invalid, NotApproved, NotFound
from assay.models import FrontierEntry
from assay.service.base import ServiceBase
from assay.service.exploration import origin_of

FRONTIER_SELECT = """select f.*, p.key as project_key, a.key as area_key,
                       coalesce((select json_agg(fs.source_id) from frontier_sources fs where fs.entry_id = f.id), '[]'::json)
                         as source_ids
                     from frontier_entries f join projects p on p.id = f.project_id left join areas a on a.id = f.area_id"""
URL_SCHEMES = ("http", "https")
CLAIM_EXPIRY_MINUTES = 60  # a claim older than this belongs to an interrupted session and is released


NON_WEB_SCHEMES = {"mailto", "javascript", "tel", "data", "sms", "about", "file", "ftp", "ftps", "blob", "intent",
                   "ws", "wss", "chrome", "edge", "market", "itms", "itms-apps", "facetime", "skype", "callto",
                   "geo", "magnet", "webcal", "view-source", "ssh", "sftp", "smb", "irc", "news", "urn"}
SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")


def _scheme(raw: str) -> str | None:
    m = SCHEME.match(raw.strip())
    if not m:
        return None
    scheme = m.group(1).lower()
    return scheme if "://" in raw or scheme in NON_WEB_SCHEMES else None


def _is_url(raw: str) -> bool:
    raw = raw.strip()
    return raw.startswith("/") or _scheme(raw) is not None


def normalise_locator(raw: str, base_url: str) -> str:
    """URLs: absolute, lower-case scheme and host, no fragment, no default port, no trailing slash except the
    root, sorted query. Named states ("Notebook › Share dialog") are kept as written, trimmed."""
    raw = (raw or "").strip()
    if not raw:
        raise Invalid("a frontier locator cannot be empty")
    if not _is_url(raw):
        return raw
    scheme = _scheme(raw)
    if scheme is not None and scheme not in URL_SCHEMES:
        return f"{scheme}:{raw.split(':', 1)[1]}"  # kept as written; never visited
    parts = urlsplit(urljoin(base_url, raw))
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    port = f":{parts.port}" if parts.port and parts.port not in (80, 443) else ""
    path = parts.path or "/"
    if len(path) > 1:
        path = path.rstrip("/") or "/"
    query = urlencode(sorted(parse_qsl(parts.query, keep_blank_values=True)))
    return urlunsplit((scheme, host + port, path, query, ""))


def _place(exclusion: str, base_url: str) -> str | None:
    """An exclusion naming a place, normalised like a locator (a path is relative to the environment's origin); None
    for an exclusion that describes an action ("Delete account")."""
    exclusion = (exclusion or "").strip()
    if not exclusion or not _is_url(exclusion):
        return None
    return normalise_locator(exclusion, base_url)


def excluded_by(locator: str, exclusion: str, base_url: str) -> bool:
    """A web page is excluded by a place at or above it; a named state ("Account › Delete dialog") by an action of
    the same name, or one it sits inside."""
    place = _place(exclusion, base_url)
    if place is not None:
        if _scheme(place) not in URL_SCHEMES or _scheme(locator) not in URL_SCHEMES:
            return locator == place
        return locator == place or locator.startswith(place.rstrip("/") + "/") or locator.startswith(place + "?")
    if _scheme(locator) is not None:
        return False
    name, action = locator.strip().casefold(), exclusion.strip().casefold()
    return name == action or name.startswith(action + " ›")


def exclusion_reason(locator: str, exclusions, base_url: str) -> str | None:
    for x in exclusions or ():
        if excluded_by(locator, x, base_url):
            return f"excluded in its area ({x})"
    return None


def classify_exclusions(exclusions, base_url: str) -> dict:
    """What the explorer needs: the places (absolute, for this environment), the actions, and the list as written."""
    exclusions = list(exclusions or [])
    places = [_place(x, base_url) for x in exclusions]
    return {"places": [p for p in places if p is not None],
            "actions": [x for x, p in zip(exclusions, places) if p is None], "as_written": exclusions}


def _entry(r) -> FrontierEntry:
    return FrontierEntry(r["id"], r["project_key"], r["area_key"], r["environment"], r["role"], r["locator"], r["title"],
                         r["status"], r["reason"], r["explored_at"], [UUID(str(s)) for s in r["source_ids"] or []])


class FrontierMixin(ServiceBase):
    def _off_limits_reason(self, locator: str, safety: dict, area_exclusions: list[str], base_url: str) -> str | None:
        scheme = _scheme(locator)
        if scheme is None:  # a named state inside the app
            return exclusion_reason(locator, area_exclusions, base_url)
        if scheme not in URL_SCHEMES:
            return f"not a web page ({scheme})"
        origin = origin_of(locator)
        if origin not in safety["allowed_origins"] and origin not in safety.get("sso_origins", []):
            return f"outside the app ({origin})"
        path = urlsplit(locator).path
        for pattern in safety.get("exclude_paths") or []:
            if fnmatch.fnmatch(path, pattern):
                return f"excluded path ({pattern})"
        return exclusion_reason(locator, area_exclusions, base_url)

    def add_frontier(self, exploration_id, locator: str, title: str = "", area: str | None = None) -> list[FrontierEntry]:
        """One entry per role of the exploration. Places outside the allowed scope are stored off_limits."""
        with self.db.connect() as conn:
            exp = self._exp_row(conn, exploration_id)
            env = self.environment_info(exp["project_key"], exp["environment"])
            norm = normalise_locator(locator, env["url"])
            area_id, exclusions = None, []
            if area:
                area = self._live_area_key(conn, area)
                a = conn.execute("select id, project_id from areas where key = %s", (area,)).fetchone()
                if not a or a["project_id"] != exp["project_id"]:
                    raise Invalid(f"area {area} is not an area of {exp['project_key']}")
                self._refuse_retired(conn, area)  # a retired area that was not merged takes no new places
                area_id = a["id"]
                exclusions = list(self._area_row(conn, area)[1]["exclusions"] or [])
            reason = self._off_limits_reason(norm, exp["safety"], exclusions, env["url"])
            out = []
            for role in exp["roles"]:
                row = conn.execute("""insert into frontier_entries (project_id, area_id, environment, role, locator, title,
                                                                    status, reason, exploration_id)
                                      values (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                                      on conflict (project_id, environment, role, locator) do nothing returning id""",
                                   (exp["project_id"], area_id, exp["environment"], role, norm, title or "",
                                    "off_limits" if reason else "found", reason, exp["id"])).fetchone()
                if row is None:
                    row = conn.execute("""select id from frontier_entries where project_id = %s and environment = %s
                                          and role = %s and locator = %s""",
                                       (exp["project_id"], exp["environment"], role, norm)).fetchone()
                out.append(_entry(conn.execute(FRONTIER_SELECT + " where f.id = %s", (row["id"],)).fetchone()))
            return out

    def _area_ids_below(self, conn, project_id, keys) -> list[str]:
        """The ids of the named areas (a merged key resolves to its target) and of every area below them."""
        roots = []
        for key in keys:
            live = self._live_area_key(conn, key)
            a = conn.execute("select id, project_id from areas where key = %s", (live,)).fetchone()
            if not a or a["project_id"] != project_id:
                raise Invalid(f"area {key} is not an area of this project")
            roots.append(a["id"])
        rows = conn.execute("""
            with recursive latest as (
              select distinct on (r.area_id) r.area_id, r.parent_area_id from area_revisions r
              join areas a on a.id = r.area_id where a.project_id = %s order by r.area_id, r.version desc
            ), below(id) as (
              select unnest(%s::uuid[]) union select l.area_id from below b join latest l on l.parent_area_id = b.id
            ) select id from below""", (project_id, roots)).fetchall()
        return [str(r["id"]) for r in rows]

    def claim_frontier(self, exploration_id, limit: int = 1, areas=None) -> list[FrontierEntry]:
        """Next places to explore for this exploration: found, then stale, then explored longer ago than stale_days.
        `areas`: only places in these areas or below them. Concurrent explorers never get the same entry (row locks,
        skip locked)."""
        with self.db.connect() as conn:
            exp = self._exp_row(conn, exploration_id)
            if exp["status"] != "active":
                raise NotApproved(f"exploration {exp['id']} is {exp['status']}; the user approves it first "
                                  "(assay explore approve)")
            wanted = self._area_ids_below(conn, exp["project_id"], areas) if areas else None
        left = self.budget_left(exploration_id)
        if left["entries"] <= 0 or left["minutes"] <= 0:
            return []
        limit = max(0, min(limit, left["entries"]))
        stale_days = int(exp["safety"].get("stale_days", 30))
        area_filter = " and f.area_id::text = any(%(areas)s)" if exp["area_ids"] else ""
        if wanted is not None:
            area_filter += " and f.area_id::text = any(%(wanted)s)"
        with self.db.connect() as conn:
            ids = conn.execute(f"""
                select f.id from frontier_entries f
                where f.project_id = %(p)s and f.environment = %(env)s and f.role = any(%(roles)s)
                  and (f.claimed_by is null or f.claimed_at < now() - make_interval(mins => %(claim_mins)s)
                       or f.claimed_by in (select id from explorations where status = 'finished'))
                  and (f.status in ('found', 'stale')
                       or (f.status = 'explored' and f.explored_at < now() - make_interval(days => %(stale)s)))
                  {area_filter}
                order by case f.status when 'found' then 0 when 'stale' then 1 else 2 end, f.created_at, f.id
                limit %(n)s for update skip locked""",
                {"p": exp["project_id"], "env": exp["environment"], "roles": list(exp["roles"]),
                 "stale": stale_days, "areas": list(exp["area_ids"] or []), "wanted": wanted or [], "n": limit,
                 "claim_mins": CLAIM_EXPIRY_MINUTES}).fetchall()
            ids = [r["id"] for r in ids]
            if ids:
                conn.execute("update frontier_entries set claimed_by = %s, claimed_at = now() where id = any(%s)",
                             (exp["id"], ids))
            rows = conn.execute(FRONTIER_SELECT + " where f.id = any(%s) order by f.created_at, f.id", (ids,)).fetchall()
            return [_entry(r) for r in rows]

    def mark_explored(self, entry_id, exploration_id, source_ids=()) -> FrontierEntry:
        eid = self._uuid(entry_id, "frontier entry id")
        with self.db.connect() as conn:
            exp = self._exp_row(conn, exploration_id)
            row = conn.execute("select * from frontier_entries where id = %s for update", (eid,)).fetchone()
            if not row:
                raise NotFound(f"frontier entry {eid} does not exist")
            if row["claimed_by"] != exp["id"]:
                raise Invalid("this entry is not claimed by this exploration; claim it first (assay frontier claim)")
            for sid in source_ids or ():
                sid = self._uuid(sid, "source id")
                src = conn.execute("select project_id from sources where id = %s", (sid,)).fetchone()
                if not src or src["project_id"] != row["project_id"]:
                    raise Invalid(f"source {sid} is not a source of this project")
                conn.execute("insert into frontier_sources (entry_id, source_id) values (%s,%s) on conflict do nothing",
                             (eid, sid))
            conn.execute("""update frontier_entries set status = 'explored', explored_at = now(), exploration_id = %s,
                            claimed_by = null, claimed_at = null where id = %s""", (exp["id"], eid))
            return _entry(conn.execute(FRONTIER_SELECT + " where f.id = %s", (eid,)).fetchone())

    def exclude_frontier(self, entry_id, reason: str) -> FrontierEntry:
        """User decision: never explore this place again; in an area, the locator joins its exclusions."""
        eid = self._uuid(entry_id, "frontier entry id")
        if not (reason or "").strip():
            raise Invalid("say why this place is excluded")
        with self.db.connect() as conn:
            row = conn.execute(FRONTIER_SELECT + " where f.id = %s", (eid,)).fetchone()
            if not row:
                raise NotFound(f"frontier entry {eid} does not exist")
            conn.execute("""update frontier_entries set status = 'off_limits', reason = %s, claimed_by = null
                            where project_id = %s and locator = %s""", (reason, row["project_id"], row["locator"]))
        if row["area_key"]:
            area = self.get_area(row["area_key"])
            if row["locator"] not in area.exclusions and area.status != "retired":  # a retired area takes no changes
                self.revise_area(area.key, area.version, exclusions=[*area.exclusions, row["locator"]])
        with self.db.connect() as conn:
            return _entry(conn.execute(FRONTIER_SELECT + " where f.id = %s", (eid,)).fetchone())

    def _mark_excluded(self, conn, area_id, project_key: str, exclusions) -> int:
        """An area's exclusions apply to the places already in it: a found, stale or explored place they cover goes
        off limits with the reason, so it is never claimed again."""
        if not exclusions:
            return 0
        urls: dict = {}
        n = 0
        for r in conn.execute("""select id, environment, locator from frontier_entries
                                 where area_id = %s and status in ('found', 'stale', 'explored')""", (area_id,)).fetchall():
            if r["environment"] not in urls:
                try:
                    urls[r["environment"]] = self.environment_info(project_key, r["environment"])["url"]
                except (NotFound, Invalid):  # an environment since removed: its paths cannot be resolved
                    urls[r["environment"]] = None
            base = urls[r["environment"]]
            reason = exclusion_reason(r["locator"], exclusions, base) if base else None
            if reason:
                n += conn.execute("""update frontier_entries set status = 'off_limits', reason = %s, claimed_by = null,
                                     claimed_at = null where id = %s""", (reason, r["id"])).rowcount
        return n

    def mark_area_stale(self, area_key: str) -> int:
        with self.db.connect() as conn:
            a = conn.execute("select id from areas where key = %s", (area_key,)).fetchone()
            if not a:
                raise NotFound(f"area {area_key} does not exist")
            return conn.execute("update frontier_entries set status = 'stale' where area_id = %s and status = 'explored'",
                                (a["id"],)).rowcount

    def list_frontier(self, project: str, area: str | None = None, status: str | None = None) -> list[FrontierEntry]:
        stale_days = int(((self.get_project(project).settings or {}).get("exploration") or {}).get("stale_days", 30))
        with self.db.connect() as conn:
            rows = conn.execute(FRONTIER_SELECT + """
                where p.key = %s and (%s::text is null or a.key = %s)
                order by f.created_at, f.id""", (project, area, area)).fetchall()
            stale_ids = {r["id"] for r in conn.execute(
                """select id from frontier_entries where status = 'explored'
                   and explored_at < now() - make_interval(days => %s)""", (stale_days,)).fetchall()}
        out = []
        for r in rows:
            e = _entry(r)
            if e.id in stale_ids:
                e = FrontierEntry(**{**e.__dict__, "status": "stale"})
            if status is None or e.status == status:
                out.append(e)
        return out
