"""Feature areas: named parts of the app that group knowledge, frontier entries, tests and explorations."""
from __future__ import annotations

from dataclasses import replace

from psycopg.types.json import Jsonb

from assay.errors import Conflict, Invalid, NotFound
from assay.models import Area, AreaSuggestion
from assay.service.base import ServiceBase

AREA_STATUSES = ("proposed", "confirmed", "retired")
ACTION_POLICIES = ("look", "submit_safe", "all")

AREA_SELECT = """select r.*, a.key, p.key as project_key, pa.key as parent_key, ma.key as merged_key,
                        u.name as author
                 from area_revisions r join areas a on a.id = r.area_id join projects p on p.id = a.project_id
                 left join areas pa on pa.id = r.parent_area_id left join areas ma on ma.id = r.merged_into_area_id
                 join users u on u.id = r.author_id"""
LATEST = " and r.version = (select max(version) from area_revisions where area_id = r.area_id)"


def _area(r) -> Area:
    return Area(r["area_id"], r["key"], r["project_key"], r["version"], r["name"], r["description"],
                r["parent_key"], r["status"], r["action_policy"], list(r["exclusions"] or []), r["author"],
                r["created_at"], r["merged_key"], note=r.get("note"))


SUGGESTION_SELECT = """select s.*, p.key as project_key, t.key as test_key, a.key as area_key, cu.name as creator,
                               du.name as decider
                        from area_suggestions s join projects p on p.id = s.project_id join tests t on t.id = s.test_id
                        left join areas a on a.id = s.area_id join users cu on cu.id = s.created_by
                        left join users du on du.id = s.decided_by"""
SUGGESTION_STATUSES = ("open", "accepted", "dismissed")


def _suggestion(r) -> AreaSuggestion:
    return AreaSuggestion(r["id"], r["project_key"], r["test_key"], r["area_key"], r["new_name"], r["reason"],
                          r["status"], r["creator"], r["created_at"], r["decider"], r["decided_at"], r["decision_note"])


class AreasMixin(ServiceBase):
    def _area_row(self, conn, key: str, lock: bool = False):
        area = self._resolve_key(conn, "area", key, missing=f"area {key} does not exist", lock=lock)
        row = conn.execute(AREA_SELECT + " where r.area_id = %s" + LATEST, (area["id"],)).fetchone()
        return area, row

    def _live_area_key(self, conn, key: str, project_id=None) -> str:
        """Follow `merged_into` from a merged area to the area that holds its content. An unknown key, or a retired
        area that was not merged, comes back unchanged for the caller to judge."""
        for _ in range(50):
            try:
                area = self._resolve_key(conn, "area", key, project_id)
            except NotFound:
                return key
            project_id = area["project_id"]  # a merged_key names an area of the same project
            cur = conn.execute(AREA_SELECT + " where r.area_id = %s" + LATEST, (area["id"],)).fetchone()
            if cur["status"] != "retired" or not cur["merged_key"]:
                return area["key"]
            key = cur["merged_key"]
        raise Invalid(f"area {key} sits in a merge chain that is too long or loops")

    def live_area_key(self, key: str) -> str:
        with self.db.connect() as conn:
            return self._live_area_key(conn, key)

    def _parent_id(self, conn, project_id, parent: str | None):
        """The id of a live parent area. A merged parent resolves to its target; a retired one is refused."""
        if not parent:
            return None
        parent = self._live_area_key(conn, parent, project_id)
        row = self._resolve_in_project(conn, "area", parent, project_id, f"parent area {parent} does not exist",
                                       f"parent area {parent} belongs to another project")
        parent = row["key"]
        self._refuse_retired(conn, parent, "parent area")
        return row["id"]

    def _refuse_retired(self, conn, key: str, what: str = "area"):
        """A retired area is history: it takes no decisions, no sub-areas and no new tests."""
        if self._area_row(conn, key)[1]["status"] == "retired":
            raise Invalid(f"{what} {key} is retired")

    def _insert_area_revision(self, conn, area_id, version, name, description, parent_id, status, policy, exclusions,
                              merged_into=None, note=None):
        if not name or not name.strip():
            raise Invalid("an area needs a name")
        if status not in AREA_STATUSES:
            raise Invalid(f"area status must be one of {list(AREA_STATUSES)}")
        if policy not in ACTION_POLICIES:
            raise Invalid(f"action policy must be one of {list(ACTION_POLICIES)}")
        conn.execute("""insert into area_revisions (area_id, version, name, description, parent_area_id, status,
                                                    action_policy, exclusions, author_id, merged_into_area_id, note)
                        values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                     (area_id, version, name.strip(), description or "", parent_id, status, policy,
                      Jsonb(list(exclusions or [])), self.actor.id, merged_into, note))
        return _area(conn.execute(AREA_SELECT + " where r.area_id = %s and r.version = %s", (area_id, version)).fetchone())

    def _live_areas_named(self, conn, project_id, name: str) -> list[dict]:
        """The live (not retired) areas whose current name is `name`, ignoring case and outer spaces:
        [{id, key, parent_area_id}] in key order."""
        return conn.execute("""select a.id, a.key, r.parent_area_id from area_revisions r join areas a on a.id = r.area_id
                               where a.project_id = %s and r.status <> 'retired'
                                 and lower(btrim(r.name)) = lower(btrim(%s))""" + LATEST + " order by a.seq",
                            (project_id, name or "")).fetchall()

    def _check_name_free(self, conn, project_id, name: str, parent_id, area_id=None) -> None:
        """An area name is used once among live areas under the same parent (Conflict names the area holding it)."""
        taken = [r for r in self._live_areas_named(conn, project_id, name)
                 if r["parent_area_id"] == parent_id and r["id"] != area_id]
        if taken:
            raise Conflict(f"area {taken[0]['key']} is already named {name.strip()!r} here; use it, or merge into it")

    def _propose_area(self, conn, project: str, name: str, description: str = "", parent: str | None = None,
                      status: str = "proposed", note: str | None = None) -> Area:
        p = self._project_row(conn, project)
        parent_id = self._parent_id(conn, p["id"], parent)
        # The project lock also serialises the name check: two concurrent creates of one name make one area.
        conn.execute("select id from projects where id = %s for update", (p["id"],))
        self._check_name_free(conn, p["id"], name, parent_id)
        seq = conn.execute("select coalesce(max(seq), 0) + 1 as n from areas where project_id = %s",
                           (p["id"],)).fetchone()["n"]
        aid = conn.execute("insert into areas (project_id, key, seq) values (%s,%s,%s) returning id",
                           (p["id"], f"{project}-A{seq}", seq)).fetchone()["id"]
        return self._insert_area_revision(conn, aid, 1, name, description, parent_id, status, "look", [], note=note)

    def propose_area(self, project: str, name: str, description: str = "", parent: str | None = None) -> Area:
        with self.db.connect() as conn:
            return self._propose_area(conn, project, name, description, parent)

    def create_area(self, project: str, name: str, description: str = "", parent: str | None = None,
                    note: str | None = None) -> Area:
        """An area the user creates themselves is their decision: confirmed at once (main session or UI only)."""
        with self.db.connect() as conn:
            return self._propose_area(conn, project, name, description, parent, status="confirmed", note=note)

    def revise_area(self, key: str, base_version: int, *, name=None, description=None, parent=None, status=None,
                    exclusions=None, action_policy=None, note=None) -> Area:
        """The next revision of an area. `parent=None` keeps the parent; `parent=""` moves the area to the top level.
        `note` says where a user decision was made (the UI records "via: ui")."""
        if exclusions is not None and (not isinstance(exclusions, (list, tuple))
                                       or not all(isinstance(x, str) and x.strip() for x in exclusions)):
            raise Invalid("exclusions are a list of non-empty texts")
        with self.db.connect() as conn:
            area, cur = self._area_row(conn, key, lock=True)
            current = _area(cur)
            if current.version != base_version:
                raise Conflict(f"area {key} is at version {current.version}, not {base_version}",
                               current=current.to_dict())
            if current.status == "retired":
                into = f" (merged into {current.merged_into})" if current.merged_into else ""
                raise Invalid(f"area {key} is retired{into}; it takes no more changes")
            parent_id = cur["parent_area_id"] if parent is None else self._parent_id(conn, area["project_id"], parent)
            if parent_id != cur["parent_area_id"]:
                self._check_not_below(conn, area["id"], parent_id, key)
            if (name is not None and name.strip().lower() != current.name.strip().lower()) \
                    or parent_id != cur["parent_area_id"]:
                conn.execute("select id from projects where id = %s for update", (area["project_id"],))
                self._check_name_free(conn, area["project_id"], current.name if name is None else name,
                                      parent_id, area["id"])
            # Only the user revises an area (main session or UI), so a rename or move keeps its status.
            if status is None:
                status = current.status
            out = self._insert_area_revision(
                conn, area["id"], current.version + 1,
                current.name if name is None else name,
                current.description if description is None else description,
                parent_id, status,
                current.action_policy if action_policy is None else action_policy,
                current.exclusions if exclusions is None else [x.strip() for x in exclusions],
                cur["merged_into_area_id"], note)
            if exclusions is not None:
                self._mark_excluded(conn, area["id"], current.project_key, out.exclusions)
            return out

    def _check_not_below(self, conn, area_id, parent_id, key):
        """An area cannot sit under itself or under one of its own sub-areas."""
        node = parent_id
        for _ in range(1000):
            if node is None:
                return
            if node == area_id:
                raise Invalid(f"area {key} cannot move under itself or one of its sub-areas")
            node = conn.execute(AREA_SELECT + " where r.area_id = %s" + LATEST, (node,)).fetchone()["parent_area_id"]
        raise Invalid(f"area {key} sits in a parent chain that is too long or loops")

    def confirm_area(self, key: str, base_version: int, note: str | None = None) -> Area:
        return self.revise_area(key, base_version, status="confirmed", note=note)

    def set_area_action_policy(self, key: str, base_version: int, policy: str, note: str | None = None) -> Area:
        """A user decision: recorded as an approval with the user's name."""
        if policy not in ACTION_POLICIES:
            raise Invalid(f"action policy must be one of {list(ACTION_POLICIES)}")
        area = self.revise_area(key, base_version, action_policy=policy, note=note)
        with self.db.connect() as conn:
            conn.execute("""insert into approvals (subject_kind, subject_id, approver_id, note)
                            values ('area_action_policy', %s, %s, %s)""", (area.id, self.actor.id, policy))
        return area

    def get_area(self, key: str) -> Area:
        with self.db.connect() as conn:
            return _area(self._area_row(conn, key)[1])

    def list_areas(self, project: str, status: str | None = None, include_retired: bool = False) -> list[Area]:
        """Areas in key order with `test_count`; retired ones only when asked for (or when filtering on retired)."""
        with self.db.connect() as conn:
            rows = conn.execute(AREA_SELECT + " where p.key = %s" + LATEST + " order by r.area_id", (project,)).fetchall()
            counts = {r["area_id"]: r["n"] for r in conn.execute(
                """select ta.area_id, count(*) as n from test_areas ta join areas a on a.id = ta.area_id
                   join projects p on p.id = a.project_id where p.key = %s group by ta.area_id""", (project,))}
        areas = sorted((replace(_area(r), test_count=counts.get(r["area_id"], 0)) for r in rows),
                       key=lambda a: int(a.key.rsplit("-A", 1)[1]))
        show_retired = include_retired or status == "retired"
        return [a for a in areas if (status is None or a.status == status) and (show_retired or a.status != "retired")]

    def find_area(self, project: str, name: str) -> Area | None:
        wanted = (name or "").strip().lower()
        return next((a for a in self.list_areas(project) if a.name.lower() == wanted), None)

    # ---- retire and merge: organising an existing map; main session or UI only ----

    def retire_area(self, key: str, base_version: int) -> Area:
        with self.db.connect() as conn:
            area, cur = self._area_row(conn, key, lock=True)
            self._check_base(key, cur, base_version)
            if cur["status"] == "retired":
                raise Invalid(f"area {key} is already retired")
            live = [r["key"] for r in self._child_rows(conn, area["id"]) if r["status"] != "retired"]
            if live:
                raise Invalid(f"area {key} still has child areas ({', '.join(live)}); retire or merge them first")
            return self._revision_like(conn, area["id"], cur, status="retired")

    def _check_base(self, key, cur, base_version):
        if cur["version"] != base_version:
            raise Conflict(f"area {key} is at version {cur['version']}, not {base_version}", current=_area(cur).to_dict())

    def _child_rows(self, conn, area_id):
        return conn.execute(AREA_SELECT + " where r.parent_area_id = %s" + LATEST + " order by a.seq", (area_id,)).fetchall()

    def _revision_like(self, conn, area_id, cur, **changes) -> Area:
        """The next revision of an area with only `changes` different (status, parent_area_id, merged_into,
        action_policy, exclusions, note)."""
        return self._insert_area_revision(
            conn, area_id, cur["version"] + 1, cur["name"], cur["description"],
            changes.get("parent_area_id", cur["parent_area_id"]), changes.get("status", cur["status"]),
            changes.get("action_policy", cur["action_policy"]), changes.get("exclusions", cur["exclusions"]),
            changes.get("merged_into", cur["merged_into_area_id"]), changes.get("note"))

    def merge_area(self, key: str, into: str, base_version: int) -> Area:
        """Move everything an area holds into another area of the same project and retire it, in one transaction."""
        with self.db.connect() as conn:
            if key == into:
                raise Invalid("an area cannot be merged into itself")
            src, scur = self._area_row(conn, key, lock=True)
            dst, dcur = self._area_row(conn, into, lock=True)
            self._check_base(key, scur, base_version)
            if scur["status"] == "retired":
                raise Invalid(f"area {key} is already retired")
            if src["project_id"] != dst["project_id"]:
                raise Invalid(f"area {into} belongs to another project")
            if dcur["status"] == "retired":
                raise Invalid(f"area {into} is retired; merge into a live area")
            try:  # the target may not sit below the source
                self._check_not_below(conn, src["id"], dst["id"], key)
            except Invalid:
                raise Invalid(f"area {into} is inside {key}; it cannot take {key} in") from None
            for t in conn.execute("""select t.key from test_areas ta join tests t on t.id = ta.test_id
                                     where ta.area_id = %s order by t.seq""", (src["id"],)).fetchall():
                self._move_test_area(conn, t["key"], key, into)
            conn.execute("update knowledge_items set area_id = %s where area_id = %s", (dst["id"], src["id"]))
            conn.execute("update frontier_entries set area_id = %s where area_id = %s", (dst["id"], src["id"]))
            conn.execute("update test_sets set area_id = %s where area_id = %s", (dst["id"], src["id"]))
            conn.execute("update anomalies set area_id = %s where area_id = %s", (dst["id"], src["id"]))
            # Merging never loosens safety: the target keeps every exclusion of both and the stricter policy.
            exclusions = list(dict.fromkeys([*(dcur["exclusions"] or []), *(scur["exclusions"] or [])]))
            policy = min(dcur["action_policy"], scur["action_policy"], key=ACTION_POLICIES.index)
            if exclusions != list(dcur["exclusions"] or []) or policy != dcur["action_policy"]:
                self._revision_like(conn, dst["id"], dcur, exclusions=exclusions, action_policy=policy,
                                    note=f"merge of {key}: its exclusions and the stricter policy kept")
            self._mark_excluded(conn, dst["id"], _area(dcur).project_key, exclusions)
            # A running exploration scoped to the source follows its entries to the target.
            conn.execute("""update explorations e set area_ids = (
                                select coalesce(jsonb_agg(x order by o), '[]'::jsonb) from (
                                  select distinct on (x) x, o from (
                                    select case when v = %s then %s else v end as x, o
                                    from jsonb_array_elements_text(e.area_ids) with ordinality as t(v, o)) m
                                  order by x, o) d)
                            where e.project_id = %s and e.status <> 'finished' and e.area_ids ? %s""",
                         (str(src["id"]), str(dst["id"]), src["project_id"], str(src["id"])))
            # Children keep their status: merging is the user's decision, so it does not withdraw their confirmation.
            for child in self._child_rows(conn, src["id"]):
                self._revision_like(conn, child["area_id"], child, parent_area_id=dst["id"])
            return self._revision_like(conn, src["id"], scur, status="retired", merged_into=dst["id"])

    # ---- suggestions: anyone may suggest; accepting or dismissing is a main-session or UI decision ----

    def suggest_area(self, test_key: str, area: str | None, new_name: str | None, reason: str) -> AreaSuggestion:
        new_name = (new_name or "").strip() or None
        if bool(area) == bool(new_name):
            raise Invalid("name exactly one of an existing area or a new area name")
        if not (reason or "").strip():
            raise Invalid("a suggestion needs a reason")
        with self.db.connect() as conn:
            t = self._resolve_key(conn, "test", test_key, missing=f"test {test_key} does not exist")
            area_id = None
            if area:
                area_id = self._project_areas(conn, t["project_id"], [area])[area]
                row = self._area_row(conn, area)[1]
                if row["status"] == "retired" and not row["merged_into_area_id"]:
                    raise Invalid(f"area {area} is retired")
            else:
                # A "new" name that one live area already has is a suggestion for that area.
                named = self._live_areas_named(conn, t["project_id"], new_name)
                if len(named) == 1:
                    area_id, new_name = named[0]["id"], None
            dup = conn.execute("""select s.id from area_suggestions s where s.test_id = %s and s.status = 'open'
                                  and (s.area_id = %s or (s.area_id is null and lower(s.new_name) = lower(%s)))""",
                               (t["id"], area_id, new_name)).fetchone()
            if dup:
                return _suggestion(conn.execute(SUGGESTION_SELECT + " where s.id = %s", (dup["id"],)).fetchone())
            sid = conn.execute("""insert into area_suggestions (project_id, test_id, area_id, new_name, reason, created_by)
                                  values (%s,%s,%s,%s,%s,%s) returning id""",
                               (t["project_id"], t["id"], area_id, new_name, reason.strip(), self.actor.id)).fetchone()["id"]
            return _suggestion(conn.execute(SUGGESTION_SELECT + " where s.id = %s", (sid,)).fetchone())

    def list_area_suggestions(self, project: str, status: str | None = "open") -> list[AreaSuggestion]:
        if status not in (None, "all", *SUGGESTION_STATUSES):
            raise Invalid(f"suggestion status must be one of {[*SUGGESTION_STATUSES, 'all']}")
        with self.db.connect() as conn:
            self._project_row(conn, project)
            rows = conn.execute(SUGGESTION_SELECT + " where p.key = %s" + ("" if status in (None, "all") else " and s.status = %s")
                                + " order by s.created_at, s.id",
                                (project,) if status in (None, "all") else (project, status)).fetchall()
        return [_suggestion(r) for r in rows]

    def _open_suggestion(self, conn, sid):
        row = conn.execute("select * from area_suggestions where id = %s for update", (self._uuid(sid, "suggestion id"),)).fetchone()
        if not row:
            raise NotFound(f"area suggestion {sid} does not exist")
        if row["status"] != "open":
            raise Invalid(f"area suggestion {sid} is already {row['status']}")
        return row

    def _decide_suggestion(self, conn, row, status, note) -> AreaSuggestion:
        conn.execute("""update area_suggestions set status = %s, decided_by = %s, decided_at = now(), decision_note = %s
                        where id = %s""", (status, self.actor.id, note, row["id"]))
        return _suggestion(conn.execute(SUGGESTION_SELECT + " where s.id = %s", (row["id"],)).fetchone())

    def accept_area_suggestion(self, suggestion_id, note: str | None = None) -> AreaSuggestion:
        with self.db.connect() as conn:
            row = self._open_suggestion(conn, suggestion_id)
            test = conn.execute("select key from tests where id = %s", (row["test_id"],)).fetchone()["key"]
            if row["area_id"]:
                key = conn.execute("select key from areas where id = %s", (row["area_id"],)).fetchone()["key"]
                key = self._live_area_key(conn, key)
                if self._area_row(conn, key)[1]["status"] == "retired":
                    raise Invalid(f"area {key} is retired and was not merged into another")
            else:
                # Several tests may suggest one new name: the first accept creates the area, the rest land in it.
                conn.execute("select id from projects where id = %s for update", (row["project_id"],))
                named = self._live_areas_named(conn, row["project_id"], row["new_name"])
                top = [r for r in named if r["parent_area_id"] is None]
                if top or len(named) == 1:
                    key = (top or named)[0]["key"]
                elif named:
                    raise Invalid(f"several areas are named {row['new_name']!r} "
                                  f"({', '.join(r['key'] for r in named)}); suggest one of them by key")
                else:
                    project = conn.execute("select key from projects where id = %s",
                                           (row["project_id"],)).fetchone()["key"]
                    key = self._propose_area(conn, project, row["new_name"]).key
            self._add_test_areas(conn, test, [key])
            return self._decide_suggestion(conn, row, "accepted", note)

    def dismiss_area_suggestion(self, suggestion_id, note: str | None = None) -> AreaSuggestion:
        with self.db.connect() as conn:
            return self._decide_suggestion(conn, self._open_suggestion(conn, suggestion_id), "dismissed", note)
