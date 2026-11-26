"""Feature areas: named parts of the app that group knowledge, frontier entries, tests and explorations."""
from __future__ import annotations

from psycopg.types.json import Jsonb

from assay.errors import Conflict, Invalid, NotFound
from assay.models import Area
from assay.service.base import ServiceBase

AREA_STATUSES = ("proposed", "confirmed", "retired")
ACTION_POLICIES = ("look", "submit_safe", "all")

AREA_SELECT = """select r.*, a.key, p.key as project_key, pa.key as parent_key, u.name as author
                 from area_revisions r join areas a on a.id = r.area_id join projects p on p.id = a.project_id
                 left join areas pa on pa.id = r.parent_area_id join users u on u.id = r.author_id"""
LATEST = " and r.version = (select max(version) from area_revisions where area_id = r.area_id)"


def _area(r) -> Area:
    return Area(r["area_id"], r["key"], r["project_key"], r["version"], r["name"], r["description"],
                r["parent_key"], r["status"], r["action_policy"], list(r["exclusions"] or []), r["author"],
                r["created_at"])


class AreasMixin(ServiceBase):
    def _area_row(self, conn, key: str, lock: bool = False):
        area = conn.execute("select * from areas where key = %s" + (" for update" if lock else ""), (key,)).fetchone()
        if not area:
            raise NotFound(f"area {key} does not exist")
        row = conn.execute(AREA_SELECT + " where r.area_id = %s" + LATEST, (area["id"],)).fetchone()
        return area, row

    def _parent_id(self, conn, project_id, parent: str | None):
        if not parent:
            return None
        row = conn.execute("select id, project_id from areas where key = %s", (parent,)).fetchone()
        if not row:
            raise NotFound(f"parent area {parent} does not exist")
        if row["project_id"] != project_id:
            raise Invalid(f"parent area {parent} belongs to another project")
        return row["id"]

    def _insert_area_revision(self, conn, area_id, version, name, description, parent_id, status, policy, exclusions):
        if not name or not name.strip():
            raise Invalid("an area needs a name")
        if status not in AREA_STATUSES:
            raise Invalid(f"area status must be one of {list(AREA_STATUSES)}")
        if policy not in ACTION_POLICIES:
            raise Invalid(f"action policy must be one of {list(ACTION_POLICIES)}")
        conn.execute("""insert into area_revisions (area_id, version, name, description, parent_area_id, status,
                                                    action_policy, exclusions, author_id)
                        values (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                     (area_id, version, name.strip(), description or "", parent_id, status, policy,
                      Jsonb(list(exclusions or [])), self.actor.id))
        return _area(conn.execute(AREA_SELECT + " where r.area_id = %s and r.version = %s", (area_id, version)).fetchone())

    def propose_area(self, project: str, name: str, description: str = "", parent: str | None = None) -> Area:
        with self.db.connect() as conn:
            p = self._project_row(conn, project)
            parent_id = self._parent_id(conn, p["id"], parent)
            conn.execute("select id from projects where id = %s for update", (p["id"],))
            seq = conn.execute("select coalesce(max(seq), 0) + 1 as n from areas where project_id = %s",
                               (p["id"],)).fetchone()["n"]
            aid = conn.execute("insert into areas (project_id, key, seq) values (%s,%s,%s) returning id",
                               (p["id"], f"{project}-A{seq}", seq)).fetchone()["id"]
            return self._insert_area_revision(conn, aid, 1, name, description, parent_id, "proposed", "look", [])

    def revise_area(self, key: str, base_version: int, *, name=None, description=None, parent=None, status=None,
                    exclusions=None, action_policy=None) -> Area:
        with self.db.connect() as conn:
            area, cur = self._area_row(conn, key, lock=True)
            current = _area(cur)
            if current.version != base_version:
                raise Conflict(f"area {key} is at version {current.version}, not {base_version}",
                               current=current.to_dict())
            parent_id = cur["parent_area_id"] if parent is None else self._parent_id(conn, area["project_id"], parent)
            content_changed = ((name is not None and name.strip() != current.name)
                               or (description is not None and description != current.description)
                               or parent_id != cur["parent_area_id"])
            if status is None:
                # Changing what an area is withdraws its confirmation: only the user re-confirms it.
                status = "proposed" if content_changed and current.status == "confirmed" else current.status
            return self._insert_area_revision(
                conn, area["id"], current.version + 1,
                current.name if name is None else name,
                current.description if description is None else description,
                parent_id, status,
                current.action_policy if action_policy is None else action_policy,
                current.exclusions if exclusions is None else exclusions)

    def confirm_area(self, key: str, base_version: int) -> Area:
        return self.revise_area(key, base_version, status="confirmed")

    def set_area_action_policy(self, key: str, base_version: int, policy: str) -> Area:
        """A user decision: recorded as an approval with the user's name."""
        if policy not in ACTION_POLICIES:
            raise Invalid(f"action policy must be one of {list(ACTION_POLICIES)}")
        area = self.revise_area(key, base_version, action_policy=policy)
        with self.db.connect() as conn:
            conn.execute("""insert into approvals (subject_kind, subject_id, approver_id, note)
                            values ('area_action_policy', %s, %s, %s)""", (area.id, self.actor.id, policy))
        return area

    def get_area(self, key: str) -> Area:
        with self.db.connect() as conn:
            return _area(self._area_row(conn, key)[1])

    def list_areas(self, project: str, status: str | None = None) -> list[Area]:
        with self.db.connect() as conn:
            rows = conn.execute(AREA_SELECT + " where p.key = %s" + LATEST + " order by r.area_id", (project,)).fetchall()
        areas = sorted((_area(r) for r in rows), key=lambda a: int(a.key.rsplit("-A", 1)[1]))
        return [a for a in areas if status is None or a.status == status]

    def find_area(self, project: str, name: str) -> Area | None:
        wanted = (name or "").strip().lower()
        return next((a for a in self.list_areas(project) if a.name.lower() == wanted), None)
