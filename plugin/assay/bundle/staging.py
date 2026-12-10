"""Bundle import, step 1: stage a .assay bundle in a throwaway schema, with restore's own machinery.

`stage(conn, file)` runs inside the caller's transaction:
1. stale staging schemas (`assay_import_*` created more than an hour ago) are dropped;
2. the bundle goes through restore's shared steps (`verify_and_open`: parts against the manifest, renamed tables,
   the manifest check, the schema guard);
3. users are matched onto this database's users as restore does; the unmatched ones are created in public.users
   (a global table, without credentials);
4. the schema `assay_import_<first 12 of the bundle's sha256>` is created, holding one table per bundled registry
   table, `LIKE public.<t> INCLUDING DEFAULTS INCLUDING GENERATED`: same columns, no keys, foreign keys, unique
   constraints, checks or triggers (so the archive and retire triggers never fire there). Generated columns
   (knowledge_revisions.tsv, ...) are computed in staging exactly as in public, so later comparisons can treat
   every column alike. Sequence defaults are dropped: a staged row keeps the bundle's value and no public sequence
   moves;
5. the rows go in through restore's `_Table` / `_insert_table` (the same column checks, user remap and typed
   conversion), and the staged users table holds the target users the bundle's users became;
6. every staged table's count is checked against the manifest.

The evidence blob tables are not staged: their bytes stay in the bundle until an import applies.

The schema's creation time is its COMMENT (an ISO 8601 timestamp, the database's now()); `drop_stale` reads it, and
a staging schema without a readable one counts as stale.
"""
from __future__ import annotations

import hashlib
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

from assay.bundle.backup import _BLOB_TABLES, _q
from assay.bundle.restore import (_FK_SQL, _create_users, _insert_table, _match_users, _Table, _bundle_projects,
                                  verify_and_open)
from assay.errors import Invalid
from assay.storage import registry

PREFIX = "assay_import_"
STALE_AFTER = timedelta(hours=1)


@dataclass
class Staging:
    schema: str
    bundle_sha: str
    manifest: dict
    projects: list[dict]


def schema_name(bundle_sha: str) -> str:
    return PREFIX + bundle_sha[:12]


def _file_sha(file: Path) -> str:
    h = hashlib.sha256()
    with open(file, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _created(comment: str | None) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(comment).strip())
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def drop_stale(conn, older_than: timedelta = STALE_AFTER) -> list[str]:
    """Drop every staging schema created more than `older_than` ago (or with no readable creation time); returns
    their names, sorted."""
    rows = conn.execute(r"""select nspname, obj_description(oid, 'pg_namespace') as created, now() as now
                            from pg_namespace where nspname like 'assay\_import\_%' order by nspname""").fetchall()
    dropped = []
    for r in rows:
        created = _created(r["created"])
        if created is None or created < r["now"] - older_than:
            conn.execute(f"drop schema if exists {_q(r['nspname'])} cascade")
            dropped.append(r["nspname"])
    return dropped


def drop(conn, staging: Staging) -> None:
    if not staging.schema.startswith(PREFIX):
        raise Invalid(f"{staging.schema} is not a staging schema")
    conn.execute(f"drop schema if exists {_q(staging.schema)} cascade")


def stage(conn, file: Path) -> Staging:
    try:
        return _stage(conn, Path(file))
    except (ValueError, TypeError, AttributeError, KeyError, RuntimeError, zipfile.BadZipFile) as exc:
        raise Invalid(f"bundle is malformed: {type(exc).__name__}: {str(exc)[:200]}") from None
    except psycopg.errors.Error as exc:
        if isinstance(exc, psycopg.OperationalError):
            raise
        # a row the database refuses (a malformed value, a missing NOT NULL): the caller's transaction is aborted
        msg = (exc.diag.message_primary if exc.diag else None) or str(exc)
        raise Invalid(f"bundle refused by the database while staging: {msg}") from None


def _create_schema(conn, schema: str, tables: list[str]) -> None:
    # the same bundle staged again (a retry) replaces its earlier staging
    conn.execute(f"drop schema if exists {_q(schema)} cascade")
    conn.execute(f"create schema {_q(schema)}")
    now = conn.execute("select now() as t").fetchone()["t"]
    conn.execute(f"comment on schema {_q(schema)} is '{now.isoformat()}'")  # an ISO timestamp: no quote in it
    for name in tables:
        conn.execute(f"create table {_q(schema)}.{_q(name)} "
                     f"(like public.{_q(name)} including defaults including generated)")
    for r in conn.execute("""select table_name, column_name from information_schema.columns
                             where table_schema = %s and column_default like 'nextval(%%'""", (schema,)).fetchall():
        conn.execute(f"alter table {_q(schema)}.{_q(r['table_name'])} alter column {_q(r['column_name'])} "
                     "drop default")


def _stage(conn, file: Path) -> Staging:
    drop_stale(conn)
    with verify_and_open(conn, file) as (bundle, m):
        sha = _file_sha(file)
        schema = schema_name(sha)
        projects = _bundle_projects(bundle, m)
        remap, create, matched = _match_users(conn, list(bundle.rows("users")))
        tables = [n for n in registry.restore_order() if n not in _BLOB_TABLES]
        _create_schema(conn, schema, tables)

        # users: the unmatched ones are created here as restore creates them; staging holds the target users
        _create_users(conn, create)
        conn.execute(f"insert into {_q(schema)}.users select * from public.users where id = any(%s::uuid[])",
                     (sorted(set(remap.values())),))

        fks = conn.execute(_FK_SQL).fetchall()
        inserted = {name: _insert_table(conn, bundle, _Table(conn, name, fks, remap, schema), schema)
                    for name in tables if name != "users"}

        wrong = []
        for name in tables:
            staged = conn.execute(f"select count(*) as n from {_q(schema)}.{_q(name)}").fetchone()["n"]
            read = inserted.get(name, matched + len(create))
            # two bundle users may become the same target user: staging holds each target user once
            expect = len(set(remap.values())) if name == "users" else read
            if not (m["counts"].get(name, 0) == read and staged == expect):
                wrong.append(f"{name} (bundle {m['counts'].get(name, 0)}, read {read}, staged {staged})")
        if wrong:
            raise Invalid(f"staging verification failed: {'; '.join(wrong)}")
        return Staging(schema, sha, m, projects)
