"""Which database Assay uses: status, and switching between local and a remote Postgres.

Mode is `remote` when `database_url` is set, else `local`. Switching validates the target first, never moves data and
never falls back to the other database; `database_previous` remembers the previous setting (a URL, or "local")."""
from __future__ import annotations

import psycopg

from assay import config
from assay.errors import Invalid, Unavailable
from assay.storage import migrate
from assay.storage.db import Database

# PostgreSQL 14 (server_version_num): the floor for gen_random_uuid() in core, DISTINCT ON and the JSON functions in use.
MIN_SERVER_VERSION = 140000
PREVIOUS_PASSWORD_ALIAS = "database-previous-password"


def redact(uri: str | None) -> str:
    """user@host:port/db, never a password."""
    if not uri:
        return "local"
    try:
        p = psycopg.conninfo.conninfo_to_dict(uri)
    except Exception:
        return "(unparsable database url)"
    host = (p.get("host") or "localhost").split(",")[0]
    if host.startswith("/"):
        host = "localhost"  # a unix socket directory
    user = p.get("user")
    port = (p.get("port") or "5432").split(",")[0]
    return f"{user + '@' if user else ''}{host}:{port}/{p.get('dbname') or user or 'postgres'}"


def _db_status(db: Database, mode: str) -> dict:
    with db.connect() as conn:
        version = conn.execute("show server_version").fetchone()["server_version"]
        has = lambda t: conn.execute("select to_regclass(%s) as r", (t,)).fetchone()["r"] is not None  # noqa: E731
        schema = conn.execute("select coalesce(max(version), 0) as v from schema_migrations").fetchone()["v"] \
            if has("schema_migrations") else 0
        projects = conn.execute("select count(*) as n from projects").fetchone()["n"] if has("projects") else 0
        size = conn.execute("select pg_database_size(current_database()) as n").fetchone()["n"]
        blob = conn.execute("select coalesce(sum(size_bytes), 0)::bigint as n from evidence_blobs").fetchone()["n"] \
            if has("evidence_blobs") else 0
    return {"mode": mode, "url": redact(db.uri), "server_version": version, "schema_version": int(schema),
            "latest_schema": migrate._migrations()[-1][0], "projects": int(projects), "size_bytes": int(size),
            "blob_bytes": int(blob)}


def status(cfg: dict) -> dict:
    return _db_status(Database.open(cfg), "remote" if cfg.get("database_url") else "local")


def _stored_password() -> str | None:
    from assay import secrets

    return secrets.provider().get(config.DB_PASSWORD_ALIAS)


def _check(db: Database, mode: str) -> dict:
    """The checks a target must pass; raises Invalid naming the failing one. No migration, nothing left behind."""
    try:
        conn_cm = db.connect()
        conn = conn_cm.__enter__()
    except Unavailable as exc:
        raise Invalid(f"check 'connect' failed for {redact(db.uri)}: {exc}") from exc
    try:
        try:
            num = int(conn.execute("select current_setting('server_version_num') as v").fetchone()["v"])
            if num < MIN_SERVER_VERSION:
                raise Invalid(f"check 'server version' failed: PostgreSQL {num} is older than the required "
                              f"{MIN_SERVER_VERSION} (PostgreSQL {MIN_SERVER_VERSION // 10000})")
            has = conn.execute("select to_regclass('schema_migrations') as r").fetchone()["r"] is not None
            newest = conn.execute("select coalesce(max(version), 0) as v from schema_migrations").fetchone()["v"] \
                if has else 0
            latest = migrate._migrations()[-1][0]
            if newest > latest:
                raise Invalid(f"check 'schema version' failed: this database (schema {newest}) is newer than this "
                              f"Assay (schema {latest}); update Assay")
            conn.execute("create temp table assay_probe (x int)")
            conn.rollback()
        except psycopg.Error as exc:
            conn.rollback()
            raise Invalid(f"check 'create temp table' failed: {exc}") from exc
    finally:
        conn_cm.__exit__(None, None, None)
    return _db_status(db, mode)


def validate(url: str, password: str | None = None) -> dict:
    """Open the target without migrating it and check it; returns its status or raises Invalid."""
    clean, pw = config.split_database_password(url)
    return _check(Database(clean, pw or password or _stored_password()), "remote")


def _current(cfg: dict) -> str:
    return cfg.get("database_url") or "local"


def use(target: str, url: str | None = None, allow_missing_evidence: bool = False) -> dict:
    if target not in ("local", "remote", "previous"):
        raise Invalid("target must be local, remote or previous")
    cfg = config.load()
    current = _current(cfg)
    current_pw = config.stored_secret(config.DB_PASSWORD_ALIAS) if cfg.get("database_url") else None
    if target == "remote":
        if not url:
            raise Invalid("db use remote needs --url")
        new, new_pw = config.split_database_password(url)
    elif target == "local":
        new, new_pw = "local", None
    else:
        new = cfg.get("database_previous")
        if not new:
            raise Invalid("there is no previous database setting to return to")
        new_pw = config.stored_secret(PREVIOUS_PASSWORD_ALIAS) if new != "local" else None
    if new != "local":
        # Decision 8: leave the old database holding every evidence blob this machine has cached.
        from assay.backend import get_backend

        missing = get_backend(cfg).sync_evidence()["missing"]
        if missing and not allow_missing_evidence:
            lines = ", ".join(f"{m['evidence_id']} ({m['path']})" for m in missing[:10])
            raise Invalid(f"{len(missing)} evidence row(s) have no bytes in the current database or this machine's "
                          f"cache: {lines}; pass --allow-missing-evidence to switch anyway")
        after = _check_target_remote(new, new_pw)
    else:
        after = _check(Database.open({**cfg, "database_url": None}), "local")
    result_from = redact(current) if current != "local" else "local"
    if new != current:
        # every check passed: write the config
        config.set_value("database_previous", current)
        if current_pw:
            config.set_secret(PREVIOUS_PASSWORD_ALIAS, current_pw)
        else:
            config.delete_secret(PREVIOUS_PASSWORD_ALIAS)
        if new == "local":
            config.set_value("database_url", None)
        else:
            config.set_value("database_url", new)
            if new_pw:
                config.set_secret(config.DB_PASSWORD_ALIAS, new_pw)
    return {"from": result_from, "to": after}


def _check_target_remote(url: str, password: str | None) -> dict:
    return _check(Database(url, password or _stored_password()), "remote")
