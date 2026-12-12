"""Bundle import, step 3: write one target project's part of a plan (merge_plan.py) into the live tables.

`apply_plan` runs inside the caller's transaction, which the importer opens per target project: it has locked
`projects`, checked that the target is not archived and set `assay.bypass_guards` (incoming retired items and archived
flags must go in as they are), then staged the bundle and built the plan again. What it writes:

- `create` and `append` rows: the staged rows, as staged (the planner already rewrote ids, keys, area folds, diverged
  heads as pending proposals, re-pointed questions and test links), through restore's `_Table` / `_insert_table` in
  `registry.restore_order()`, parents before children within a self-referencing table. A new project takes the key
  the plan gave it. test_area_events get new bigint ids from the sequence.
- `conflict` rows by their decision: `keep_target` changes nothing; `take_incoming` overwrites the compare columns of a
  mutable row, or only the lifecycle columns of an append_only row. The old and the new values go into the
  `import_applied` artifact.
- the evidence bytes created evidence rows need and the target lacks, from the bundle (re-opened and verified).
- the `imports` row (before the rows that name it), a `key_aliases` row per `renumber` row and a pair mark per `mark`
  row (`origin='import'`, `import_id`), then the `import_applied` artifact.
- nothing for `already_present`, `omitted` or `map` rows, except one thing: a `tm_link_versions` row the planner
  merged into the target's link with `detail.published_at` refreshes that version's published_at (the later one).

A conflict without a decision refuses. "Equal" is decided by the planner only (SQL, column by column).
"""
from __future__ import annotations

import json
from dataclasses import asdict, replace
from pathlib import Path

from assay.bundle.backup import _BLOB_TABLES, _q, _where
from assay.bundle.merge_plan import _KEYED, NEW, Plan, PlanRow, _identity, _search_path, _uuid_identity
from assay.bundle.restore import _FK_SQL, _insert_table, _Table, _verify_blob, verify_and_open
from assay.bundle.staging import Staging
from assay.errors import Invalid, NotFound
from assay.storage import blobs, registry

class NeedsDecision(Invalid):
    """A real import has conflicts without a decision."""


DECISIONS = ("keep_target", "take_incoming")
_KIND_TABLE = {kind: table for table, (_letter, kind) in _KEYED.items()}
_WRITES = ("create", "append", "conflict", "renumber", "mark")
_MAX_LISTED = 20
# never overwritten by take_incoming: where the row lives and the key it is known by here (an imported row's key was
# renumbered into the target project's prefix; taking the source's key back would break its key and aliases)
_KEPT = {"project_id", "key", "seq"}


# ---- decisions -----------------------------------------------------------------------------------------------------


def load_decisions(path, bundle_sha: str) -> dict[str, str]:
    """{conflict id: 'keep_target' | 'take_incoming'} from a decisions file written for this bundle."""
    path = Path(path)
    if not path.is_file():
        raise NotFound(f"decisions file {path} does not exist")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Invalid(f"decisions file {path} is not readable JSON: {exc}") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("decisions"), dict):
        raise Invalid(f'decisions file {path} must be {{"bundle_sha": "...", "decisions": {{"C-...": "keep_target"}}}}')
    if doc.get("bundle_sha") != bundle_sha:
        raise Invalid(f"decisions file {path} is for bundle_sha {str(doc.get('bundle_sha'))[:80]!r}, not this bundle "
                      f"({bundle_sha}): write it from this bundle's dry run")
    bad = [f"{k}: {v!r}" for k, v in doc["decisions"].items() if v not in DECISIONS]
    if bad:
        raise Invalid(f"a decision is keep_target or take_incoming; decisions file {path} has {', '.join(bad[:10])}")
    return {str(k): v for k, v in doc["decisions"].items()}


def check_decisions(known: set[str], decisions: dict[str, str], open_rows: list[PlanRow], *, strict: bool,
                    real: bool) -> list[str]:
    """Refuse decisions naming conflicts not in `known` (the conflict ids of the plans; `strict` — a re-run after a
    partly applied import passes strict=False: the applied projects' conflicts are gone) and, for a real import,
    conflicts in `open_rows` without a decision. Returns the unknown ids (empty when strict)."""
    unknown = sorted(set(decisions) - set(known))
    if unknown and strict:
        raise Invalid("the decisions file names conflict(s) this import does not have: "
                      f"{', '.join(unknown[:_MAX_LISTED])} (a dry run lists the conflicts)")
    if real:
        missing = sorted({r.conflict_id for r in open_rows if r.action == "conflict"} - set(decisions))
        if missing:
            more = f" and {len(missing) - _MAX_LISTED} more" if len(missing) > _MAX_LISTED else ""
            raise NeedsDecision(f"{len(missing)} conflict(s) need a decision before a real import: "
                          f"{', '.join(missing[:_MAX_LISTED])}{more}. Write each into --decisions FILE as keep_target "
                          "or take_incoming (a dry run lists them); nothing was imported")
    return unknown


# ---- which target project a plan row belongs to --------------------------------------------------------------------


def _ident_sql(table: str, alias: str) -> str:
    """A row's identity as text, as merge_plan spells it (key values joined by ':', null as '')."""
    return " || ':' || ".join(f"coalesce({alias}.{_q(k)}::text, '')" for k in _identity(table))


def _staged_tables() -> list[str]:
    return [n for n in registry.restore_order() if n not in _BLOB_TABLES and n != "users"]


def _id_tables() -> list[str]:
    """Staged tables whose rows are known by a uuid `id` (what foreign keys and polymorphic pointers name)."""
    return [t for t in _staged_tables() if t == "projects" or _uuid_identity(t) == "id"]


def _owners(conn, staging: Staging) -> dict[str, str]:
    """{row id: the key of the bundle project it belongs to}, over the whole (not yet planned) staging."""
    out: dict[str, str] = {}
    with _search_path(conn, staging.schema):
        for p in staging.projects:
            for table in _id_tables():
                for r in conn.execute(f"select t.id::text as id from {_q(table)} t where {_where(conn, table)}",
                                      {"pids": [str(p["id"])]}).fetchall():
                    out[r["id"]] = str(p["key"])
    return out


def project_order(conn, staging: Staging, keys: list[str]) -> list[str]:
    """`keys` (bundle projects to apply) in an order where a project whose rows point at another one's through a
    foreign key comes after it (the service never writes such rows; an old or hand-made bundle may carry them).
    Projects that point at each other refuse: one transaction per project cannot insert them. Ties: by key."""
    owners = _owners(conn, staging)
    deps: dict[str, set[str]] = {k: set() for k in keys}
    examples: dict[tuple[str, str], str] = {}
    fks = [r for r in conn.execute(_FK_SQL).fetchall()
           if r["tbl"] in _staged_tables() and r["ref"] in _id_tables() and r["ref"] != "projects"]
    with _search_path(conn, staging.schema):
        for p in staging.projects:
            if str(p["key"]) not in deps:
                continue
            for fk in fks:
                for r in conn.execute(f"select distinct t.{_q(fk['col'])}::text as v from {_q(fk['tbl'])} t "
                                      f"where t.{_q(fk['col'])} is not null and {_where(conn, fk['tbl'])}",
                                      {"pids": [str(p["id"])]}).fetchall():
                    q = owners.get(r["v"])
                    if q is not None and q != str(p["key"]) and q in deps:
                        deps[str(p["key"])].add(q)
                        examples.setdefault((str(p["key"]), q), f"{fk['tbl']}.{fk['col']}")
    order: list[str] = []
    left = dict(deps)
    while left:
        ready = sorted(k for k, d in left.items() if not d - set(order))
        if not ready:
            cyc = sorted(left)
            how = "; ".join(f"{a} -> {b} ({examples[(a, b)]})" for a in cyc for b in sorted(left[a]) if b in left)
            raise Invalid(f"bundle projects {', '.join(cyc)} point at each other through foreign keys ({how}): "
                          "one transaction per project cannot import them; nothing was imported")
        order.append(ready[0])
        del left[ready[0]]
    return order


def bundle_renames(conn, staging: Staging, mapping: dict[str, str]) -> dict[str, str]:
    """Every incoming id the whole bundle's plan re-points (fresh ids, folded areas, reused sources, projects),
    planned under a savepoint that is rolled back: the staging is as it was."""
    from assay.bundle.merge_plan import build_plan

    conn.execute("savepoint whole_bundle")
    try:
        return dict(build_plan(conn, staging, mapping).id_remap)
    finally:
        conn.execute("rollback to savepoint whole_bundle")


def only_project(conn, staging: Staging, key: str, renames: dict[str, str] | None = None) -> Staging:
    """The staging narrowed to one bundle project: the other bundle projects' rows are deleted from the staging
    schema (children first), so a plan and an apply see one source project even when several go into one target
    project. Run before build_plan (the rows still carry the bundle's ids). Users stay: they are shared.

    `renames` (`bundle_renames`): what the whole bundle's plan does with the other projects' ids. The kept rows'
    pointers at those rows (foreign keys, refs ends and the other polymorphic columns) are re-pointed first, so a
    ref from this project to another bundle project's row names the id that row has (or gets) here."""
    from assay.bundle.merge_plan import remap

    keep = [p for p in staging.projects if str(p["key"]) == key]
    if not keep:
        raise Invalid(f"the bundle has no project {key}")
    others = [str(p["id"]) for p in staging.projects if str(p["key"]) != key]
    if not others:
        return replace(staging, projects=keep)
    outside: dict[str, str] = {}
    with _search_path(conn, staging.schema):
        for table in _id_tables():
            for r in conn.execute(f"select t.id::text as id from {_q(table)} t where {_where(conn, table)}",
                                  {"pids": others}).fetchall():
                if (renames or {}).get(r["id"], r["id"]) != r["id"]:
                    outside[r["id"]] = renames[r["id"]]
        for table in reversed(_staged_tables()):
            conn.execute(f"delete from {_q(table)} t where {_where(conn, table)}", {"pids": others})
    narrowed = replace(staging, projects=keep)
    if outside:
        remap(conn, narrowed, Plan(rows=[], project_map={}, id_remap={}, bundle_sha=staging.bundle_sha), outside,
              identities=False)
    return narrowed


def rows_by_project(conn, staging: Staging, plan: Plan) -> dict[str | None, list[PlanRow]]:
    """The plan's rows grouped by the target project they belong to (None: rows about the whole bundle, such as refs
    the backup left out). A staged row's project comes from the registry's project SQL run on staging."""
    staged: dict[tuple[str, str], str] = {}
    pids = plan.target_pids()
    with _search_path(conn, staging.schema):
        for table in _staged_tables():
            for pid in pids:
                for r in conn.execute(f"select {_ident_sql(table, 't')} as ident from {_q(table)} t "
                                      f"where {_where(conn, table)}", {"pids": [pid]}).fetchall():
                    staged[(table, r["ident"])] = pid
    public: dict[tuple[str, str], str | None] = {}

    def in_public(table: str, ident: str) -> str | None:
        # a row folded onto a target row (an area, a reused source) is known by the target row's id
        if (table, ident) not in public:
            public[(table, ident)] = None
            if _uuid_identity(table) or table == "projects":
                for pid in pids:
                    if conn.execute(f"select 1 from public.{_q(table)} t where t.id::text = %(i)s and "
                                    f"{_where(conn, table)}", {"i": ident, "pids": [pid]}).fetchone():
                        public[(table, ident)] = pid
                        break
        return public[(table, ident)]

    out: dict[str | None, list[PlanRow]] = {}
    for row in plan.rows:
        pid = None
        if row.table == "projects":
            pid = row.target_id
        elif row.action == "mark":
            pid = row.detail.get("project_id")
        elif row.table == "pair_marks" and row.id.endswith(":over_cap"):
            pid = row.id.split(":")[1]
        elif row.table == "key_aliases" and "new_key" in row.detail and row.action in ("renumber", "omitted") \
                and row.detail.get("kind") in _KIND_TABLE and (row.table, row.id) not in staged:
            table = _KIND_TABLE[row.detail["kind"]]
            # the renumbered row, in staging: its new key carries its target project's prefix
            r = conn.execute(f"select project_id::text as p from {_q(staging.schema)}.{_q(table)} "
                             "where project_id = any(%s::uuid[]) and key = %s",
                             (pids, row.detail["new_key"])).fetchone()
            pid = r["p"] if r else None
        else:
            for ident in (row.target_id, plan.id_remap.get(row.id, row.id), row.id):
                if ident is not None and (row.table, ident) in staged:
                    pid = staged[(row.table, ident)]
                    break
            if pid is None and row.target_id is not None and row.table in registry.TABLES:
                pid = in_public(row.table, row.target_id)
        out.setdefault(pid, []).append(row)
    # a row that writes must belong to one target project: never dropped, never written into the wrong one
    lost = [f"{r.table} {r.target_id or r.id}" for p, rows in out.items() if p is None or p not in pids
            for r in rows if r.action in _WRITES]
    if lost:
        raise Invalid(f"import stopped, nothing was imported: cannot tell which target project these planned rows "
                      f"belong to: {', '.join(lost[:_MAX_LISTED])}")
    return out


# ---- the summary ---------------------------------------------------------------------------------------------------


def summary(rows: list[PlanRow], decisions: dict[str, str] | None = None) -> dict:
    """Counts by action and by table, the conflicts (with their decision, None while open), renumbered keys, marks
    and omitted rows."""
    decisions = decisions or {}
    counts: dict[str, int] = {}
    tables: dict[str, dict[str, int]] = {}
    for r in rows:
        counts[r.action] = counts.get(r.action, 0) + 1
        t = tables.setdefault(r.table, {})
        t[r.action] = t.get(r.action, 0) + 1
    conflicts = [{"id": r.conflict_id, "table": r.table, "row": r.target_id, "summary": r.summary,
                  "columns": r.detail.get("columns", []), "merge": r.detail.get("merge"),
                  "decision": decisions.get(r.conflict_id)} for r in rows if r.action == "conflict"]
    return {
        "counts": dict(sorted(counts.items())),
        "tables": dict(sorted(tables.items())),
        "conflicts": conflicts,
        "open_conflicts": [c["id"] for c in conflicts if c["decision"] is None],
        "renumbered": [{"kind": r.detail["kind"], "old_key": r.detail["old_key"], "new_key": r.detail["new_key"]}
                       for r in rows if r.action == "renumber"],
        "marks": sum(1 for r in rows if r.action == "mark"),
        "shadowed": [{"kind": r.detail["kind"], "old_key": r.detail["old_key"], "new_key": r.detail["new_key"],
                      "existing": r.detail["existing"], "summary": r.summary}
                     for r in rows if r.action == "omitted" and r.detail.get("reason") == "alias_shadowed"],
        "omitted": [{"table": r.table, "id": r.id, "summary": r.summary, "reason": r.detail.get("reason")}
                    for r in rows if r.action == "omitted"],
    }


ROW_CAP = 500  # rows per action kept in full in an import artifact
_FULL_ROWS = ("conflict", "mark", "renumber", "omitted", "append")


def artifact_rows(rows: list[PlanRow]) -> dict:
    """What an import artifact keeps of the plan's rows: the counts by table and action are in the summary; the rows
    themselves in full only for the actions a person has to look at (conflict, mark, renumber, omitted, append), each
    list cut at `ROW_CAP` with the number left out in `rows_more`."""
    out, more = {}, {}
    for action in _FULL_ROWS:
        picked = [r for r in rows if r.action == action]
        if picked:
            out[action] = [asdict(r) for r in picked[:ROW_CAP]]
        if len(picked) > ROW_CAP:
            more[action] = len(picked) - ROW_CAP
    return {"rows": out, "rows_more": more}


def body_md(title: str, project_key: str, s: dict, extra: list[str] = ()) -> str:
    lines = [f"# {title}", "", f"Target project: **{project_key}**", ""]
    lines += [f"- {action}: {n}" for action, n in s["counts"].items()]
    if s["conflicts"]:
        lines += ["", "## Conflicts", ""]
        lines += [f"- `{c['id']}` {c['summary']}: **{c['decision'] or 'needs a decision'}**" for c in s["conflicts"]]
    if s["renumbered"]:
        lines += ["", "## Renumbered keys", ""]
        lines += [f"- {r['old_key']} -> {r['new_key']}" for r in s["renumbered"]]
    if s["shadowed"]:
        lines += ["", "## Old keys that now mean another item (no alias written)", ""]
        lines += [f"- {x['summary']}" for x in s["shadowed"]]
    rest = [o for o in s["omitted"] if o["reason"] != "alias_shadowed"]
    if rest:
        lines += ["", "## Not imported", ""]
        lines += [f"- {o['summary']}" for o in rest]
    lines += list(extra)
    return "\n".join(lines) + "\n"


# ---- apply ---------------------------------------------------------------------------------------------------------


class _Planned:
    """Stands in for restore's bundle reader: the staged rows of one table that the plan inserts, as Postgres's own
    to_jsonb (so jsonb_populate_recordset gives back the same values)."""

    def __init__(self, conn, staging: Staging, table: str, idents: set[str], override=None):
        cols = {r["column_name"] for r in conn.execute(
            "select column_name from information_schema.columns where table_schema = 'public' and table_name = %s",
            (table,))}
        order = "t.version, " if "version" in cols else ""
        ident = _ident_sql(table, "t")
        fetched = conn.execute(f"select {ident} as ident, to_jsonb(t) as j from {_q(staging.schema)}.{_q(table)} t "
                               f"where {ident} = any(%s) order by {order}{ident}", (sorted(idents),)).fetchall()
        self._rows = [override(r["j"]) if override else r["j"] for r in fetched]
        found = {r["ident"] for r in fetched}
        if found != idents or len(fetched) != len(idents):
            raise Invalid(f"import stopped, nothing was imported into this project: {table} rows the plan creates are "
                          f"not staged once each ({', '.join(sorted(idents - found)[:5])})")

    def rows(self, _table: str):
        yield from self._rows


def _project_override(conn, row: PlanRow):
    def apply(j: dict) -> dict:
        j = {**j, "key": row.detail["key"]}
        if conn.execute("select 1 from public.projects where uid = %s", (j.get("uid"),)).fetchone():
            j["uid"] = str(conn.execute("select gen_random_uuid() as u").fetchone()["u"])
        return j
    return apply


def begin_project(conn, dst_key: str | None) -> None:
    """Inside a target project's transaction, after `lock table projects` and the already-imported check: refuse an
    archived target (the trigger's own message: the bypass below would silence the trigger), then let the archive and
    retire guards stand aside for this transaction only (incoming retired items and archived flags go in as they
    are). `dst_key` None: a new project."""
    if dst_key is not None:
        p = conn.execute("select key, archived_at, archive_note from projects where key = %s", (dst_key,)).fetchone()
        if p is not None and p["archived_at"] is not None:
            raise Invalid(archived_message(p["key"], p["archive_note"]))
    conn.execute("set local assay.bypass_guards = 'on'")


def archived_message(key: str, note: str | None) -> str:
    """The archive trigger's message (migration 0032, assay_check_archived)."""
    return f"project {key} is archived ({note or 'no note'}); unarchive it with: assay project unarchive {key}"


def _carried(j: dict) -> dict:
    """A bundled `imports` row is the source's import history: it comes in as `carried`, which the already-imported
    check ignores (its project_id was remapped onto the target; it must never read as "imported here")."""
    return {**j, "carried": True}


def _take_incoming(conn, staging: Staging, row: PlanRow) -> dict:
    t = registry.TABLES[row.table]
    generated = {r["column_name"] for r in conn.execute(
        "select column_name from information_schema.columns where table_schema = 'public' and table_name = %s "
        "and is_generated = 'ALWAYS'", (row.table,))}
    if t.merge == "append_only":
        cols = [c for c in registry.lifecycle_columns(row.table) if c not in generated]
    elif t.merge == "mutable":
        cols = [c for c in registry.compare_columns(conn, row.table) if c not in generated and c not in _KEPT]
    else:
        raise Invalid(f"a {t.merge} row cannot be a conflict: {row.table} {row.target_id}")
    s, tbl = _q(staging.schema), _q(row.table)
    if not cols:  # only the row's key differs (a source key renumbered here): the target row stays as it is
        return {"conflict_id": row.conflict_id, "table": row.table, "id": row.target_id, "columns": [],
                "old": {}, "new": {}}
    p_ident, s_ident = _ident_sql(row.table, "p"), _ident_sql(row.table, "s")
    old = conn.execute(f"select to_jsonb(p) as j from public.{tbl} p where {p_ident} = %s", (row.target_id,)).fetchone()
    new = conn.execute(f"select to_jsonb(s) as j from {s}.{tbl} s where {s_ident} = %s", (row.target_id,)).fetchone()
    if old is None or new is None:
        raise Invalid(f"import stopped: conflict {row.conflict_id} ({row.table} {row.target_id}) is no longer there")
    names = ", ".join(_q(c) for c in cols)
    sub = f"(select {names} from {s}.{tbl} s where {s_ident} = %(i)s)"
    target = f"({names}) = {sub}" if len(cols) > 1 else f"{names} = {sub}"
    n = conn.execute(f"update public.{tbl} p set {target} where {p_ident} = %(i)s", {"i": row.target_id}).rowcount
    if n != 1:
        raise Invalid(f"import stopped: conflict {row.conflict_id} matched {n} rows of {row.table}")
    return {"conflict_id": row.conflict_id, "table": row.table, "id": row.target_id, "columns": cols,
            "old": {c: old["j"].get(c) for c in cols}, "new": {c: new["j"].get(c) for c in cols}}


def _store_blobs(conn, staging: Staging, bundle_file, evidence_ids: list[str]) -> dict:
    """The evidence bytes the created evidence rows need and this database lacks, from the bundle."""
    if not evidence_ids:
        return {"stored": 0, "missing": 0}
    shas = [r["sha256"] for r in conn.execute(
        f"select distinct sha256 from {_q(staging.schema)}.evidence where id::text = any(%s) order by sha256",
        (evidence_ids,)).fetchall()]
    need = [sha for sha in shas if not blobs.has(conn, sha)]
    stored = missing = 0
    if need:
        with verify_and_open(conn, bundle_file) as (bundle, m):
            parts = set(m["parts"])
            for sha in need:
                if f"blobs/{sha}" not in parts:
                    missing += 1  # the backup did not have these bytes either (manifest blobs.missing)
                    continue
                with bundle.reader.blob(sha) as src:
                    blobs.put(conn, sha, src)
                _verify_blob(conn, sha)
                stored += 1
    return {"stored": stored, "missing": missing}


def apply_plan(svc, conn, staging: Staging, plan: Plan, decisions: dict[str, str], *, project: str,
               bundle_file) -> dict:
    """Write bundle project `project`'s part of `plan` (see the module docstring), inside the caller's transaction.
    Returns the project's summary with what was written."""
    src = next((p for p in staging.projects if str(p["key"]) == project), None)
    if src is None:
        raise Invalid(f"the bundle has no project {project}")
    prow = plan.row("projects", str(src["id"]))
    pid = prow.target_id
    groups = rows_by_project(conn, staging, plan)
    mine = groups.get(pid, [])
    check_decisions(set(), decisions, mine, strict=False, real=True)

    # 1. created and appended rows, parents first
    fks = conn.execute(_FK_SQL).fetchall()
    users = {str(r["id"]): str(r["id"]) for r in conn.execute(f"select id from {_q(staging.schema)}.users")}
    planned: dict[str, list[PlanRow]] = {}
    for r in mine:
        if r.action in ("create", "append"):
            planned.setdefault(r.table, []).append(r)
    inserted: dict[str, int] = {}
    for table in _staged_tables():  # projects first: it follows users in restore_order()
        rows = planned.get(table)
        if not rows:
            continue
        override = {"projects": _project_override(conn, prow), "imports": _carried}.get(table)
        source = _Planned(conn, staging, table, {r.target_id for r in rows}, override)
        inserted[table] = _insert_table(conn, source, _Table(conn, table, fks, users))
        if inserted[table] != len(rows):
            raise Invalid(f"import stopped: {table} inserted {inserted[table]} rows, the plan has {len(rows)}")
    key = conn.execute("select key from projects where id = %s", (pid,)).fetchone()["key"]

    # 2. decided conflicts
    overwritten, kept = [], []
    for r in mine:
        if r.action != "conflict":
            continue
        if decisions[r.conflict_id] == "take_incoming":
            overwritten.append(_take_incoming(conn, staging, r))
        else:
            kept.append(r.conflict_id)

    # 2b. a tm link made on both sides (merged by the planner): a version both published keeps the later published_at
    for r in mine:
        if r.table == "tm_link_versions" and r.action == "already_present" and "published_at" in r.detail:
            link_id, version = r.target_id.split(":")
            conn.execute("update tm_link_versions set published_at = greatest(published_at, %s::timestamptz) "
                         "where link_id = %s and version = %s", (r.detail["published_at"], link_id, int(version)))

    # 3. evidence bytes
    evidence = _store_blobs(conn, staging, bundle_file, [r.target_id for r in planned.get("evidence", [])])

    # 4. the imports row, then the aliases and marks that name it
    import_id = str(conn.execute(
        """insert into imports (bundle_sha, project_id, source_project_uid, applied_by) values (%s, %s, %s, %s)
           returning id""", (staging.bundle_sha, pid, str(src["uid"]), svc.actor.id)).fetchone()["id"])
    aliases = 0
    for r in mine:
        if r.action == "renumber":
            conn.execute("""insert into key_aliases (project_id, kind, old_key, new_key, import_id)
                            values (%s, %s, %s, %s, %s)""",
                         (pid, r.detail["kind"], r.detail["old_key"], r.detail["new_key"], import_id))
            aliases += 1
    marks = 0
    for r in mine:
        if r.action == "mark":
            d = r.detail
            marks += svc._record_pair_mark(conn, pid, d["subject_kind"], d["a"], d["b"], score=d["score"],
                                           method=d["method"], origin="import", import_id=import_id)

    # 5. the record of what was done
    mine_decisions = {r.conflict_id: decisions[r.conflict_id] for r in mine if r.action == "conflict"}
    s = summary(mine + groups.get(None, []), mine_decisions)
    outcome = {"import_id": import_id, "inserted": inserted, "aliases_written": aliases, "marks_written": marks,
               "evidence_blobs": evidence}
    data = {"bundle_sha": staging.bundle_sha, "source_project": {"key": project, "uid": str(src["uid"])},
            "project": key, "mapping": plan.mapping.get(project), **s, "decisions": mine_decisions,
            "overwritten": overwritten, "kept": kept, "outcome": outcome,
            **artifact_rows(mine + groups.get(None, []))}
    extra = ["", "## Outcome", "", f"- rows inserted: {sum(inserted.values())}", f"- aliases written: {aliases}",
             f"- marks written: {marks}", f"- conflicts overwritten (take_incoming): {len(overwritten)}",
             f"- conflicts kept (keep_target): {len(kept)}"]
    artifact = svc._write_import_artifact(conn, pid, "import_applied", f"Import of {project} into {key}",
                                          body_md(f"Import of {project} into {key}", key, s, extra), data)
    return {**s, "dst": key, "import_id": import_id, "artifact": artifact, "inserted": inserted,
            "marks_written": marks, "aliases_written": aliases, "overwritten": [o["conflict_id"] for o in overwritten]}


__all__ = ["DECISIONS", "NEW", "apply_plan", "archived_message", "begin_project", "check_decisions", "only_project",
           "load_decisions", "rows_by_project", "summary"]
