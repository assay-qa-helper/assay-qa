from __future__ import annotations

import re

from psycopg.types.json import Jsonb

from assay.errors import Conflict, Invalid
from assay.models import Project
from assay.service.base import ServiceBase

KEY_RE = re.compile(r"^[A-Z][A-Z0-9]{1,15}$")


def _project(row) -> Project:
    return Project(row["id"], row["key"], row["name"], row["settings"], row["settings_version"])


class ProjectsMixin(ServiceBase):
    def create_project(self, key: str, name: str, settings: dict) -> Project:
        if not KEY_RE.match(key or ""):
            raise Invalid("project key must be 2-16 characters: an upper-case letter, then upper-case letters or digits")
        with self.db.connect() as conn:
            if conn.execute("select 1 from projects where key = %s", (key,)).fetchone():
                raise Conflict(f"project '{key}' already exists")
            row = conn.execute("insert into projects (key, name, settings) values (%s, %s, %s) returning *",
                               (key, name, Jsonb(settings or {}))).fetchone()
        return _project(row)

    def get_project(self, key: str) -> Project:
        with self.db.connect() as conn:
            return _project(self._project_row(conn, key))

    def list_projects(self) -> list[Project]:
        with self.db.connect() as conn:
            return [_project(r) for r in conn.execute("select * from projects order by key")]

    def update_project_settings(self, key: str, base_version: int, settings: dict) -> Project:
        with self.db.connect() as conn:
            row = conn.execute("select * from projects where key = %s for update", (key,)).fetchone()
            if not row:
                self._project_row(conn, key)
            if row["settings_version"] != base_version:
                raise Conflict(f"project '{key}' settings changed since version {base_version}",
                               current=_project(row).to_dict())
            row = conn.execute("""update projects set settings = %s, settings_version = settings_version + 1
                                  where id = %s returning *""", (Jsonb(settings), row["id"])).fetchone()
        return _project(row)
