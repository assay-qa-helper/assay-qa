"""Shared plumbing for the service mixins."""
from __future__ import annotations

from uuid import UUID

from assay.errors import Invalid, NotFound
from assay.models import User
from assay.storage.db import Database

# Key kind -> table. The kinds are the ones `key_aliases.kind` allows.
KIND_TABLE: dict[str, str] = {
    "test": "tests", "area": "areas", "execution": "executions", "test_set": "test_sets",
    "test_plan": "test_plans", "bug": "bugs", "trial_round": "trial_rounds", "session": "sessions",
    "anomaly": "anomalies",
    "artifact": "artifacts",  # an imported artifact's old key resolves through its alias (refs, text links)
}


def resolve_key_row(conn, kind: str, key: str, project_id: UUID | None = None,
                    missing: str | None = None, lock: bool = False) -> tuple[dict, bool]:
    """The row of `KIND_TABLE[kind]` that `key` names, and whether it was found through `key_aliases`.

    Keys carry their project prefix. With `project_id`: an exact match in that project, else its `key_aliases`
    entry. Without one, the first of these that has a hit (more than one hit within it is ambiguous): an exact match
    in a live project, an alias in a live project, an exact match in an archived project (so a merged-away
    project's old keys follow their aliases). Else NotFound. `missing` replaces the default NotFound message;
    `lock` selects the row `for update`."""
    table = KIND_TABLE[kind]
    suffix = " for update" if lock else ""
    if project_id is None:
        live = " and project_id in (select id from projects where archived_at is null)"
        archived = " and project_id in (select id from projects where archived_at is not null)"
        args = [key]
    else:
        live = archived = " and project_id = %s"
        args = [key, project_id]

    def exact(scope):
        rows = conn.execute(f"select * from {table} where key = %s{scope} limit 2{suffix}", args).fetchall()
        if len(rows) > 1:
            raise Invalid(f"ambiguous key {key}: it exists in more than one project; pass --project")
        return rows[0] if rows else None

    row = exact(live)
    if row:
        return row, False
    aliases = conn.execute(f"select project_id, new_key from key_aliases where kind = %s and old_key = %s{live} "
                           "limit 2", [kind, *args]).fetchall()
    if len(aliases) > 1:
        raise Invalid(f"ambiguous key {key}: it is an old key in more than one project; pass --project")
    if aliases:
        row = conn.execute(f"select * from {table} where project_id = %s and key = %s{suffix}",
                           (aliases[0]["project_id"], aliases[0]["new_key"])).fetchone()
        if row:
            return row, True
    row = exact(archived) if project_id is None else None
    if row:
        return row, False
    raise NotFound(missing or f"{kind.replace('_', ' ')} '{key}' not found")


class ServiceBase:
    def __init__(self, db: Database, actor: User):
        self.db = db
        self.actor = actor
        self.alias_hits: list[tuple[str, str]] = []  # (old key, new key) for every key resolved through an alias

    @staticmethod
    def _uuid(value, what: str = "id") -> UUID:
        try:
            return value if isinstance(value, UUID) else UUID(str(value))
        except ValueError as exc:
            raise Invalid(f"{what} '{value}' is not a valid id") from exc

    @staticmethod
    def _project_row(conn, key: str, lock: bool = False) -> dict:
        row = conn.execute("select * from projects where key = %s" + (" for update" if lock else ""), (key,)).fetchone()
        if not row:
            raise NotFound(f"project '{key}' does not exist; create it with: assay project create {key} --name ...")
        return row

    def _resolve_in_project(self, conn, kind: str, key: str, project_id: UUID, missing: str, elsewhere: str) -> dict:
        """`_resolve_key` inside one project; a key that only exists in another project is refused with `elsewhere`."""
        try:
            return self._resolve_key(conn, kind, key, project_id, missing)
        except NotFound:
            try:
                self._resolve_key(conn, kind, key)
            except NotFound:
                raise NotFound(missing) from None
            raise Invalid(elsewhere) from None

    def _resolve_key(self, conn, kind: str, key: str, project_id: UUID | None = None,
                     missing: str | None = None, lock: bool = False) -> dict:
        """The row `key` names (see `resolve_key_row`); an alias hit is recorded in `self.alias_hits`."""
        row, via_alias = resolve_key_row(conn, kind, key, project_id, missing, lock)
        if via_alias and (key, row["key"]) not in self.alias_hits:
            self.alias_hits.append((key, row["key"]))
        return row

    def _area_filter_key(self, conn, project_id: UUID, area: str | None) -> str | None:
        """The key an area filter (`list_tests(area=)` and the like) compares with: an old area key (folded or
        renumbered by an import) becomes the area's current key. `none`, an unknown key, or no filter stay as given."""
        if not area or area == "none":
            return area
        try:
            return self._resolve_key(conn, "area", area, project_id)["key"]
        except NotFound:
            return area
