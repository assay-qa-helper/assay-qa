"""Bundle import, step 2: the plan. Compares a staged bundle (staging.py) against the live tables and decides, per row,
what an import would do. It writes only to the staging schema (the id remap and the references it rewrites), never to
public.

`build_plan(conn, staging, mapping)` runs the passes in `_PASSES`, in order, over one `Plan`:

- `_projects`: every bundle project must be mapped (`mapping` is {source key: target key or 'new'}). A project mapped
  onto an existing one is a `map` row and its id is remapped onto the target's, so every staged project_id follows;
  `new` is a `create` row with the source key if free, else the next free one (`ACME2`, `ACME3`, ...), and keeps
  its id unless that id is already a project here.
- `_rows`: **UUID matching is scoped to the mapped target project.** A staged UUID identity that exists in the target
  table under another project (or none of the targets) gets a fresh UUID. Then every staged row is compared with the
  target row of the same identity (the uuid `id`; `uid` for test_area_events, whose bigint `id` means nothing in
  another database; the registry `key` columns for tables without an `id`):
  - missing -> `create`;
  - every compare column equal -> `already_present` (bookkeeping columns, `registry.ignore`, are not compared);
  - `link` tables -> `already_present` whatever their other columns say;
  - `mutable` -> `conflict`;
  - `append_only`: a content column differs -> the import is refused (`Invalid`, naming up to 10 rows); only
    lifecycle columns differ -> `conflict`.

"Equal" has one definition here: column by column `IS DISTINCT FROM` in SQL, after the user remap (staging) and the
id remap (this module). `rowhash.row_hash` is not used by the planner.

Later passes (Tasks 12-13: `_keys`, `_areas`, `_sources`, `_knowledge`, `_duplicates`) are appended to `_PASSES`.
A pass may change a row's action (`plan.row(table, id)` finds it), add rows (`plan.add`), and re-point incoming ids
onto other ids with `remap(conn, staging, plan, pairs, identities=False)` (references only: the row itself keeps
its id, e.g. an incoming area folded onto a target area).

The id remap is kept twice: `plan.id_remap` (str -> str) and the table `<schema>._id_remap(old, new)`, for the apply
step. Helper tables in the staging schema start with `_`.
"""
from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from typing import Literal

from psycopg import pq

from assay.bundle.backup import _BLOB_TABLES, _q
from assay.bundle.restore import _FK_SQL
from assay.bundle.staging import Staging
from assay.errors import Invalid
from assay.storage import registry

Action = Literal["create", "already_present", "append", "renumber", "map", "mark", "conflict", "omitted"]

NEW = "new"
_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]{1,15}$")  # service/projects.py KEY_RE
# uuid columns without a foreign key that name a row: (table, column)
_POLYMORPHIC = (("refs", "from_id"), ("refs", "to_id"), ("approvals", "subject_id"),
                ("pair_marks", "a_id"), ("pair_marks", "b_id"),
                ("test_plan_entries", "ref_id"))  # a test or a test set, by kind
# the identity a row is matched by, where it is not the registry key
_IDENTITY = {"test_area_events": ("uid",)}
_LABEL_COLUMNS = ("key", "story_key", "title", "name", "alias", "old_key")
_MAX_LISTED = 10


@dataclass
class PlanRow:
    action: Action
    table: str
    id: str  # the row's identity in the bundle (composite keys: their values joined by ':', after the id remap)
    target_id: str | None  # the identity it has or will have in the target
    summary: str
    conflict_id: str | None = None
    detail: dict = field(default_factory=dict)


@dataclass
class Plan:
    rows: list[PlanRow]
    project_map: dict[str, str]  # source project id -> target project id, or 'new'
    id_remap: dict[str, str]  # incoming uuid -> the uuid it becomes (fresh ids, and source -> target project)
    bundle_sha: str
    mapping: dict[str, str] = field(default_factory=dict)  # source key -> target key or 'new', as given
    _index: dict[tuple[str, str], PlanRow] = field(default_factory=dict, repr=False, compare=False)

    def add(self, row: PlanRow) -> PlanRow:
        self.rows.append(row)
        self._index[(row.table, row.id)] = row
        return row

    def row(self, table: str, id: str) -> PlanRow | None:
        return self._index.get((table, str(id)))

    def target_pids(self) -> list[str]:
        """The target project id of every bundle project (a new project's planned id)."""
        return sorted({r.target_id for r in self.rows if r.table == "projects" and r.target_id})

    def to_dict(self) -> dict:
        return {"bundle_sha": self.bundle_sha, "mapping": self.mapping, "project_map": self.project_map,
                "id_remap": self.id_remap, "rows": [asdict(r) for r in self.rows]}


def conflict_id(table: str, ident: str) -> str:
    return "C-" + hashlib.sha256(f"{table}:{ident}".encode()).hexdigest()[:8]


def resolve_mapping(staging: Staging, into_project: str | None = None,
                    maps: dict[str, str] | None = None) -> dict[str, str]:
    """The mapping build_plan takes, from `--into-project KEY` or the `--map SRC=DST` pairs."""
    keys = sorted(str(p["key"]) for p in staging.projects)
    if into_project and maps:
        raise Invalid("use either --into-project or --map, not both")
    if into_project:
        if len(keys) != 1:
            raise Invalid(f"--into-project needs a bundle of one project; this one holds {', '.join(keys)}: "
                          "map each with --map SRC=DST")
        return {keys[0]: into_project}
    return dict(maps or {})


def build_plan(conn, staging: Staging, mapping: dict[str, str]) -> Plan:
    _check_mapping(conn, staging, mapping)
    plan = Plan(rows=[], project_map={}, id_remap={}, bundle_sha=staging.bundle_sha, mapping=dict(mapping))
    for step in _PASSES:
        step(conn, staging, plan)
    return plan


# ---- projects ------------------------------------------------------------------------------------------------------


def _check_mapping(conn, staging: Staging, mapping: dict[str, str]) -> None:
    keys = {str(p["key"]) for p in staging.projects}
    unknown = sorted(set(mapping) - keys)
    if unknown:
        raise Invalid(f"--map names {', '.join(unknown)}, which the bundle does not hold "
                      f"(it holds {', '.join(sorted(keys))})")
    unmapped = sorted(keys - set(mapping))
    if unmapped:
        raise Invalid(f"bundle project(s) {', '.join(unmapped)} not mapped: add --map SRC=DST for each, DST being "
                      "a project key here or 'new'")
    targets = sorted({d for d in mapping.values() if d != NEW})
    found = {r["key"]: r for r in conn.execute(
        "select key, archived_at from public.projects where key = any(%s)", (targets,))}
    missing = [d for d in targets if d not in found]
    if missing:
        raise Invalid(f"no project {', '.join(missing)} here: map onto an existing project key or 'new'")
    archived = [d for d in targets if found[d]["archived_at"] is not None]
    if archived:
        raise Invalid(f"project {', '.join(archived)} is archived: it takes no writes, so nothing can be imported "
                      "into it")


def _free_key(key: str, taken: set[str]) -> str:
    if key not in taken:
        return key
    n = 2
    while True:
        cand = key[:16 - len(str(n))] + str(n)
        if cand not in taken and _KEY_RE.match(cand):
            return cand
        n += 1


def _projects(conn, staging: Staging, plan: Plan) -> None:
    taken = {r["key"] for r in conn.execute("select key from public.projects")}
    pairs: dict[str, str] = {}
    for p in sorted(staging.projects, key=lambda p: str(p["key"])):
        src, key = str(p["id"]), str(p["key"])
        dst = plan.mapping[key]
        if dst == NEW:
            new_key = _free_key(key, taken)
            taken.add(new_key)
            exists = conn.execute("select 1 from public.projects where id = %s", (src,)).fetchone()
            new_id = str(conn.execute("select gen_random_uuid() as u").fetchone()["u"]) if exists else src
            if new_id != src:
                pairs[src] = new_id
            plan.project_map[src] = NEW
            plan.add(PlanRow("create", "projects", src, new_id, f"project {key} -> new project {new_key}",
                             detail={"key": new_key, "source_key": key}))
        else:
            tid = str(conn.execute("select id from public.projects where key = %s", (dst,)).fetchone()["id"])
            if tid != src:
                pairs[src] = tid
            plan.project_map[src] = tid
            plan.add(PlanRow("map", "projects", src, tid, f"project {key} -> {dst}",
                             detail={"key": dst, "source_key": key}))
    remap(conn, staging, plan, pairs)


# ---- the id remap --------------------------------------------------------------------------------------------------


def _staged_tables() -> list[str]:
    return [n for n in registry.restore_order() if n not in _BLOB_TABLES]


def _identity(table: str) -> tuple[str, ...]:
    return _IDENTITY.get(table, registry.TABLES[table].key)


def _uuid_identity(table: str) -> str | None:
    """The single uuid column a row of `table` is known by, or None (composite keys, users, projects)."""
    if table in ("users", "projects"):
        return None
    ident = _identity(table)
    if registry.TABLES[table].key == ("id",) and len(ident) == 1:
        return ident[0]
    return None


@contextmanager
def _search_path(conn, schema: str):
    """Bare table names resolve to `schema` (staging or public) inside the block, so registry.project_sql runs on
    either side."""
    old = conn.execute("select current_setting('search_path') as p").fetchone()["p"]
    conn.execute("select set_config('search_path', %s, true)", (_q(schema),))
    try:
        yield
    finally:
        if conn.info.transaction_status != pq.TransactionStatus.INERROR:
            conn.execute("select set_config('search_path', %s, true)", (old,))


def remap(conn, staging: Staging, plan: Plan, pairs: dict[str, str], identities: bool = True) -> None:
    """Rewrite incoming ids in staging, old -> new: every foreign key column (from pg_constraint, self-references
    included), the polymorphic columns (refs ends, approvals.subject_id, pair_marks.a_id/b_id, keeping a_id < b_id)
    and, with `identities`, the rows' own uuid identity. Records the pairs in plan.id_remap and <schema>._id_remap."""
    if not pairs:
        return
    s = _q(staging.schema)
    conn.execute(f"create table if not exists {s}._id_remap (old uuid primary key, new uuid not null)")
    conn.execute(f"drop table if exists {s}._id_batch")
    conn.execute(f"create table {s}._id_batch (old uuid primary key, new uuid not null)")
    with conn.cursor() as cur:
        cur.executemany(f"insert into {s}._id_batch (old, new) values (%s, %s)", list(pairs.items()))
    staged = set(_staged_tables()) - {"users"}
    columns = [(r["tbl"], r["col"]) for r in conn.execute(_FK_SQL).fetchall()
               if r["tbl"] in staged and r["ref"] != "users"]
    columns += [c for c in _POLYMORPHIC if c[0] in staged]
    if identities:
        columns += [(t, c) for t in sorted(staged) if (c := _uuid_identity(t))]
        if "projects" in staged:
            columns.append(("projects", "id"))
    for table, col in sorted(set(columns)):
        conn.execute(f"update {s}.{_q(table)} t set {_q(col)} = b.new from {s}._id_batch b "
                     f"where t.{_q(col)} = b.old")
    conn.execute(f"update {s}.pair_marks set a_id = b_id, b_id = a_id where a_id > b_id")
    conn.execute(f"insert into {s}._id_remap select old, new from {s}._id_batch "
                 "on conflict (old) do update set new = excluded.new")
    conn.execute(f"drop table {s}._id_batch")
    plan.id_remap.update({str(k): str(v) for k, v in pairs.items()})


# ---- rows ----------------------------------------------------------------------------------------------------------


def _fresh_ids(conn, staging: Staging, plan: Plan) -> dict[str, str]:
    """Staged uuid identities that exist in the target table outside the row's target project -> a fresh uuid."""
    s = _q(staging.schema)
    conn.execute(f"drop table if exists {s}._scope")
    conn.execute(f"create table {s}._scope (side text, tbl text, pid uuid, ident uuid)")
    tables = [t for t in _staged_tables() if _uuid_identity(t)]
    for side, schema in (("in", staging.schema), ("tg", "public")):
        with _search_path(conn, schema):
            for pid in plan.target_pids():
                for t in tables:
                    sql = registry.TABLES[t].project_sql
                    conn.execute(f"insert into {s}._scope select %(side)s, %(t)s, %(pid)s, x.{_q(_uuid_identity(t))} "
                                 f"from {_q(t)} x where x.id in ({sql})",
                                 {"side": side, "t": t, "pid": pid, "pids": [uuid.UUID(pid)]})
    conn.execute(f"create table if not exists {s}._fresh (old uuid primary key, new uuid not null)")
    for t in tables:
        c = _q(_uuid_identity(t))
        conn.execute(f"""insert into {s}._fresh (old, new)
                         select q.ident, gen_random_uuid() from (
                           select distinct i.ident from {s}._scope i
                           where i.side = 'in' and i.tbl = %(t)s
                             and exists (select 1 from public.{_q(t)} p where p.{c} = i.ident)
                             and not exists (select 1 from {s}._scope g where g.side = 'tg' and g.tbl = i.tbl
                                             and g.pid = i.pid and g.ident = i.ident)) q
                         on conflict (old) do nothing""", {"t": t})
    out = {str(r["old"]): str(r["new"]) for r in conn.execute(f"select old, new from {s}._fresh")}
    conn.execute(f"drop table {s}._scope")
    conn.execute(f"drop table {s}._fresh")
    return out


def _columns(conn, table: str) -> list[str]:
    return [r["column_name"] for r in conn.execute(
        "select column_name from information_schema.columns where table_schema = 'public' and table_name = %s "
        "order by ordinal_position", (table,))]


def _compare(conn, staging: Staging, table: str) -> list[dict]:
    """Each staged row of `table`: its identity, a label, whether the target has it, and which compare columns
    differ (`IS DISTINCT FROM`, column by column)."""
    s = _q(staging.schema)
    ident = _identity(table)
    cols = registry.compare_columns(conn, table)
    present = set(_columns(conn, table))
    label = next((c for c in _LABEL_COLUMNS if c in present), None)
    diffs = ", ".join(f"case when s.{_q(c)} is distinct from p.{_q(c)} then {_lit(c)} end" for c in cols)
    diff_sql = f"array_remove(array[{diffs}]::text[], null)" if cols else "'{}'::text[]"
    on = " and ".join(f"p.{_q(k)} is not distinct from s.{_q(k)}" for k in ident)
    keys = ", ".join(f"s.{_q(k)}::text as {_q('k_' + k)}" for k in ident)
    label_sql = f"s.{_q(label)}::text" if label else "null::text"
    order = ", ".join(f"s.{_q(k)}" for k in ident)
    return conn.execute(f"""select {keys}, {label_sql} as label, (p.ctid is null) as missing, {diff_sql} as diff
                            from {s}.{_q(table)} s left join public.{_q(table)} p on {on}
                            order by {order}""").fetchall()


def _lit(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _rows(conn, staging: Staging, plan: Plan) -> None:
    fresh = _fresh_ids(conn, staging, plan)
    remap(conn, staging, plan, fresh)
    back = {new: old for old, new in fresh.items()}
    refused: list[str] = []
    for table in _staged_tables():
        if table in ("users", "projects"):
            continue
        t = registry.TABLES[table]
        ident = _identity(table)
        life = set(t.lifecycle)
        for r in _compare(conn, staging, table):
            target = ":".join(r[f"k_{k}"] or "" for k in ident)
            incoming = back.get(target, target)
            name = f"{table} {r['label']}" if r["label"] else f"{table} {target}"
            if r["missing"]:
                detail = {"fresh_uuid": True} if incoming != target else {}
                plan.add(PlanRow("create", table, incoming, target, f"create {name}", detail=detail))
            elif not r["diff"] or t.merge == "link":
                plan.add(PlanRow("already_present", table, incoming, target, f"already present: {name}"))
            elif t.merge == "append_only" and set(r["diff"]) - life:
                refused.append(f"{table} {target} ({', '.join(c for c in r['diff'] if c not in life)})")
            else:
                plan.add(PlanRow("conflict", table, incoming, target, f"conflict: {name} ({', '.join(r['diff'])})",
                                 conflict_id(table, target),
                                 {"columns": list(r["diff"]), "merge": t.merge}))
    if refused:
        more = f"; and {len(refused) - _MAX_LISTED} more" if len(refused) > _MAX_LISTED else ""
        raise Invalid(f"refusing the import: {len(refused)} bundle row(s) differ from append-only rows already in "
                      f"the target project (a changed or corrupted bundle): {'; '.join(refused[:_MAX_LISTED])}{more}")


_PASSES: list[Callable[..., None]] = [_projects, _rows]
