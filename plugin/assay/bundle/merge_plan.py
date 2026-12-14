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
id remap (this module); equality is defined only there.

- `_areas`: an incoming area with the key, else the normalised name, of a target area folds onto it (`map` row,
  `id_remap`, references re-pointed and their rows judged again; its revisions and area approvals are `omitted`).
  It runs before `_keys`: matching uses the keys as the bundle wrote them, and a folded area is not renumbered.
- `_keys`: every created row of a keyed table gets the target prefix and the next seq (a `renumber` row on
  `key_aliases` for each key that changes; a `map` row on `projects` when a new project's key was taken).
- `_sources`: same project, origin and content hash -> the target's source (`already_present`, citations follow);
  then one `omitted` row per relation of the manifest's `omitted_refs`.

- `_knowledge`: new revisions of an item the target has: `append` as they are when the target did not move
  (fast-forward); otherwise only the incoming head, as a pending proposal after the target's highest version, the
  rest `omitted` (diverged_chain). No incoming revision becomes current without a decision.
- `_tm_links`: a test-management link is matched on (project, tool, kind, item_id), its unique key, not on its row
  id: the same link made on both sides is merged (`already_present`, versions united); one with another tool_key keeps
  the target's link and `omits` the incoming one and its versions (tm_link_kept_local).
- `_duplicates`: possible duplicates between created knowledge items / tests and the target's current ones, with
  kb check's similarity (incoming x target only): `mark` rows, recorded by the apply step. Nothing is written here.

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

Action = Literal["create", "already_present", "append", "renumber", "map", "mark", "conflict", "omitted",
                 "refused"]  # "refused": provisional, between `_rows` and `_areas`; build_plan raises for any left

NEW = "new"
_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]{1,15}$")  # service/projects.py KEY_RE
# uuid columns without a foreign key that name a row: (table, column)
_POLYMORPHIC = (("refs", "from_id"), ("refs", "to_id"), ("approvals", "subject_id"),
                ("pair_marks", "a_id"), ("pair_marks", "b_id"),
                ("test_plan_entries", "ref_id"),  # a test or a test set, by kind
                ("tm_links", "item_id"))  # a test, set, plan or execution, by kind
# jsonb columns holding an array of row uuids (as strings): the remap rewrites their elements
_JSON_UUID_ARRAYS = (("explorations", "area_ids"),)
# every other jsonb column, known to hold no row ids (settings, free-form content, counters, structured text)
_JSON_NO_IDS = {("projects", "settings"), ("test_versions", "steps"), ("runs", "observations"), ("runs", "external"), ("runs", "apps"),
                ("sources", "metadata"),
                ("area_revisions", "exclusions"), ("explorations", "roles"), ("explorations", "safety"),
                ("explorations", "counts"), ("knowledge_revisions", "structured"),
                ("execution_items", "needs_change"), ("bugs", "fields"), ("anomalies", "numbers"), ("artifact_versions", "data"),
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
        if step is _areas:
            _refuse([r.detail["note"] for r in plan.rows if r.action == "refused"])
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
        "select p.key, p.archived_at from public.projects p where p.key = any(%s)", (targets,))}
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
            # deterministic (the bundle and the source project), so every plan of this bundle gives the same id
            new_id = _derived_id(f"project:{staging.bundle_sha}:{src}") if exists else src
            if new_id != src:
                pairs[src] = new_id
            plan.project_map[src] = NEW
            plan.add(PlanRow("create", "projects", src, new_id, f"project {key} -> new project {new_key}",
                             detail={"key": new_key, "source_key": key}))
        else:
            tid = str(conn.execute("select p.id from public.projects p where p.key = %s", (dst,)).fetchone()["id"])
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
    included), the polymorphic columns (refs ends, approvals.subject_id, pair_marks.a_id/b_id keeping a_id < b_id,
    test_plan_entries.ref_id, tm_links.item_id)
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


def _derived_id(seed: str) -> str:
    """A uuid derived from `seed` (md5, as `_fresh_ids` derives them in SQL)."""
    return str(uuid.UUID(hashlib.md5(f"assay-import:{seed}".encode()).hexdigest()))


def _fresh_ids(conn, staging: Staging, plan: Plan) -> dict[str, str]:
    """Staged uuid identities that exist in the target table outside the row's target project -> a fresh uuid. The ids are derived deterministically (md5 of the
    bundle's id, see `_derived_id`), not random: planning twice gives the same ids."""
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
        # deterministic (table, target project, incoming id): every plan of a bundle gives the same ids (the
        # preview shows what an import writes; each project's narrowed plan agrees with the whole bundle's), and a
        # later bundle's row finds the copy an earlier import made
        conn.execute(f"""insert into {s}._fresh (old, new)
                         select q.ident,
                                md5('assay-import:' || %(t)s || ':' || q.pid::text || ':' || q.ident::text)::uuid
                         from (
                           select distinct i.ident, i.pid from {s}._scope i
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
    differ (`IS DISTINCT FROM`, column by column). A keyed table's `key` and `seq` are not compared: an earlier import
    renumbered the row here (its alias records the source key), and the row is known by its uuid."""
    s = _q(staging.schema)
    ident = _identity(table)
    cols = registry.compare_columns(conn, table)
    if table in _KEYED:
        cols = [c for c in cols if c not in ("key", "seq")]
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
            else:  # a provisional row: a row that points at an incoming area `_areas` folds is judged again there
                plan.add(PlanRow("refused", table, back.get(target, target), target, f"refused: {table} {target}",
                                 detail={"note": refused[-1]}))
    # the refusal itself is raised by `build_plan`, once the folding of areas has had its say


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
        if row is None or row.action == "refused":  # a provisional refusal is not cleared by omitting the row
            continue
        a, hit, _how = folded[subject]
        row.action, row.conflict_id = "omitted", None
        row.summary = f"area history not imported: {table} of {a['key']} (folded onto {hit['key']})"
        row.detail = {"reason": "area_folded", "policy_differs": a["action_policy"] != hit["action_policy"]}


# ---- keys ----------------------------------------------------------------------------------------------------------

# table -> (key letter, key_aliases.kind); artifacts have a key and seq but no alias kind
_KEYED = {"tests": ("T", "test"), "areas": ("A", "area"), "executions": ("E", "execution"),
          "test_sets": ("S", "test_set"), "test_plans": ("P", "test_plan"), "bugs": ("B", "bug"),
          "trial_rounds": ("R", "trial_round"), "sessions": ("W", "session"), "artifacts": ("D", "artifact"),
          "anomalies": ("N", "anomaly")}


def _keys(conn, staging: Staging, plan: Plan) -> None:
    """Every row the import creates takes the target project's prefix and the next seq after the target's highest
    (SHOP-T3 -> WEBSHOP-T58), rewritten in staging; a `renumber` row per key that changes tells the apply step which
    alias to write. A new project keeps the incoming numbers where they do not collide. When the old key is a live key
    of the target project (or becomes one of another imported row) no alias is written, the resolver ranking a live key
    above an alias: an `omitted` row (alias_shadowed) says what the old key now means. A new project whose key was
    taken is announced with one `map` row."""
    s = _q(staging.schema)
    prefix = {r.target_id: r.detail["key"] for r in plan.rows if r.table == "projects" and r.target_id}
    for r in [r for r in plan.rows if r.table == "projects" and r.action == "create"
              and r.detail["key"] != r.detail["source_key"]]:
        plan.add(PlanRow("map", "projects", f"{r.id}:key", r.target_id,
                         f"project key {r.detail['source_key']} is taken: the new project is {r.detail['key']}",
                         detail={"old_key": r.detail["source_key"], "new_key": r.detail["key"], "kind": "project"}))
    taken = _claim_aliases(conn, staging, plan)
    new_pids = {r.target_id for r in plan.rows if r.table == "projects" and r.action == "create"}
    moved: dict[tuple[str, str, str], str] = {}  # (project, kind, old key) -> the key it now has
    for table, (letter, kind) in _KEYED.items():
        created = {r.target_id: r for r in plan.rows if r.table == table and r.action == "create"}
        if not created:
            continue
        rows = conn.execute(f"select id::text as id, project_id::text as pid, key, seq from {s}.{_q(table)} "
                            "where id = any(%s::uuid[]) order by project_id, seq, id", (list(created),)).fetchall()
        by_pid: dict[str, list[dict]] = {}
        for r in rows:
            by_pid.setdefault(r["pid"], []).append(r)
        changed: list[tuple[str, dict, str]] = []  # (project, staged row, its final key)
        final_keys: dict[str, set[str]] = {}
        for pid, group in by_pid.items():
            pub = conn.execute(f"select coalesce(max(seq), 0) as n from public.{_q(table)} where project_id = %s",
                               (pid,)).fetchone()["n"]
            seqs: dict[str, int] = {}
            if pid in new_pids:  # a new project: the incoming numbers stay where they do not collide
                used: set[int] = set()
                for r in group:
                    if r["seq"] is not None and r["seq"] > pub and r["seq"] not in used:
                        seqs[r["id"]] = r["seq"]
                        used.add(r["seq"])
                top = max(used | {pub})
                for r in group:
                    if r["id"] not in seqs:
                        top += 1
                        seqs[r["id"]] = top
            else:
                for n, r in enumerate(group, pub + 1):
                    seqs[r["id"]] = n
            for r in group:
                seq, key = seqs[r["id"]], f"{prefix[pid]}-{letter}{seqs[r['id']]}"
                conn.execute(f"update {s}.{_q(table)} set key = %s, seq = %s where project_id = %s and id = %s",
                             (key, seq, pid, r["id"]))
                created[r["id"]].detail = {**created[r["id"]].detail, "key": key, "seq": seq, "old_key": r["key"]}
                final_keys.setdefault(pid, set()).add(key)
                if key != r["key"]:
                    changed.append((pid, r, key))
        live: dict[str, set[str]] = {}
        for pid, r, key in changed:
            if pid not in live:
                live[pid] = {x["key"] for x in conn.execute(
                    f"select key from public.{_q(table)} where project_id = %s", (pid,)).fetchall()}
            old = r["key"]
            moved[(pid, kind, old)] = key
            where = "target" if old in live[pid] else "imported" if old in final_keys[pid] else None
            if where:  # the live key outranks an alias: the old key keeps naming the item that has it
                names = "the existing" if where == "target" else "the imported"
                plan.add(PlanRow("omitted", "key_aliases", f"{kind}:{old}", None,
                                 f"{old} in imported text now means {names} {old}; the imported item is {key}",
                                 detail={"reason": "alias_shadowed", "old_key": old, "new_key": key, "kind": kind,
                                         "existing": where}))
                continue
            if (pid, kind, old) in taken:  # the old key already points somewhere: that alias stays
                plan.add(PlanRow("omitted", "key_aliases", f"{kind}:{old}", None,
                                 f"alias {old} not written: it already points elsewhere",
                                 detail={"reason": "alias_taken", "key": old, "kind": kind, "new_key": key}))
                continue
            taken.add((pid, kind, old))
            plan.add(PlanRow("renumber", "key_aliases", f"{kind}:{old}", key,
                             f"{kind} {old} becomes {key}",
                             detail={"old_key": old, "new_key": key, "kind": kind}))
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


# ---- knowledge chains ----------------------------------------------------------------------------------------------

# rows that point at a knowledge revision and cannot follow an omitted one: they are omitted with it
_REVISION_LINKS = (("citations", "revision_id"), ("test_version_knowledge", "knowledge_revision_id"))


def _knowledge(conn, staging: Staging, plan: Plan) -> None:
    """New revisions of an item the target project already has (same item UUID): the bundle carries revisions the
    target does not.
    - **fast-forward**: the target's highest version (pending ones count: a pending proposal means the target moved)
      is a revision the bundle holds *identically* (its plan row is `already_present`, lifecycle included), and every
      new revision comes after it: they are `append`ed as they are.
    - **diverged**: otherwise. Only the incoming head (highest version) comes in, as a pending proposal
      (status proposed, pending, undecided), numbered after the target's highest version and superseding the
      target's current revision; staging is rewritten so. The other new revisions are `omitted` (diverged_chain),
      listed in the head's detail; their citations go with them, while test links and questions resolved by them
      point at the head instead. No incoming revision becomes current without a decision.
    - an item retired in the target takes no new revisions: they are `omitted` (item_retired), with their citations
      and test links; a question they resolved is left unlinked (`detail.unresolved_link`)."""
    s = _q(staging.schema)
    items = [r.target_id for r in plan.rows if r.table == "knowledge_items" and r.action in ("already_present", "conflict")]
    if not items:
        return
    back = {new: old for old, new in plan.id_remap.items()}
    staged = conn.execute(f"""select id::text as id, item_id::text as item, version, title, body, status
                              from {s}.knowledge_revisions where item_id = any(%s::uuid[])
                              order by item_id, version, id""", (items,)).fetchall()
    new: dict[str, list[dict]] = {}
    held: dict[str, set[str]] = {}
    for r in staged:
        held.setdefault(r["item"], set()).add(r["id"])
        row = plan.row("knowledge_revisions", back.get(r["id"], r["id"]))
        if row is not None and row.action == "create":
            new.setdefault(r["item"], []).append({**r, "row": row})
    if not new:
        return
    target = {str(r["item"]): r for r in conn.execute(
        """select i.id as item, i.retired_at is not null as retired,
                  (select id::text from public.knowledge_revisions where item_id = i.id
                   order by version desc limit 1) as head,
                  (select max(version) from public.knowledge_revisions where item_id = i.id) as max_version,
                  (select id::text from public.knowledge_revisions where item_id = i.id and not pending
                   order by version desc limit 1) as current
           from public.knowledge_items i where i.id = any(%s::uuid[])""", (list(new),)).fetchall()}
    repoint: dict[str, str] = {}
    dropped: dict[str, str] = {}  # omitted revision -> its reason
    for item, revs in new.items():
        t = target[item]
        if t["retired"]:
            for r in revs:
                _omit(r["row"], f"revision v{r['version']} not imported: its item is retired here",
                      {"reason": "item_retired", "item": item})
                dropped[r["id"]] = "item_retired"
            continue
        top = t["max_version"] or 0
        # the target's head must be in the bundle *identical*, lifecycle included: a head decided differently on the
        # two sides (rejected here, accepted there) is a conflict, and the chain after it diverged
        head_row = plan.row("knowledge_revisions", back.get(t["head"], t["head"])) if t["head"] else None
        if (t["head"] in held[item] and head_row is not None and head_row.action == "already_present"
                and all(r["version"] > top for r in revs)):
            for r in revs:
                row = r["row"]
                row.action, row.conflict_id = "append", None
                row.summary = f"append revision v{r['version']} of {r['title']!r} (the target did not move)"
            continue
        head, rest = revs[-1], revs[:-1]
        version = top + 1
        conn.execute(f"""update {s}.knowledge_revisions set version = %s, supersedes = %s, status = 'proposed',
                         pending = true, decided_by = null, decided_at = null, decision_note = null
                         where id = %s""", (version, t["current"], head["id"]))
        row = head["row"]
        row.action, row.conflict_id = "append", None
        row.summary = (f"append {head['title']!r} as a pending proposal v{version}: the target changed this rule too "
                       f"({len(rest)} intermediate revision(s) left out)")
        row.detail = {**row.detail, "as_pending": True, "version": version, "supersedes": t["current"],
                      "original": {"version": head["version"], "status": head["status"]},
                      "skipped": [{"id": r["row"].id, "version": r["version"], "title": r["title"], "body": r["body"]}
                                  for r in rest]}
        for r in rest:
            _omit(r["row"], f"revision v{r['version']} of {r['title']!r} not imported: the chain diverged "
                            f"(only its head comes in, as a pending proposal)",
                  {"reason": "diverged_chain", "head": row.id})
            dropped[r["id"]] = "diverged_chain"
            repoint[r["id"]] = head["id"]
    _repoint_test_links(conn, staging, plan, repoint)
    _omit_links(conn, staging, plan, back, dropped)
    # a question resolved by an omitted revision points at the head that carries the chain on; one resolved by a
    # revision of a retired item is left unlinked (the revision never arrives). Only this column changes: the omitted
    # rows keep their identities, so the apply step can still skip them by id.
    for old, reason in dropped.items():
        head_id = repoint.get(old)
        for r in conn.execute(f"update {s}.questions set resolved_revision_id = %s where resolved_revision_id = %s "
                              "returning id::text as id", (head_id, old)).fetchall():
            row = plan.row("questions", back.get(r["id"], r["id"]))
            if row is None:
                continue
            if head_id:
                row.detail = {**row.detail, "resolved_revision_repointed": {"from": back.get(old, old), "to": head_id}}
            else:
                row.detail = {**row.detail,
                              "unresolved_link": f"{back.get(old, old)} ({reason.replace('_', ' ')})"}


def _repoint_test_links(conn, staging: Staging, plan: Plan, repoint: dict[str, str]) -> None:
    """A test version linked to an omitted intermediate is linked to the incoming head instead, so an incoming test
    never loses its rule link. The plan row keeps its bundle identity and gets the new one as target_id; where the
    test version already links the head, the moved link is `already_present` and its staged copy is dropped."""
    if not repoint:
        return
    s = _q(staging.schema)
    table = "test_version_knowledge"
    rows = conn.execute(f"select test_version_id::text as tv, knowledge_revision_id::text as rev from {s}.{table} "
                        "where knowledge_revision_id = any(%s::uuid[]) order by 1, 2", (list(repoint),)).fetchall()
    for r in rows:
        head = repoint[r["rev"]]
        row = plan.row(table, f"{r['tv']}:{r['rev']}")
        if row is None or row.action != "create":
            continue
        new = f"{r['tv']}:{head}"
        exists = conn.execute(f"select 1 from {s}.{table} where test_version_id = %s and knowledge_revision_id = %s",
                              (r["tv"], head)).fetchone()
        if exists:
            conn.execute(f"delete from {s}.{table} where test_version_id = %s and knowledge_revision_id = %s",
                         (r["tv"], r["rev"]))
            row.action, row.target_id = "already_present", new
            row.summary = f"already present: test link moved to the incoming head {head} (same as another bundle row)"
        else:
            conn.execute(f"update {s}.{table} set knowledge_revision_id = %s where test_version_id = %s "
                         "and knowledge_revision_id = %s", (head, r["tv"], r["rev"]))
            row.target_id = new
            row.summary = f"create test link to the incoming head {head} (its revision was left out: chain diverged)"
        row.detail = {**row.detail, "repointed": {"from": r["rev"], "to": head}}


def _omit(row: PlanRow, summary: str, detail: dict) -> None:
    row.action, row.conflict_id, row.summary = "omitted", None, summary
    row.detail = {**{k: v for k, v in row.detail.items() if k == "fresh_uuid"}, **detail}


def _omit_links(conn, staging: Staging, plan: Plan, back: dict[str, str], dropped: dict[str, str]) -> None:
    """Rows that only hang off an omitted revision (its citations, its test links) are omitted with it."""
    if not dropped:
        return
    s = _q(staging.schema)
    for table, col in _REVISION_LINKS:
        keys = ", ".join(f"{_q(k)}::text as {_q('k_' + k)}" for k in _identity(table))
        for r in conn.execute(f"select {keys}, {_q(col)}::text as rev from {s}.{_q(table)} "
                              f"where {_q(col)} = any(%s::uuid[])", (list(dropped),)).fetchall():
            row = plan.row(table, _ident_of(table, r))
            if row is not None and row.action == "create":
                _omit(row, f"{table} of an omitted revision not imported", {"reason": dropped[r["rev"]],
                                                                            "revision": back.get(r["rev"], r["rev"])})


# ---- test-management links -----------------------------------------------------------------------------------------

# tm_links.kind -> the table of the item it names (tm_links.item_id)
_TM_ITEM_TABLE = {"test": "tests", "set": "test_sets", "plan": "test_plans", "execution": "executions"}


def _tm_links(conn, staging: Staging, plan: Plan) -> None:
    """A link is unique by (project, tool, kind, item), not by its row id: two machines that each linked the same item
    (after the item_id remap) hold two rows for one link, and inserting the incoming one would break the constraint.
    - the same tool_key: it is the same link. The incoming row is re-pointed onto the target's (identities and its
      versions' link_id follow) and is `already_present`; its versions are judged again against the target's: a
      version only the bundle has is created, one both have is `already_present` and keeps the later published_at
      (`detail.published_at`, written by the apply step).
    - another tool_key: the target's link and its history stay. The incoming link is `omitted` (tm_link_kept_local,
      naming the item, the tool and both keys), and so are its versions, which would otherwise dangle."""
    s = _q(staging.schema)
    key_sql = " ".join(f"when '{k}' then coalesce((select key from public.{t} where id = x.item_id), "
                       f"(select key from {s}.{t} where id = x.item_id))" for k, t in _TM_ITEM_TABLE.items())
    hits = conn.execute(f"""select x.id::text as sid, p.id::text as tid, x.tool, x.kind, x.tool_key as incoming,
                                   p.tool_key as local, (case x.kind {key_sql} end) as item_key
                            from {s}.tm_links x join public.tm_links p
                              on p.project_id = x.project_id and p.tool = x.tool and p.kind = x.kind
                             and p.item_id = x.item_id and p.id <> x.id
                            order by x.id""").fetchall()
    if not hits:
        return
    back = {new: old for old, new in plan.id_remap.items()}
    versions: dict[str, list[int]] = {}
    for r in conn.execute(f"select link_id::text as sid, version from {s}.tm_link_versions "
                          "where link_id = any(%s::uuid[]) order by version", ([h["sid"] for h in hits],)):
        versions.setdefault(r["sid"], []).append(r["version"])
    same: dict[str, dict] = {}
    for h in hits:
        row = plan.row("tm_links", back.get(h["sid"], h["sid"]))
        if row is None or row.action != "create":
            continue
        what = f"tm link {h['item_key']} ({h['tool']}, {h['kind']})"
        if h["incoming"] == h["local"]:
            same[h["sid"]] = {**h, "row": row, "what": what}
            continue
        note = {"reason": "tm_link_kept_local", "tool": h["tool"], "kind": h["kind"], "item_key": h["item_key"],
                "local": h["local"], "incoming": h["incoming"], "target_link": h["tid"]}
        _omit(row, f"{what}: kept local link {h['local']}; incoming {h['incoming']} skipped", note)
        for v in versions.get(h["sid"], []):
            vrow = plan.row("tm_link_versions", f"{h['sid']}:{v}")
            if vrow is not None and vrow.action == "create":
                _omit(vrow, f"{what} v{v} not imported: kept local link {h['local']}; incoming {h['incoming']} "
                            "skipped", note)
    if not same:
        return
    pairs = {sid: h["tid"] for sid, h in same.items()}
    remap(conn, staging, plan, pairs)
    for old, new in pairs.items():  # an id made fresh and now re-pointed goes straight from the bundle's to the target's
        for k, v in list(plan.id_remap.items()):
            if v == old and k != old:
                plan.id_remap[k] = new
                conn.execute(f"update {s}._id_remap set new = %s where old = %s", (new, k))
    for sid, h in same.items():
        row = h["row"]
        row.action, row.target_id, row.conflict_id = "already_present", h["tid"], None
        row.summary = f"already present: {h['what']} {h['local']}, linked on both sides (published versions united)"
        row.detail = {**row.detail, "merged_into": h["tid"]}
        here = {r["version"]: r["published_at"] for r in conn.execute(
            "select version, published_at from public.tm_link_versions where link_id = %s", (h["tid"],))}
        staged = {r["version"]: r["published_at"] for r in conn.execute(
            f"select version, published_at from {s}.tm_link_versions where link_id = %s", (h["tid"],))}
        for v in versions.get(sid, []):
            vrow = plan.row("tm_link_versions", f"{sid}:{v}")
            if vrow is None or vrow.action != "create":
                continue
            vrow.target_id = f"{h['tid']}:{v}"
            if v not in here:
                vrow.summary = f"create {h['what']} v{v} (in the link both sides made)"
                continue
            vrow.action = "already_present"
            vrow.summary = f"already present: {h['what']} v{v}"
            if staged[v] > here[v]:
                vrow.summary += " (the later published_at, from the bundle, is kept)"
                vrow.detail = {**vrow.detail, "published_at": staged[v].isoformat()}


# ---- duplicate candidates ------------------------------------------------------------------------------------------

# an incoming knowledge item's current revision, in staging: the latest non-pending revision of a non-retired item
# (knowledge_current), not disputed; the same columns as kbcheck._CUR_ITEMS gives for the target
_INCOMING_KNOWLEDGE = """select distinct on (r.item_id) r.item_id, r.title || ' ' || coalesce(r.body, '') as txt,
                                tsvector_to_array(to_tsvector('simple', r.title || ' ' || r.body)) as lex,
                                i.type, i.area_id, r.status
                         from {s}.knowledge_revisions r join {s}.knowledge_items i on i.id = r.item_id
                         where i.id = any(%(ids)s::uuid[]) and i.project_id = %(pid)s and i.retired_at is null
                           and not r.pending
                         order by r.item_id, r.version desc"""
_DUP_FETCH = 10  # fetch this many times the cap, so pairs dropped as already known do not hide new ones


def _duplicates(conn, staging: Staging, plan: Plan) -> None:
    """Possible duplicates between what the import creates and what the target project has, with kb check's
    similarity (incoming x target only): each new pair is a `mark` row for the apply step to record. Pairs already
    marked (any status) or linked by a `duplicates` ref, in the target or in the bundle, are not planned; retired
    target items and inactive tests are not compared. At most MAX_DUP_PAIRS per kind and project; the rest are
    reported in one `omitted` row."""
    from assay.service.kbcheck import _trgm_installed

    method = "trgm" if _trgm_installed(conn) else "lexeme"
    s = _q(staging.schema)
    for pid in plan.target_pids():
        for kind, table in (("knowledge", "knowledge_items"), ("test", "tests")):
            ids = [r.target_id for r in plan.rows if r.table == table and r.action == "create"]
            if not ids:
                continue
            conn.execute(f"drop table if exists {s}._dup_in")
            conn.execute(f"create table {s}._dup_in (item_id uuid, txt text, lex text[], type text, area_id uuid)")
            if kind == "knowledge":
                conn.execute(f"insert into {s}._dup_in select item_id, txt, lex, type, area_id from "
                             f"({_INCOMING_KNOWLEDGE.format(s=s)}) c where c.status <> 'disputed'",
                             {"ids": ids, "pid": pid})
            else:
                with _search_path(conn, staging.schema):
                    conn.execute(f"insert into {s}._dup_in select item_id, txt, lex, type, area_id from "
                                 f"({_tests_items()}) q where q.item_id = any(%(ids)s::uuid[])",
                                 {"pid": pid, "ids": ids})
            pairs = _dup_pairs(conn, staging, kind, method, pid)
            conn.execute(f"drop table {s}._dup_in")
            _plan_marks(conn, staging, plan, kind, pid, pairs)


def _tests_items() -> str:
    from assay.service.kbcheck import TESTS_SQL, items_of_tests

    return items_of_tests(TESTS_SQL)


def _dup_pairs(conn, staging: Staging, kind: str, method: str, pid: str) -> list[dict]:
    """(incoming id, target id, score, method) for the staged `_dup_in` set against the target project, as kb check
    pairs them: knowledge by type within an area and, more strictly, across areas; tests within one area, an exact
    title + steps match first."""
    from assay.service import kbcheck

    s = _q(staging.schema)
    left = f"select item_id, txt, lex, type, area_id from {s}._dup_in"
    fetch = kbcheck.MAX_DUP_PAIRS * _DUP_FETCH + 1
    out: dict[tuple[str, str], dict] = {}
    if kind == "knowledge":
        right, floors = kbcheck._CUR_ITEMS, kbcheck.knowledge_floors(method)
    else:
        right, floors = kbcheck.items_of_tests(), (kbcheck.TEST_DUP, 1.1)  # tests never pair across areas
        limit = kbcheck.DUP_GROUP_LIMIT
        small = "select * from (select q.*, count(*) over (partition by q.area_id) as n from ({}) q) x where n <= %(limit)s"
        for r in conn.execute(f"""select a.item_id::text as a, b.item_id::text as b
                                  from ({small.format(left)}) a join ({small.format(kbcheck.TESTS_SQL)}) b
                                    on a.area_id is not distinct from b.area_id and md5(a.txt) = md5(b.txt)
                                   and a.txt = b.txt
                                  order by a.item_id, b.item_id limit %(max)s""",
                              {"pid": pid, "limit": limit, "max": fetch}).fetchall():
            out[(r["a"], r["b"])] = {"in": r["a"], "tg": r["b"], "score": 1.0, "method": "exact"}
    for c in kbcheck.dup_candidates(conn, left, right, method, *floors, params={"pid": pid}, same_set=False,
                                    max_pairs=fetch):
        key = (str(c["a"]), str(c["b"]))
        out.setdefault(key, {"in": key[0], "tg": key[1], "score": round(c["similarity"], 3), "method": method})
    return sorted(out.values(), key=lambda p: (-p["score"], p["in"], p["tg"]))


def _plan_marks(conn, staging: Staging, plan: Plan, kind: str, pid: str, pairs: list[dict]) -> None:
    from assay.service.kbcheck import MAX_DUP_PAIRS

    if not pairs:
        return
    s = _q(staging.schema)
    ids = list({p[k] for p in pairs for k in ("in", "tg")})
    known: set[frozenset] = set()
    for schema in ("public", staging.schema):
        q = _q(schema)
        for r in conn.execute(f"""select a_id::text as a, b_id::text as b from {q}.pair_marks
                                  where subject_kind = %(k)s and a_id = any(%(ids)s::uuid[]) and b_id = any(%(ids)s::uuid[])
                                  union all
                                  select from_id::text, to_id::text from {q}.refs
                                  where rel = 'duplicates' and from_kind = %(k)s and to_kind = %(k)s
                                    and from_id = any(%(ids)s::uuid[]) and to_id = any(%(ids)s::uuid[])""",
                              {"k": kind, "ids": ids}).fetchall():
            known.add(frozenset((r["a"], r["b"])))
    fresh = [p for p in pairs if frozenset((p["in"], p["tg"])) not in known]
    titles = _titles(conn, s, kind, ids)
    for p in fresh[:MAX_DUP_PAIRS]:
        a, b = sorted((p["in"], p["tg"]))
        plan.add(PlanRow("mark", "pair_marks", f"{kind}:{a}:{b}", None,
                         f"possible duplicate ({kind}): incoming {titles.get(p['in'])!r} ~ "
                         f"{titles.get(p['tg'])!r} here ({p['score']}, {p['method']})",
                         detail={"subject_kind": kind, "a": a, "b": b, "score": p["score"], "method": p["method"],
                                 "label": "possible_duplicate", "incoming": p["in"], "project_id": pid}))
    if len(fresh) > MAX_DUP_PAIRS:
        plan.add(PlanRow("omitted", "pair_marks", f"{kind}:{pid}:over_cap", None,
                         f"{len(fresh) - MAX_DUP_PAIRS}+ more possible {kind} duplicate(s) found: not marked "
                         f"(at most {MAX_DUP_PAIRS} per import); run kb check after the import",
                         detail={"reason": "dup_cap", "subject_kind": kind, "cap": MAX_DUP_PAIRS,
                                 "more": len(fresh) - MAX_DUP_PAIRS}))


def _titles(conn, s: str, kind: str, ids: list[str]) -> dict[str, str]:
    """A title per item id, from staging or the target (the latest revision / test version)."""
    out: dict[str, str] = {}
    for schema in ("public", s):
        if kind == "knowledge":
            sql = (f"select distinct on (item_id) item_id::text as id, title from {schema}.knowledge_revisions "
                   "where item_id = any(%s::uuid[]) order by item_id, pending, version desc")
        else:
            sql = (f"select distinct on (test_id) test_id::text as id, title from {schema}.test_versions "
                   "where test_id = any(%s::uuid[]) order by test_id, version desc")
        out.update({r["id"]: r["title"] for r in conn.execute(sql, (ids,)).fetchall()})
    return out


_PASSES: list[Callable[..., None]] = [_projects, _rows, _areas, _keys, _sources, _knowledge, _tm_links, _duplicates]
