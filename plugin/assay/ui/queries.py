"""Queries behind the local web UI: searches, groupings, paging, bulk selections and the approvals inbox.

Everything here is set-based SQL over the existing tables; writes reuse the service's rules and stay all-or-nothing.
Sets show no results anywhere, so group counts carry no verdicts.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from assay.errors import Invalid, NotFound
from assay.models import REF_KINDS, _plain
from assay.service.base import resolve_key_row
from assay.service.runs import RUN_SELECT

PAGE_SIZES = (50, 100, 200)
GROUPS = ("area", "set", "plan", "none")
STATUSES = ("draft", "approved", "retired")
MARKS = ("obsolete", "needs_change")
LASTS = ("pass", "fail", "blocked", "not_run")
BULK_ACTIONS = ("add_to_set", "remove_from_set", "add_to_plan", "remove_from_plan", "mark_obsolete", "restore",
                "mark_needs_change", "add_area", "remove_area", "move_area")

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
    and r.voided_at is null and r.verdict <> 'data_issue'
  order by v.test_id, r.finished_at desc, r.created_at desc
), f as (
  select cur.*, l.verdict, l.execution,
         (%(like)s::text is null or cur.title ilike %(like)s or cur.key ilike %(like)s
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
    return {"project": project, "like": _like(q), "status": status, "marks": marks, "last": last,
            "qseq": _key_number(project, q)}


def _key_number(project: str, text: str) -> int | None:
    """The test number a search text names as a key (`ACME-T94`, `T94` or `94`), else None."""
    m = re.fullmatch(r"(?:(.+)-)?[Tt]?(\d+)", (text or "").strip())
    if not m or (m.group(1) is not None and m.group(1).lower() != project.lower()):
        return None
    n = int(m.group(2))
    return n if n <= 2**31 - 1 else None  # beyond a Postgres integer no test can have it


def resolve_key(conn, kind: str, key: str, project_id=None, missing: str | None = None) -> dict:
    """The row `key` names, by the service's rule (exact key, else `key_aliases`); NotFound otherwise."""
    return resolve_key_row(conn, kind, key, project_id, missing)[0]


def alias_redirect(conn, kind: str, key: str) -> dict | None:
    """{"redirect": new_key, "project": its project key} when `key` is an old key that now names another record,
    else None (the page loads it). The page builds its address from `project`: the old key's prefix may name a
    project the record no longer lives in."""
    row, via_alias = resolve_key_row(conn, kind, key)
    if not via_alias:
        return None
    project = conn.execute("select key from projects where id = %s", (row["project_id"],)).fetchone()["key"]
    return {"redirect": row["key"], "project": project}


def following_alias(kind: str, load):
    """A route handler for a detail page of `kind`: an old key answers the redirect, any other key loads the page."""
    def handler(svc, q, key):
        with svc.db.connect() as conn:
            redirect = alias_redirect(conn, kind, key)
        return redirect or load(svc, key)
    return handler


def _project(conn, key):
    if not conn.execute("select 1 from projects where key = %s", (key,)).fetchone():
        raise NotFound(f"project '{key}' does not exist")


# An area and all the areas below it (by each area's latest revision); `union` stops on a loop.
_SUB_AREAS = """with recursive sub(id) as (
                  select a.id from areas a join projects p on p.id = a.project_id
                  where a.key = %(gkey)s and p.key = %(project)s
                  union
                  select r.area_id from area_revisions r join sub on r.parent_area_id = sub.id
                  where r.version = (select max(version) from area_revisions where area_id = r.area_id))
                select id from sub"""


def _group_filter(group, group_key, params, include_sub_areas=False):
    """An extra where clause (over f) limiting the tests to one area, set or plan. A set or plan named by key is
    listed even when archived (group counts still leave archived ones out). An area matches any of a test's
    memberships; with `include_sub_areas` its descendants match too; `group_key="none"` means no membership."""
    _check(group, GROUPS, "group")
    if not isinstance(include_sub_areas, bool):
        raise Invalid("include_sub_areas must be true or false")
    if group == "none" or group_key is None:
        return ""
    params["gkey"] = group_key
    if group == "area":
        if group_key == "none":
            return "and not exists (select 1 from test_areas ta where ta.test_id = f.test_id)"
        if include_sub_areas:
            return f"""and exists (select 1 from test_areas ta where ta.test_id = f.test_id
                                   and ta.area_id in ({_SUB_AREAS}))"""
        return """and exists (select 1 from test_areas ta join areas a on a.id = ta.area_id
                              where ta.test_id = f.test_id and a.key = %(gkey)s
                                and a.project_id = (select id from projects where key = %(project)s))"""
    if group == "set":
        return """and exists (select 1 from test_set_members m join test_sets s on s.id = m.set_id
                              where m.test_id = f.test_id and s.key = %(gkey)s
                                and s.project_id = (select id from projects where key = %(project)s))"""
    return """and exists (select 1 from test_plan_entries m join test_plans s on s.id = m.plan_id
                          where m.ref_id = f.test_id and s.key = %(gkey)s
                            and s.project_id = (select id from projects where key = %(project)s))"""


def _marks(row) -> dict:
    nc = None
    if row["needs_change_at"] is not None:
        nc = {"note": row["needs_change_note"], "at": row["needs_change_at"], "by": row.get("needs_change_by_name")}
    return _plain({"obsolete": row["obsolete_at"] is not None, "needs_change": nc})


def search_tests(svc, project: str, *, q: str = "", group: str = "area", group_key: str | None = None,
                 status: str | None = None, marks: str | None = None, last: str | None = None,
                 page: int = 1, size: int = 50, include_sub_areas: bool = False) -> dict:
    if isinstance(size, bool) or size not in PAGE_SIZES:
        raise Invalid(f"page size must be one of {list(PAGE_SIZES)}")
    if isinstance(size, bool) or isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise Invalid("page must be 1 or more")
    params = _params(project, q, status, marks, last)
    gfilter = _group_filter(group, group_key, params, include_sub_areas)
    params.update(limit=size, offset=(page - 1) * size)
    order = "(f.seq is distinct from %(qseq)s::int), f.seq"  # an exact key match first
    if group == "plan" and group_key is not None:  # a plan lists its tests in plan order
        order = ("(f.seq is distinct from %(qseq)s::int), (select m.position from test_plan_entries m join test_plans s on s.id = m.plan_id "
                 "where m.ref_id = f.test_id and s.key = %(gkey)s "
                 "and s.project_id = (select id from projects where key = %(project)s)), f.seq")
    with svc.db.connect() as conn:
        _project(conn, project)
        rows = conn.execute(CTE + f"""
            select f.*, count(*) over () as total, nu.name as needs_change_by_name
            from f left join users nu on nu.id = f.needs_change_by
            where f.match {gfilter} order by {order} limit %(limit)s offset %(offset)s""", params).fetchall()
        total = rows[0]["total"] if rows else conn.execute(
            CTE + f"select count(*) as n from f where f.match {gfilter}", params).fetchone()["n"]
        ids = [r["test_id"] for r in rows]
        sets = _memberships(conn, "test_set_members", "set_id", "test_id", "test_sets", ids)
        plans = _memberships(conn, "test_plan_entries", "plan_id", "ref_id", "test_plans", ids)
        areas = _test_areas(conn, ids)
        tool_keys: dict = {}
        for link in conn.execute("""select item_id, tool, tool_key, tool_folder from tm_links
                                    where kind = 'test' and item_id = any(%s) order by tool, tool_key""", (ids,)):
            tool_keys.setdefault(link["item_id"], []).append(
                {"tool": link["tool"], "tool_key": link["tool_key"], "folder": link["tool_folder"]})
    items = [{"key": r["key"], "title": r["title"], "version": r["version"], "status": r["status"],
              "areas": areas.get(r["test_id"], []), "tool_keys": tool_keys.get(r["test_id"], []),
              "sets": sets.get(r["test_id"], []), "plans": plans.get(r["test_id"], []),
              "marks": _marks(r),
              "last": {"verdict": r["verdict"], "execution": r["execution"]} if r["verdict"] else None}
             for r in rows]
    return {"total": total, "page": page, "size": size, "items": items}


def _test_areas(conn, test_ids) -> dict:
    """{test id: [{key, name, status}]}: every area of each test (retired ones too), in area order."""
    out: dict = {}
    if not test_ids:
        return out
    for r in conn.execute("""select ta.test_id, a.key, r.name, r.status from test_areas ta join areas a on a.id = ta.area_id
                             join lateral (select name, status from area_revisions where area_id = a.id
                                           order by version desc limit 1) r on true
                             where ta.test_id = any(%s) order by a.seq""", (test_ids,)):
        out.setdefault(r["test_id"], []).append({"key": r["key"], "name": r["name"], "status": r["status"]})
    return out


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
    unknown = set(flt) - {"q", "group", "group_key", "status", "marks", "last", "include_sub_areas"}
    if unknown:
        raise Invalid(f"unknown filter field(s): {', '.join(sorted(unknown))}")
    subs = flt.pop("include_sub_areas", False)
    for field in flt:
        if flt[field] is not None and not isinstance(flt[field], str):
            raise Invalid(f"filter field {field} must be text")
    params = _params(project, flt.get("q", ""), flt.get("status"), flt.get("marks"), flt.get("last"))
    gfilter = _group_filter(flt.get("group", "area"), flt.get("group_key"), params, subs)
    rows = conn.execute(CTE + f"select f.key from f where f.match {gfilter} order by f.seq", params).fetchall()
    return [r["key"] for r in rows]


def resolve_selection(svc, project: str, selection: dict) -> list[str]:
    with svc.db.connect() as conn:
        return _resolve(conn, project, selection)


def bulk(svc, project: str, action: str, selection: dict, target=None, note: str | None = None) -> dict:
    """Apply one action to a selection, all or nothing. The target is a set or plan key, an area key (`add_area`,
    `remove_area`), or `{"from": area, "to": area}` (`move_area`). Area actions organise: no new test version.
    `remove_area` and `move_area` skip tests not directly in the area and list them as `skipped`."""
    if action not in BULK_ACTIONS:
        raise Invalid(f"action must be one of {list(BULK_ACTIONS)}")
    if action == "move_area":
        if (not isinstance(target, dict) or set(target) != {"from", "to"}
                or not all(isinstance(v, str) and v for v in target.values())):
            raise Invalid('move_area needs a target {"from": area, "to": area}')
    elif target is not None and not isinstance(target, str):
        raise Invalid(f"{action} needs a target key")
    needs_target = action in ("add_to_set", "remove_from_set", "add_to_plan", "remove_from_plan")
    if needs_target and not target:
        raise Invalid(f"{action} needs a target set or plan")
    if action in ("add_area", "remove_area") and not target:
        raise Invalid(f"{action} needs a target area")
    if action == "mark_needs_change" and not (note and note.strip()):
        raise Invalid("a needs-change mark needs a note saying what must change")
    skipped = None
    with svc.db.connect() as conn:  # one transaction: resolve the selection, then write through the service
        keys = _resolve(conn, project, selection)
        if action in ("remove_area", "move_area"):  # tests not directly in the area (e.g. only in a sub-area) are skipped
            source = target if action == "remove_area" else target["from"]
            pid = conn.execute("select id from projects where key = %s", (project,)).fetchone()["id"]
            src = resolve_key(conn, "area", source, pid, f"area {source} does not exist")
            members = {r["key"] for r in conn.execute(
                """select t.key from test_areas ta join tests t on t.id = ta.test_id
                   where ta.area_id = %s and t.project_id = %s and t.key = any(%s)""", (src["id"], pid, keys))}
            skipped = [k for k in keys if k not in members]
            keys = [k for k in keys if k in members]
        if keys:
            if action in ("mark_obsolete", "restore", "mark_needs_change"):
                svc._apply_marks(conn, keys, action, note)
            elif action == "add_area":
                for key in keys:
                    svc._add_test_areas(conn, key, [target])
            elif action == "remove_area":
                for key in keys:
                    svc._remove_test_areas(conn, key, [target])
            elif action == "move_area":
                for key in keys:
                    svc._move_test_area(conn, key, target["from"], target["to"])
            else:
                getattr(svc, "_" + action)(conn, target, keys)
    out = {"applied": len(keys), "keys": keys}
    if skipped is not None:
        out["skipped"] = skipped
    return out


def _count(conn, sql: str, project: str) -> int:
    return conn.execute(sql, (project,)).fetchone()["n"]


_DRAFTS = """select count(*) as n from (
               select distinct on (v.test_id) v.status from test_versions v join tests t on t.id = v.test_id
               join projects p on p.id = t.project_id where p.key = %s order by v.test_id, v.version desc) x
             where status = 'draft'"""
# Knowledge waiting for the user: a current revision that is proposed, or a pending proposal nobody decided yet.
_KB_WAITING = """(r.status = 'proposed' and ((r.pending and r.decided_at is null)
                  or (not r.pending and r.id in (select id from knowledge_current))))"""
_PROPOSED = f"""select count(*) as n from knowledge_revisions r join knowledge_items i on i.id = r.item_id
               join projects p on p.id = i.project_id where p.key = %s and {_KB_WAITING}"""
_OPEN_Q = """select count(*) as n from questions qs join projects p on p.id = qs.project_id
             where p.key = %s and qs.status = 'open'"""
_PROPOSED_AREAS = """select count(*) as n from (
                       select distinct on (r.area_id) r.status from area_revisions r join areas a on a.id = r.area_id
                       join projects p on p.id = a.project_id where p.key = %s order by r.area_id, r.version desc) x
                     where status = 'proposed'"""
_OPEN_SUGGESTIONS = """select count(*) as n from area_suggestions s join projects p on p.id = s.project_id
                       where p.key = %s and s.status = 'open'"""


_BUG_DRAFTS = """select count(*) as n from bugs b join projects p on p.id = b.project_id
                 where p.key = %s and b.status = 'draft'"""


def _approvals_count(conn, project: str) -> int:
    return sum(_count(conn, sql, project) for sql in (_DRAFTS, _PROPOSED, _OPEN_Q, _PROPOSED_AREAS, _OPEN_SUGGESTIONS,
                                                       _BUG_DRAFTS))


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
            "knowledge": c("""select count(*) as n from knowledge_items i join projects p on p.id = i.project_id
                              where p.key = %s"""),
            "trial_rounds": len(_rounds(_trial_rows(conn, project))) + c(
                """select count(*) as n from trial_rounds r join projects p on p.id = r.project_id where p.key = %s"""),
            "bugs": c("""select count(*) as n from bugs b join projects p on p.id = b.project_id
                         where p.key = %s and b.status <> 'dismissed'"""),
            "sessions": c("""select count(*) as n from sessions s join projects p on p.id = s.project_id
                             where p.key = %s and s.lifecycle = 'open'"""),
        }


_QUESTION_EVIDENCE = """
    with qs as (select id, project_id from questions where id = any(%(ids)s::uuid[])),
    found as (
      select qs.id as qid, 'question' as via, e.id as eid, null::integer as ref_step
      from qs join refs_all ra on ra.from_kind = 'question' and ra.from_id = qs.id and ra.to_kind = 'evidence'
      join evidence e on e.id = ra.to_id
      where e.project_id = qs.project_id
      union all
      select qs.id, 'run', e.id, ra.to_step
      from qs join refs_all ra on ra.from_kind = 'question' and ra.from_id = qs.id and ra.to_kind = 'run'
      join evidence e on e.run_id = ra.to_id
      where e.project_id = qs.project_id
      union all
      select qs.id, 'source', e.id, null::integer
      from qs join refs_all ql on ql.from_kind = 'question' and ql.from_id = qs.id and ql.to_kind = 'source'
      join refs_all se on se.from_kind = 'source' and se.from_id = ql.to_id and se.to_kind = 'evidence'
      join evidence e on e.id = se.to_id
      where e.project_id = qs.project_id
    )
    select f.qid, f.via, e.id, e.label, e.media_type, e.kind, e.step, e.run_id
    from found f join evidence e on e.id = f.eid
    order by f.qid,
             case f.via when 'question' then 0 when 'run' then 1 else 2 end,
             coalesce(e.step = f.ref_step, false) desc, e.step nulls last, e.created_at, e.id"""


def question_evidence(conn, question_ids) -> dict:
    """{question id: [{id, label, media_type, kind, step, run_id, via}]} for many questions in one query. Evidence
    reached three ways: the question refs it (`question`), the question refs its run (`run`: the evidence at the
    ref's step first, then by step), or the question is about a source that refs it (`source`). Each evidence shows
    once, under the first way; only evidence of the question's own project counts."""
    ids = [str(i) for i in question_ids]
    out = {i: [] for i in ids}
    if not ids:
        return out
    seen = set()
    for r in conn.execute(_QUESTION_EVIDENCE, {"ids": ids}):
        key = (str(r["qid"]), r["id"])
        if key in seen:
            continue
        seen.add(key)
        out[str(r["qid"])].append({"id": str(r["id"]), "label": r["label"], "media_type": r["media_type"],
                                   "kind": r["kind"], "step": r["step"],
                                   "run_id": str(r["run_id"]) if r["run_id"] else None, "via": r["via"]})
    return out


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
        knowledge = conn.execute(f"""
            select r.id, r.item_id, r.version, r.title, r.body, r.status, r.created_at, r.pending, r.planned_for,
                   i.type, a.key as area, u.name as author
            from knowledge_revisions r join knowledge_items i on i.id = r.item_id join projects p on p.id = i.project_id
            join users u on u.id = r.author_id left join areas a on a.id = i.area_id
            where p.key = %s and {_KB_WAITING} order by r.created_at, r.version""", (project,)).fetchall()
        questions = conn.execute("""
            select qs.id, qs.text, qs.created_at, u.name as author
            from questions qs join projects p on p.id = qs.project_id join users u on u.id = qs.author_id
            where p.key = %s and qs.status = 'open' order by qs.created_at""", (project,)).fetchall()
        q_evidence = question_evidence(conn, [r["id"] for r in questions])
        areas = conn.execute("""
            select * from (
              select distinct on (r.area_id) a.key, a.seq, r.version, r.name, r.description, pa.key as parent,
                     r.status, r.created_at, u.name as author
              from area_revisions r join areas a on a.id = r.area_id join projects p on p.id = a.project_id
              join users u on u.id = r.author_id left join areas pa on pa.id = r.parent_area_id
              where p.key = %s order by r.area_id, r.version desc) x
            where status = 'proposed' order by seq""", (project,)).fetchall()
        suggestions = _suggestions(conn, project, "open")
        bugs = conn.execute("""
            select b.key, b.summary, b.created_at, u.name as author,
                   (select count(*) from bug_runs br where br.bug_id = b.id) as runs
            from bugs b join projects p on p.id = b.project_id join users u on u.id = b.created_by
            where p.key = %s and b.status = 'draft' order by b.seq""", (project,)).fetchall()
    def clean(rows, drop=()):
        return [_plain({k: v for k, v in r.items() if k not in drop}) for r in rows]
    return {"tests": clean(tests, ("seq", "status")), "knowledge": clean(knowledge),
            "questions": [{**q, "evidence": q_evidence[str(q["id"])]} for q in clean(questions)],
            "areas": clean(areas, ("seq", "status")), "area_suggestions": suggestions, "bugs": clean(bugs)}


# ---- areas ----

SUGGESTION_STATUSES = ("open", "accepted", "dismissed", "all")


def _suggestions(conn, project: str, status: str = "open", area_id=None) -> list[dict]:
    """Area suggestions with the test's latest title and the suggested area's latest name. With `area_id`: the ones
    naming that area, and the new-name ones for tests in that area."""
    if status not in SUGGESTION_STATUSES:
        raise Invalid(f"suggestion status must be one of {list(SUGGESTION_STATUSES)}")
    rows = conn.execute("""
        select s.id, t.key as test_key, tv.title as test_title, a.key as area, ar.name as area_name, s.new_name,
               s.reason, s.status, cu.name as created_by, s.created_at, du.name as decided_by, s.decided_at,
               s.decision_note
        from area_suggestions s join projects p on p.id = s.project_id join tests t on t.id = s.test_id
        join lateral (select title from test_versions where test_id = t.id order by version desc limit 1) tv on true
        left join areas a on a.id = s.area_id
        left join lateral (select name from area_revisions where area_id = a.id order by version desc limit 1) ar on true
        join users cu on cu.id = s.created_by left join users du on du.id = s.decided_by
        where p.key = %(project)s and (%(status)s = 'all' or s.status = %(status)s)
          and (%(area)s::uuid is null or s.area_id = %(area)s::uuid
               or (s.area_id is null and exists (select 1 from test_areas ta
                                                 where ta.test_id = s.test_id and ta.area_id = %(area)s::uuid)))
        order by s.created_at, s.id""", {"project": project, "status": status, "area": area_id}).fetchall()
    return [_plain(dict(r)) for r in rows]


def area_suggestions(svc, project: str, status: str = "open") -> list[dict]:
    with svc.db.connect() as conn:
        _project(conn, project)
        return _suggestions(conn, project, status)


def area_tree(svc, project: str, include_retired: bool = False) -> list[dict]:
    """Every area of the project in key order, each with its parent and its number of tests (direct memberships);
    retired areas only when asked for. The page builds the nesting from `parent`."""
    with svc.db.connect() as conn:
        _project(conn, project)
        # distinct tests in each area and every area below it (by latest revisions; `union` stops on a loop)
        subtree = {r["key"]: r["n"] for r in conn.execute("""
            with recursive latest as (
              select distinct on (r.area_id) r.area_id, r.parent_area_id from area_revisions r
              join areas a on a.id = r.area_id join projects p on p.id = a.project_id
              where p.key = %s order by r.area_id, r.version desc
            ), below(root, id) as (
              select area_id, area_id from latest
              union
              select b.root, l.area_id from below b join latest l on l.parent_area_id = b.id
            )
            select a.key, count(distinct ta.test_id) as n from below b join areas a on a.id = b.root
            left join test_areas ta on ta.area_id = b.id group by a.key""", (project,))}
    return [{"key": a.key, "name": a.name, "parent": a.parent_key, "status": a.status, "policy": a.action_policy,
             "tests": a.test_count, "tests_subtree": subtree.get(a.key, 0), "version": a.version,
             "merged_into": a.merged_into}
            for a in svc.list_areas(project, include_retired=include_retired)]


def area_overview(svc, project: str, include_retired: bool = False) -> dict:
    """The Areas tab's tree, plus the number of tests in no area and of retired areas (for "Show retired (n)")."""
    tree = area_tree(svc, project, include_retired)
    with svc.db.connect() as conn:
        no_area = _count(conn, """select count(*) as n from tests t join projects p on p.id = t.project_id
                                  where p.key = %s and not exists (select 1 from test_areas ta where ta.test_id = t.id)""",
                         project)
        retired = _count(conn, """select count(*) as n from (
                                    select distinct on (r.area_id) r.status from area_revisions r
                                    join areas a on a.id = r.area_id join projects p on p.id = a.project_id
                                    where p.key = %s order by r.area_id, r.version desc) x
                                  where status = 'retired'""", project)
        open_anomalies = {r["key"]: r["n"] for r in conn.execute(
            """select a.key, count(*) as n from anomalies x join areas a on a.id = x.area_id
               join projects p on p.id = x.project_id where p.key = %s and x.status = 'open' group by a.key""",
            (project,))}
    for a in tree:
        a["anomalies_open"] = open_anomalies.get(a["key"], 0)
    return {"areas": tree, "no_area": no_area, "retired": retired}


# ---- anomalies: what the explorer found odd ----

_ANOMALY_ORDER = {"error": 0, "slow": 1, "security": 2, "other": 3}


def _anomaly_rows(found) -> list[dict]:
    """Open ones first, by category (error, slow, security, other) and most seen first; then the decided ones."""
    return [a.to_dict() for a in sorted(found, key=lambda a: (a.status != "open", _ANOMALY_ORDER[a.category],
                                                             -a.seen_count, a.key))]


def anomalies(svc, project: str, status: str = "open", area: str | None = None,
              exploration: str | None = None) -> dict:
    found = svc.list_anomalies(project, None if status == "all" else status, None, area, exploration)
    return {"anomalies": _anomaly_rows(found)}


def anomaly_detail(svc, key: str) -> dict:
    """One anomaly with its evidence files (id, label, media type), oldest first."""
    a = svc.get_anomaly(key)
    with svc.db.connect() as conn:
        rows = conn.execute("""select e.id, e.label, e.media_type from evidence e
                               where e.id = any(%s::uuid[]) order by e.created_at, e.id""", (a.evidence,)).fetchall()
    return {"anomaly": a.to_dict(), "evidence": [_plain(dict(r)) for r in rows]}


def area_detail(svc, key: str) -> dict:
    """One area: its latest revision (policy, exclusions), its live sub-areas, its number of tests, its pages (the
    frontier entries in it), its knowledge (each item's latest revision) and the open suggestions naming it. The
    Tests tab lists its tests through `search_tests(group="area", group_key=key)`."""
    area = svc.get_area(key)
    with svc.db.connect() as conn:
        tests = conn.execute("select count(*) as n from test_areas where area_id = %s", (area.id,)).fetchone()["n"]
        children = conn.execute("""
            select a.key from area_revisions r join areas a on a.id = r.area_id
            where r.parent_area_id = %s and r.status <> 'retired'
              and r.version = (select max(version) from area_revisions where area_id = r.area_id)
            order by a.seq""", (area.id,)).fetchall()
        pages = conn.execute("""
            select id, locator, title, environment, role, status, reason, explored_at from frontier_entries
            where area_id = %s order by locator, environment, role""", (area.id,)).fetchall()
        # The area's knowledge and its sub-areas' (each row names its area; the page shows sub-areas on request),
        # and how many of the project's items are in no area at all.
        knowledge = conn.execute(f"""
            select * from (
              select r.item_id, r.version, r.title, r.status, i.type, r.created_at,
                     a.key as area_key
              from knowledge_current r join knowledge_items i on i.id = r.item_id join areas a on a.id = i.area_id
              where i.area_id in ({_SUB_AREAS})) x
            order by lower(title), item_id""", {"gkey": area.key, "project": area.project_key}).fetchall()
        no_area_knowledge = conn.execute("""
            select count(*) as n from knowledge_items i join projects p on p.id = i.project_id
            where p.key = %s and i.area_id is null""", (area.project_key,)).fetchone()["n"]
        suggestions = _suggestions(conn, area.project_key, "open", area.id)
    return {"area": area.to_dict(), "children": [r["key"] for r in children], "tests": tests,
            "pages": [_plain(dict(r)) for r in pages], "knowledge": [_plain(dict(r)) for r in knowledge],
            "no_area_knowledge": no_area_knowledge, "suggestions": suggestions,
            "anomalies": _anomaly_rows(svc.list_anomalies(area.project_key, None, None, area.key))}


def _keys_list(value, name) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(k, str) and k for k in value):
        raise Invalid(f"{name} must be a list of area keys")
    return value


def edit_test_areas(svc, key: str, add=None, remove=None) -> list[dict]:
    """Add and remove a test's areas in one transaction (removals first). Organising: no new version."""
    add, remove = _keys_list(add, "add"), _keys_list(remove, "remove")
    if not add and not remove:
        raise Invalid("name at least one area to add or remove")
    with svc.db.connect() as conn:
        if remove:
            svc._remove_test_areas(conn, key, remove)
        if add:
            svc._add_test_areas(conn, key, add)
        t = svc._test_row(conn, key)
        return _plain(svc._areas_of(conn, t["id"]))


def projects_overview(svc, include_archived: bool = False) -> list[dict]:
    """The project picker. Archived projects are left out unless `include_archived`; each row says whether it is one."""
    with svc.db.connect() as conn:
        rows = conn.execute(f"""
            select p.key, p.name, p.archived_at is not null as archived, p.archive_note,
              (select count(*) from tests t where t.project_id = p.id) as tests,
              (select count(*) from executions e where e.project_id = p.id and e.status = 'open') as open_executions,
              (select count(*) from (select distinct on (v.test_id) v.status from test_versions v
                 join tests t on t.id = v.test_id where t.project_id = p.id order by v.test_id, v.version desc) x
                 where status = 'draft')
              + (select count(*) from knowledge_revisions r join knowledge_items i on i.id = r.item_id
                 where i.project_id = p.id and {_KB_WAITING})
              + (select count(*) from questions qs where qs.project_id = p.id and qs.status = 'open')
              + (select count(*) from (select distinct on (r.area_id) r.status from area_revisions r
                 join areas a on a.id = r.area_id where a.project_id = p.id order by r.area_id, r.version desc) x
                 where status = 'proposed')
              + (select count(*) from area_suggestions s where s.project_id = p.id and s.status = 'open') as approvals,
              (select max(ts) from (
                 select max(v.created_at) ts from test_versions v join tests t on t.id = v.test_id where t.project_id = p.id
                 union all select max(coalesce(r.finished_at, r.created_at)) from runs r
                   join test_versions v on v.id = r.test_version_id join tests t on t.id = v.test_id where t.project_id = p.id
                 union all select max(e.created_at) from executions e where e.project_id = p.id
                 union all select max(r.created_at) from knowledge_revisions r join knowledge_items i on i.id = r.item_id
                   where i.project_id = p.id
                 union all select max(qs.created_at) from questions qs where qs.project_id = p.id
                 union all select max(s.created_at) from sources s where s.project_id = p.id) a) as last_activity
            from projects p {'' if include_archived else 'where p.archived_at is null'} order by p.key""").fetchall()
    return [_plain(dict(r)) for r in rows]


# ---- knowledge ----

# The latest revision of every knowledge item of the project, with its area (key and current name) and the number of
# tests whose latest version cites any revision of it.
_KNOWLEDGE_CUR = """
with cur as (
  select r.item_id, r.id, r.version, r.title, r.body, r.status, r.note, r.created_at, r.basis,
         i.type, i.area_id, a.key as area_key, u.name as author
  from knowledge_current r join knowledge_items i on i.id = r.item_id join projects p on p.id = i.project_id
  join users u on u.id = r.author_id left join areas a on a.id = i.area_id
  where p.key = %(project)s
), latest_tests as (
  select distinct on (v.test_id) v.id, v.test_id from test_versions v join tests t on t.id = v.test_id
  join projects p on p.id = t.project_id where p.key = %(project)s order by v.test_id, v.version desc
)
select cur.*,
       (select name from area_revisions ar where ar.area_id = cur.area_id order by ar.version desc limit 1) as area_name,
       (select count(distinct lt.test_id) from latest_tests lt join test_version_knowledge k on k.test_version_id = lt.id
        join knowledge_revisions kr on kr.id = k.knowledge_revision_id where kr.item_id = cur.item_id) as tests,
       (select count(*) from knowledge_revisions pr where pr.item_id = cur.item_id and pr.pending
          and (pr.decided_at is null or (pr.planned_for is not null and pr.status = 'confirmed'
               and not exists (select 1 from knowledge_revisions n where n.supersedes = pr.id)))) as pending_count,
       exists (select 1 from refs_all ra join questions qq on qq.id = ra.from_id
               where ra.from_kind = 'question' and ra.rel = 'about' and ra.to_kind = 'knowledge'
                 and ra.to_id = cur.item_id and qq.status = 'open') as unresolved,
       (select count(*) from pair_marks pm where pm.subject_kind = 'knowledge' and pm.status = 'open'
          and (pm.a_id = cur.item_id or pm.b_id = cur.item_id)) as open_marks
from cur where true
"""


def knowledge_list(svc, project: str, *, q: str = "", type: str | None = None, status: str | None = None,
                   area: str | None = None, include_sub_areas: bool = False) -> dict:
    """The project's knowledge (each item's latest revision), filtered by text (title or body), type, status and area:
    an area key (with `include_sub_areas`, its descendants too) or "none" for items in no area. `counts` are over the
    whole project, unfiltered."""
    from assay.service.knowledge import KNOWLEDGE_TYPES, STATUSES as KB_STATUSES, knowledge_label

    _check(type, KNOWLEDGE_TYPES, "type")
    _check(status, KB_STATUSES, "status")
    if not isinstance(include_sub_areas, bool):
        raise Invalid("include_sub_areas must be true or false")
    params = {"project": project, "like": _like(q), "type": type, "status": status, "gkey": area}
    where = """ and (%(like)s::text is null or cur.title ilike %(like)s or cur.body ilike %(like)s)
                and (%(type)s::text is null or cur.type = %(type)s)
                and (%(status)s::text is null or cur.status = %(status)s)"""
    if area == "none":
        where += " and cur.area_id is null"
    elif area and include_sub_areas:
        where += f" and cur.area_id in ({_SUB_AREAS})"
    elif area:
        where += " and cur.area_key = %(gkey)s"
    with svc.db.connect() as conn:
        _project(conn, project)
        if area and area != "none" and not conn.execute(
                "select 1 from areas a join projects p on p.id = a.project_id where a.key = %s and p.key = %s",
                (area, project)).fetchone():
            raise NotFound(f"area {area} does not exist in {project}")
        rows = conn.execute(_KNOWLEDGE_CUR + where + " order by lower(cur.title), cur.item_id", params).fetchall()
        all_rows = conn.execute(_KNOWLEDGE_CUR, {"project": project}).fetchall()
    counts = {"total": len(all_rows), "no_area": sum(1 for r in all_rows if r["area_id"] is None)}
    for s in KB_STATUSES:
        counts[s] = sum(1 for r in all_rows if r["status"] == s)
    items = [_plain({**{k: r[k] for k in ("item_id", "version", "title", "type", "status", "area_key", "area_name",
                                          "author", "created_at", "tests", "basis", "pending_count",
                                          "open_marks")},
                     "label": knowledge_label(r["status"], r["basis"], r["unresolved"])}) for r in rows]
    return {"knowledge": items, "counts": counts}


def _history_entry(h) -> dict:
    from assay.service.knowledge import knowledge_label

    d = {k: v for k, v in h.to_dict().items() if k in ("id", "version", "title", "status", "author", "created_at",
                                                       "note", "basis", "pending", "decided_by", "decided_at",
                                                       "decision_note", "session_key", "agent")}
    d["decision"] = h.decision
    d["label"] = knowledge_label(h.status, h.basis, False, h.planned_for, h.pending)
    return d


def _open_proposals(svc, conn, item_id, history) -> list[dict]:
    """The pending revisions still waiting: undecided ones, and approved planned ones not yet activated. `stale` is
    whether the content they were based on has changed since; `based_on_version` is the revision they supersede."""
    from assay.service.knowledge import REV_SELECT, knowledge_label

    rows = {r["version"]: r for r in conn.execute(REV_SELECT + " where r.item_id = %s", (item_id,)).fetchall()}
    current = svc._current_row(conn, item_id)
    activated = {h.supersedes_version for h in history if h.supersedes_version is not None}
    out = []
    for h in history:
        approved = bool(h.planned_for and h.status == "confirmed" and h.decided_at)
        if not h.pending or (h.decided_at and not (approved and h.version not in activated)):
            continue
        # what differs from the current revision besides title and body (those are shown as a diff)
        mine, cur = svc._content_of(conn, rows[h.version]), svc._content_of(conn, current)
        changed = [name for i, name in ((3, "citations"), (4, "basis"), (2, "structured part")) if mine[i] != cur[i]]
        out.append(_plain({
            "changed": changed,
            "version": h.version, "title": h.title, "body": h.body, "structured": h.structured, "author": h.author,
            "session_key": h.session_key, "agent": h.agent, "created_at": h.created_at,
            "based_on_version": h.supersedes_version, "stale": svc._is_stale(conn, rows[h.version], current),
            "planned_for": h.planned_for, "planned_when": h.planned_when, "planned_flag": h.planned_flag,
            "planned_removal": h.planned_removal, "approved_planned": approved, "basis": h.basis,
            "label": knowledge_label(h.status, h.basis, False, h.planned_for, True)}))
    return out


def knowledge_detail(svc, item_id: str) -> dict:
    """One knowledge item: its current revision (body, structured part, citations with each source's title, label),
    the proposals waiting beside it, every revision (oldest first, with who decided what and where it came from), where
    it comes from (derived_from refs and citations) and the tests whose latest version cites it (and which revision)."""
    from assay.service.knowledge import knowledge_label

    history = svc.knowledge_history(item_id)
    # the current revision is the latest one that is not a pending proposal
    latest = next((h for h in reversed(history) if not h.pending), history[-1])
    with svc.db.connect() as conn:
        source_ids = list({c.source_id for c in latest.citations})
        titles = {str(r["id"]): r for r in conn.execute(
            "select id, title, kind, origin from sources where id = any(%s::uuid[])", (source_ids,))}
        tests = conn.execute("""
            select * from (
              select distinct on (v.test_id) t.key, t.seq, v.id, v.version, v.title, v.status
              from test_versions v join tests t on t.id = v.test_id order by v.test_id, v.version desc) lt
            join lateral (select max(kr.version) as cites_version from test_version_knowledge k
                          join knowledge_revisions kr on kr.id = k.knowledge_revision_id
                          where k.test_version_id = lt.id and kr.item_id = %s) c on c.cites_version is not null
            order by lt.seq""", (latest.item_id,)).fetchall()
        area_name = None
        if latest.area_key:
            row = conn.execute("""select ar.name from knowledge_items i join area_revisions ar on ar.area_id = i.area_id
                                  where i.id = %s order by ar.version desc limit 1""", (latest.item_id,)).fetchone()
            area_name = row["name"] if row else None
        unresolved = bool(conn.execute(
            """select 1 from refs_all ra join questions qq on qq.id = ra.from_id
               where ra.from_kind = 'question' and ra.rel = 'about' and ra.to_kind = 'knowledge' and ra.to_id = %s
                 and qq.status = 'open' limit 1""", (latest.item_id,)).fetchone())
        proposals = _open_proposals(svc, conn, latest.item_id, history)
    item = latest.to_dict()
    item["area_name"] = area_name
    item["retired_into_title"] = None
    if latest.retired_into:
        item["retired_into_title"] = next((h.title for h in reversed(svc.knowledge_history(latest.retired_into))
                                           if not h.pending), None)
    item["label"] = knowledge_label(latest.status, latest.basis, unresolved)
    item["open_marks"] = mark_badges(svc, "knowledge", item.get("open_marks") or [])
    item["citations"] = [{**c, "source_title": (titles.get(str(c["source_id"])) or {}).get("title"),
                          "source_kind": (titles.get(str(c["source_id"])) or {}).get("kind")}
                         for c in item["citations"]]
    refs = refs_of(svc, "knowledge", latest.item_id)["from"]
    origins = {"derived_from": [r for r in refs if r["rel"] == "derived_from"], "citations": item["citations"]}
    return {"item": item, "proposals": proposals, "history": [_history_entry(h) for h in history],
            "origins": origins,
            "tests": [_plain({k: r[k] for k in ("key", "version", "title", "status", "cites_version")})
                      for r in tests]}


def mark_badges(svc, kind: str, marks: list[dict]) -> list[dict]:
    """Open marks of an item ([{id, label, other, reason}]) with the other item's title (and, for a test, its key), for
    the badge on the item's page."""
    from assay.service.pairmarks import _TITLE_SQL

    out = []
    with svc.db.connect() as conn:
        for m in marks:
            row = conn.execute(_TITLE_SQL[kind], (m["other"],)).fetchone()
            extra = {}
            if kind == "test":
                t = conn.execute("select key from tests where id = %s", (m["other"],)).fetchone()
                extra["other_key"] = t["key"] if t else None
            out.append({**m, "other_title": row["title"] if row else None, **extra})
    return out


def _mark_side(svc, kind: str, item_id: str) -> dict:
    """One side of a mark: the item as it reads now, with its area, status and the tests that cite it."""
    if kind == "knowledge":
        d = knowledge_detail(svc, item_id)
        k = d["item"]
        return {"id": str(k["item_id"]), "kind": kind, "title": k["title"], "body": k["body"], "type": k["type"],
                "status": k["status"], "label": k["label"], "version": k["version"], "structured": k["structured"],
                "area_key": k["area_key"], "area_name": k["area_name"], "retired_at": k["retired_at"],
                "retired_into": k["retired_into"], "tests": d["tests"]}
    with svc.db.connect() as conn:
        row = conn.execute("select key from tests where id = %s", (item_id,)).fetchone()
        if not row:
            raise NotFound(f"test {item_id} does not exist")
        key = row["key"]
        areas = svc._areas_of(conn, item_id)
    t = svc.get_test(key).to_dict()
    return _plain({"id": str(item_id), "kind": kind, "key": key, "title": t["title"], "version": t["version"],
                   "status": t["status"], "preconditions": t.get("preconditions") or "", "steps": t["steps"],
                   "areas": areas, "marks": t.get("marks")})


def pair_mark_view(svc, mark_id: str) -> dict:
    """A pair mark and both items side by side: each one's current text, area, status and the tests citing it
    (a test's own steps and areas, for a pair of tests)."""
    mark = svc.show_pair_mark(mark_id)
    with svc.db.connect() as conn:
        project = conn.execute("""select p.key from pair_marks m join projects p on p.id = m.project_id
                                  where m.id = %s""", (mark["id"],)).fetchone()["key"]
    return _plain({"mark": mark, "project": project, "kind": mark["kind"],
                   "items": [_mark_side(svc, mark["kind"], mark["a"]), _mark_side(svc, mark["kind"], mark["b"])]})


def knowledge_from_sessions(svc, project: str) -> dict:
    """What sessions left waiting for the user's decision: current `proposed` revisions and undecided pending
    proposals (approved planned ones are decided one at a time and are not listed), grouped by the session that wrote
    them, newest session first; undecided pending proposals written outside any session come last, in a group with
    `key` None titled "No session". An undecided planned proposal is listed with `batchable: false` (it is decided on its
    own); every other entry is `batchable: true`."""
    from assay.service.knowledge import REV_SELECT, knowledge_label

    with svc.db.connect() as conn:
        _project(conn, project)
        rows = conn.execute(
            REV_SELECT + """ where p.key = %(p)s and r.status = 'proposed'
                and ((r.pending and r.decided_at is null) or
                     (r.session_id is not null and not r.pending
                      and r.id = (select id from knowledge_current where item_id = r.item_id)))
                order by r.created_at, r.version""", {"p": project}).fetchall()
        current = {r["item_id"]: r for r in conn.execute(
            REV_SELECT + " where p.key = %s and r.id in (select id from knowledge_current)", (project,))}
        sessions = {r["id"]: r for r in conn.execute(
            """select s.id, s.key, s.subject_ref, s.title, s.updated_at from sessions s join projects p on p.id = s.project_id
               where p.key = %s""", (project,))}
        groups: dict = {}
        loose = {"key": None, "subject": None, "title": "No session", "updated_at": None, "proposals": []}
        for r in rows:
            stale = bool(r["pending"] and svc._is_stale(conn, r, current[r["item_id"]]))
            if r["session_id"] is None:
                g = loose
            else:
                sess = sessions[r["session_id"]]
                g = groups.setdefault(r["session_id"], {"key": sess["key"], "subject": sess["subject_ref"],
                                                        "title": sess["title"], "updated_at": sess["updated_at"],
                                                        "proposals": []})
            g["proposals"].append({
                "item_id": r["item_id"], "version": r["version"], "title": r["title"], "type": r["type"],
                "label": knowledge_label(r["status"], r["basis"], False, r["planned_for"], r["pending"]),
                "pending": r["pending"], "based_on_version": r["supersedes_version"] if r["pending"] else None,
                "stale": stale, "author": r["author"], "agent": r["agent_name"], "planned_for": r["planned_for"],
                "batchable": not r["planned_for"], "created_at": r["created_at"]})
    ordered = sorted(groups.values(), key=lambda g: (g["updated_at"], g["key"]), reverse=True)
    if loose["proposals"]:  # pending proposals written outside a session (a UI draft edit, kb revise without --session)
        loose["updated_at"] = max(p["created_at"] for p in loose["proposals"])
        ordered.append(loose)
    for g in ordered:
        for p in g["proposals"]:
            p.pop("created_at", None)
    return _plain({"sessions": ordered})


# ---- trial runs ----

def _trial_runs(svc, project: str, test_key: str | None = None, limit: int = 200) -> dict:
    """Trial runs (draft tests tried before approval; they stay outside executions), newest first: one test's, or
    the project's latest `limit`, each with the tried version's title and its number of evidence files."""
    with svc.db.connect() as conn:
        _project(conn, project)
        rows = conn.execute("""
            select r.id, t.key as test_key, v.version as test_version, v.title, r.environment, r.status, r.verdict,
                   r.created_at, r.finished_at, u.name as author, r.voided_at is not null as voided, r.void_reason,
                   (select count(*) from evidence e where e.run_id = r.id) as evidence
            from runs r join test_versions v on v.id = r.test_version_id join tests t on t.id = v.test_id
            join projects p on p.id = t.project_id join users u on u.id = r.author_id
            where p.key = %s and r.kind = 'trial' and (%s::text is null or t.key = %s)
            order by r.created_at desc, r.id limit %s""", (project, test_key, test_key, limit)).fetchall()
        total = conn.execute("""
            select count(*) as n from runs r join test_versions v on v.id = r.test_version_id
            join tests t on t.id = v.test_id join projects p on p.id = t.project_id
            where p.key = %s and r.kind = 'trial' and (%s::text is null or t.key = %s)""",
            (project, test_key, test_key)).fetchone()["n"]
        bugs = _bugs_by_run(conn, [r["id"] for r in rows])
    return {"runs": [_plain({**dict(r), "bugs": bugs.get(str(r["id"]), [])}) for r in rows], "total": total}


def run_summaries(svc, conn, run_ids) -> dict[str, dict]:
    """What a run's summary row shows, for many runs in one batch: verdict, status, the failure summary and the
    step-status counts ({} when no step was recorded)."""
    ids = [str(i) for i in run_ids if i]
    if not ids:
        return {}
    runs = svc._runs(conn, conn.execute(RUN_SELECT + " where r.id = any(%s::uuid[])", (ids,)).fetchall())
    out = {}
    for r in runs:
        counts: dict[str, int] = {}
        for st in r.steps:
            counts[st.status] = counts.get(st.status, 0) + 1
        out[str(r.id)] = {"verdict": r.verdict, "status": r.status, "failure_summary": r.failure_summary,
                          "step_counts": counts, "voided": r.voided_at is not None,
                          "void_reason": r.void_reason if r.voided_at else None}
    return out


def _with_summaries(svc, out: dict) -> dict:
    """Each run of a trial list gets its `summary` (one batched read)."""
    with svc.db.connect() as conn:
        sums = run_summaries(svc, conn, [r.get("id") for r in out["runs"]])
    for r in out["runs"]:
        if r.get("id"):
            r["summary"] = sums.get(str(r["id"]))
    return out


def trial_runs(svc, project: str, test_key: str | None = None, limit: int = 200) -> dict:
    """Trial runs, newest first, each with its summary-row data."""
    return _with_summaries(svc, _trial_runs(svc, project, test_key, limit))


def trial_round(svc, project: str, round_id: str) -> dict:
    """One trial round: its runs carry their summary-row data."""
    return _with_summaries(svc, _trial_round(svc, project, round_id))


# Trial runs carry no round of their own: a round is the project's trial runs on one environment with no gap above
# this between one run and the next (an "explore and test" pass tries its drafts one after another).
TRIAL_ROUND_GAP_S = 30 * 60
TRIAL_VERDICTS = ("runnable", "mismatch", "not_runnable", "data_issue")
# Older trial runs (from before trial rounds existed) have no round: they are grouped by environment and time.


def _trial_rows(conn, project):
    return conn.execute("""
        select r.id, t.key as test_key, t.seq, v.version as test_version, v.title, r.environment, r.status, r.verdict,
               r.created_at, r.finished_at, u.name as author, r.voided_at,
               (select count(*) from evidence e where e.run_id = r.id) as evidence
        from runs r join test_versions v on v.id = r.test_version_id join tests t on t.id = v.test_id
        join projects p on p.id = t.project_id join users u on u.id = r.author_id
        where p.key = %s and r.kind = 'trial' and r.trial_round_id is null order by r.created_at, r.id""",
        (project,)).fetchall()


def _rounds(rows) -> list[list[dict]]:
    rounds: list[list[dict]] = []
    for r in rows:
        last = rounds[-1][-1] if rounds else None
        if (last is None or r["environment"] != last["environment"]
                or (r["created_at"] - (last["finished_at"] or last["created_at"])).total_seconds() > TRIAL_ROUND_GAP_S):
            rounds.append([])
        rounds[-1].append(r)
    return rounds


def _round_summary(all_runs) -> dict:
    runs = [r for r in all_runs if not r["voided_at"]]  # a void run stays listed but never counts
    latest = {}
    for r in runs:
        latest[r["test_key"]] = r  # runs are in time order: the last one per test wins
    counts = {v: sum(1 for r in latest.values() if r["verdict"] == v) for v in TRIAL_VERDICTS}
    counts["unfinished"] = sum(1 for r in latest.values() if r["verdict"] is None)
    return _plain({"id": str(all_runs[0]["id"]), "kind": "grouped", "status": "finished",
                   "environment": all_runs[0]["environment"], "author": all_runs[0]["author"],
                   "started_at": all_runs[0]["created_at"],
                   "finished_at": max(r["finished_at"] or r["created_at"] for r in all_runs),
                   "tests": len(latest), "runs": len(runs), "verdicts": counts})


def _round_goals(conn, project, rounds) -> dict[str, str]:
    """A round's name: the goal of the project's latest exploration on the same environment that started before the
    round, the same day ("explore and test" explores, then tries its drafts). Rounds with no such goal have none."""
    explorations = conn.execute("""select e.environment, e.goal, e.created_at from explorations e
                                   join projects p on p.id = e.project_id
                                   where p.key = %s and e.goal is not null and e.goal <> ''
                                   order by e.created_at""", (project,)).fetchall()
    out = {}
    for runs in rounds:
        start, env = runs[0]["created_at"], runs[0]["environment"]
        before = [e for e in explorations if e["environment"] == env and e["created_at"] <= start
                  and (start - e["created_at"]).total_seconds() <= 24 * 3600]
        if before:
            out[str(runs[0]["id"])] = before[-1]["goal"]
    return out


_ROUND_ITEMS = """
    select rt.position, t.key as test_key, t.seq, lv.version as latest_version, lv.title as latest_title,
           run.id, run.test_version, run.title, run.environment, run.status, run.verdict, run.created_at,
           run.finished_at, run.author, run.evidence, coalesce(run.tries, 0) as tries
    from trial_round_tests rt join tests t on t.id = rt.test_id
    join lateral (select v.version, v.title from test_versions v where v.test_id = t.id
                  order by v.version desc limit 1) lv on true
    left join lateral (
      select r.id, v.version as test_version, v.title, r.environment, r.status, r.verdict, r.created_at, r.finished_at,
             u.name as author, (select count(*) from evidence e where e.run_id = r.id) as evidence,
             count(*) over () as tries
      from runs r join test_versions v on v.id = r.test_version_id join users u on u.id = r.author_id
      where r.trial_round_id = rt.round_id and r.voided_at is null and v.test_id = t.id order by r.created_at desc limit 1) run on true
    where rt.round_id = %s order by rt.position"""


def _explicit_rounds(conn, project) -> list[dict]:
    rounds = []
    for r in conn.execute("""select r.id, r.key, r.environment, r.goal, r.status, r.created_at, r.finished_at,
                                    u.name as author from trial_rounds r join projects p on p.id = r.project_id
                             join users u on u.id = r.started_by where p.key = %s order by r.seq""", (project,)):
        items = conn.execute(_ROUND_ITEMS, (r["id"],)).fetchall()
        counts = {v: sum(1 for i in items if i["verdict"] == v) for v in TRIAL_VERDICTS}
        counts["unfinished"] = sum(1 for i in items if i["id"] is not None and i["verdict"] is None)
        counts["not_run"] = sum(1 for i in items if i["id"] is None)
        rounds.append({"row": r, "items": items, "summary": _plain({
            "id": r["key"], "kind": "round", "status": r["status"], "environment": r["environment"],
            "author": r["author"], "goal": r["goal"], "started_at": r["created_at"],
            "finished_at": r["finished_at"] or max([i["finished_at"] or i["created_at"] for i in items
                                                    if i["id"] is not None] or [r["created_at"]]),
            "tests": len(items), "runs": sum(i["tries"] for i in items), "verdicts": counts})})
    return rounds


def trial_rounds(svc, project: str) -> dict:
    """The project's trial rounds, newest first. A round started with `assay trial start` knows its drafts, its
    author and its goal; older trial runs without a round are grouped by environment and time (`kind: grouped`),
    named after the exploration before them. Verdicts count each draft's latest trial run (or `not_run`)."""
    with svc.db.connect() as conn:
        _project(conn, project)
        explicit = [x["summary"] for x in _explicit_rounds(conn, project)]
        rounds = _rounds(_trial_rows(conn, project))
        goals = _round_goals(conn, project, rounds)
    grouped = [{**_round_summary(r), "goal": goals.get(str(r[0]["id"]))} for r in rounds]
    return {"rounds": sorted(explicit + grouped, key=lambda r: r["started_at"], reverse=True)}


def _approved_versions(conn, project: str, keys) -> dict[str, int]:
    """{test key: its latest approved version}, for the tests that have one."""
    return {r["key"]: r["version"] for r in conn.execute("""
        select t.key, max(v.version) as version from test_versions v join tests t on t.id = v.test_id
        join projects p on p.id = t.project_id
        where p.key = %s and t.key = any(%s) and v.status = 'approved' group by t.key""",
        (project, list(keys))).fetchall()}


def _trial_round(svc, project: str, round_id: str) -> dict:
    """One trial round: its summary and each draft with its latest trial run in it (drafts not tried yet too), with
    how many times it was tried. `round_id` is a round's key, or for older runs the first run's id."""
    with svc.db.connect() as conn:
        _project(conn, project)
        explicit = next((x for x in _explicit_rounds(conn, project) if x["row"]["key"] == round_id), None)
        if explicit:
            voided = conn.execute("""
                select r.id, t.key as test_key, v.version as test_version, v.title, r.environment, r.status, r.verdict,
                       r.created_at, r.finished_at, u.name as author,
                       (select count(*) from evidence e where e.run_id = r.id) as evidence
                from runs r join test_versions v on v.id = r.test_version_id join tests t on t.id = v.test_id
                join users u on u.id = r.author_id
                where r.trial_round_id = %s and r.voided_at is not null order by r.created_at, r.id""",
                                   (explicit["row"]["id"],)).fetchall()
            ids = [i["id"] for i in explicit["items"] if i["id"] is not None] + [v["id"] for v in voided]
            bugs = _bugs_by_run(conn, ids)
            # whether each draft was reviewed, or its review skipped by the user (unknown: a round from before 0040)
            drafts = conn.execute("""select t.id, t.key from trial_round_tests rt join tests t on t.id = rt.test_id
                                     where rt.round_id = %s order by rt.position""",
                                  (explicit["row"]["id"],)).fetchall()
            states = svc._test_review_states(conn, [x["id"] for x in drafts])
            reviews = {x["key"]: states[x["id"]] for x in drafts}
            runs = [_plain({"id": i["id"], "test_key": i["test_key"],
                            "test_version": i["test_version"] or i["latest_version"],
                            "title": i["title"] or i["latest_title"], "environment": i["environment"] or
                            explicit["row"]["environment"], "status": i["status"] or "not_run",
                            "verdict": i["verdict"], "created_at": i["created_at"], "finished_at": i["finished_at"],
                            "author": i["author"], "evidence": i["evidence"] or 0, "tries": i["tries"],
                            "bugs": bugs.get(str(i["id"]), []) if i["id"] else [],
                            "review": reviews[i["test_key"]]}) for i in explicit["items"]]
            runs += [_plain({**{k: v[k] for k in ("id", "test_key", "test_version", "title", "environment", "status",
                                                  "verdict", "created_at", "finished_at", "author", "evidence")},
                             "tries": 0, "voided": True, "bugs": bugs.get(str(v["id"]), []),
                             "review": reviews[v["test_key"]]}) for v in voided]
            approved = _approved_versions(conn, project, [r["test_key"] for r in runs])
            for r in runs:  # approved since the trial: the tried version, or a later one
                r["approved_version"] = approved.get(r["test_key"])
            return {"round": {**explicit["summary"], "reviews": reviews}, "runs": runs}
        rounds = _rounds(_trial_rows(conn, project))
        goals = _round_goals(conn, project, rounds)
        found = next((r for r in rounds if str(r[0]["id"]) == round_id), None)
        bugs = _bugs_by_run(conn, [r["id"] for r in found]) if found else {}
        approved = _approved_versions(conn, project, {r["test_key"] for r in found}) if found else {}
    if found is None:
        raise NotFound(f"no trial round {round_id} in {project}")
    tries: dict[str, int] = {}
    latest = {}
    for r in found:
        if r["voided_at"]:
            continue  # listed after the live runs, marked void; never a draft's latest run or a try
        tries[r["test_key"]] = tries.get(r["test_key"], 0) + 1
        latest[r["test_key"]] = r
    items = sorted(latest.values(), key=lambda r: r["seq"])
    voided = [r for r in found if r["voided_at"]]
    keys = ("id", "test_key", "test_version", "title", "environment", "status", "verdict", "created_at", "finished_at",
            "author", "evidence")
    return {"round": {**_round_summary(found), "goal": goals.get(round_id)},
            "runs": [_plain({**{k: r[k] for k in keys}, "tries": tries[r["test_key"]],
                             "bugs": bugs.get(str(r["id"]), []),
                             "approved_version": approved.get(r["test_key"])}) for r in items]
            + [_plain({**{k: r[k] for k in keys}, "tries": 0, "voided": True,
                       "bugs": bugs.get(str(r["id"]), []),
                       "approved_version": approved.get(r["test_key"])}) for r in voided]}


def run_outcomes(svc, project: str, source: str) -> dict[str, dict]:
    """What each test of an execution or a trial round ran: {test key: {version, outcome}}, the outcome `passed`
    (verdict pass, or runnable for a trial), `voided` (its only runs are void) or `failed` (anything else, or not run).
    `source` is an execution key or a trial round id."""
    try:
        ex = svc.get_execution(source)
    except NotFound:
        ex = None
    if ex is not None and ex.project_key != project:
        raise NotFound(f"no execution or trial round {source} in {project}")
    out: dict[str, dict] = {}
    if ex is not None:
        with svc.db.connect() as conn:
            sums = run_summaries(svc, conn, [r for i in ex.items for r in i.run_ids])
        for i in ex.items:
            gone = bool(i.run_ids) and all((sums.get(str(r)) or {}).get("voided") for r in i.run_ids)
            outcome = "passed" if i.verdict == "pass" else "voided" if gone else "failed"
            out[i.test_key] = {"version": i.version, "outcome": outcome}
        return out
    for r in _trial_round(svc, project, source)["runs"]:  # live runs first, then the void ones
        if r.get("voided"):
            out.setdefault(r["test_key"], {"version": r["test_version"], "outcome": "voided"})
        else:
            out[r["test_key"]] = {"version": r["test_version"],
                                  "outcome": "passed" if r["verdict"] == "runnable" else "failed"}
    return out


# ---- bugs ----

def _bugs_by_run(conn, run_ids) -> dict[str, list[dict]]:
    """The bugs (not dismissed) found by each run: key, status and the tracker issue."""
    out: dict[str, list[dict]] = {}
    for r in conn.execute("""select br.run_id, b.key, b.status, b.tracker_key, b.tracker_url, br.step, br.note
                             from bug_runs br join bugs b on b.id = br.bug_id where br.run_id = any(%s::uuid[]) and b.status <> 'dismissed'
                             order by b.seq""", ([str(x) for x in run_ids],)):
        out.setdefault(str(r["run_id"]), []).append(
            {k: r[k] for k in ("key", "status", "tracker_key", "tracker_url", "step", "note")})
    return out


def bug_detail(svc, key: str) -> dict:
    """A bug with its tests (key, latest title) and runs (test, version, kind, verdict, when)."""
    bug = svc.get_bug(key)
    with svc.db.connect() as conn:
        tests = conn.execute("""
            select distinct on (t.seq) t.key, v.title from tests t join test_versions v on v.test_id = t.id
            where t.key = any(%s) and t.project_id = (select id from projects where key = %s)
            order by t.seq, v.version desc""", (bug.test_keys, bug.project_key)).fetchall()
        runs = conn.execute("""
            select r.id, t.key as test_key, v.version as test_version, r.kind, r.verdict, r.environment, r.created_at
            from runs r join test_versions v on v.id = r.test_version_id join tests t on t.id = v.test_id
            where r.id = any(%s::uuid[]) order by r.created_at""", (bug.run_ids,)).fetchall()
    return {"bug": bug.to_dict(), "tests": [_plain(dict(t)) for t in tests], "runs": [_plain(dict(r)) for r in runs]}


# ---- run page ----

def _network_counts(svc, evidence) -> dict[str, int]:
    """Requests per step, counted from the run's network evidence (files that are not Assay network JSON are skipped)."""
    counts: dict[str, int] = {}
    for ev in evidence:
        if ev.kind != "network":
            continue
        try:
            path, _ = svc.evidence_file(ev.id)
            data = json.loads(path.read_text(encoding="utf-8"))
        except (NotFound, OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("assay_network") != 1 or not isinstance(data.get("requests"), list):
            continue
        for req in data["requests"]:
            step = req.get("step") if isinstance(req, dict) else None
            if isinstance(step, int) and not isinstance(step, bool):
                counts[str(step)] = counts.get(str(step), 0) + 1
    return counts


def run_page(svc, run_id) -> dict:
    """Everything the run page shows: the run (evidence without local paths), its version's steps, evidence grouped by
    step ("none" for evidence of no step), request counts per step, and the bugs found by the run."""
    with svc.db.connect() as conn:
        row = svc._run_row(conn, run_id)  # carries the version's title and steps: no second lookup of the version
        run = svc._runs(conn, [row])[0]
    data = run.to_dict()
    revs = {rid for st in data.get("steps") or [] for rid in (st.get("rule") or {}).get("knowledge_revision_ids", [])}
    items: dict[str, dict] = {}
    if revs:
        with svc.db.connect() as conn:
            for r in conn.execute("select id, item_id, version from knowledge_revisions where id = any(%s::uuid[])",
                                  (list(revs),)):
                items[str(r["id"])] = {"item_id": str(r["item_id"]), "version": r["version"]}
    for st in data.get("steps") or []:  # the rule's knowledge, as items pinned to the revision the test cites
        rule = st.get("rule") or {}
        if rule.get("basis") == "rule":
            rule["items"] = [items[r] for r in rule.get("knowledge_revision_ids", []) if r in items]
    for ev in data.get("evidence") or []:
        ev.pop("path", None)  # the page fetches evidence by id; local paths never leave the server
    groups: dict[str, list[dict]] = {}
    for ev in run.evidence:
        groups.setdefault("none" if ev.step is None else str(ev.step), []).append(_plain({
            "id": ev.id, "label": ev.label, "kind": ev.kind, "media_type": ev.media_type, "size_bytes": ev.size_bytes,
            "attached_after_run": ev.attached_after_run}))
    steps = [{"step": n, "action": s["action"], "expected": s["expected"], "basis": s.get("basis", "rule"),
              **({"app": s["app"]} if s.get("app") else {})} for n, s in enumerate(row["test_steps"], 1)]
    # failed on observations alone: steps were recorded, every one passed, and the run still carries observations
    statuses = [s.get("status") for s in data.get("steps") or []]
    run_level_only = bool(data.get("verdict") == "fail" and statuses and all(s == "passed" for s in statuses)
                          and data.get("observations"))
    return {"run": data, "project": row["project_key"], "test_title": row["test_title"], "version_steps": steps,
            "run_level_only": run_level_only,
            "evidence_by_step": groups, "requests_by_step": _network_counts(svc, run.evidence),
            "linked_bugs": svc.run_bugs(run.id)}


# ---- references: previews and the refs of one record ----

_EXCERPT_MAX = 1200


def _excerpt(body: str) -> str:
    """The body up to its second `## ` heading, at most 1200 characters."""
    seen, out = 0, []
    for line in (body or "").splitlines():
        if line.startswith("## "):
            seen += 1
            if seen == 2:
                break
        out.append(line)
    return "\n".join(out).strip()[:_EXCERPT_MAX]


def _need(row, what, id):
    if not row:
        raise NotFound(f"{what} {id} does not exist")
    return row


def ref_preview(svc, kind: str, id, version: int | None = None, step: int | None = None) -> dict:
    """What a reference chip shows when expanded, read from the original row at the pinned version."""
    rid = svc._uuid(id, f"{kind} id")
    with svc.db.connect() as conn:
        if kind == "knowledge":
            revs = conn.execute("select version, title, body, status, pending from knowledge_revisions "
                                "where item_id = %s order by version", (rid,)).fetchall()
            _need(revs, kind, id)
            # current is the latest revision that is not a pending proposal
            current = max((r["version"] for r in revs if not r["pending"]), default=revs[-1]["version"])
            row = next((r for r in revs if r["version"] == (version or current)), None)
            _need(row, "knowledge revision", f"{id} v{version}")
            return {"kind": kind, "id": str(rid), "key": None, "title": row["title"], "status": row["status"],
                    "version": row["version"], "current_version": current, "newer_exists": row["version"] < current,
                    "body": row["body"]}
        if kind == "test":
            t = _need(conn.execute("select key from tests where id = %s", (rid,)).fetchone(), kind, id)
            row = conn.execute("""select version, title, steps, status from test_versions where test_id = %s
                                  and (%s::int is null or version = %s) order by version desc limit 1""",
                               (rid, version, version)).fetchone()
            _need(row, "test version", f"{id} v{version}")
            return {"kind": kind, "id": str(rid), "key": t["key"], "title": row["title"], "status": row["status"],
                    "version": row["version"], "steps": row["steps"], "highlight": step}
        if kind == "run":
            run = _need(conn.execute("""select r.verdict, r.actual, t.key, v.steps from runs r
                join test_versions v on v.id = r.test_version_id join tests t on t.id = v.test_id
                where r.id = %s""", (rid,)).fetchone(), kind, id)
            out = {"kind": kind, "id": str(rid), "test_key": run["key"], "step": step, "status": run["verdict"],
                   "expected": None, "actual": run["actual"], "screenshot": None, "href": f"#/runs/{rid}"}
            if step is not None:
                rs = conn.execute("select status, expected, actual from run_steps where run_id = %s and step = %s",
                                  (rid, step)).fetchone()
                steps = run["steps"] or []
                planned = steps[step - 1] if 0 < step <= len(steps) else {}
                out.update(status=rs["status"] if rs else "not_run",
                           expected=(rs["expected"] if rs and rs["expected"] else planned.get("expected")),
                           actual=rs["actual"] if rs else None, href=f"#/runs/{rid}/step/{step}")
                shot = conn.execute("""select id from evidence where run_id = %s and step = %s and kind = 'screenshot'
                                       order by created_at, id limit 1""", (rid, step)).fetchone()
                out["screenshot"] = str(shot["id"]) if shot else None
            return out
        if kind == "artifact":
            a = _need(conn.execute("select key from artifacts where id = %s", (rid,)).fetchone(), kind, id)
            row = conn.execute("""select version, title, status, body_md from artifact_versions where artifact_id = %s
                                  and (%s::int is null or version = %s) order by version desc limit 1""",
                               (rid, version, version)).fetchone()
            _need(row, "artifact version", f"{id} v{version}")
            return {"kind": kind, "key": a["key"], "title": row["title"], "version": row["version"],
                    "status": row["status"], "excerpt": _excerpt(row["body_md"])}
        labels = _labels(conn, kind, [rid])
        if not labels:
            raise NotFound(f"{kind} {id} does not exist")
        lab = labels[rid]
        out = {"kind": kind, "title": lab["title"], "status": lab["status"]}
        out.update({"key": lab["key"]} if lab["key"] else {"id": str(rid)})
        return out


_SIMPLE_LABELS = {  # kind -> sql giving (id, key, title, status) for ids
    "session": "select id, key, coalesce(title, subject_ref) as title, lifecycle as status from sessions "
               "where id = any(%s)",
    "question": "select id, null::text as key, text as title, status from questions where id = any(%s)",
    "source": "select id, null::text as key, title, kind as status from sources where id = any(%s)",
    "evidence": "select id, null::text as key, label as title, media_type as status from evidence where id = any(%s)",
    "bug": "select id, key, summary as title, status from bugs where id = any(%s)",
    "execution": "select id, key, title, status from executions where id = any(%s)",
    "area": """select distinct on (a.id) a.id, a.key, r.name as title, r.status from areas a
               join area_revisions r on r.area_id = a.id where a.id = any(%s) order by a.id, r.version desc""",
    "knowledge": """select r.item_id as id, null::text as key, r.title, r.status
                    from knowledge_current r where r.item_id = any(%s)""",
    "test": """select distinct on (t.id) t.id, t.key, v.title, v.status from tests t
               join test_versions v on v.test_id = t.id where t.id = any(%s) order by t.id, v.version desc""",
    "artifact": """select distinct on (a.id) a.id, a.key, v.title, v.status from artifacts a
                   join artifact_versions v on v.artifact_id = a.id where a.id = any(%s) order by a.id, v.version desc""",
    "run": """select r.id, null::text as key, t.key || ' · ' || v.title as title, coalesce(r.verdict, r.status) as status
              from runs r join test_versions v on v.id = r.test_version_id join tests t on t.id = v.test_id
              where r.id = any(%s)""",
}


def _labels(conn, kind: str, ids) -> dict:
    """{id: {key, title, status}} for many ids of one kind in one query."""
    sql = _SIMPLE_LABELS.get(kind)
    if not sql or not ids:
        return {}
    return {r["id"]: {"key": r["key"], "title": r["title"], "status": r["status"]}
            for r in conn.execute(sql, (list(ids),))}


def refs_of_many(svc, kind: str, ids) -> dict:
    """{id: {"from": [...], "to": [...]}} for many records of one kind: the refs from and to each, with the other end's
    key, title and status. Two queries for the refs and one per kind of other end, however many ids."""
    if kind not in REF_KINDS:
        raise Invalid(f"ref kind must be one of {list(REF_KINDS)}")
    uuids = [svc._uuid(i) for i in ids]
    out = {u: {"from": [], "to": []} for u in uuids}
    if not uuids:
        return out
    with svc.db.connect() as conn:
        for side, other in (("from", "to"), ("to", "from")):
            rows = [dict(r) for r in conn.execute(
                f"select * from refs_all where {side}_kind = %s and {side}_id = any(%s::uuid[]) "
                "order by origin, rel, to_kind", (kind, uuids))]
            labels = {k: _labels(conn, k, {r[f"{other}_id"] for r in rows if r[f"{other}_kind"] == k})
                      for k in {r[f"{other}_kind"] for r in rows}}
            for r in rows:
                lab = labels[r[f"{other}_kind"]].get(r[f"{other}_id"]) or {"key": None, "title": None, "status": None}
                r[f"{other}_key"] = lab["key"]
                r["title"] = lab["title"]
                r["status"] = lab["status"]
                out[r[f"{side}_id"]][side].append(r)
    return {u: {"from": _plain(v["from"]), "to": _plain(v["to"])} for u, v in out.items()}


def refs_of(svc, kind: str, id) -> dict:
    """The refs from and to one record, each with the other end's key, title and status (one query per kind)."""
    return next(iter(refs_of_many(svc, kind, [id]).values()))


# ---- sessions ----

KNOWN_GATES = ["analysis", "exploration", "execution", "tracker_write"]


NOW_STALE_HOURS = 4  # a person last seen longer ago than this is shown as "last seen", not as working now


def sessions_now(conn, session_ids) -> dict:
    """The Now line of each session, in two queries however many sessions: each person's (actor and agent run)
    latest phase in the main session, and the running agent runs (their latest phase, else phase "running").
    Finished agent runs and closed or cancelled sessions show nothing. Newest first; an entry older than
    NOW_STALE_HOURS is `stale`. Entries: {who, agent, phase, step, done, at, stale}."""
    ids = list(session_ids)
    out = {i: [] for i in ids}
    if not ids:
        return out
    for r in conn.execute("""select distinct on (e.session_id, e.actor_id, e.agent_run_id) e.session_id,
                                    u.name as who, r.agent, e.phase, e.step, e.done, e.created_at as at
                             from session_events e join users u on u.id = e.actor_id
                             join sessions s on s.id = e.session_id and s.lifecycle = 'open'
                             left join agent_runs r on r.id = e.agent_run_id
                             where e.session_id = any(%s) and e.kind = 'phase'
                               and (e.agent_run_id is null or r.status = 'running')
                             order by e.session_id, e.actor_id, e.agent_run_id, e.created_at desc, e.id desc""", (ids,)):
        out[r["session_id"]].append({k: r[k] for k in ("who", "agent", "phase", "step", "done", "at")})
    for r in conn.execute("""select r.session_id, u.name as who, r.agent, r.started_at as at from agent_runs r
                             join sessions s on s.id = r.session_id and s.lifecycle = 'open'
                             left join users u on u.id = r.started_by
                             where r.session_id = any(%s) and r.status = 'running'
                               and not exists (select 1 from session_events e where e.agent_run_id = r.id
                                               and e.kind = 'phase')""", (ids,)):
        out[r["session_id"]].append({"who": r["who"], "agent": r["agent"], "phase": "running", "step": None,
                                     "done": False, "at": r["at"]})
    cutoff = datetime.now(timezone.utc) - timedelta(hours=NOW_STALE_HOURS)
    for entries in out.values():
        entries.sort(key=lambda n: n["at"], reverse=True)
        for n in entries:
            n["stale"] = n["at"] < cutoff
    return out


def _timeline(conn, sid) -> list[dict]:
    """What happened in a session, newest first: one query per kind of entity."""
    out = []
    for r in conn.execute("""select a.key, v.version, v.title, v.created_at from artifact_versions v
                             join artifacts a on a.id = v.artifact_id where a.session_id = %s""", (sid,)):
        out.append({"at": r["created_at"], "kind": "artifact", "label": r["title"], "key": r["key"],
                    "version": r["version"]})
    for r in conn.execute("""select id, agent, item, status, started_at from agent_runs where session_id = %s""", (sid,)):
        out.append({"at": r["started_at"], "kind": "agent_run", "label": f"{r['agent']} on {r['item']} ({r['status']})",
                    "id": r["id"]})
    for r in conn.execute("select gate, created_at, cleared_at from gate_approvals where session_id = %s", (sid,)):
        out.append({"at": r["created_at"], "kind": "gate",
                    "label": f"{r['gate']} approved" + (" (cleared)" if r["cleared_at"] else ""), "key": r["gate"]})
    for r in conn.execute("""select r.id, r.created_at, r.verdict, r.status, t.key from runs r
                             join test_versions v on v.id = r.test_version_id join tests t on t.id = v.test_id
                             where r.session_id = %s""", (sid,)):
        out.append({"at": r["created_at"], "kind": "run", "label": f"{r['key']}: {r['verdict'] or r['status']}",
                    "id": r["id"]})
    for r in conn.execute("""select e.key, e.title, min(r.created_at) as at from runs r
                             join execution_items ei on ei.id = r.execution_item_id
                             join executions e on e.id = ei.execution_id where r.session_id = %s
                             group by e.id""", (sid,)):
        out.append({"at": r["at"], "kind": "execution", "label": r["title"] or r["key"], "key": r["key"]})
    for r in conn.execute("""select e.kind, e.created_at, e.phase, e.step, e.done, u.name, r.agent
                             from session_events e join users u on u.id = e.actor_id
                             left join agent_runs r on r.id = e.agent_run_id
                             where e.session_id = %s""", (sid,)):
        if r["kind"] == "phase":
            who = f"{r['name']}'s {r['agent']}" if r["agent"] else r["name"]
            label = f"{who}: {r['phase']}" + (f" ({r['step']})" if r["step"] else "") + (" (done)" if r["done"] else "")
        else:
            label = f"{r['kind']} by {r['name']}"
        out.append({"at": r["created_at"], "kind": r["kind"], "label": label})
    out.sort(key=lambda e: e["at"], reverse=True)
    return out


def _pr_checks(conn, sid) -> list[dict]:
    """The pull-request checks that relate to a story's session: the PR session, its title, the verdict of its newest
    check and when it was made."""
    rows = conn.execute("""select s.key, s.subject_ref, s.created_at, a.key as artifact, v.title, v.data, v.created_at as at
                           from refs r join sessions s on s.id = r.from_id
                           join lateral (select a.id, a.key from artifacts a
                                         where a.session_id = s.id and a.kind = 'pr_check'
                                         order by a.seq desc limit 1) a on true
                           join lateral (select * from artifact_versions where artifact_id = a.id
                                         order by version desc limit 1) v on true
                           where r.from_kind = 'session' and r.rel = 'relates_to' and r.to_kind = 'session'
                             and r.to_id = %s order by v.created_at desc""", (sid,)).fetchall()
    return [{"session": r["key"], "pr": r["subject_ref"], "title": r["title"], "artifact": r["artifact"],
             "verdict": (r["data"] or {}).get("verdict"), "at": r["at"]} for r in rows]


def _proposals(conn, sid) -> list[dict]:
    """What this session left waiting: items it touched whose current revision is still proposed, and its pending
    proposals nobody decided yet (those carry `pending`)."""
    return conn.execute("""select * from (
                             select r.item_id, r.title, r.version, r.body, r.version as base_version, r.status,
                                    false as pending, null::int as based_on_version, r.created_at
                             from knowledge_current r
                             where r.item_id in (select item_id from knowledge_revisions where session_id = %s)
                               and r.status = 'proposed'
                             union all
                             select r.item_id, r.title, r.version, r.body, null::int as base_version, r.status,
                                    true as pending, sr.version as based_on_version, r.created_at
                             from knowledge_revisions r left join knowledge_revisions sr on sr.id = r.supersedes
                             where r.session_id = %s and r.pending and r.decided_at is null) w
                           order by created_at, version""", (sid, sid)).fetchall()


def session_page(svc, key: str) -> dict:
    session = svc.get_session(key)
    project = session.project_key
    gates = svc.gate_status(session.key, project)
    artifacts = [{"key": a.key, "kind": a.kind, "title": a.latest.title, "latest_version": a.latest.version,
                  "status": a.latest.status, "approved_version": a.approved_version}
                 for a in svc.list_artifacts(project, session=session.key)]
    with svc.db.connect() as conn:
        qrows = conn.execute("""select id, text, status, resolution from questions where session_id = %s
                                order by created_at""", (session.id,)).fetchall()
        q_evidence = question_evidence(conn, [q["id"] for q in qrows])
        proposals = _proposals(conn, session.id)
        timeline = _timeline(conn, session.id)
        now = sessions_now(conn, [session.id])[session.id]
        pr_checks = _pr_checks(conn, session.id) if session.subject_kind == "story" else None
    questions = []
    all_refs = refs_of_many(svc, "question", [q["id"] for q in qrows])  # one batch, not one lookup per question
    for q in qrows:
        refs = all_refs[q["id"]]
        questions.append({"id": q["id"], "text": q["text"], "status": q["status"], "resolution": q["resolution"],
                          "refs": refs["from"] + refs["to"], "evidence": q_evidence[str(q["id"])]})
    page = {"session": session.to_dict(), "gates": {g: a.to_dict() for g, a in gates.items()},
            "known_gates": KNOWN_GATES, "artifacts": artifacts, "questions": questions,
            "proposals": [dict(p) for p in proposals], "timeline": timeline, "now": now}
    if pr_checks is not None:
        page["pr_checks"] = pr_checks
    if session.subject_kind == "story":
        # The tech analyst saves its report as a code source, not a session artifact: show it here, oldest first.
        page["code_reports"] = [
            {"id": s.id, "title": s.title, "content": s.content, "origin": s.origin, "author": s.author,
             "created_at": s.created_at}
            for origin in (f"code-forecast:{session.subject_ref}", f"code-analysis:{session.subject_ref}")
            for s in svc.find_sources(project, origin)]
        page["code_reports"].sort(key=lambda r: r["created_at"])
    page.update(_session_output(svc, session))
    return _plain(page)


def source_page(svc, source_id: str) -> dict:
    """One source on a page of its own (the tech analyst's code report): its text, and for a code report the story
    session it belongs to (the newest story session of that item), so the page can link back."""
    src = svc.get_source(source_id)
    session = None
    kind, _, item = src.origin.partition(":")
    if kind in ("code-analysis", "code-forecast") and item:
        with svc.db.connect() as conn:
            row = conn.execute("""select s.key from sessions s join projects p on p.id = s.project_id
                                  where p.key = %s and s.subject_kind = 'story' and s.subject_ref = %s
                                  order by s.created_at desc limit 1""", (src.project_key, item)).fetchone()
        session = row["key"] if row else None
    return _plain({"source": {"id": src.id, "project": src.project_key, "kind": src.kind, "title": src.title,
                              "content": src.content, "origin": src.origin, "author": src.author,
                              "created_at": src.created_at}, "session": session})


def _session_output(svc, session) -> dict:
    """What any session made: its explorations (a story's session can hold several) with their budget used, the tests
    created in it (at their latest version), the knowledge it recorded, the trial rounds of its explorations with
    their verdicts, and the runs of the session."""
    with svc.db.connect() as conn:
        exps = conn.execute("select * from explorations where session_id = %s order by created_at, id",
                            (session.id,)).fetchall()
        ids = [e["id"] for e in exps]
        tests = conn.execute("""select t.key, lv.version, lv.title, lv.status, v.provenance
                                from test_versions v join tests t on t.id = v.test_id
                                join test_versions lv on lv.test_id = t.id
                                 and lv.version = (select max(version) from test_versions where test_id = t.id)
                                where v.session_id = %s and v.version = 1 order by t.seq""", (session.id,)).fetchall()
        knowledge = conn.execute("""select r.item_id, i.type, r.title, r.version, r.status
                                    from knowledge_current r join knowledge_items i on i.id = r.item_id
                                    where r.item_id in (select item_id from knowledge_revisions where session_id = %s)
                                    order by r.created_at""", (session.id,)).fetchall()
        rounds = []
        for r in conn.execute("""select r.id, r.key, r.goal, r.environment, r.status, r.created_at
                                 from trial_rounds r where r.exploration_id = any(%s) order by r.seq""",
                              (ids,)).fetchall():
            # As the round page counts: each named test's latest live run; a test never run is "not run".
            items = conn.execute(_ROUND_ITEMS, (r["id"],)).fetchall()
            rounds.append({"key": r["key"], "goal": r["goal"], "environment": r["environment"],
                           "status": r["status"], "created_at": r["created_at"], "tests": len(items),
                           "verdicts": [("not_run" if i["id"] is None else i["verdict"]) for i in items]})
        runs = conn.execute("""select r.id, t.key as test_key, v.version, r.verdict, r.status, r.environment,
                                      r.created_at, tr.key as round_key
                               from runs r join test_versions v on v.id = r.test_version_id
                               join tests t on t.id = v.test_id left join trial_rounds tr on tr.id = r.trial_round_id
                               where (r.session_id = %s or r.trial_round_id in
                                      (select id from trial_rounds where exploration_id = any(%s)))
                                 and r.voided_at is null order by r.created_at""",
                            (session.id, ids)).fetchall()
    explorations = []
    for e in exps:
        left = svc.budget_left(e["id"])
        explorations.append({"id": e["id"], "goal": e["goal"], "environment": e["environment"], "roles": e["roles"],
                             "counts": e["counts"], "status": e["status"], "created_at": e["created_at"],
                             "finished_at": e["finished_at"], "budget_minutes": e["budget_minutes"],
                             "budget_entries": e["budget_entries"], "entries_used": e["budget_entries"] - left["entries"],
                             "minutes_left": left["minutes"]})
    return {"explorations": explorations, "exploration": explorations[0] if explorations else None,
            "tests_created": [dict(t) for t in tests],
            "knowledge": [dict(k) for k in knowledge], "trial_rounds": [dict(r) for r in rounds],
            "runs": [dict(r) for r in runs],
            # what was found odd: in its explorations, and in the session itself (story mode has no exploration)
            "anomalies": _anomaly_rows({a.key: a for a in [
                *[a for e in exps for a in svc.list_anomalies(session.project_key, None, None, None, e["id"])],
                *svc.list_anomalies(session.project_key, None, None, None, None, session.key)]}.values())}


def artifact_page(svc, key: str, version: int | None = None) -> dict:
    """An artifact at one version (the latest by default): its text and posts, every version, and its refs. Only the
    refs written for that version are returned, so a finding shows the evidence its own version cited."""
    art, v = svc.get_artifact(key, version)
    refs = refs_of(svc, "artifact", art.id)
    with svc.db.connect() as conn:  # the view has no note; a finding's refs are the ones noted "finding:<id>"
        notes = {(r["rel"], r["to_kind"], str(r["to_id"]), r["to_version"], r["to_step"]): r["note"] for r in conn.execute(
            """select rel, to_kind, to_id, to_version, to_step, note from refs
               where from_kind = 'artifact' and from_id = %s and from_version = %s""", (art.id, v.version))}
    own = [{**r, "note": notes.get((r["rel"], r["to_kind"], str(r["to_id"]), r["to_version"], r["to_step"]))}
           for r in refs["from"] if r.get("from_version") == v.version]
    history = [{"version": h.version, "status": h.status, "title": h.title, "author": h.author,
                "created_at": h.created_at} for h in svc.artifact_history(key)]
    return _plain({"artifact": {"key": art.key, "kind": art.kind, "project": art.project_key,
                                "session": art.session_key, "approved_version": art.approved_version,
                                "latest_version": art.latest.version},
                   "version": v.to_dict(), "history": history, "refs": {"from": own, "to": refs["to"]}})
