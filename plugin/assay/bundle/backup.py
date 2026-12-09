"""`assay backup`: export whole projects, driven by the table registry, into a .assay bundle.

What goes in: every registry table's rows for the chosen projects (`registry.TABLES[t].project_sql`), only the users
those rows reference (id, name, email, is_local: never credentials, tokens or settings), and the bytes of every
evidence blob under blobs/. evidence_blobs and evidence_blob_chunks are not written as tables: their content is the
blobs/ members (a restore stores each one with `blobs.put`).

What stays out, and is counted in the manifest:
- `omitted_refs`: refs whose from or to target lives in a project that is not in the bundle, by `rel`;
- `omitted_rows`: rows whose foreign key points at a row that is not in the bundle (a test set member whose test is in
  another project), by table. Omission cascades to rows that depend on an omitted row.
`counts` are the rows actually written.

The secrets pass: every string value of every row written (recursing into JSON, dict keys included) is checked
against `secrets.known_values()` by plain substring match, as tests/leakscan.py does with strpos. A hit deletes the
partial file and raises Invalid naming table.column and the row, never the value. Blobs are not scanned: page HTML
was redacted when it was stored and the rest are images. With no known secret values nothing is scanned.

Everything is read in one repeatable-read, read-only transaction, so the bundle is a consistent snapshot. The file is
written as `<out>.partial` and renamed when the manifest is in.
"""
from __future__ import annotations

import datetime as dt
import os
from pathlib import Path

import psycopg

from assay import __version__, secrets
from assay.bundle.format import FORMAT_VERSION, BundleWriter, encode_row
from assay.errors import Invalid, NotFound
from assay.models import REF_KINDS
from assay.storage import registry

# Written as blobs/, not as tables.
_BLOB_TABLES = frozenset({"evidence_blobs", "evidence_blob_chunks"})

# kind -> sql giving (id, project_id) for many ids; the batched form of service/refs.py's _PROJECT_OF.
_REF_PROJECT_SQL = {
    "session": "select id, project_id from sessions where id = any(%s)",
    "question": "select id, project_id from questions where id = any(%s)",
    "knowledge": "select id, project_id from knowledge_items where id = any(%s)",
    "source": "select id, project_id from sources where id = any(%s)",
    "test": "select id, project_id from tests where id = any(%s)",
    "run": """select r.id, t.project_id from runs r join test_versions v on v.id = r.test_version_id
              join tests t on t.id = v.test_id where r.id = any(%s)""",
    "execution": "select id, project_id from executions where id = any(%s)",
    "bug": "select id, project_id from bugs where id = any(%s)",
    "area": "select id, project_id from areas where id = any(%s)",
    "artifact": "select id, project_id from artifacts where id = any(%s)",
    "evidence": "select id, project_id from evidence where id = any(%s)",
}
assert set(REF_KINDS) <= set(_REF_PROJECT_SQL), "a new ref kind needs its project lookup in bundle/backup.py"

_FK_SQL = """
select cl.relname as tbl, a.attname as col, rl.relname as ref, ra.attname as refcol, array_length(c.conkey, 1) as n
from pg_constraint c
join pg_class cl on cl.oid = c.conrelid join pg_namespace ns on ns.oid = cl.relnamespace
join pg_class rl on rl.oid = c.confrelid
join pg_attribute a on a.attrelid = c.conrelid and a.attnum = c.conkey[1]
join pg_attribute ra on ra.attrelid = c.confrelid and ra.attnum = c.confkey[1]
where c.contype = 'f' and ns.nspname = 'public'
"""


def _contains(value, needles: list[str]) -> bool:
    """True when any needle appears in a string inside value (strings, lists, dicts with their keys)."""
    if isinstance(value, str):
        return any(n in value for n in needles)
    if isinstance(value, dict):
        return any(_contains(k, needles) or _contains(v, needles) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_contains(v, needles) for v in value)
    return False


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _where(conn, name: str) -> str:
    """The condition selecting a table's project rows (alias t). Key columns that may be null (question_links)
    cannot use IN, which never matches a null."""
    t = registry.TABLES[name]
    nullable = conn.execute(
        "select column_name from information_schema.columns where table_schema = 'public' and table_name = %s "
        "and column_name = any(%s) and is_nullable = 'YES'", (name, list(t.key))).fetchall()
    if nullable:
        same = " AND ".join(f"k.{_q(c)} IS NOT DISTINCT FROM t.{_q(c)}" for c in t.key)
        return f"EXISTS (SELECT 1 FROM ({t.project_sql}) k WHERE {same})"
    return f"({', '.join('t.' + _q(c) for c in t.key)}) IN ({t.project_sql})"


def _ref_projects(conn, rows: list[dict]) -> dict:
    """{(kind, id): project_id} for every end of every ref that exists; an end that does not exist is absent."""
    ids: dict[str, set] = {}
    for r in rows:
        for side in ("from", "to"):
            if r[f"{side}_kind"] in _REF_PROJECT_SQL:
                ids.setdefault(r[f"{side}_kind"], set()).add(r[f"{side}_id"])
    out = {}
    for kind, found in ids.items():
        for row in conn.execute(_REF_PROJECT_SQL[kind], (list(found),)).fetchall():
            out[(kind, row["id"])] = row["project_id"]
    return out


def _fks(conn) -> dict[str, list[tuple[str, str, str]]]:
    by_table: dict[str, list[tuple[str, str, str]]] = {}
    for r in conn.execute(_FK_SQL).fetchall():
        if r["tbl"] in registry.TABLES and registry.TABLES[r["tbl"]].scope == "project":
            if r["n"] != 1:
                raise RuntimeError(f"{r['tbl']} has a composite foreign key; bundle/backup.py handles single columns")
            by_table.setdefault(r["tbl"], []).append((r["col"], r["ref"], r["refcol"]))
    return by_table


def _plan(conn, pids: list, order: list[str]):
    """Pass 1: decide, per table in restore order, which rows go in. Returns (allowed, omitted_rows, omitted_refs,
    user_ids): `allowed[table]` is the set of key tuples to write, or None when every selected row goes in."""
    fks = _fks(conn)
    # Memory here is O(the bundled rows' key and foreign-key columns): ids, never whole rows.
    bundled = {n for n in order if n not in _BLOB_TABLES and n != "users"}
    # values of each (table, column) that some foreign key points at, among the rows that go in
    needed = {(ref, refcol) for cols in fks.values() for _, ref, refcol in cols if ref in bundled}
    values: dict[tuple[str, str], set] = {("projects", "id"): set(pids)}
    allowed: dict[str, set | None] = {}
    omitted_rows: dict[str, int] = {}
    omitted_refs: dict[str, int] = {}
    user_ids: set = set()
    for name in order:
        if name not in bundled:
            continue
        t = registry.TABLES[name]
        cols = list(dict.fromkeys([*t.key, *(c for c, _, _ in fks.get(name, [])),
                                   *(c for (tb, c) in needed if tb == name)]))
        if name == "refs":
            cols = list(dict.fromkeys([*cols, "rel", "from_kind", "from_id", "to_kind", "to_id"]))
        rows = conn.execute(f"SELECT {', '.join(_q(c) for c in cols)} FROM {_q(name)} t WHERE {_where(conn, name)}",
                            {"pids": pids}).fetchall()
        total = len(rows)
        others, selfs = [], []
        for c, ref, refcol in fks.get(name, []):
            if ref == name:
                selfs.append((c, refcol))
            elif ref in bundled:
                if (ref, refcol) not in values:
                    raise RuntimeError(f"{name}.{c} points at {ref}, which is not exported before it")
                others.append((c, values[(ref, refcol)]))
        keep = [r for r in rows if all(r[c] is None or r[c] in ok for c, ok in others)]
        if name == "refs":
            where = _ref_projects(conn, keep)
            mine = set(pids)
            inside = []
            for r in keep:
                # an end that no longer exists (refs have no foreign key there) is kept; an end elsewhere is not
                ends = [where.get((r[f"{s}_kind"], r[f"{s}_id"])) for s in ("from", "to")]
                if any(p is not None and p not in mine for p in ends):
                    omitted_refs[r["rel"]] = omitted_refs.get(r["rel"], 0) + 1
                else:
                    inside.append(r)
            keep, total = inside, len(inside)  # refs are counted by rel, not as omitted rows
        while selfs:  # a row whose self-referenced row was omitted goes too, repeatedly
            have = [{r[refcol] for r in keep} for _, refcol in selfs]
            nxt = [r for r in keep if all(r[c] is None or r[c] in h for (c, _), h in zip(selfs, have))]
            if len(nxt) == len(keep):
                break
            keep = nxt
        if len(keep) != total:
            omitted_rows[name] = total - len(keep)
        allowed[name] = None if len(keep) == len(rows) else {tuple(r[c] for c in t.key) for r in keep}
        for c, ref, _ in fks.get(name, []):
            if ref == "users":
                user_ids.update(r[c] for r in keep if r[c] is not None)
        for tb, col in needed:
            if tb == name:
                values[(tb, col)] = {r[col] for r in keep}
    return allowed, omitted_rows, omitted_refs, user_ids


def _stream(conn, name: str, pids: list):
    t = registry.TABLES[name]
    order = ", ".join(_q(c) for c in t.key)
    with conn.cursor(name=f"backup_{name}") as cur:
        cur.itersize = 1000
        cur.execute(f"SELECT t.* FROM {_q(name)} t WHERE {_where(conn, name)} ORDER BY {order}", {"pids": pids})
        yield from cur


def _check(row: dict, name: str, key: tuple[str, ...], needles: list[str]) -> None:
    for column, value in row.items():
        if _contains(value, needles):
            ident = ", ".join(f"{c}={row[c]}" for c in key if c in row and not _contains(row[c], needles))
            raise Invalid(f"backup refused: a stored secret value appears in {name}.{column} "
                          f"(row {ident or 'unkeyed'}); remove it, then back up again")


def _blob_chunks(conn, sha: str, chunk_count: int):
    for seq in range(chunk_count):
        row = conn.execute("select data from evidence_blob_chunks where sha256 = %s and seq = %s", (sha, seq)).fetchone()
        if row is None:
            raise Invalid(f"evidence blob {sha} is corrupt (chunk {seq} is missing); backup stopped")
        yield bytes(row["data"])


def _db_uid(svc) -> str:
    with svc.db.connect() as conn:
        conn.execute("insert into assay_meta (key, value) values ('db_uid', gen_random_uuid()::text) "
                     "on conflict do nothing")
        return conn.execute("select value from assay_meta where key = 'db_uid'").fetchone()["value"]


def backup(svc, out: Path, projects: list[str] | None, all_projects: bool,
           allow_missing_evidence: bool = False, force: bool = False) -> dict:
    """Write the bundle and return the manifest (without its `parts` list)."""
    if bool(projects) == bool(all_projects):
        raise Invalid("pass --project KEY (repeatable) or --all, not both and not neither")
    out = Path(out)
    if out.exists() and not force:
        raise Invalid(f"{out} already exists; pass --force to overwrite it")
    out.parent.mkdir(parents=True, exist_ok=True)
    # 1. Evidence bytes held only in this machine's cache go into the database first, outside the snapshot.
    keys = None if all_projects else list(dict.fromkeys(projects))
    missing = []
    for key in (keys or [None]):
        missing += svc.sync_evidence(key)["missing"]
    if missing and not allow_missing_evidence:
        lines = ", ".join(f"{m['evidence_id']} ({m['path']})" for m in missing[:10])
        raise Invalid(f"{len(missing)} evidence row(s) have no bytes in the database or this machine's cache: "
                      f"{lines}; pass --allow-missing-evidence to back up without them")
    uid = _db_uid(svc)
    needles = secrets.known_values()
    partial = out.with_name(out.name + ".partial")
    writer = None
    try:
        with svc.db.connect() as conn:
            conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            conn.read_only = True
            # 2. the projects
            found = conn.execute("select id, key, uid, name from projects order by key").fetchall()
            if keys is not None:
                have = {r["key"] for r in found}
                for k in keys:
                    if k not in have:
                        raise NotFound(f"project '{k}' does not exist")
                found = [r for r in found if r["key"] in keys]
            if not found:
                raise Invalid("there are no projects to back up")
            pids = [r["id"] for r in found]
            schema = conn.execute("select coalesce(max(version), 0) as v from schema_migrations").fetchone()["v"]
            order = registry.restore_order()
            allowed, omitted_rows, omitted_refs, user_ids = _plan(conn, pids, order)
            writer = BundleWriter(partial)
            counts: dict[str, int] = {}
            shas: set[str] = set()

            def write_table(name: str, rows) -> None:
                key = registry.TABLES[name].key
                n = 0
                with writer.part(f"tables/{name}.jsonl") as part:
                    for row in rows:
                        if needles:
                            _check(row, name, key, needles)
                        if name == "evidence":
                            shas.add(row["sha256"])
                        part.write(encode_row(row))
                        n += 1
                counts[name] = n

            # 3. every table, parents first (a bundle is read in the same order)
            for name in order:
                if name in _BLOB_TABLES:
                    continue
                if name == "users":
                    rows = conn.execute("select id, name, email, is_local from users where id = any(%s) "
                                        "order by name, id", (list(user_ids),)).fetchall()
                    write_table(name, rows)
                    continue
                ok = allowed[name]
                key = registry.TABLES[name].key
                write_table(name, (r for r in _stream(conn, name, pids)
                                   if ok is None or tuple(r[c] for c in key) in ok))
            # 4. the blobs
            blob_count = blob_bytes = lost = 0
            for sha in sorted(shas):
                meta = conn.execute("select size_bytes, chunk_count from evidence_blobs where sha256 = %s",
                                    (sha,)).fetchone()
                if meta is None:
                    if not allow_missing_evidence:
                        raise Invalid(f"evidence blob {sha} has no bytes; pass --allow-missing-evidence to back up "
                                      "without it")
                    lost += 1
                    continue
                try:
                    writer.add_blob(sha, _blob_chunks(conn, sha, meta["chunk_count"]))
                except ValueError:  # the chunks do not hash to the name
                    raise Invalid(f"backup refused: evidence blob {sha} in the database is corrupt") from None
                blob_count += 1
                blob_bytes += meta["size_bytes"]
            manifest = {
                "format_version": FORMAT_VERSION, "schema_version": int(schema), "assay_version": __version__,
                "created_at": dt.datetime.now(dt.timezone.utc).isoformat(), "source_db_uid": uid,
                "projects": [{"key": r["key"], "uid": str(r["uid"]), "name": r["name"]} for r in found],
                "counts": counts, "omitted_refs": omitted_refs, "omitted_rows": omitted_rows,
                "blobs": {"count": blob_count, "bytes": blob_bytes, **({"missing": lost} if lost else {})},
            }
            # 5. the manifest last, then the rename
            writer.finish(manifest)
            writer = None
        os.replace(partial, out)
        return manifest
    except BaseException:
        if writer is not None:
            writer.close()
        partial.unlink(missing_ok=True)
        raise
