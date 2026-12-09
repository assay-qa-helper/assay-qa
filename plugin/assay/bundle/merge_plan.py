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

- `_areas`: an incoming area with the key, else the normalised name, of a target area folds onto it (`map` row,
  `id_remap`, references re-pointed and their rows judged again; its revisions and area approvals are `omitted`).
  It runs before `_keys`: matching uses the keys as the bundle wrote them, and a folded area is not renumbered.
- `_keys`: every created row of a keyed table gets the target prefix and the next seq (a `renumber` row on
  `key_aliases` for each key that changes; a `map` row on `projects` when a new project's key was taken).
- `_sources`: same project, origin and content hash -> the target's source (`already_present`, citations follow);
  then one `omitted` row per relation of the manifest's `omitted_refs`.

Later passes (Task 13: `_knowledge`, `_duplicates`) are appended to `_PASSES`.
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
# jsonb columns holding an array of row uuids (as strings): the remap rewrites their elements
_JSON_UUID_ARRAYS = (("explorations", "area_ids"),)
# every other jsonb column, known to hold no row ids (settings, free-form content, counters, structured text)
_JSON_NO_IDS = {("projects", "settings"), ("test_versions", "steps"), ("runs", "observations"), ("runs", "external"),
                ("sources", "metadata"),
                ("area_revisions", "exclusions"), ("explorations", "roles"), ("explorations", "safety"),
                ("explorations", "counts"), ("knowledge_revisions", "structured"),
                ("execution_items", "needs_change"), ("bugs", "fields"), ("artifact_versions", "data"),
                ("sessions", "state")}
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
    for table, col in _JSON_UUID_ARRAYS:
        if table in staged:
            c = _q(col)
            conn.execute(f"""update {s}.{_q(table)} t set {c} = (
                               select coalesce(jsonb_agg(case when b.old is null then e.v else to_jsonb(b.new::text) end
                                                         order by e.ord), '[]'::jsonb)
                               from jsonb_array_elements(t.{c}) with ordinality as e(v, ord)
                               left join {s}._id_batch b on b.old::text = e.v #>> '{{}}')
                             where exists (select 1 from jsonb_array_elements_text(t.{c}) x(v)
                                           join {s}._id_batch b on b.old::text = x.v)""")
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
        for r in _compare(conn, staging, table):
            target = _ident_of(table, r)
            row = _judge(table, r, back.get(target, target), refused)
            if row:
                plan.add(row)
    _refuse(refused)


def _ident_of(table: str, r: dict) -> str:
    return ":".join(r[f"k_{k}"] or "" for k in _identity(table))


def _judge(table: str, r: dict, incoming: str, refused: list[str]) -> PlanRow | None:
    """The plan row for one compared staged row (None, and a note in `refused`, for an append-only content change)."""
    t = registry.TABLES[table]
    target = _ident_of(table, r)
    name = f"{table} {r['label']}" if r["label"] else f"{table} {target}"
    if r["missing"]:
        detail = {"fresh_uuid": True} if incoming != target else {}
        return PlanRow("create", table, incoming, target, f"create {name}", detail=detail)
    if not r["diff"] or t.merge == "link":
        return PlanRow("already_present", table, incoming, target, f"already present: {name}")
    life = set(t.lifecycle)
    if t.merge == "append_only" and set(r["diff"]) - life:
        refused.append(f"{table} {target} ({', '.join(c for c in r['diff'] if c not in life)})")
        return None
    return PlanRow("conflict", table, incoming, target, f"conflict: {name} ({', '.join(r['diff'])})",
                   conflict_id(table, target), {"columns": list(r["diff"]), "merge": t.merge})


def _refuse(refused: list[str]) -> None:
    if refused:
        more = f"; and {len(refused) - _MAX_LISTED} more" if len(refused) > _MAX_LISTED else ""
        raise Invalid(f"refusing the import: {len(refused)} bundle row(s) differ from append-only rows already in "
                      f"the target project (a changed or corrupted bundle): {'; '.join(refused[:_MAX_LISTED])}{more}")


# ---- folding rows onto target rows (areas, sources) ----------------------------------------------------------------


def _fk_columns(conn, ref: str) -> list[tuple[str, str]]:
    """(table, column) of every staged foreign key that points at `ref`."""
    staged = set(_staged_tables()) - {"users"}
    return sorted({(r["tbl"], r["col"]) for r in conn.execute(_FK_SQL).fetchall()
                   if r["ref"] == ref and r["tbl"] in staged})


def _refollow(conn, staging: Staging, plan: Plan, back: dict[str, str], pairs: dict[str, str],
              columns: list[tuple[str, str]]) -> None:
    """Re-point incoming ids onto target ids (`pairs`, references only) and judge again the rows that pointed at them:
    a link row keyed by the id changes identity, and any of them may now equal, or differ from, a target row.
    `back` maps ids made fresh by `_rows` to the ids the bundle had."""
    s = _q(staging.schema)
    old_ids = list(pairs)
    snap: dict[str, list[str]] = {}
    for table, col in columns:
        keys = ", ".join(f"{_q(k)}::text as {_q('k_' + k)}" for k in _identity(table))
        if (table, col) in _JSON_UUID_ARRAYS:
            where, arg = (f"exists (select 1 from jsonb_array_elements_text({_q(col)}) x(v) where x.v = any(%s::text[]))",
                          old_ids)
        else:
            where, arg = f"{_q(col)} = any(%s::uuid[])", old_ids
        for r in conn.execute(f"select {keys} from {s}.{_q(table)} where {where}", (arg,)).fetchall():
            snap.setdefault(table, []).append(_ident_of(table, r))
    remap(conn, staging, plan, pairs, identities=False)
    for old, new in pairs.items():  # an id made fresh and now re-pointed goes straight from the bundle's to the target's
        for k, v in list(plan.id_remap.items()):
            if v == old and k != old:
                plan.id_remap[k] = new
                conn.execute(f"update {s}._id_remap set new = %s where old = %s", (new, k))
    refused: list[str] = []
    for table, idents in snap.items():
        judged = {_ident_of(table, r): r for r in _compare(conn, staging, table)}
        single = _uuid_identity(table) is not None
        created: set[str] = set()  # identities already taken by a row that will be created
        for old in sorted(dict.fromkeys(idents)):
            new = ":".join(pairs.get(p, p) for p in old.split(":"))
            row = plan.row(table, back.get(old, old) if single else old)
            if row is None or new not in judged:
                continue
            fresh = _judge(table, judged[new], row.id, refused)
            if fresh and fresh.action == "create" and not single:
                # several incoming link rows (a citation, a test-area link) became one identity: one is created
                if new in created:
                    fresh = PlanRow("already_present", table, row.id, fresh.target_id,
                                    f"already present: {fresh.summary.removeprefix('create ')} (same as another bundle row)")
                created.add(new)
            if fresh:
                row.action, row.target_id, row.summary, row.conflict_id = (
                    fresh.action, fresh.target_id, fresh.summary, fresh.conflict_id)
                row.detail = {**row.detail, **{k: v for k, v in fresh.detail.items() if k != "fresh_uuid"}}
    _refuse(refused)


# ---- areas ---------------------------------------------------------------------------------------------------------

_AREA_APPROVALS = ["area_action_policy", "area_review"]


def _latest_areas(conn, schema: str, pids: list[str]) -> list[dict]:
    """Each area of the projects with its latest revision's name (and its whitespace/case-folded form) and policy."""
    with _search_path(conn, schema):
        return conn.execute(
            r"""select a.id::text as id, a.project_id::text as pid, a.key, r.name, r.action_policy,
                       lower(regexp_replace(r.name, '\s+', ' ', 'g')) as norm
                from areas a left join lateral (select name, action_policy from area_revisions
                                                where area_id = a.id order by version desc limit 1) r on true
                where a.project_id = any(%s::uuid[]) order by a.seq, a.id""", (pids,)).fetchall()


def _areas(conn, staging: Staging, plan: Plan) -> None:
    """Fold incoming areas onto target areas of the same key, else the same normalised name. The target's name and
    policy win: the incoming revisions and area approvals are `omitted` (area_folded) and everything pointing at the
    area follows. Runs before `_keys`: matching is by the key as the bundle wrote it, and a folded area is not
    renumbered."""
    back = {new: old for old, new in plan.id_remap.items()}
    pids = plan.target_pids()
    target = _latest_areas(conn, "public", pids)
    by_key = {(a["pid"], a["key"]): a for a in target}
    by_name: dict[tuple[str, str], dict] = {}
    for a in target:
        if a["norm"] is not None:
            by_name.setdefault((a["pid"], a["norm"]), a)
    folded: dict[str, tuple[dict, dict, str]] = {}
    for a in _latest_areas(conn, staging.schema, pids):
        row = plan.row("areas", back.get(a["id"], a["id"]))
        if row is None or row.action != "create":
            continue
        hit, how = by_key.get((a["pid"], a["key"])), "key"
        if hit is None and a["norm"] is not None:
            hit, how = by_name.get((a["pid"], a["norm"])), "name"
        if hit is not None:
            folded[a["id"]] = (a, hit, how)
    if not folded:
        return
    s = _q(staging.schema)
    ids = list(folded)
    history = [("area_revisions", str(r["id"]), str(r["subject"])) for r in conn.execute(
        f"select id, area_id as subject from {s}.area_revisions where area_id = any(%s::uuid[])", (ids,))]
    history += [("approvals", str(r["id"]), str(r["subject"])) for r in conn.execute(
        f"select id, subject_id as subject from {s}.approvals where subject_kind = any(%s::text[]) "
        "and subject_id = any(%s::uuid[])", (_AREA_APPROVALS, ids))]
    columns = [c for c in _fk_columns(conn, "areas") if c[0] != "areas"] + [("refs", "from_id"), ("refs", "to_id")]
    columns += list(_JSON_UUID_ARRAYS)
    _refollow(conn, staging, plan, back, {i: h["id"] for i, (_a, h, _how) in folded.items()}, columns)
    for aid, (a, hit, how) in folded.items():
        row = plan.row("areas", back.get(aid, aid))
        row.action, row.target_id, row.conflict_id = "map", hit["id"], None
        row.summary = f"area {a['key']} folded onto {hit['key']} (same {how}); the target's name and policy stay"
        row.detail = {**row.detail, "source_key": a["key"], "target_key": hit["key"], "by": how,
                      "policy_differs": a["action_policy"] != hit["action_policy"]}
    for table, rid, subject in history:
        row = plan.row(table, back.get(rid, rid))
        if row is None:
            continue
        a, hit, _how = folded[subject]
        row.action, row.conflict_id = "omitted", None
        row.summary = f"area history not imported: {table} of {a['key']} (folded onto {hit['key']})"
        row.detail = {"reason": "area_folded", "policy_differs": a["action_policy"] != hit["action_policy"]}


# ---- keys ----------------------------------------------------------------------------------------------------------

# table -> (key letter, key_aliases.kind); artifacts have a key and seq but no alias kind
_KEYED = {"tests": ("T", "test"), "areas": ("A", "area"), "executions": ("E", "execution"),
          "test_sets": ("S", "test_set"), "test_plans": ("P", "test_plan"), "bugs": ("B", "bug"),
          "trial_rounds": ("R", "trial_round"), "sessions": ("W", "session"), "artifacts": ("D", "artifact")}


def _keys(conn, staging: Staging, plan: Plan) -> None:
    """Every row the import creates takes the target project's prefix and the next seq after the target's highest
    (SHOP-T3 -> WEBSHOP-T58), rewritten in staging; a `renumber` row per key that changes tells the apply step which
    alias to write. A new project whose key was taken is announced with one `map` row."""
    s = _q(staging.schema)
    prefix = {r.target_id: r.detail["key"] for r in plan.rows if r.table == "projects" and r.target_id}
    for r in [r for r in plan.rows if r.table == "projects" and r.action == "create"
              and r.detail["key"] != r.detail["source_key"]]:
        plan.add(PlanRow("map", "projects", f"{r.id}:key", r.target_id,
                         f"project key {r.detail['source_key']} is taken: the new project is {r.detail['key']}",
                         detail={"old_key": r.detail["source_key"], "new_key": r.detail["key"], "kind": "project"}))
    taken = _claim_aliases(conn, staging, plan)
    moved: dict[tuple[str, str, str], str] = {}  # (project, kind, old key) -> the key it now has
    for table, (letter, kind) in _KEYED.items():
        created = {r.target_id: r for r in plan.rows if r.table == table and r.action == "create"}
        if not created:
            continue
        rows = conn.execute(f"select id::text as id, project_id::text as pid, key, seq from {s}.{_q(table)} "
                            "where id = any(%s::uuid[]) order by project_id, seq, id", (list(created),)).fetchall()
        nxt: dict[str, int] = {}
        for r in rows:
            pid = r["pid"]
            if pid not in nxt:
                nxt[pid] = conn.execute(f"select coalesce(max(seq), 0) as n from public.{_q(table)} "
                                        "where project_id = %s", (pid,)).fetchone()["n"]
            nxt[pid] += 1
            seq, key = nxt[pid], f"{prefix[pid]}-{letter}{nxt[pid]}"
            conn.execute(f"update {s}.{_q(table)} set key = %s, seq = %s where id = %s", (key, seq, r["id"]))
            created[r["id"]].detail = {**created[r["id"]].detail, "key": key, "seq": seq, "old_key": r["key"]}
            if key == r["key"]:
                continue
            moved[(pid, kind, r["key"])] = key
            if (pid, kind, r["key"]) in taken:  # the old key already points somewhere: that alias stays
                plan.add(PlanRow("omitted", "key_aliases", f"{kind}:{r['key']}", None,
                                 f"alias {r['key']} not written: it already points elsewhere",
                                 detail={"reason": "alias_taken", "key": r["key"], "kind": kind, "new_key": key}))
                continue
            taken.add((pid, kind, r["key"]))
            plan.add(PlanRow("renumber", "key_aliases", f"{kind}:{r['key']}", key,
                             f"{kind} {r['key']} becomes {key}",
                             detail={"old_key": r["key"], "new_key": key, "kind": kind}))
    # aliases the bundle carries point at the final key, not at a key that was just renumbered
    for a in conn.execute(f"select id::text as id, project_id::text as pid, kind, new_key from {s}.key_aliases").fetchall():
        row = plan.row("key_aliases", a["id"])
        final = moved.get((a["pid"], a["kind"], a["new_key"]))
        if final and row is not None and row.action == "create":
            conn.execute(f"update {s}.key_aliases set new_key = %s where id = %s", (final, a["id"]))
            row.detail = {**row.detail, "new_key": final}


def _claim_aliases(conn, staging: Staging, plan: Plan) -> set[tuple[str, str, str]]:
    """(project, kind, old key) of every alias the target has, then of each alias the bundle brings, the first one
    winning: a bundle alias whose old key is already claimed is `omitted` (alias_taken)."""
    s = _q(staging.schema)
    pids = plan.target_pids()
    taken = {(str(r["pid"]), r["kind"], r["old_key"]) for r in conn.execute(
        "select project_id as pid, kind, old_key from public.key_aliases where project_id = any(%s::uuid[])", (pids,))}
    for a in conn.execute(f"select id::text as id, project_id::text as pid, kind, old_key from {s}.key_aliases "
                          "order by created_at, id").fetchall():
        row = plan.row("key_aliases", a["id"])
        if row is None or row.action != "create":
            continue
        claim = (a["pid"], a["kind"], a["old_key"])
        if claim in taken:
            row.action, row.conflict_id = "omitted", None
            row.summary = f"alias {a['old_key']} not imported: it already points elsewhere"
            row.detail = {"reason": "alias_taken", "key": a["old_key"], "kind": a["kind"]}
        else:
            taken.add(claim)
    return taken


# ---- sources and omitted refs --------------------------------------------------------------------------------------

_HASH = "sha256(convert_to(content, 'UTF8'))"


def _sources(conn, staging: Staging, plan: Plan) -> None:
    """A source with the origin and content hash of one the target project already has is that source: citations (and
    the other rows that point at it) follow it. The incoming source row is `already_present`."""
    back = {new: old for old, new in plan.id_remap.items()}
    pids = plan.target_pids()
    sql = f"select id::text as id, project_id::text as pid, origin, {_HASH} as h from sources " \
          "where project_id = any(%s::uuid[]) order by created_at, id"
    have: dict[tuple, str] = {}
    for r in conn.execute(sql, (pids,)).fetchall():
        have.setdefault((r["pid"], r["origin"], bytes(r["h"])), r["id"])
    pairs: dict[str, str] = {}
    with _search_path(conn, staging.schema):
        incoming = conn.execute(sql.replace("created_at, id", "id"), (pids,)).fetchall()
    for r in incoming:
        row = plan.row("sources", back.get(r["id"], r["id"]))
        hit = have.get((r["pid"], r["origin"], bytes(r["h"])))
        if row is not None and row.action == "create" and hit:
            pairs[r["id"]] = hit
    if pairs:
        _refollow(conn, staging, plan, back, pairs, _fk_columns(conn, "sources"))
        for sid, hit in pairs.items():
            row = plan.row("sources", back.get(sid, sid))
            row.action, row.target_id, row.conflict_id = "already_present", hit, None
            row.summary = f"already present: source {row.summary.removeprefix('create ').removeprefix('source ')}"
            row.detail = {**row.detail, "reused": True}
    _omitted_refs(staging, plan)


def _omitted_refs(staging: Staging, plan: Plan) -> None:
    """Refs the backup left out (an end lives in a project that is not in the bundle), one row per relation."""
    for rel, n in sorted((staging.manifest.get("omitted_refs") or {}).items()):
        plan.add(PlanRow("omitted", "refs", f"omitted:{rel}", None, f"{n} {rel} ref(s) point outside the bundle: not imported",
                         detail={"rel": rel, "count": n}))


_PASSES: list[Callable[..., None]] = [_projects, _rows, _areas, _keys, _sources]
