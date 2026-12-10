"""`assay restore`: load a .assay bundle into this database, all of it or nothing.

The order:
1. every part is checked against the manifest (`verify_parts`); a mismatch is refused, naming the parts;
2. the schema guard: a bundle from a newer schema is refused, as is one older than schema 30 (bundles exist from
   0.5.1); one in between goes through `_upgrade` (the single call site for transforms);
3. the empty-target guard: a bundled project whose uid or key already exists here is refused, unless it is the one
   project named by --replace-project and confirmed by --confirm with the key of the project it replaces here;
4. a dry run stops here, after matching the users, and changes nothing;
5. one transaction: the replaced project's rows are deleted (children first), users are matched or created, rows go
   in parents first, evidence bytes are stored chunk by chunk, then everything is verified: per-table counts for
   the restored projects against the manifest, every blob's sha256 recomputed over its stored chunks, and every
   other project's per-table counts unchanged. Any mismatch raises and the transaction rolls back.
No evidence cache is filled: the bytes are served from the database on first view.

A bundle is untrusted input: unknown tables and columns are refused, every evidence sha256 must be 64 lowercase hex
digits, every user a row points at must be one the bundle carries, and rows are inserted by Postgres's own typed
conversion (jsonb_populate_recordset), never by building SQL from values.
"""
from __future__ import annotations

import re
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import psycopg
from psycopg.types.json import Jsonb

from assay.bundle.backup import _BLOB_TABLES, _q, _where
from assay.bundle.format import BundleReader
from assay.errors import Invalid, NotFound
from assay.storage import blobs, registry

BATCH = 1000
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_USER_COLUMNS = {"id", "name", "email", "is_local"}

_FK_SQL = """
select cl.relname as tbl, a.attname as col, rl.relname as ref, ra.attname as refcol
from pg_constraint c
join pg_class cl on cl.oid = c.conrelid join pg_namespace ns on ns.oid = cl.relnamespace
join pg_class rl on rl.oid = c.confrelid
join pg_attribute a on a.attrelid = c.conrelid and a.attnum = c.conkey[1]
join pg_attribute ra on ra.attrelid = c.confrelid and ra.attnum = c.confkey[1]
where c.contype = 'f' and ns.nspname = 'public'
"""


# ---- the single transform call site ----------------------------------------------------------------------------------


def _check_upgradable(from_version: int, to_version: int) -> None:
    if from_version > to_version:
        raise Invalid(f"bundle is from a newer Assay (schema {from_version}, this database is {to_version}): "
                      "upgrade Assay first")
    from assay.bundle import transforms
    transforms.check_supported(from_version)


def _upgrade(rows, table: str, from_version: int, to_version: int):
    """Every row read from the bundle passes through here, once."""
    if from_version == to_version:
        return rows
    from assay.bundle import transforms
    return transforms.upgrade(rows, table, from_version, to_version)


# ---- helpers ---------------------------------------------------------------------------------------------------------


class _Bundle:
    """The reader plus the bundle's schema version: rows come out upgraded to this database's schema."""

    def __init__(self, reader: BundleReader, from_version: int, to_version: int, renames: dict[str, str] | None = None):
        self.reader = reader
        self.from_version = from_version
        self.to_version = to_version
        self._old_name = {new: old for old, new in (renames or {}).items()}

    def rows(self, table: str):
        # a table renamed since the bundle was made is read from its old part, and goes on under its new name
        part = self._old_name.get(table, table)
        for row in _upgrade(self.reader.rows(part), table, self.from_version, self.to_version):
            if not isinstance(row, dict):
                raise Invalid(f"bundle table {table} has a row that is not an object")
            yield row


def _columns(conn, table: str, schema: str = "public") -> dict:
    """{column: {"generated": bool, "serial": bool}} of a table in this database (in `schema`)."""
    rows = conn.execute("""select column_name, is_generated, column_default from information_schema.columns
                           where table_schema = %s and table_name = %s""", (schema, table)).fetchall()
    return {r["column_name"]: {"generated": r["is_generated"] == "ALWAYS",
                               "serial": (r["column_default"] or "").startswith("nextval(")} for r in rows}


def _schema_version(conn) -> int:
    return int(conn.execute("select coalesce(max(version), 0) as v from schema_migrations").fetchone()["v"])


def _uuid_str(value, what: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise Invalid(f"bundle {what} is not a uuid: {str(value)[:80]!r}") from None


def _count_sql(table: str) -> str:
    return f"select count(*) as n from ({registry.TABLES[table].project_sql}) s"


def _project_counts(conn, pids: list, tables: list[str]) -> dict:
    if not pids:
        return {t: 0 for t in tables}
    return {t: conn.execute(_count_sql(t), {"pids": pids}).fetchone()["n"] for t in tables}


# ---- the manifest ----------------------------------------------------------------------------------------------------


def _renamed_manifest(m: dict, renames: dict[str, str]) -> dict:
    """A copy of the manifest with table names mapped old -> new, so it is checked against this Assay's tables."""
    if not renames or not isinstance(m.get("counts"), dict) or not isinstance(m.get("parts"), dict):
        return m

    for old, new in renames.items():
        old_present = old in m["counts"] or f"tables/{old}.jsonl" in m["parts"]
        if old != new and old_present and (new in m["counts"] or f"tables/{new}.jsonl" in m["parts"]):
            raise Invalid(f"the bundle holds both {old} and {new}, and this Assay maps {old} onto {new}; "
                          "refusing to merge two tables")

    def part(name: str) -> str:
        if name.startswith("tables/") and name.endswith(".jsonl"):
            old = name[len("tables/"):-len(".jsonl")]
            return f"tables/{renames.get(old, old)}.jsonl"
        return name

    return {**m, "counts": {renames.get(t, t): n for t, n in m["counts"].items()},
            "parts": {part(n): v for n, v in m["parts"].items()}}


def _check_manifest(m: dict, order: list[str]) -> None:
    if not isinstance(m.get("schema_version"), int) or isinstance(m.get("schema_version"), bool):
        raise Invalid("bundle manifest has no schema_version")
    projects = m.get("projects")
    if not isinstance(projects, list) or not projects or not all(
            isinstance(p, dict) and isinstance(p.get("key"), str) and isinstance(p.get("uid"), str) for p in projects):
        raise Invalid("bundle manifest has no projects")
    counts = m.get("counts")
    if not isinstance(counts, dict) or not all(isinstance(v, int) and v >= 0 for v in counts.values()):
        raise Invalid("bundle manifest has no counts")
    restorable = set(order) - _BLOB_TABLES
    unknown = sorted(set(counts) - restorable)
    tables = {n[len("tables/"):-len(".jsonl")] for n in m["parts"] if n.startswith("tables/")}
    unknown += sorted(tables - restorable - set(unknown))
    if unknown:
        raise Invalid(f"bundle has tables this Assay does not restore: {', '.join(unknown)}")
    if not isinstance(m.get("blobs"), dict) or not isinstance(m["blobs"].get("count"), int):
        raise Invalid("bundle manifest has no blobs count")
    for field in ("omitted_refs", "omitted_rows"):
        v = m.get(field, {})
        if not isinstance(v, dict) or not all(isinstance(k, str) and isinstance(n, int) and not isinstance(n, bool)
                                              for k, n in v.items()):
            raise Invalid(f"bundle manifest {field} is malformed")
    missing = m["blobs"].get("missing", 0)
    if not isinstance(missing, int) or isinstance(missing, bool):
        raise Invalid("bundle manifest blobs.missing is malformed")
    for n in m["parts"]:
        if n.startswith("blobs/") and not _SHA_RE.fullmatch(n[len("blobs/"):]):
            raise Invalid(f"bundle has a blob part with a bad name: {n[:80]!r}")
    if sum(1 for n in m["parts"] if n.startswith("blobs/")) != m["blobs"]["count"]:
        raise Invalid("bundle manifest blob count does not match its blob parts")


# ---- the guard -------------------------------------------------------------------------------------------------------


def _guard(conn, bundle_projects: list[dict], replace_project: str | None, confirm: str | None) -> dict | None:
    """The target project to replace (its row), or None. Refuses every other existing match."""
    # --replace-project names the bundle's project; --confirm must name the key of the project found HERE, which
    # differs when the target holds the bundle's uid under another key.
    if replace_project is None and confirm is not None:
        raise Invalid("--confirm needs --replace-project KEY")
    if replace_project is not None and confirm is None:
        raise Invalid(f"--replace-project {replace_project} needs --confirm KEY, the key of the project it replaces "
                      "here")
    if replace_project is not None and replace_project not in {p["key"] for p in bundle_projects}:
        raise Invalid(f"the bundle has no project {replace_project}")
    replaced = None
    for p in bundle_projects:
        found = conn.execute("select id, key, uid from projects where uid = %s::uuid or key = %s order by key",
                             (p["uid"], p["key"])).fetchall()
        if not found:
            if p["key"] == replace_project:
                raise Invalid(f"project {replace_project} does not exist in this database; restore it without "
                              "--replace-project")
            continue
        if p["key"] != replace_project:
            hint = found[0]["key"] if len(found) == 1 else p["key"]
            raise Invalid(f"project {p['key']} already exists in this database; to replace it: "
                          f"--replace-project {p['key']} --confirm {hint}")
        if len(found) > 1:
            raise Invalid(f"project {p['key']} matches {len(found)} projects here (by uid and by key: "
                          f"{', '.join(r['key'] for r in found)}); a restore replaces exactly one")
        if confirm != found[0]["key"]:
            raise Invalid(f"--replace-project {replace_project} would replace project {found[0]['key']} here; "
                          f"confirm with --confirm {found[0]['key']}")
        replaced = {**found[0], "by_key_only": str(found[0]["uid"]) != p["uid"]}
    return replaced


# ---- users -----------------------------------------------------------------------------------------------------------


def _match_users(conn, rows: list[dict]) -> tuple[dict, list[dict], int]:
    """(remap {bundle id: target id}, users to create, matched): local users by name, others by name and email."""
    remap: dict[str, str] = {}
    create: list[dict] = []
    matched = 0
    taken: set[str] = set()
    for u in rows:
        if set(u) - _USER_COLUMNS:
            raise Invalid(f"bundle users carry unknown column(s): {', '.join(sorted(set(u) - _USER_COLUMNS))}")
        bid = _uuid_str(u.get("id"), "user id")
        name, email, local = u.get("name"), u.get("email"), u.get("is_local")
        if not isinstance(name, str) or not name or not isinstance(local, bool) or (
                email is not None and not isinstance(email, str)):
            raise Invalid(f"bundle user {bid} is malformed")
        if bid in remap:
            raise Invalid(f"bundle user {bid} appears twice")
        if local:
            found = conn.execute("select id from users where is_local and name = %s", (name,)).fetchone()
        else:
            found = conn.execute("select id from users where not is_local and name = %s "
                                 "and email is not distinct from %s order by created_at, id limit 1",
                                 (name, email)).fetchone()
        if found:
            remap[bid] = str(found["id"])
            matched += 1
            continue
        if local and any(c["name"] == name and c["is_local"] for c in create):
            raise Invalid(f"bundle has two local users named {name!r}")
        new = bid
        if bid in taken or conn.execute("select 1 from users where id = %s::uuid", (bid,)).fetchone():
            new = str(uuid.uuid4())
        taken.add(new)
        remap[bid] = new
        create.append({"id": new, "name": name, "email": email, "is_local": local})
    return remap, create, matched


def _create_users(conn, create: list[dict]) -> None:
    """The users _match_users found no match for, into public.users (a global table)."""
    for u in create:
        conn.execute("insert into users (id, name, email, is_local) values (%s::uuid, %s, %s, %s)",
                     (u["id"], u["name"], u["email"], u["is_local"]))


# ---- rows ------------------------------------------------------------------------------------------------------------


class _Table:
    """How one table's bundle rows are checked and inserted. `schema`: the schema whose table of that name receives
    the rows and is checked for columns (None: public, unqualified, as restore does; an import's staging schema)."""

    def __init__(self, conn, name: str, fks: list[dict], remap: dict[str, str], schema: str | None = None):
        self.name = name
        self.schema = schema
        self.columns = _columns(conn, name, schema or "public")
        if not self.columns:
            raise Invalid(f"table {name} does not exist in this database")
        self.user_cols = [f["col"] for f in fks if f["tbl"] == name and f["ref"] == "users"]
        self.self_refs = [(f["col"], f["refcol"]) for f in fks if f["tbl"] == name and f["ref"] == name]
        referenced = {(f["ref"], f["refcol"]) for f in fks}
        self.dropped = {c for c, info in self.columns.items() if info["generated"]}
        for c, info in self.columns.items():
            if info["serial"]:
                if (name, c) in referenced:
                    raise Invalid(f"{name}.{c} is a sequence that a foreign key points at; restore cannot "
                                       "reassign it")
                self.dropped.add(c)  # a per-database sequence: this database assigns its own value
        self.remap = remap

    def prepare(self, row: dict) -> dict:
        unknown = set(row) - set(self.columns)
        if unknown:
            raise Invalid(f"bundle table {self.name} has unknown column(s): {', '.join(sorted(unknown))}")
        out = {k: v for k, v in row.items() if k not in self.dropped}
        for c in self.user_cols:
            if out.get(c) is not None:
                uid = _uuid_str(out[c], f"{self.name}.{c}")
                if uid not in self.remap:
                    raise Invalid(f"bundle table {self.name}.{c} points at user {uid}, which the bundle does not carry")
                out[c] = self.remap[uid]
        # evidence.sha256 names a blob (and a cache file); other sha256 columns (artifact_posts) are just text
        if self.name == "evidence" and not (isinstance(out.get("sha256"), str) and _SHA_RE.fullmatch(out["sha256"])):
            raise Invalid(f"bundle table {self.name} has an invalid sha256: {str(out['sha256'])[:80]!r}")
        return out

    def insert(self, conn, batch: list[dict], schema: str | None = None) -> None:
        if not batch:
            return
        schema = schema if schema is not None else self.schema
        target = f"{_q(schema)}.{_q(self.name)}" if schema is not None else _q(self.name)
        cols = list(dict.fromkeys(c for r in batch for c in r))
        names = ", ".join(_q(c) for c in cols)
        conn.execute(f"insert into {target} ({names}) select {names} "
                     f"from jsonb_populate_recordset(null::{target}, %s)", (Jsonb(batch),))


def _depths(bundle: _Bundle, table: _Table) -> dict:
    """{key value: depth} for a self-referencing table: a row goes in after the rows it points at."""
    parents: dict = {}
    for row in bundle.rows(table.name):
        for col, refcol in table.self_refs:
            parents.setdefault(row.get(refcol), set())
            if row.get(col) is not None:
                parents[row.get(refcol)].add(row[col])
    depth: dict = {}

    for start in parents:
        stack = [(start, iter(parents[start]))]
        path = {start}
        while stack:
            node, it = stack[-1]
            nxt = next((p for p in it if p in parents and p not in depth), None)
            if nxt is not None:
                if nxt in path:
                    raise Invalid(f"bundle table {table.name} has a reference cycle at {nxt}")
                path.add(nxt)
                stack.append((nxt, iter(parents[nxt])))
                continue
            depth[node] = 1 + max((depth[p] for p in parents[node] if p in depth), default=-1)
            path.discard(node)
            stack.pop()
    return depth


def _insert_table(conn, bundle: _Bundle, table: _Table, schema: str | None = None) -> int:
    """Insert the bundle's rows of `table`, parents before children within the table. `schema` overrides the
    table's own target schema (None: the table's, which is public for restore)."""
    n = 0
    if table.self_refs:
        depth = _depths(bundle, table)
        refcol = table.self_refs[0][1]
        levels = range(max(depth.values(), default=0) + 1)
    else:
        depth, refcol, levels = {}, None, range(1)
    for level in levels:
        batch: list[dict] = []
        for row in bundle.rows(table.name):
            if refcol is not None and depth.get(row.get(refcol), 0) != level:
                continue
            batch.append(table.prepare(row))
            if len(batch) >= BATCH:
                table.insert(conn, batch, schema)
                n += len(batch)
                batch = []
        table.insert(conn, batch, schema)
        n += len(batch)
    return n


def _verify_blob(conn, sha: str) -> None:
    import hashlib

    meta = conn.execute("select size_bytes, chunk_count from evidence_blobs where sha256 = %s", (sha,)).fetchone()
    if meta is None:
        raise Invalid(f"restore verification failed: evidence blob {sha} is not stored")
    h = hashlib.sha256()
    size = 0
    for seq in range(meta["chunk_count"]):
        row = conn.execute("select data from evidence_blob_chunks where sha256 = %s and seq = %s",
                           (sha, seq)).fetchone()
        if row is None:
            raise Invalid(f"restore verification failed: evidence blob {sha} is missing chunk {seq}")
        h.update(row["data"])
        size += len(row["data"])
    if h.hexdigest() != sha or size != meta["size_bytes"]:
        raise Invalid(f"restore verification failed: evidence blob {sha} does not hash to its name")


# ---- restore ---------------------------------------------------------------------------------------------------------


def restore(svc, file: Path, dry_run: bool = False, replace_project: str | None = None,
            confirm: str | None = None) -> dict:
    try:
        return _restore(svc, file, dry_run, replace_project, confirm)
    except (ValueError, TypeError, AttributeError, KeyError, RuntimeError, zipfile.BadZipFile) as exc:
        # reading the bundle failed in a way no check above anticipated (a part of the wrong type, an unhashable
        # value, an encrypted member, a JSON line that does not decode): the transaction has rolled back
        raise Invalid(f"bundle is malformed: {type(exc).__name__}: {str(exc)[:200]}") from None


def _open(file: Path) -> BundleReader:
    file = Path(file)
    if not file.is_file():
        raise NotFound(f"bundle {file} does not exist")
    try:
        return BundleReader(file)
    except (ValueError, zipfile.BadZipFile, UnicodeDecodeError) as exc:
        raise Invalid(f"{file} is not a valid Assay bundle: {exc}") from None


def _verify_parts(reader: BundleReader, file: Path) -> None:
    try:
        bad = reader.verify_parts()
    except zipfile.BadZipFile as exc:
        raise Invalid(f"{file} is damaged: {exc}") from None
    if bad:
        raise Invalid(f"bundle parts do not match the manifest: {', '.join(bad[:20])}"
                      + (f" and {len(bad) - 20} more" if len(bad) > 20 else ""))


def _checked_manifest(m: dict, target: int | None) -> tuple[dict, dict[str, str]]:
    """(the manifest with renamed tables mapped, the renames), checked. `target`: this database's schema version
    (None when the manifest's own is unusable, which _check_manifest then refuses)."""
    renames: dict[str, str] = {}
    sv = m.get("schema_version")
    if target is not None and isinstance(sv, int) and not isinstance(sv, bool) and sv <= target:
        from assay.bundle import transforms
        renames = transforms.renamed_tables(sv, target)
    m = _renamed_manifest(m, renames)
    _check_manifest(m, registry.restore_order())
    return m, renames


def _bundle_projects(bundle: _Bundle, m: dict) -> list[dict]:
    """The bundle's project rows, which must be exactly the projects its manifest lists."""
    projects = list(bundle.rows("projects"))
    if not all(isinstance(p, dict) and p.get("id") for p in projects):
        raise Invalid("a bundle project row has no id")
    listed = sorted((p["key"], p["uid"]) for p in m["projects"])
    if sorted((str(p.get("key")), str(p.get("uid"))) for p in projects) != listed:
        raise Invalid("bundle projects do not match its manifest")
    return projects


@contextmanager
def verify_and_open(conn, file: Path) -> Iterator[tuple[_Bundle, dict]]:
    """The steps restore and import share: verify the parts, map renamed tables (transforms), check the manifest and
    the schema guard. Yields (the bundle, its manifest); the bundle reads only while the block is open."""
    file = Path(file)
    with _open(file) as reader:
        _verify_parts(reader, file)
        sv = reader.manifest.get("schema_version")
        target = _schema_version(conn) if isinstance(sv, int) and not isinstance(sv, bool) else None
        m, renames = _checked_manifest(reader.manifest, target)
        _check_upgradable(m["schema_version"], target)
        yield _Bundle(reader, m["schema_version"], target, renames), m


def _restore(svc, file: Path, dry_run: bool, replace_project: str | None, confirm: str | None) -> dict:
    file = Path(file)
    reader = _open(file)
    with reader:
        _verify_parts(reader, file)
        order = registry.restore_order()
        target = None
        sv = reader.manifest.get("schema_version")
        if isinstance(sv, int) and not isinstance(sv, bool):
            with svc.db.connect() as conn:
                target = _schema_version(conn)
        m, renames = _checked_manifest(reader.manifest, target)
        try:
            with svc.db.connect() as conn:
                # REPEATABLE READ: the "other projects unchanged" check compares one snapshot, so a commit in another
                # project while this runs does not trip it. (Set before the first statement of the transaction.)
                conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
                # One transaction from the guard to the commit; no project can appear or vanish meanwhile.
                conn.execute("lock table projects in share row exclusive mode")
                # Restore writes whole projects, archived ones included (rows of an archived project, deleting a
                # replaced one): the archive and retire triggers stand aside for this transaction only.
                conn.execute("set local assay.bypass_guards = 'on'")
                target_version = _schema_version(conn)
                _check_upgradable(m["schema_version"], target_version)
                bundle = _Bundle(reader, m["schema_version"], target_version, renames)
                projects = _bundle_projects(bundle, m)
                replaced = _guard(conn, m["projects"], replace_project, confirm)
                remap, create, matched = _match_users(conn, list(bundle.rows("users")))
                result = {
                    "projects": m["projects"], "counts": m["counts"], "blobs": m["blobs"]["count"],
                    "users": {"matched": matched, "created": len(create)},
                    "replaced": replaced["key"] if replaced else None,
                    "replaced_by_key_only": replaced["by_key_only"] if replaced else None,
                    "schema_version": m["schema_version"], "dry_run": dry_run,
                    # what the bundle left out, as the backup counted it
                    "omitted_refs": m.get("omitted_refs", {}), "omitted_rows": m.get("omitted_rows", {}),
                    "blobs_missing": m["blobs"].get("missing", 0),
                }
                if dry_run:
                    conn.rollback()
                    return result

                tables = [n for n in order if n not in _BLOB_TABLES and n != "users"]
                # other projects' rows, per table (blobs aside: bytes a restore adds can only fill a gap, never remove)
                others = [r["id"] for r in conn.execute("select id from projects where id <> all(%s::uuid[])",
                                                        ([replaced["id"]] if replaced else [],)).fetchall()]
                others_before = _project_counts(conn, others, tables)

                # 1. the replaced project goes, children first
                if replaced:
                    for name in reversed(tables):
                        conn.execute(f"delete from {_q(name)} t where {_where(conn, name)}", {"pids": [replaced["id"]]})

                # 2. users
                _create_users(conn, create)

                # 3. rows, parents first
                fks = conn.execute(_FK_SQL).fetchall()
                inserted: dict[str, int] = {}
                for name in tables:
                    inserted[name] = _insert_table(conn, bundle, _Table(conn, name, fks, remap))

                # 4. evidence bytes, streamed from the bundle
                shas = sorted(n[len("blobs/"):] for n in m["parts"] if n.startswith("blobs/"))
                for sha in shas:
                    with reader.blob(sha) as src:
                        blobs.put(conn, sha, src)

                # 5. verification
                pids = [_uuid_str(p["id"], "project id") for p in projects]
                after = _project_counts(conn, pids, tables)
                wrong = [f"{t} (bundle {m['counts'].get(t, 0)}, read {inserted[t]}, restored {after[t]})"
                         for t in tables if not (m["counts"].get(t, 0) == inserted[t] == after[t])]
                users_in = matched + len(create)
                if m["counts"].get("users", 0) != users_in:
                    wrong.append(f"users (bundle {m['counts'].get('users', 0)}, read {users_in})")
                if wrong:
                    raise Invalid(f"restore verification failed, nothing was restored: {'; '.join(wrong)}")
                for sha in shas:
                    _verify_blob(conn, sha)
                others_after = _project_counts(conn, others, tables)
                if others_after != others_before:
                    changed = [t for t in tables if others_after[t] != others_before[t]]
                    raise Invalid(f"restore would change other projects ({', '.join(changed)}); nothing was restored "
                                  "(concurrent activity in them is a possible cause: try again)")
                return result
        except psycopg.errors.Error as exc:
            if isinstance(exc, psycopg.OperationalError):
                raise
            # a row the database refuses (a foreign key, a constraint, a malformed value): the transaction rolled back
            msg = (exc.diag.message_primary if exc.diag else None) or str(exc)
            raise Invalid(f"restore refused by the database, nothing was restored: {msg}") from None
