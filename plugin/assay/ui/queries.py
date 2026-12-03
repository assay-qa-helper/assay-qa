"""Queries behind the local web UI: searches, groupings, paging, bulk selections and the approvals inbox.

Everything here is set-based SQL over the existing tables; writes reuse the service's rules and stay all-or-nothing.
Sets show no results anywhere, so group counts carry no verdicts.
"""
from __future__ import annotations

from assay.errors import Invalid, NotFound
from assay.models import _plain

PAGE_SIZES = (50, 100, 200)
GROUPS = ("area", "set", "plan", "none")
STATUSES = ("draft", "approved", "retired")
MARKS = ("obsolete", "needs_change")
LASTS = ("pass", "fail", "blocked", "not_run")
BULK_ACTIONS = ("add_to_set", "remove_from_set", "add_to_plan", "remove_from_plan", "mark_obsolete", "restore",
                "mark_needs_change")

# The latest version of every test of the project, and each test's latest finished official run.
CTE = """
with cur as (
  select distinct on (v.test_id) v.test_id, v.version, v.title, v.status, v.steps,
         t.key, t.seq, t.obsolete_at, t.needs_change_at, t.needs_change_note, t.needs_change_by
  from test_versions v join tests t on t.id = v.test_id join projects p on p.id = t.project_id
  where p.key = %(project)s order by v.test_id, v.version desc
), lastrun as (
  select distinct on (v.test_id) v.test_id, r.verdict, e.key as execution
  from runs r join test_versions v on v.id = r.test_version_id join tests t on t.id = v.test_id
  join projects p on p.id = t.project_id
  left join execution_items ei on ei.id = r.execution_item_id left join executions e on e.id = ei.execution_id
  where p.key = %(project)s and r.kind = 'official' and r.status = 'finished' and r.verdict is not null
  order by v.test_id, r.finished_at desc, r.created_at desc
), f as (
  select cur.*, l.verdict, l.execution,
         (%(like)s::text is null or cur.title ilike %(like)s
          or exists (select 1 from jsonb_array_elements(cur.steps) s
                     where s->>'action' ilike %(like)s or s->>'expected' ilike %(like)s)) as match
  from cur left join lastrun l on l.test_id = cur.test_id
  where (%(status)s::text is null or cur.status = %(status)s)
    and (%(marks)s::text is null
         or (%(marks)s = 'obsolete' and cur.obsolete_at is not null)
         or (%(marks)s = 'needs_change' and cur.needs_change_at is not null))
    and (%(last)s::text is null
         or (%(last)s = 'not_run' and l.verdict is null) or (%(last)s <> 'not_run' and l.verdict = %(last)s))
)
"""


def _like(text: str) -> str | None:
    text = (text or "").strip()
    if not text:
        return None
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _check(value, allowed, what):
    if value is not None and value not in allowed:
        raise Invalid(f"{what} must be one of {list(allowed)}")


def _params(project, q, status, marks, last):
    _check(status, STATUSES, "status")
    _check(marks, MARKS, "marks")
    _check(last, LASTS, "last")
    return {"project": project, "like": _like(q), "status": status, "marks": marks, "last": last}


def _project(conn, key):
    if not conn.execute("select 1 from projects where key = %s", (key,)).fetchone():
        raise NotFound(f"project '{key}' does not exist")


def _group_filter(group, group_key, params):
    """An extra where clause (over f) limiting the tests to one area, set or plan. A set or plan named by key is
    listed even when archived (group counts still leave archived ones out)."""
    _check(group, GROUPS, "group")
    if group == "none" or group_key is None:
        return ""
    params["gkey"] = group_key
    if group == "area":
        if group_key == "none":
            return "and not exists (select 1 from test_areas ta where ta.test_id = f.test_id)"
        return """and exists (select 1 from test_areas ta join areas a on a.id = ta.area_id
                              where ta.test_id = f.test_id and a.key = %(gkey)s)"""
    if group == "set":
        return """and exists (select 1 from test_set_members m join test_sets s on s.id = m.set_id
                              where m.test_id = f.test_id and s.key = %(gkey)s)"""
    return """and exists (select 1 from test_plan_entries m join test_plans s on s.id = m.plan_id
                          where m.ref_id = f.test_id and s.key = %(gkey)s)"""


def _marks(row) -> dict:
    nc = None
    if row["needs_change_at"] is not None:
        nc = {"note": row["needs_change_note"], "at": row["needs_change_at"], "by": row.get("needs_change_by_name")}
    return _plain({"obsolete": row["obsolete_at"] is not None, "needs_change": nc})


def search_tests(svc, project: str, *, q: str = "", group: str = "area", group_key: str | None = None,
                 status: str | None = None, marks: str | None = None, last: str | None = None,
                 page: int = 1, size: int = 50) -> dict:
    if isinstance(size, bool) or size not in PAGE_SIZES:
        raise Invalid(f"page size must be one of {list(PAGE_SIZES)}")
    if isinstance(size, bool) or isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise Invalid("page must be 1 or more")
    params = _params(project, q, status, marks, last)
    gfilter = _group_filter(group, group_key, params)
    params.update(limit=size, offset=(page - 1) * size)
    order = "f.seq"
    if group == "plan" and group_key is not None:  # a plan lists its tests in plan order
        order = ("(select m.position from test_plan_entries m join test_plans s on s.id = m.plan_id "
                 "where m.ref_id = f.test_id and s.key = %(gkey)s), f.seq")
    with svc.db.connect() as conn:
        _project(conn, project)
        rows = conn.execute(CTE + f"""
            select f.*, count(*) over () as total, nu.name as needs_change_by_name,
                   a.key as area_key,
                   (select r.name from area_revisions r where r.area_id = a.id order by r.version desc limit 1) as area_name
            from f left join users nu on nu.id = f.needs_change_by
            left join lateral (select a.id, a.key from test_areas ta join areas a on a.id = ta.area_id
                               where ta.test_id = f.test_id order by a.seq limit 1) a on true
            where f.match {gfilter} order by {order} limit %(limit)s offset %(offset)s""", params).fetchall()
        total = rows[0]["total"] if rows else conn.execute(
            CTE + f"select count(*) as n from f where f.match {gfilter}", params).fetchone()["n"]
        ids = [r["test_id"] for r in rows]
        sets = _memberships(conn, "test_set_members", "set_id", "test_id", "test_sets", ids)
        plans = _memberships(conn, "test_plan_entries", "plan_id", "ref_id", "test_plans", ids)
    items = [{"key": r["key"], "title": r["title"], "version": r["version"], "status": r["status"],
              "area": {"key": r["area_key"], "name": r["area_name"]} if r["area_key"] else None,
              "sets": sets.get(r["test_id"], []), "plans": plans.get(r["test_id"], []),
              "marks": _marks(r),
              "last": {"verdict": r["verdict"], "execution": r["execution"]} if r["verdict"] else None}
             for r in rows]
    return {"total": total, "page": page, "size": size, "items": items}


def _memberships(conn, table, owner_col, test_col, owners, test_ids) -> dict:
    out: dict = {}
    if not test_ids:
        return out
    for r in conn.execute(f"""select m.{test_col} as test_id, o.key from {table} m join {owners} o on o.id = m.{owner_col}
                              where m.{test_col} = any(%s) and o.archived_at is null order by o.seq""", (test_ids,)):
        out.setdefault(r["test_id"], []).append(r["key"])
    return out


def group_counts(svc, project: str, *, group: str, q: str = "", status=None, marks=None, last=None) -> list[dict]:
    if group not in ("area", "set", "plan"):
        raise Invalid("group must be one of ['area', 'set', 'plan']")
    params = _params(project, q, status, marks, last)
    agg = "count(f.test_id) as count, count(f.test_id) filter (where f.match) as matches"
    with svc.db.connect() as conn:
        _project(conn, project)
        if group == "area":
            rows = conn.execute(CTE + f"""
                select a.key, (select r.name from area_revisions r where r.area_id = a.id order by r.version desc limit 1) as name,
                       (select r.status from area_revisions r where r.area_id = a.id order by r.version desc limit 1) as astatus,
                       {agg}
                from areas a join projects p on p.id = a.project_id
                left join test_areas ta on ta.area_id = a.id left join f on f.test_id = ta.test_id
                where p.key = %(project)s group by a.id order by a.seq""", params).fetchall()
            rows = [r for r in rows if r["astatus"] != "retired" or r["count"]]
            none = conn.execute(CTE + f"""select {agg} from f
                                          where not exists (select 1 from test_areas ta where ta.test_id = f.test_id)""",
                                params).fetchone()
            out = [{"key": r["key"], "name": r["name"], "count": r["count"], "matches": r["matches"]} for r in rows]
            out.append({"key": "none", "name": "No area", "count": none["count"], "matches": none["matches"]})
            return out
        tbl, mem, col = (("test_sets", "test_set_members", "set_id") if group == "set"
                         else ("test_plans", "test_plan_entries", "plan_id"))
        tcol = "test_id" if group == "set" else "ref_id"
        rows = conn.execute(CTE + f"""
            select o.key, o.name, {agg}
            from {tbl} o join projects p on p.id = o.project_id
            left join {mem} m on m.{col} = o.id left join f on f.test_id = m.{tcol}
            where p.key = %(project)s and o.archived_at is null group by o.id order by o.seq""", params).fetchall()
        return [dict(r) for r in rows]


def _resolve(conn, project: str, selection: dict) -> list[str]:
    _project(conn, project)
    if not isinstance(selection, dict) or ("keys" in selection) == ("filter" in selection):
        raise Invalid("a selection is {\"keys\": [...]} or {\"filter\": {...}}")
    if "keys" in selection:
        wanted = selection["keys"]
        if not isinstance(wanted, list) or not all(isinstance(k, str) for k in wanted):
            raise Invalid("selection keys must be a list of test keys")
        wanted = list(dict.fromkeys(wanted))
        rows = conn.execute("""select t.key from tests t join projects p on p.id = t.project_id
                               where p.key = %s and t.key = any(%s) order by t.seq""", (project, wanted)).fetchall()
        found = {r["key"] for r in rows}
        for key in wanted:
            if key not in found:
                raise NotFound(f"test {key} does not exist in project {project}")
        return [r["key"] for r in rows]
    if not isinstance(selection["filter"], dict):
        raise Invalid("a selection filter must be an object")
    flt = dict(selection["filter"])
    for bad in ("page", "size"):
        flt.pop(bad, None)
    unknown = set(flt) - {"q", "group", "group_key", "status", "marks", "last"}
    if unknown:
        raise Invalid(f"unknown filter field(s): {', '.join(sorted(unknown))}")
    for field in flt:
        if flt[field] is not None and not isinstance(flt[field], str):
            raise Invalid(f"filter field {field} must be text")
    params = _params(project, flt.get("q", ""), flt.get("status"), flt.get("marks"), flt.get("last"))
    gfilter = _group_filter(flt.get("group", "area"), flt.get("group_key"), params)
    rows = conn.execute(CTE + f"select f.key from f where f.match {gfilter} order by f.seq", params).fetchall()
    return [r["key"] for r in rows]


def resolve_selection(svc, project: str, selection: dict) -> list[str]:
    with svc.db.connect() as conn:
        return _resolve(conn, project, selection)


def bulk(svc, project: str, action: str, selection: dict, target: str | None = None, note: str | None = None) -> dict:
    if action not in BULK_ACTIONS:
        raise Invalid(f"action must be one of {list(BULK_ACTIONS)}")
    needs_target = action in ("add_to_set", "remove_from_set", "add_to_plan", "remove_from_plan")
    if needs_target and not target:
        raise Invalid(f"{action} needs a target set or plan")
    if action == "mark_needs_change" and not (note and note.strip()):
        raise Invalid("a needs-change mark needs a note saying what must change")
    with svc.db.connect() as conn:  # one transaction: resolve the selection, then write through the service
        keys = _resolve(conn, project, selection)
        if keys:
            if action in ("mark_obsolete", "restore", "mark_needs_change"):
                svc._apply_marks(conn, keys, action, note)
            else:
                getattr(svc, "_" + action)(conn, target, keys)
    return {"applied": len(keys), "keys": keys}


def _count(conn, sql: str, project: str) -> int:
    return conn.execute(sql, (project,)).fetchone()["n"]


_DRAFTS = """select count(*) as n from (
               select distinct on (v.test_id) v.status from test_versions v join tests t on t.id = v.test_id
               join projects p on p.id = t.project_id where p.key = %s order by v.test_id, v.version desc) x
             where status = 'draft'"""
_PROPOSED = """select count(*) as n from (
                 select distinct on (r.item_id) r.status from knowledge_revisions r join knowledge_items i on i.id = r.item_id
                 join projects p on p.id = i.project_id where p.key = %s order by r.item_id, r.version desc) x
               where status = 'proposed'"""
_OPEN_Q = """select count(*) as n from questions qs join projects p on p.id = qs.project_id
             where p.key = %s and qs.status = 'open'"""


def _approvals_count(conn, project: str) -> int:
    return _count(conn, _DRAFTS, project) + _count(conn, _PROPOSED, project) + _count(conn, _OPEN_Q, project)


def project_summary(svc, project: str) -> dict:
    with svc.db.connect() as conn:
        _project(conn, project)
        c = lambda sql: _count(conn, sql, project)  # noqa: E731
        return {
            "tests": c("select count(*) as n from tests t join projects p on p.id = t.project_id where p.key = %s"),
            "sets": c("""select count(*) as n from test_sets s join projects p on p.id = s.project_id
                         where p.key = %s and s.archived_at is null"""),
            "plans": c("""select count(*) as n from test_plans s join projects p on p.id = s.project_id
                          where p.key = %s and s.archived_at is null"""),
            "executions": c("select count(*) as n from executions e join projects p on p.id = e.project_id where p.key = %s"),
            "open_executions": c("""select count(*) as n from executions e join projects p on p.id = e.project_id
                                    where p.key = %s and e.status = 'open'"""),
            "approvals": _approvals_count(conn, project),
        }


def approvals(svc, project: str) -> dict:
    with svc.db.connect() as conn:
        _project(conn, project)
        tests = conn.execute("""
            select * from (
              select distinct on (v.test_id) t.key, t.seq, v.version, v.title, v.story_ref, v.created_at, u.name as author,
                     v.status
              from test_versions v join tests t on t.id = v.test_id join projects p on p.id = t.project_id
              join users u on u.id = v.author_id where p.key = %s order by v.test_id, v.version desc) x
            where status = 'draft' order by seq""", (project,)).fetchall()
        knowledge = conn.execute("""
            select * from (
              select distinct on (r.item_id) r.id, r.item_id, r.version, r.title, r.body, r.status, r.created_at,
                     i.type, a.key as area, u.name as author
              from knowledge_revisions r join knowledge_items i on i.id = r.item_id join projects p on p.id = i.project_id
              join users u on u.id = r.author_id left join areas a on a.id = i.area_id
              where p.key = %s order by r.item_id, r.version desc) x
            where status = 'proposed' order by created_at""", (project,)).fetchall()
        questions = conn.execute("""
            select qs.id, qs.text, qs.created_at, u.name as author
            from questions qs join projects p on p.id = qs.project_id join users u on u.id = qs.author_id
            where p.key = %s and qs.status = 'open' order by qs.created_at""", (project,)).fetchall()
    def clean(rows, drop=()):
        return [_plain({k: v for k, v in r.items() if k not in drop}) for r in rows]
    return {"tests": clean(tests, ("seq", "status")), "knowledge": clean(knowledge), "questions": clean(questions)}


def projects_overview(svc) -> list[dict]:
    with svc.db.connect() as conn:
        rows = conn.execute("""
            select p.key, p.name,
              (select count(*) from tests t where t.project_id = p.id) as tests,
              (select count(*) from executions e where e.project_id = p.id and e.status = 'open') as open_executions,
              (select count(*) from (select distinct on (v.test_id) v.status from test_versions v
                 join tests t on t.id = v.test_id where t.project_id = p.id order by v.test_id, v.version desc) x
                 where status = 'draft')
              + (select count(*) from (select distinct on (r.item_id) r.status from knowledge_revisions r
                 join knowledge_items i on i.id = r.item_id where i.project_id = p.id order by r.item_id, r.version desc) x
                 where status = 'proposed')
              + (select count(*) from questions qs where qs.project_id = p.id and qs.status = 'open') as approvals,
              (select max(ts) from (
                 select max(v.created_at) ts from test_versions v join tests t on t.id = v.test_id where t.project_id = p.id
                 union all select max(coalesce(r.finished_at, r.created_at)) from runs r
                   join test_versions v on v.id = r.test_version_id join tests t on t.id = v.test_id where t.project_id = p.id
                 union all select max(e.created_at) from executions e where e.project_id = p.id
                 union all select max(r.created_at) from knowledge_revisions r join knowledge_items i on i.id = r.item_id
                   where i.project_id = p.id
                 union all select max(qs.created_at) from questions qs where qs.project_id = p.id
                 union all select max(s.created_at) from sources s where s.project_id = p.id) a) as last_activity
            from projects p order by p.key""").fetchall()
    return [_plain(dict(r)) for r in rows]
