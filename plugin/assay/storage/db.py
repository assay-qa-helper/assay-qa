"""Database access: a local pgserver instance, or any Postgres via database_url."""
from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator

import psycopg
from psycopg.rows import dict_row

from assay import paths

try:
    import fcntl
except ImportError:  # Windows: no flock; concurrent first start is not serialised there
    fcntl = None
from assay.errors import Invalid, SchemaMismatch, Unavailable

_SETUP_HINT = "run /assay:setup"
_GUARD_STATES = {"AY001", "AY002"}  # project archived, knowledge item retired


def upgrade_file():
    """Written when an open migrated a remote database from an older version, so the announcement reaches the user
    even when the migrating process was the background bootstrap (whose output only goes to the setup log)."""
    return paths.home() / "state" / "db-upgraded"


def upgrade_message(old: int, new: int) -> str:
    return (f"upgraded the shared Assay database from version {old} to {new}; "
            "teammates on older Assay must update the plugin")


def _record_upgrade(old: int, new: int) -> None:
    import json

    try:
        f = upgrade_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"from": old, "to": new}), encoding="utf-8")
    except OSError:  # the in-process notice still announces it
        pass


def pop_upgrade() -> tuple[int, int] | None:
    """(from, to) of a recorded upgrade, deleting the record; None when there is none (or it is unreadable). Not
    while the setup runs: its output only reaches the setup log, so the record waits for the next session or command."""
    import json

    from assay import plugin_config

    f = upgrade_file()
    if not f.exists() or plugin_config.setup_running():
        return None
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        found = (int(data["from"]), int(data["to"]))
    except (OSError, ValueError, KeyError, TypeError):
        found = None
    f.unlink(missing_ok=True)
    return found


class Database:
    def __init__(self, uri: str, password: str | None = None, budget_ms: int | None = None,
                 connect_timeout: int | None = None):
        self.uri = uri
        self.connect_timeout = connect_timeout  # seconds; for validation connections, without the statement budget
        self._password = password
        # An optional time budget for callers that must never hang (the hook's phase rail): a connect timeout and
        # transaction-local statement and lock timeouts. None (the default) changes nothing. The budget applies to each
        # connection and each statement separately, not to a whole hook call; the gated hook path reuses the gate
        # check's own (unbudgeted) backend for the rail instead.
        self.budget_ms = budget_ms

    upgraded_from: int | None = None  # set when this open migrated a remote database from an older version

    @staticmethod
    def update_hint() -> str:
        if os.environ.get("ASSAY_CI") == "1":  # in CI the Assay version is the action ref, not an installed plugin
            return ("In the workflow, update the Assay action ref "
                    "(uses: assay-qa-helper/assay-qa/.github/actions/pr-check@<newer ref>).")
        return "Update the plugin: /plugin marketplace update, then /plugin update assay@assay."

    def _refuse_newer(self) -> int:
        """Return the database's version; raise SchemaMismatch when it is newer than this Assay. Never migrates."""
        from assay import __version__
        from assay.storage import migrate

        try:
            have, known = migrate.db_version(self), migrate.bundled_version()
        except psycopg.Error as exc:  # e.g. the statement budget ran out
            raise Unavailable(f"database unreachable: {exc}; {_SETUP_HINT}") from exc
        if have > known:
            raise SchemaMismatch(f"The Assay database is at version {have}; this Assay ({__version__}) "
                                 f"knows up to {known}. " + self.update_hint(), have, known)
        return have

    def _refuse_newer_budgeted(self) -> None:
        """The version check for budgeted opens: only a newer database is an error here. An unreachable one is left to
        the caller's own queries (it fails open), as a budgeted open never connected before."""
        try:
            self._refuse_newer()
        except SchemaMismatch:
            raise
        except Unavailable:
            pass

    @classmethod
    def open(cls, cfg: dict, budget_ms: int | None = None, migrate_remote: bool | None = None) -> "Database":
        url = cfg.get("database_url")
        if url:
            from assay import config, secrets

            # The password lives in secrets.yml, never in config.yml; without one, libpq falls back
            # to PGPASSWORD or ~/.pgpass.
            db = cls(url, secrets.provider().get(config.DB_PASSWORD_ALIAS), budget_ms)
            if not budget_ms:
                from assay.storage import migrate

                if migrate_remote is None:
                    migrate_remote = os.environ.get("ASSAY_CI") != "1"
                try:
                    have = db._refuse_newer()
                    known = migrate.bundled_version()
                    if have < known:
                        if not migrate_remote:
                            raise SchemaMismatch(f"Assay database is version {have}, this CI run expects {known}",
                                                 have, known)
                        migrate.apply(db)
                        if have:
                            db.upgraded_from = have
                            _record_upgrade(have, known)
                except psycopg.OperationalError as exc:
                    raise Unavailable(f"database unreachable: {exc}; {_SETUP_HINT}") from exc
                return db
        elif budget_ms:
            # A budgeted caller (the hook's phase rail) never starts the server or waits on pg.lock: it attaches to a
            # server that is already running, else it gives up.
            try:
                from pgserver.utils import PostmasterInfo

                info = PostmasterInfo.read_from_pgdata(paths.pg_dir())
                if info is None or not info.is_running():
                    raise RuntimeError("the local database is not running")
                db = cls(info.get_uri(), None, budget_ms)
            except Exception as exc:
                raise Unavailable(f"local database is not running: {exc}; {_SETUP_HINT}") from exc
            db._refuse_newer_budgeted()
            return db  # and it never migrates
        else:
            try:
                import pgserver

                pg = paths.pg_dir()
                pg.parent.mkdir(parents=True, exist_ok=True)
                # cleanup_mode=None keeps the server running so later commands attach to it.
                # pgserver's initdb/start is not safe when two processes race on a fresh
                # directory, so starting is serialised with a lock file next to it.
                with open(pg.parent / "pg.lock", "w") as lock:
                    if fcntl:
                        fcntl.flock(lock, fcntl.LOCK_EX)
                    srv = pgserver.get_server(pg, cleanup_mode=None)
                db = cls(srv.get_uri(), None, budget_ms)
            except Exception as exc:  # pgserver raises assorted errors on startup
                raise Unavailable(f"local database could not start: {exc}; {_SETUP_HINT}") from exc
        if budget_ms:
            db._refuse_newer_budgeted()
            return db  # a budgeted caller never migrates (an old schema makes its queries fail, and it fails open)
        try:
            from assay.storage import migrate

            db._refuse_newer()  # a newer local database (an older Assay reinstalled) is refused, never migrated
            migrate.apply(db)
        except psycopg.OperationalError as exc:
            raise Unavailable(f"database unreachable: {exc}; {_SETUP_HINT}") from exc
        return db

    @contextmanager
    def connect(self) -> Iterator[psycopg.Connection]:
        try:
            extra = {"password": self._password} if self._password else {}
            if self.budget_ms:
                extra["connect_timeout"] = max(1, -(-self.budget_ms // 1000))
            elif self.connect_timeout:
                extra["connect_timeout"] = self.connect_timeout
            conn = psycopg.connect(self.uri, row_factory=dict_row, **extra)
        except psycopg.OperationalError as exc:
            raise Unavailable(f"database unreachable: {exc}; {_SETUP_HINT}") from exc
        try:
            # A session-level bypass (PGOPTIONS, a role setting) must not reach the guards; only restore's SET LOCAL
            # inside its own transaction may. Autocommit, so the reset is not inside the caller's transaction.
            conn.autocommit = True
            conn.execute("select set_config('assay.bypass_guards', '', false)")
            conn.autocommit = False
            with conn:
                if self.budget_ms:
                    conn.execute("select set_config('statement_timeout', %s, true), "
                                 "set_config('lock_timeout', %s, true)", (str(self.budget_ms), str(self.budget_ms)))
                yield conn
        except psycopg.Error as exc:
            # the archive and retire triggers (migration 0032) refuse writes with their own SQLSTATEs and messages
            if exc.sqlstate in _GUARD_STATES:
                raise Invalid(str(exc.diag.message_primary)) from None
            raise
