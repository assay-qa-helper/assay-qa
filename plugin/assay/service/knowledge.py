from __future__ import annotations

from assay.errors import Conflict, Invalid, NotFound
from assay.models import Citation, KnowledgeRevision
from assay.service.base import ServiceBase

KNOWLEDGE_TYPES = ("heuristic", "flow", "locator", "check", "test_data", "environment", "help_doc", "domain_rule")
STATUSES = ("proposed", "confirmed", "disputed")

REV_SELECT = """select r.*, i.type, p.key as project_key, u.name as author
                from knowledge_revisions r join knowledge_items i on i.id = r.item_id
                join projects p on p.id = i.project_id join users u on u.id = r.author_id"""


class KnowledgeMixin(ServiceBase):
    def _revision(self, conn, row) -> KnowledgeRevision:
        cites = [Citation(c["source_id"], c["quote"]) for c in
                 conn.execute("select source_id, quote from citations where revision_id = %s order by ctid", (row["id"],))]
        return KnowledgeRevision(row["id"], row["item_id"], row["project_key"], row["type"], row["version"],
                                 row["title"], row["body"], row["status"], cites, row["author"], row["created_at"])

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

    def _insert_revision(self, conn, item_id, version, title, body, status, citations, supersedes=None):
        if status not in STATUSES:
            raise Invalid(f"status must be one of {list(STATUSES)}")
        if not title or body is None:
            raise Invalid("knowledge needs a title and a body")
        rid = conn.execute("""insert into knowledge_revisions (item_id, version, title, body, status, author_id, supersedes)
                              values (%s,%s,%s,%s,%s,%s,%s) returning id""",
                           (item_id, version, title, body, status, self.actor.id, supersedes)).fetchone()["id"]
        for c in citations:
            conn.execute("insert into citations (revision_id, source_id, quote) values (%s,%s,%s)",
                         (rid, self._uuid(c.source_id), c.quote))
        return self._revision(conn, conn.execute(REV_SELECT + " where r.id = %s", (rid,)).fetchone())

    def propose_knowledge(self, project: str, type: str, title: str, body: str,
                          citations: list[Citation]) -> KnowledgeRevision:
        if type not in KNOWLEDGE_TYPES:
            raise Invalid(f"knowledge type must be one of {list(KNOWLEDGE_TYPES)}")
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            self._check_citations(conn, pid, citations)
            item_id = conn.execute("insert into knowledge_items (project_id, type) values (%s,%s) returning id",
                                   (pid, type)).fetchone()["id"]
            return self._insert_revision(conn, item_id, 1, title, body, "proposed", citations)

    def revise_knowledge(self, item_id, base_version: int, *, title=None, body=None, status=None,
                         citations=None) -> KnowledgeRevision:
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
            content_changed = ((title is not None and title != current.title)
                               or (body is not None and body != current.body)
                               or (citations is not None and new_cites != current.citations))
            # Changing what a rule says withdraws its confirmation: only the user re-confirms it.
            new_status = status if status is not None else ("proposed" if content_changed else current.status)
            return self._insert_revision(conn, iid, current.version + 1,
                                         current.title if title is None else title,
                                         current.body if body is None else body,
                                         new_status, new_cites, supersedes=current.id)

    def list_knowledge(self, project: str, type: str | None = None, status: str | None = None) -> list[KnowledgeRevision]:
        with self.db.connect() as conn:
            self._project_row(conn, project)
            rows = conn.execute(f"""select * from (select distinct on (r.item_id) x.* from ({REV_SELECT}) x
                                    join knowledge_revisions r on r.id = x.id
                                    where x.project_key = %s order by r.item_id, r.version desc) cur
                                    where (%s::text is null or type = %s) and (%s::text is null or status = %s)
                                    order by title""", (project, type, type, status, status)).fetchall()
            return [self._revision(conn, r) for r in rows]

    def knowledge_history(self, item_id) -> list[KnowledgeRevision]:
        iid = self._uuid(item_id, "knowledge item id")
        with self.db.connect() as conn:
            rows = conn.execute(REV_SELECT + " where r.item_id = %s order by r.version", (iid,)).fetchall()
            if not rows:
                raise NotFound(f"knowledge item {iid} does not exist")
            return [self._revision(conn, r) for r in rows]
