"""Shared plumbing for the service mixins."""
from __future__ import annotations

from uuid import UUID

from assay.errors import Invalid, NotFound
from assay.models import User
from assay.storage.db import Database


class ServiceBase:
    def __init__(self, db: Database, actor: User):
        self.db = db
        self.actor = actor

    @staticmethod
    def _uuid(value, what: str = "id") -> UUID:
        try:
            return value if isinstance(value, UUID) else UUID(str(value))
        except ValueError as exc:
            raise Invalid(f"{what} '{value}' is not a valid id") from exc

    @staticmethod
    def _project_row(conn, key: str) -> dict:
        row = conn.execute("select * from projects where key = %s", (key,)).fetchone()
        if not row:
            raise NotFound(f"project '{key}' does not exist; create it with: assay project create {key} --name ...")
        return row
