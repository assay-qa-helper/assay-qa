"""Test sets (and, later, plans): named groups of tests that are run together."""
from __future__ import annotations

import re

from assay.errors import Invalid, NotFound
from assay.models import TestPlan, TestSet
from assay.service.base import ServiceBase
from assay.service.executions import FINAL_VERDICT, ITEM_VERDICT

SET_SELECT = """select s.*, p.key as project_key, a.key as area_key, u.name as author
                from test_sets s join projects p on p.id = s.project_id join users u on u.id = s.created_by
                left join areas a on a.id = s.area_id"""

PLAN_SELECT = """select pl.*, p.key as project_key, u.name as author
                 from test_plans pl join projects p on p.id = pl.project_id join users u on u.id = pl.created_by"""
LINK_KINDS = ("story", "bug", "other")


class SetsPlansMixin(ServiceBase):
    def _set_view(self, conn, row) -> TestSet:
        keys = [r["key"] for r in conn.execute(
            """select t.key from test_set_members m join tests t on t.id = m.test_id
               where m.set_id = %s order by t.seq""", (row["id"],))]
        return TestSet(row["key"], row["project_key"], row["name"], row["description"], row["area_key"], keys,
                       row["author"], row["created_at"], row["archived_at"] is not None)

    def _set_row(self, conn, key: str, lock: bool = False):
        row = conn.execute(SET_SELECT + " where s.key = %s" + (" for update of s" if lock else ""), (key,)).fetchone()
        if not row:
            raise NotFound(f"set {key} does not exist")
        return row

    def create_set(self, project: str, name: str, description: str = "", area: str | None = None) -> TestSet:
        with self.db.connect() as conn:
            return self._create_set(conn, project, name, description, area)

    def _create_set(self, conn, project: str, name: str, description: str = "", area: str | None = None) -> TestSet:
        if not name or not name.strip():
            raise Invalid("a set needs a name")
        p = self._project_row(conn, project)
        area_id = None
        if area:
            a = conn.execute("select id, project_id from areas where key = %s", (area,)).fetchone()
            if not a:
                raise NotFound(f"area {area} does not exist")
            if a["project_id"] != p["id"]:
                raise Invalid(f"area {area} belongs to another project")
            area_id = a["id"]
        conn.execute("select id from projects where id = %s for update", (p["id"],))
        seq = conn.execute("select coalesce(max(seq), 0) + 1 as n from test_sets where project_id = %s",
                           (p["id"],)).fetchone()["n"]
        conn.execute("""insert into test_sets (project_id, key, seq, name, description, area_id, created_by)
                        values (%s,%s,%s,%s,%s,%s,%s)""",
                     (p["id"], f"{project}-S{seq}", seq, name.strip(), description or "", area_id, self.actor.id))
        return self._set_view(conn, self._set_row(conn, f"{project}-S{seq}"))

    def rename_set(self, key: str, name: str, description: str | None = None) -> TestSet:
        if not name or not name.strip():
            raise Invalid("a set needs a name")
        with self.db.connect() as conn:
            s = self._set_row(conn, key, lock=True)
            conn.execute("update test_sets set name = %s, description = %s where id = %s",
                         (name.strip(), s["description"] if description is None else description, s["id"]))
            return self._set_view(conn, self._set_row(conn, key))

    def _member_tests(self, conn, s, test_keys: list[str]) -> list[dict]:
        """Resolve the tests, checking all of them before anything is changed."""
        rows = []
        for key in dict.fromkeys(test_keys):
            t = conn.execute("select id, key, project_id from tests where key = %s", (key,)).fetchone()
            if not t:
                raise NotFound(f"test {key} does not exist")
            if t["project_id"] != s["project_id"]:
                raise Invalid(f"test {key} belongs to another project than set {s['key']}")
            rows.append(t)
        return rows

    def add_to_set(self, set_key: str, test_keys: list[str]) -> TestSet:
        with self.db.connect() as conn:
            return self._add_to_set(conn, set_key, test_keys)

    def _add_to_set(self, conn, set_key: str, test_keys: list[str]):
        """The write, on the caller's connection, so a bulk action can run it inside its own transaction."""
        s = self._set_row(conn, set_key, lock=True)
        for t in self._member_tests(conn, s, test_keys):
            conn.execute("""insert into test_set_members (set_id, test_id, added_by) values (%s,%s,%s)
                            on conflict do nothing""", (s["id"], t["id"], self.actor.id))
        return self._set_view(conn, s)

    def remove_from_set(self, set_key: str, test_keys: list[str]) -> TestSet:
        with self.db.connect() as conn:
            return self._remove_from_set(conn, set_key, test_keys)

    def _remove_from_set(self, conn, set_key: str, test_keys: list[str]):
        """The write, on the caller's connection, so a bulk action can run it inside its own transaction."""
        s = self._set_row(conn, set_key, lock=True)
        tests = self._member_tests(conn, s, test_keys)
        members = {r["test_id"] for r in conn.execute("select test_id from test_set_members where set_id = %s",
                                                       (s["id"],))}
        for t in tests:
            if t["id"] not in members:
                raise Invalid(f"{t['key']} is not in set {set_key}")
        for t in tests:
            conn.execute("delete from test_set_members where set_id = %s and test_id = %s", (s["id"], t["id"]))
        return self._set_view(conn, s)

    def get_set(self, key: str) -> TestSet:
        with self.db.connect() as conn:
            return self._set_view(conn, self._set_row(conn, key))

    def list_sets(self, project: str, area: str | None = None) -> list[TestSet]:
        with self.db.connect() as conn:
            self._project_row(conn, project)
            rows = conn.execute(SET_SELECT + """ where p.key = %s and s.archived_at is null
                                                and (%s::text is null or a.key = %s) order by s.seq""",
                                (project, area, area)).fetchall()
            return [self._set_view(conn, r) for r in rows]

    def archive_set(self, key: str) -> TestSet:
        with self.db.connect() as conn:
            s = self._set_row(conn, key, lock=True)
            conn.execute("update test_sets set archived_at = coalesce(archived_at, now()) where id = %s", (s["id"],))
            return self._set_view(conn, self._set_row(conn, key))

    def suggest_sets(self, project: str) -> list[dict]:
        """One proposed set per area that has live tests and no unarchived set. Proposals only: nothing is created."""
        with self.db.connect() as conn:
            self._project_row(conn, project)
            rows = conn.execute("""
                select a.key as area_key, a.seq, r.name, t.key as test_key, t.seq as test_seq
                from areas a join projects p on p.id = a.project_id
                join area_revisions r on r.area_id = a.id
                  and r.version = (select max(version) from area_revisions where area_id = a.id)
                join test_areas ta on ta.area_id = a.id
                join tests t on t.id = ta.test_id
                join test_versions v on v.test_id = t.id
                  and v.version = (select max(version) from test_versions where test_id = t.id)
                where p.key = %s and v.status <> 'retired'
                  and not exists (select 1 from test_sets s where s.area_id = a.id and s.archived_at is null)
                order by a.seq, t.seq""", (project,)).fetchall()
        out: dict[str, dict] = {}
        for r in rows:
            out.setdefault(r["area_key"], {"area_key": r["area_key"], "name": r["name"], "test_keys": []})
            out[r["area_key"]]["test_keys"].append(r["test_key"])
        return list(out.values())

    def create_suggested_sets(self, project: str, area_keys: list[str]) -> list[TestSet]:
        """Create the suggested set of each named area, with its suggested tests, in one transaction. An area
        without a current suggestion (no live tests, or a set already) is refused and nothing is created."""
        if not isinstance(area_keys, list) or not area_keys or not all(isinstance(k, str) for k in area_keys):
            raise Invalid("name at least one area key")
        suggestions = {s["area_key"]: s for s in self.suggest_sets(project)}
        for key in area_keys:
            if key not in suggestions:
                raise Invalid(f"area {key} has no suggested set (no live tests, or it already has a set)")
        with self.db.connect() as conn:
            out = []
            for key in dict.fromkeys(area_keys):
                s = suggestions[key]
                created = self._create_set(conn, project, s["name"], "", key)
                self._add_to_set(conn, created.key, s["test_keys"])
                out.append(self._set_view(conn, self._set_row(conn, created.key)))
            return out

    # ---- plans ----

    def _plan_view(self, conn, row) -> TestPlan:
        entries = [{"kind": "test", "key": r["key"]} for r in conn.execute(
            """select t.key from test_plan_entries e join tests t on t.id = e.ref_id
               where e.plan_id = %s order by e.position""", (row["id"],))]
        links = [{"key": r["tracker_key"], "kind": r["kind"]} for r in conn.execute(
            "select tracker_key, kind from test_plan_links where plan_id = %s order by tracker_key", (row["id"],))]
        return TestPlan(row["key"], row["project_key"], row["name"], row["description"], entries, links,
                        row["author"], row["created_at"], row["archived_at"] is not None)

    def _plan_row(self, conn, key: str, lock: bool = False):
        row = conn.execute(PLAN_SELECT + " where pl.key = %s" + (" for update of pl" if lock else ""),
                           (key,)).fetchone()
        if not row:
            raise NotFound(f"plan {key} does not exist")
        return row

    def create_plan(self, project: str, name: str, description: str = "",
                    links: list[tuple[str, str]] = ()) -> TestPlan:
        if not name or not name.strip():
            raise Invalid("a plan needs a name")
        for _, kind in links:
            if kind not in LINK_KINDS:
                raise Invalid(f"link kind must be one of {', '.join(LINK_KINDS)}, not {kind}")
        with self.db.connect() as conn:
            p = self._project_row(conn, project)
            conn.execute("select id from projects where id = %s for update", (p["id"],))
            seq = conn.execute("select coalesce(max(seq), 0) + 1 as n from test_plans where project_id = %s",
                               (p["id"],)).fetchone()["n"]
            plan_id = conn.execute("""insert into test_plans (project_id, key, seq, name, description, created_by)
                                      values (%s,%s,%s,%s,%s,%s) returning id""",
                                   (p["id"], f"{project}-P{seq}", seq, name.strip(), description or "",
                                    self.actor.id)).fetchone()["id"]
            for key, kind in links:
                conn.execute("""insert into test_plan_links (plan_id, tracker_key, kind) values (%s,%s,%s)
                                on conflict (plan_id, tracker_key) do update set kind = excluded.kind""",
                             (plan_id, key, kind))
            return self._plan_view(conn, self._plan_row(conn, f"{project}-P{seq}"))

    def rename_plan(self, key: str, name: str, description: str | None = None) -> TestPlan:
        if not name or not name.strip():
            raise Invalid("a plan needs a name")
        with self.db.connect() as conn:
            plan = self._plan_row(conn, key, lock=True)
            conn.execute("update test_plans set name = %s, description = %s where id = %s",
                         (name.strip(), plan["description"] if description is None else description, plan["id"]))
            return self._plan_view(conn, self._plan_row(conn, key))

    def _plan_refs(self, conn, plan, keys: list[str], allow_sets: bool = True) -> list[dict]:
        """Resolve test keys (and, when allowed, set keys, expanded to their current members in member order) to
        test rows, checking all of them before anything is changed."""
        out = []
        pattern = re.compile(rf"^{re.escape(plan['project_key'])}-([TS])\d+$")
        for key in dict.fromkeys(keys):
            m = pattern.match(key)
            if not m:
                raise Invalid(f"{key} is not a test or set of project {plan['project_key']}")
            if m.group(1) == "S":
                if not allow_sets:
                    raise Invalid(f"{key} is a set: plans hold tests; remove the tests")
                row = conn.execute("select id, key from test_sets where key = %s", (key,)).fetchone()
                if not row:
                    raise NotFound(f"set {key} does not exist")
                out.extend(conn.execute("""select t.id, t.key from test_set_members m join tests t on t.id = m.test_id
                                           where m.set_id = %s order by t.seq""", (row["id"],)).fetchall())
            else:
                row = conn.execute("select id, key from tests where key = %s", (key,)).fetchone()
                if not row:
                    raise NotFound(f"test {key} does not exist")
                out.append(row)
        return out

    def add_to_plan(self, plan_key: str, keys: list[str]) -> TestPlan:
        """Add tests; a set key is copied in as its current members. Tests already in the plan are skipped."""
        with self.db.connect() as conn:
            return self._add_to_plan(conn, plan_key, keys)

    def _add_to_plan(self, conn, plan_key: str, keys: list[str]):
        """The write, on the caller's connection, so a bulk action can run it inside its own transaction."""
        plan = self._plan_row(conn, plan_key, lock=True)
        for row in self._plan_refs(conn, plan, keys):
            pos = conn.execute("select coalesce(max(position), 0) + 1 as n from test_plan_entries where plan_id = %s",
                               (plan["id"],)).fetchone()["n"]
            conn.execute("""insert into test_plan_entries (plan_id, kind, ref_id, position, added_by)
                            values (%s,'test',%s,%s,%s) on conflict do nothing""",
                         (plan["id"], row["id"], pos, self.actor.id))
        return self._plan_view(conn, plan)

    def remove_from_plan(self, plan_key: str, keys: list[str]) -> TestPlan:
        with self.db.connect() as conn:
            return self._remove_from_plan(conn, plan_key, keys)

    def _remove_from_plan(self, conn, plan_key: str, keys: list[str]):
        """The write, on the caller's connection, so a bulk action can run it inside its own transaction."""
        plan = self._plan_row(conn, plan_key, lock=True)
        refs = self._plan_refs(conn, plan, keys, allow_sets=False)
        present = {r["ref_id"] for r in conn.execute(
            "select ref_id from test_plan_entries where plan_id = %s", (plan["id"],))}
        for row in refs:
            if row["id"] not in present:
                raise Invalid(f"{row['key']} is not in plan {plan_key}")
        for row in refs:
            conn.execute("delete from test_plan_entries where plan_id = %s and ref_id = %s",
                         (plan["id"], row["id"]))
        return self._plan_view(conn, plan)

    def link_plan(self, plan_key: str, tracker_key: str, kind: str = "story") -> TestPlan:
        if kind not in LINK_KINDS:
            raise Invalid(f"link kind must be one of {', '.join(LINK_KINDS)}, not {kind}")
        with self.db.connect() as conn:
            plan = self._plan_row(conn, plan_key, lock=True)
            conn.execute("""insert into test_plan_links (plan_id, tracker_key, kind) values (%s,%s,%s)
                            on conflict (plan_id, tracker_key) do update set kind = excluded.kind""",
                         (plan["id"], tracker_key, kind))
            return self._plan_view(conn, plan)

    def unlink_plan(self, plan_key: str, tracker_key: str) -> TestPlan:
        with self.db.connect() as conn:
            plan = self._plan_row(conn, plan_key, lock=True)
            gone = conn.execute("delete from test_plan_links where plan_id = %s and tracker_key = %s returning 1",
                                (plan["id"], tracker_key)).fetchone()
            if not gone:
                raise Invalid(f"{tracker_key} is not linked to plan {plan_key}")
            return self._plan_view(conn, plan)

    def get_plan(self, key: str) -> TestPlan:
        with self.db.connect() as conn:
            return self._plan_view(conn, self._plan_row(conn, key))

    def list_plans(self, project: str) -> list[TestPlan]:
        with self.db.connect() as conn:
            self._project_row(conn, project)
            rows = conn.execute(PLAN_SELECT + " where p.key = %s and pl.archived_at is null order by pl.seq",
                                (project,)).fetchall()
            return [self._plan_view(conn, r) for r in rows]

    def archive_plan(self, key: str) -> TestPlan:
        with self.db.connect() as conn:
            plan = self._plan_row(conn, key, lock=True)
            conn.execute("update test_plans set archived_at = coalesce(archived_at, now()) where id = %s",
                         (plan["id"],))
            return self._plan_view(conn, self._plan_row(conn, key))

    @staticmethod
    def _plan_test_rows(conn, plan_id) -> list[dict]:
        """The plan's tests in order ({test_id, test_key})."""
        return conn.execute(
            """select t.id as test_id, t.key as test_key from test_plan_entries e join tests t on t.id = e.ref_id
               where e.plan_id = %s order by e.position""", (plan_id,)).fetchall()

    def plan_tests(self, plan_key: str) -> list[str]:
        """The plan's test keys in plan order."""
        with self.db.connect() as conn:
            plan = self._plan_row(conn, plan_key)
            return [r["test_key"] for r in self._plan_test_rows(conn, plan["id"])]

    # ---- where a plan stands ----
    # A round of a plan is a top-level execution linked to it through execution_plans, with its sub-executions.

    def plan_standing(self, plan_key: str) -> list[dict]:
        """Per test of the plan: its final verdict in the latest round that had it from this plan, otherwise not_run."""
        with self.db.connect() as conn:
            plan = self._plan_row(conn, plan_key)
            latest = {r["test_id"]: r for r in conn.execute(
                f"""select distinct on (i.test_id) i.test_id, e.key as execution, {FINAL_VERDICT} as verdict
                    from execution_items i join executions e on e.id = i.execution_id
                    join execution_plans x on x.execution_id = e.id
                    where x.plan_id = %s and e.parent_execution_id is null and i.from_plan_id = x.plan_id
                    order by i.test_id, e.created_at desc, e.seq desc""", (plan["id"],))}
            return [{"test_key": t["test_key"],
                     "verdict": latest[t["test_id"]]["verdict"] if t["test_id"] in latest else "not_run",
                     "execution": latest[t["test_id"]]["execution"] if t["test_id"] in latest else None}
                    for t in self._plan_test_rows(conn, plan["id"])]

    def plan_history(self, plan_key: str) -> list[dict]:
        """The plan's rounds, newest first, each with the tests that came from the plan and their first and final
        verdicts."""
        with self.db.connect() as conn:
            plan = self._plan_row(conn, plan_key)
            rounds = conn.execute("""select e.id, e.key, e.created_at from executions e
                                     join execution_plans x on x.execution_id = e.id
                                     where x.plan_id = %s and e.parent_execution_id is null
                                     order by e.created_at desc, e.seq desc""", (plan["id"],)).fetchall()
            return [{"execution": r["key"], "created_at": r["created_at"],
                     "items": [dict(i) for i in conn.execute(
                         f"""select t.key as test_key, {ITEM_VERDICT} as first_verdict, {FINAL_VERDICT} as final_verdict
                             from execution_items i join tests t on t.id = i.test_id
                             where i.execution_id = %s and i.from_plan_id = %s order by i.position""",
                         (r["id"], plan["id"]))]}
                    for r in rounds]
