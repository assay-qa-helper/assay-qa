"""Database access: a local pgserver instance, or any Postgres via database_url."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

import psycopg
from psycopg.rows import dict_row

from assay import paths

try:
    import fcntl
except ImportError:  # Windows: no flock; concurrent first start is not serialised there
    fcntl = None
from assay.errors import Unavailable

_SETUP_HINT = "run /assay:setup"


class Database:
    def __init__(self, uri: str, password: str | None = None):
        self.uri = uri
        self._password = password

    @classmethod
    def open(cls, cfg: dict) -> "Database":
        url = cfg.get("database_url")
        if url:
            from assay import config, secrets

            # The password lives in secrets.yml, never in config.yml; without one, libpq falls back
            # to PGPASSWORD or ~/.pgpass.
            db = cls(url, secrets.provider().get(config.DB_PASSWORD_ALIAS))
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
                db = cls(srv.get_uri())
            except Exception as exc:  # pgserver raises assorted errors on startup
                raise Unavailable(f"local database could not start: {exc}; {_SETUP_HINT}") from exc
        try:
            from assay.storage import migrate

            migrate.apply(db)
        except psycopg.OperationalError as exc:
            raise Unavailable(f"database unreachable: {exc}; {_SETUP_HINT}") from exc
        return db

    @contextmanager
    def connect(self) -> Iterator[psycopg.Connection]:
        try:
            extra = {"password": self._password} if self._password else {}
            conn = psycopg.connect(self.uri, row_factory=dict_row, **extra)
        except psycopg.OperationalError as exc:
            raise Unavailable(f"database unreachable: {exc}; {_SETUP_HINT}") from exc
        with conn:
            yield conn
