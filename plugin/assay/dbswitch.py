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
CONNECT_TIMEOUT = 10  # seconds, for validation connections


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
        imported = [{"project": r["key"], "note": r["archive_note"]} for r in conn.execute(
            """select key, archive_note from projects where archived_at is not null
               and (archive_note like 'imported into %%' or archive_note like 'merged into %%') order by key""")
            ] if has("projects") else []
        size = conn.execute("select pg_database_size(current_database()) as n").fetchone()["n"]
        blob = conn.execute("select coalesce(sum(size_bytes), 0)::bigint as n from evidence_blobs").fetchone()["n"] \
            if has("evidence_blobs") else 0
    return {"mode": mode, "url": redact(db.uri), "server_version": version, "schema_version": int(schema),
            "latest_schema": migrate._migrations()[-1][0], "projects": int(projects), "size_bytes": int(size),
            "blob_bytes": int(blob), "imported": imported}


def status(cfg: dict, db: Database | None = None) -> dict:
    """The status of the configured database; with `db`, of that already-open one (the UI's own connection)."""
    if db is None:
        return _db_status(Database.open(cfg), "remote" if cfg.get("database_url") else "local")
    # The mode describes the database actually read, whatever the config says now.
    return _db_status(db, "local" if _is_local_uri(db.uri) else "remote")


def _is_local_uri(uri: str) -> bool:
    """True for the local pgserver, which listens on a unix socket only (`postgresql://…@/db?host=/socket/dir`; the
    socket directory is not always the data directory). Any URL with a network host is remote."""
    from urllib.parse import parse_qs, urlsplit

    parts = urlsplit(uri)
    host = (parse_qs(parts.query).get("host") or [""])[0]
    return not parts.hostname and host.startswith("/")


def _check(db: Database, mode: str) -> dict:
    """The checks a target must pass; raises Invalid naming the failing one. No migration, nothing left behind."""
    step = "connect"
    try:
        conn_cm = db.connect()
        conn = conn_cm.__enter__()
    except Unavailable as exc:
        raise Invalid(f"check 'connect' failed for {redact(db.uri)}: {exc}") from exc
    try:
        try:
            step = "server version"
            num = int(conn.execute("select current_setting('server_version_num') as v").fetchone()["v"])
            if num < MIN_SERVER_VERSION:
                raise Invalid(f"check 'server version' failed: PostgreSQL {num} is older than the required "
                              f"{MIN_SERVER_VERSION} (PostgreSQL {MIN_SERVER_VERSION // 10000})")
            step = "schema version"
            has = conn.execute("select to_regclass('schema_migrations') as r").fetchone()["r"] is not None
            newest = conn.execute("select coalesce(max(version), 0) as v from schema_migrations").fetchone()["v"] \
                if has else 0
            latest = migrate._migrations()[-1][0]
            if newest > latest:
                raise Invalid(f"check 'schema version' failed: this database (schema {newest}) is newer than this "
                              f"Assay (schema {latest}); update Assay")
            step = "create temp table"
            conn.execute("create temp table assay_probe (x int)")
            conn.rollback()
        except psycopg.Error as exc:
            conn.rollback()
            raise Invalid(f"check '{step}' failed: {exc}") from exc
    finally:
        conn_cm.__exit__(None, None, None)
    return _db_status(db, mode)


def validate(url: str) -> dict:
    """Open the target without migrating it and check it; returns its status or raises Invalid. The password is the
    one in the URL; without one, libpq falls back to PGPASSWORD or ~/.pgpass."""
    clean, pw = config.split_database_password(url)
    return _check(Database(clean, pw, connect_timeout=CONNECT_TIMEOUT), "remote")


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
    skipped = None
    if new != "local":
        # Decision 8: leave the old database holding every evidence blob this machine has cached.
        from assay.backend import get_backend

        try:
            missing = get_backend(cfg).sync_evidence()["missing"]
        except Unavailable as exc:
            if not allow_missing_evidence:
                raise Invalid("the current database is unreachable, so its evidence cannot be synced; run `assay db "
                              "use local` first, or pass --allow-missing-evidence to switch anyway (evidence that "
                              f"exists only in the unreachable database stays there): {exc}") from exc
            missing, skipped = [], f"the current database is unreachable: {exc}"
        if missing and not allow_missing_evidence:
            lines = ", ".join(f"{m['evidence_id']} ({m['path']})" for m in missing[:10])
            raise Invalid(f"{len(missing)} evidence row(s) have no bytes in the current database or this machine's "
                          f"cache: {lines}; pass --allow-missing-evidence to switch anyway")
        # The password follows the URL: only the one that came with the target is used to validate it.
        after = _check(Database(new, new_pw, connect_timeout=CONNECT_TIMEOUT), "remote")
    else:
        after = _check(Database.open({**cfg, "database_url": None}), "local")
    result_from = redact(current) if current != "local" else "local"
    if new != current:
        # Every check passed. Secrets go first: a crash between the writes leaves the old URL with the new password
        # (the next `db status` fails to connect and the switch can be rerun), never a new URL with the old password.
        _put_secret(PREVIOUS_PASSWORD_ALIAS, current_pw)
        _put_secret(config.DB_PASSWORD_ALIAS, new_pw)
        config.set_value("database_previous", current)
        config.set_value("database_url", None if new == "local" else new)
    elif new_pw and new_pw != current_pw:
        _put_secret(config.DB_PASSWORD_ALIAS, new_pw)  # same URL, rotated password
    result = {"from": result_from, "to": after}
    if skipped:
        result["sync_skipped"] = skipped
    # The report never fails the switch, which is already done: opening the databases is inside its guard too.
    result.update(report(_opener(new, new_pw, cfg), _opener(current, current_pw, cfg) if new != current else None,
                         cfg.get("active_project")))
    return result


# The report only reads. A local database is attached to if it is already running (a budgeted open never starts the
# server, waits on its lock or migrates), else it is reported as unreadable.
ATTACH_BUDGET_MS = 10000


def _opener(url: str, password: str | None, cfg: dict):
    if url == "local":
        return lambda: Database.open({**cfg, "database_url": None}, budget_ms=ATTACH_BUDGET_MS)
    return lambda: Database(url, password, connect_timeout=CONNECT_TIMEOUT)


def project_summaries(db: Database) -> list[dict]:
    """Every project of a database (archived ones too, marked): key, name, test and knowledge counts."""
    with db.connect() as conn:
        rows = conn.execute("""
            select p.key, p.name, p.archived_at, p.archive_note,
                   (select count(*) from tests t where t.project_id = p.id) as tests,
                   (select count(*) from knowledge_items i where i.project_id = p.id
                     and i.retired_at is null) as knowledge
            from projects p order by p.key""").fetchall()
    return [{"key": r["key"], "name": r["name"], "tests": int(r["tests"]), "knowledge": int(r["knowledge"]),
             "archived": r["archived_at"] is not None, "archive_note": r["archive_note"]} for r in rows]


def suggest_imports(here: list[dict], left: list[dict]) -> list[str]:
    """One dry-run import command per live project of the database just left: onto the project with the same key,
    else with the same name, else as a new project. Nothing is copied by suggesting."""
    live = [p for p in here if not p["archived"]]
    keys = {p["key"] for p in live}
    names = {" ".join(p["name"].lower().split()): p["key"] for p in reversed(live)}
    out = []
    for p in left:
        if p["archived"]:
            continue
        dst = p["key"] if p["key"] in keys else names.get(" ".join(p["name"].lower().split()), "new")
        out.append(f"assay import --from previous --map {p['key']}={dst} --dry-run")
    return out


def report(here_db, left_db, active_project: str | None) -> dict:
    """What the switch leaves: the projects here, the projects of the database just left, whether the active project
    exists here, and the import commands that would bring the left ones over. `here_db` and `left_db` are a Database,
    a function that opens one, or (left only) None. A left database that cannot be opened or read adds
    `left_unreadable`; nothing here ever raises."""
    out: dict = {"projects": {"here": [], "left": []}, "active_project_missing": False, "suggestions": []}
    try:
        out["projects"]["here"] = project_summaries(here_db() if callable(here_db) else here_db)
    except Exception as exc:  # noqa: BLE001 - a report must not fail a switch
        out["here_unreadable"] = str(exc)
    if active_project and "here_unreadable" not in out:
        out["active_project_missing"] = active_project not in {p["key"] for p in out["projects"]["here"]}
    if left_db is not None:
        try:
            out["projects"]["left"] = project_summaries(left_db() if callable(left_db) else left_db)
        except Exception as exc:  # noqa: BLE001
            out["left_unreadable"] = f"the database just left could not be read: {exc}"
        out["suggestions"] = suggest_imports(out["projects"]["here"], out["projects"]["left"])
    return out


def open_other(which: str) -> Database:
    """The database `db use local|previous` would switch to, opened without switching the configuration. The local
    one is opened with `Database.open`, which starts it and brings its schema up to date (migrates it); a remote
    previous database is connected to as it is (`Database(url, password)`, no migration). Refused when it is the
    database in use."""
    if which not in ("local", "previous"):
        raise Invalid("--from must be local or previous")
    cfg = config.load()
    current = _current(cfg)
    if which == "local":
        new, new_pw = "local", None
    else:
        new = cfg.get("database_previous")
        if not new:
            raise Invalid("there is no previous database setting to import from")
        new_pw = config.stored_secret(PREVIOUS_PASSWORD_ALIAS) if new != "local" else None
    if _identity(new) == _identity(current):
        raise Invalid(f"--from {which} is the current database ({redact(current)}); nothing to import from it")
    other = Database.open({**cfg, "database_url": None}) if new == "local" \
        else Database(new, new_pw, connect_timeout=CONNECT_TIMEOUT)
    mine, theirs = _db_uid_of(lambda: Database.open(cfg)), _db_uid_of(lambda: other)
    if mine and mine == theirs:
        raise Invalid(f"--from {which} is the same database as the current one (same database uid, reached as "
                      f"{redact(new)}); nothing to import from it")
    return other


_LOOPBACK = {"localhost", "127.0.0.1", "::1"}


def _identity(url: str) -> tuple:
    """(host, port, dbname, user) of a database URL; the password and the options are ignored and loopback names are
    one host."""
    if not url or url == "local":
        return ("local",)
    try:
        p = psycopg.conninfo.conninfo_to_dict(url)
    except Exception:
        return ("unparsable", url)
    host = (p.get("host") or p.get("hostaddr") or "localhost").split(",")[0].strip("[]")
    host = "localhost" if host in _LOOPBACK else host
    port = (p.get("port") or "5432").split(",")[0]
    user = p.get("user")
    return (host, port, p.get("dbname") or user or "postgres", user)


def _db_uid_of(open_db) -> str | None:
    """The database's own uid (`assay_meta.db_uid`, written by the first backup); None when it has none or the
    database cannot be read."""
    try:
        with open_db().connect() as conn:
            r = conn.execute("select value from assay_meta where key = 'db_uid'").fetchone()
        return r["value"] if r else None
    except Exception:
        return None


def _put_secret(alias: str, value: str | None) -> None:
    if value:
        config.set_secret(alias, value)
    else:
        config.delete_secret(alias)


def ui_report(cfg: dict, db: Database) -> dict:
    """The same summary `db use` printed, for the UI after it sees the database change: this UI's own database, and the
    one `database_previous` names (the one the switch left), when that is another database."""
    previous = cfg.get("database_previous")
    left = None
    if previous and _identity(previous) != _identity(_current(cfg)):
        left = _opener(previous, config.stored_secret(PREVIOUS_PASSWORD_ALIAS) if previous != "local" else None, cfg)
    return report(db, left, cfg.get("active_project"))
