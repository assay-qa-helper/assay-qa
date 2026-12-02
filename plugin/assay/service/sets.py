"""Test sets (and, later, plans): named groups of tests that are run together."""
from __future__ import annotations

from assay.errors import Invalid, NotFound
from assay.models import TestSet
from assay.service.base import ServiceBase

SET_SELECT = """select s.*, p.key as project_key, a.key as area_key, u.name as author
                from test_sets s join projects p on p.id = s.project_id join users u on u.id = s.created_by
                left join areas a on a.id = s.area_id"""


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
        if not name or not name.strip():
            raise Invalid("a set needs a name")
        with self.db.connect() as conn:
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
            s = self._set_row(conn, set_key, lock=True)
            for t in self._member_tests(conn, s, test_keys):
                conn.execute("""insert into test_set_members (set_id, test_id, added_by) values (%s,%s,%s)
                                on conflict do nothing""", (s["id"], t["id"], self.actor.id))
            return self._set_view(conn, s)

    def remove_from_set(self, set_key: str, test_keys: list[str]) -> TestSet:
        with self.db.connect() as conn:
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
                join test_versions v on v.area_ref = a.key
                  and v.version = (select max(version) from test_versions where test_id = v.test_id)
                join tests t on t.id = v.test_id
                where p.key = %s and v.status <> 'retired'
                  and not exists (select 1 from test_sets s where s.area_id = a.id and s.archived_at is null)
                order by a.seq, t.seq""", (project,)).fetchall()
        out: dict[str, dict] = {}
        for r in rows:
            out.setdefault(r["area_key"], {"area_key": r["area_key"], "name": r["name"], "test_keys": []})
            out[r["area_key"]]["test_keys"].append(r["test_key"])
        return list(out.values())
