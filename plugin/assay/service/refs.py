"""References between any two records: the `refs` table, read together with the older link tables as `refs_all`."""
from __future__ import annotations

from assay.errors import Invalid, NotFound
from assay.models import REF_KINDS, REF_RELS, RefTarget, parse_ref
from assay.service.base import KIND_TABLE, ServiceBase

# kind -> sql giving (project_id) for an id
_PROJECT_OF = {
    "session": "select project_id from sessions where id = %s",
    "question": "select project_id from questions where id = %s",
    "knowledge": "select project_id from knowledge_items where id = %s",
    "source": "select project_id from sources where id = %s",
    "test": "select project_id from tests where id = %s",
    "run": """select t.project_id from runs r join test_versions v on v.id = r.test_version_id
              join tests t on t.id = v.test_id where r.id = %s""",
    "execution": "select project_id from executions where id = %s",
    "bug": "select project_id from bugs where id = %s",
    "area": "select project_id from areas where id = %s",
    "artifact": "select project_id from artifacts where id = %s",
    "evidence": "select project_id from evidence where id = %s",
}
_KEY_TABLE = {"test": "tests", "execution": "executions", "bug": "bugs", "area": "areas", "session": "sessions",
              "artifact": "artifacts"}


class RefsMixin(ServiceBase):
    def _provenance(self, conn, project_id, agent_run_id):
        """(agent_run_id, session_id) for a record made by an agent run; (None, None) without one."""
        if not agent_run_id:
            return None, None
        rid = self._uuid(agent_run_id, "agent run id")
        row = conn.execute("select project_id, session_id from agent_runs where id = %s", (rid,)).fetchone()
        if not row:
            raise Invalid(f"agent run {rid} does not exist")
        if row["project_id"] != project_id:
            raise Invalid(f"agent run {rid} belongs to another project")
        return rid, row["session_id"]

    def _resolve_ref_key(self, conn, project_id, kind: str, key: str):
        table = _KEY_TABLE.get(kind)
        if not table:
            raise Invalid(f"a {kind} is named by its id, not a key: '{key}'")
        missing = f"{kind} {key} does not exist in this project"
        if kind in KIND_TABLE:
            return self._resolve_key(conn, kind, key, project_id, missing)["id"]
        row = conn.execute(f"select id from {table} where project_id = %s and key = %s", (project_id, key)).fetchone()
        if not row:
            raise NotFound(missing)
        return row["id"]

    def parse_ref(self, project: str, text: str) -> tuple[RefTarget, str]:
        """parse_ref with keys (ACME-T3, ACME-B2, ...) resolved in `project`."""
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            return parse_ref(text, lambda kind, key: self._resolve_ref_key(conn, pid, kind, key))

    def _check_target(self, conn, project_id, t: RefTarget) -> None:
        if t.kind not in REF_KINDS:
            raise Invalid(f"ref kind must be one of {list(REF_KINDS)}")
        row = conn.execute(_PROJECT_OF[t.kind], (self._uuid(t.id),)).fetchone()
        if not row or row["project_id"] != project_id:
            raise NotFound(f"{t.kind} {t.id} does not exist in this project")
        if t.kind == "artifact" and t.version is not None and not conn.execute(
                "select 1 from artifact_versions where artifact_id = %s and version = %s",
                (self._uuid(t.id), t.version)).fetchone():
            raise NotFound(f"artifact {t.id} has no version {t.version}")

    def _insert_ref(self, conn, project_id, from_: RefTarget, rel: str, to: RefTarget, note=None) -> dict:
        if rel not in REF_RELS:
            raise Invalid(f"ref rel must be one of {list(REF_RELS)}")
        self._check_target(conn, project_id, from_)
        self._check_target(conn, project_id, to)
        row = conn.execute("""insert into refs (project_id, from_kind, from_id, from_version, rel, to_kind, to_id,
                                                to_version, to_step, note, created_by)
                              values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning *""",
                           (project_id, from_.kind, from_.id, from_.version, rel, to.kind, to.id, to.version, to.step,
                            note, self.actor.id)).fetchone()
        return dict(row)

    def add_ref(self, project: str, from_: RefTarget, rel: str, to: RefTarget, note: str | None = None) -> dict:
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            return self._insert_ref(conn, pid, from_, rel, to, note)

    def _refs_side(self, side: str, kind: str, id) -> list[dict]:
        if kind not in REF_KINDS:
            raise Invalid(f"ref kind must be one of {list(REF_KINDS)}")
        with self.db.connect() as conn:
            rows = conn.execute(f"select * from refs_all where {side}_kind = %s and {side}_id = %s "
                                "order by origin, rel, to_kind", (kind, self._uuid(id))).fetchall()
        return [dict(r) for r in rows]

    def refs_from(self, kind: str, id) -> list[dict]:
        return self._refs_side("from", kind, id)

    def refs_to(self, kind: str, id) -> list[dict]:
        return self._refs_side("to", kind, id)

    def dangling_refs(self, project: str) -> list[dict]:
        """`refs` rows whose either end no longer exists (there is no foreign key on the polymorphic columns)."""
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            out = []
            for r in conn.execute("select * from refs where project_id = %s order by created_at", (pid,)).fetchall():
                missing = [side for side in ("from", "to")
                           if r[f"{side}_kind"] in _PROJECT_OF
                           and not conn.execute(_PROJECT_OF[r[f"{side}_kind"]], (r[f"{side}_id"],)).fetchone()]
                if missing:
                    out.append({**dict(r), "missing": missing})
            return out
