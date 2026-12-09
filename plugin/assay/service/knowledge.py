from __future__ import annotations

from psycopg.types.json import Jsonb

from assay.errors import Conflict, Invalid, NotFound
from assay.models import Citation, KnowledgeRevision
from assay.service.base import ServiceBase

KNOWLEDGE_TYPES = ("heuristic", "flow", "locator", "check", "test_data", "environment", "help_doc", "domain_rule",
                   "page", "role", "entity")
# App-map types carry a small structured part next to the free-text body.
CONTROL_KINDS = ("choice", "dropdown", "toggle", "input", "editable_section", "switch", "button", "link", "list", "other")
STRUCTURED_KEYS = {"page": {"how_to_reach", "main_elements", "controls"}, "role": {"can", "cannot"},
                   "entity": {"states", "transitions"}}
STATUSES = ("proposed", "confirmed", "disputed")

REV_SELECT = """select r.*, i.type, p.key as project_key, u.name as author, a.key as area_key,
                       du.name as decided_by_name, s.key as session_key, ar.agent as agent_name,
                       sr.version as supersedes_version
                from knowledge_revisions r join knowledge_items i on i.id = r.item_id
                join projects p on p.id = i.project_id join users u on u.id = r.author_id
                left join areas a on a.id = i.area_id
                left join users du on du.id = r.decided_by
                left join sessions s on s.id = r.session_id
                left join agent_runs ar on ar.id = r.agent_run_id
                left join knowledge_revisions sr on sr.id = r.supersedes"""


def knowledge_label(status: str, basis: str | None, unresolved: bool = False, planned_for: str | None = None,
                    pending: bool = False) -> str:
    """The user-facing label of a revision."""
    if planned_for and pending:
        return f"Approved, planned for {planned_for}" if status == "confirmed" else f"Planned for {planned_for}"
    if unresolved:
        return "Unresolved"
    if status == "confirmed":
        return "Confirmed"
    if status == "disputed":
        return "Disputed"
    return {"inferred": "Assumption", "observed": "Observation"}.get(basis, "Proposed")


def _check_structured(type: str, structured) -> dict:
    structured = dict(structured or {})
    if not structured:
        return {}
    allowed = STRUCTURED_KEYS.get(type)
    if allowed is None:
        raise Invalid(f"only {', '.join(STRUCTURED_KEYS)} knowledge has a structured part")
    unknown = set(structured) - allowed
    if unknown:
        raise Invalid(f"unknown structured key(s) for {type}: {', '.join(sorted(unknown))}; allowed: {', '.join(sorted(allowed))}")
    if "controls" in structured:
        _check_controls(structured["controls"])
    return structured


def _check_controls(controls) -> None:
    """A page's control inventory: [{name, kind, options?, effects?}] — every interactive thing on the page."""
    if not isinstance(controls, list):
        raise Invalid("controls must be a list of {name, kind, options, effects}")
    for c in controls:
        if not isinstance(c, dict) or not str(c.get("name") or "").strip():
            raise Invalid("every entry in controls needs a name")
        if c.get("kind") not in CONTROL_KINDS:
            raise Invalid(f"control '{c.get('name')}': kind must be one of {list(CONTROL_KINDS)}")
        options = c.get("options", [])
        if not isinstance(options, list) or not all(isinstance(o, str) and o.strip() for o in options):
            raise Invalid(f"control '{c['name']}': options must be a list of option labels")
        unknown = set(c) - {"name", "kind", "options", "effects", "notes"}
        if unknown:
            raise Invalid(f"control '{c['name']}': unknown field(s) {', '.join(sorted(unknown))}")


class KnowledgeMixin(ServiceBase):
    def _revision(self, conn, row) -> KnowledgeRevision:
        cites = [Citation(c["source_id"], c["quote"]) for c in
                 conn.execute("select source_id, quote from citations where revision_id = %s order by ctid", (row["id"],))]
        return KnowledgeRevision(row["id"], row["item_id"], row["project_key"], row["type"], row["version"],
                                 row["title"], row["body"], row["status"], cites, row["author"], row["created_at"],
                                 dict(row.get("structured") or {}), row.get("area_key"), row.get("note"),
                                 row.get("basis"), bool(row.get("pending")), row.get("decided_by_name"),
                                 row.get("decided_at"), row.get("decision_note"), row.get("session_key"),
                                 row.get("agent_name"), row.get("supersedes_version"), row.get("planned_for"),
                                 row.get("planned_when"), row.get("planned_flag"), bool(row.get("planned_removal")))

    def _check_citations(self, conn, project_id, citations: list[Citation]) -> None:
        for c in citations:
            sid = self._uuid(c.source_id, "source id")
            src = conn.execute("select project_id, content from sources where id = %s", (sid,)).fetchone()
            if not src:
                raise Invalid(f"cited source {sid} does not exist")
            if src["project_id"] != project_id:
                raise Invalid(f"cited source {sid} belongs to another project")
            if not c.quote or c.quote not in src["content"]:
                raise Invalid(f"quote not found in source {sid}; cite the exact text")

    def _insert_revision(self, conn, item_id, version, title, body, status, citations, supersedes=None, structured=None,
                         note=None, agent_run_id=None):
        if status not in STATUSES:
            raise Invalid(f"status must be one of {list(STATUSES)}")
        if not title or body is None:
            raise Invalid("knowledge needs a title and a body")
        run_id, session_id = self._provenance(
            conn, conn.execute("select project_id from knowledge_items where id = %s", (item_id,)).fetchone()["project_id"],
            agent_run_id)
        rid = conn.execute("""insert into knowledge_revisions (item_id, version, title, body, status, author_id, supersedes,
                                                                structured, note, session_id, agent_run_id)
                              values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
                           (item_id, version, title, body, status, self.actor.id, supersedes,
                            Jsonb(structured or {}), note, session_id, run_id)).fetchone()["id"]
        for c in citations:
            conn.execute("insert into citations (revision_id, source_id, quote) values (%s,%s,%s)",
                         (rid, self._uuid(c.source_id), c.quote))
        return self._revision(conn, conn.execute(REV_SELECT + " where r.id = %s", (rid,)).fetchone())

    def _area_id(self, conn, project_id, area: str | None):
        if not area:
            return None
        area = self._live_area_key(conn, area)  # a merged area's content lives in its target
        row = conn.execute("select id, project_id from areas where key = %s", (area,)).fetchone()
        if not row:
            raise NotFound(f"area {area} does not exist")
        if row["project_id"] != project_id:
            raise Invalid(f"area {area} belongs to another project")
        return row["id"]

    def propose_knowledge(self, project: str, type: str, title: str, body: str,
                          citations: list[Citation], area: str | None = None,
                          structured: dict | None = None, agent_run_id=None) -> KnowledgeRevision:
        if type not in KNOWLEDGE_TYPES:
            raise Invalid(f"knowledge type must be one of {list(KNOWLEDGE_TYPES)}")
        structured = _check_structured(type, structured)
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            self._check_citations(conn, pid, citations)
            area_id = self._area_id(conn, pid, area)
            item_id = conn.execute("insert into knowledge_items (project_id, type, area_id) values (%s,%s,%s) returning id",
                                   (pid, type, area_id)).fetchone()["id"]
            return self._insert_revision(conn, item_id, 1, title, body, "proposed", citations, structured=structured,
                                         agent_run_id=agent_run_id)

    def revise_knowledge(self, item_id, base_version: int, *, title=None, body=None, status=None,
                         citations=None, structured=None, area=None, note=None,
                         agent_run_id=None) -> KnowledgeRevision:
        iid = self._uuid(item_id, "knowledge item id")
        with self.db.connect() as conn:
            item = conn.execute("select * from knowledge_items where id = %s for update", (iid,)).fetchone()
            if not item:
                raise NotFound(f"knowledge item {iid} does not exist")
            cur = conn.execute(REV_SELECT + " where r.item_id = %s order by r.version desc limit 1", (iid,)).fetchone()
            current = self._revision(conn, cur)
            if current.version != base_version:
                raise Conflict(f"knowledge item {iid} is at version {current.version}, not {base_version}",
                               current=current.to_dict())
            new_cites = current.citations if citations is None else list(citations)
            if citations is not None:
                self._check_citations(conn, item["project_id"], new_cites)
            new_structured = current.structured if structured is None else _check_structured(item["type"], structured)
            if area is not None:
                conn.execute("update knowledge_items set area_id = %s where id = %s",
                             (self._area_id(conn, item["project_id"], area), iid))
            content_changed = ((title is not None and title != current.title)
                               or (body is not None and body != current.body)
                               or (citations is not None and new_cites != current.citations)
                               or new_structured != current.structured)
            # Changing what a rule says withdraws its confirmation: only the user re-confirms it.
            new_status = status if status is not None else ("proposed" if content_changed else current.status)
            return self._insert_revision(conn, iid, current.version + 1,
                                         current.title if title is None else title,
                                         current.body if body is None else body,
                                         new_status, new_cites, supersedes=current.id, structured=new_structured,
                                         note=note, agent_run_id=agent_run_id)

    def list_knowledge(self, project: str, type: str | None = None, status: str | None = None,
                       area: str | None = None) -> list[KnowledgeRevision]:
        with self.db.connect() as conn:
            self._project_row(conn, project)
            rows = conn.execute(f"""select * from (select distinct on (r.item_id) x.* from ({REV_SELECT}) x
                                    join knowledge_revisions r on r.id = x.id
                                    where x.project_key = %s order by r.item_id, r.version desc) cur
                                    where (%s::text is null or type = %s) and (%s::text is null or status = %s)
                                      and (%s::text is null or area_key = %s)
                                    order by title""", (project, type, type, status, status, area, area)).fetchall()
            return [self._revision(conn, r) for r in rows]

    def knowledge_history(self, item_id) -> list[KnowledgeRevision]:
        iid = self._uuid(item_id, "knowledge item id")
        with self.db.connect() as conn:
            rows = conn.execute(REV_SELECT + " where r.item_id = %s order by r.version", (iid,)).fetchall()
            if not rows:
                raise NotFound(f"knowledge item {iid} does not exist")
            return [self._revision(conn, r) for r in rows]
