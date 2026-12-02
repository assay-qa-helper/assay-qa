"""Apply numbered SQL migrations once, under an advisory lock (safe across processes)."""
from __future__ import annotations

from importlib import resources

_LOCK_ID = 7_431_002  # arbitrary, constant


def _migrations() -> list[tuple[int, str, str]]:
    files = resources.files("assay.storage").joinpath("migrations")
    out = []
    for f in files.iterdir():
        if f.name.endswith(".sql"):
            out.append((int(f.name.split("_", 1)[0]), f.name, f.read_text(encoding="utf-8")))
    return sorted(out)


def apply(db, upto: int | None = None) -> int:
    """Apply pending migrations (only those numbered <= `upto` when given); return the latest applied version."""
    with db.connect() as conn:
        conn.execute("select pg_advisory_xact_lock(%s)", (_LOCK_ID,))
        conn.execute("""create table if not exists schema_migrations (
            version integer primary key, name text not null, applied_at timestamptz not null default now())""")
        done = {r["version"] for r in conn.execute("select version from schema_migrations")}
        for version, name, sql in _migrations():
            if version not in done and (upto is None or version <= upto):
                conn.execute(sql)
                conn.execute("insert into schema_migrations (version, name) values (%s, %s)", (version, name))
        return conn.execute("select coalesce(max(version), 0) as v from schema_migrations").fetchone()["v"]
