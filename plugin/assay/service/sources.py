from __future__ import annotations

from psycopg.types.json import Jsonb

from assay.errors import Invalid, NotFound
from assay.models import SearchHit, Source
from assay.service.base import ServiceBase

SOURCE_KINDS = ("document", "issue_snapshot", "observation", "interview_answer", "code", "tm_snapshot")

SOURCE_SELECT = """select s.*, p.key as project_key, u.name as author
                   from sources s join projects p on p.id = s.project_id join users u on u.id = s.author_id"""


def _source(r) -> Source:
    return Source(r["id"], r["project_key"], r["kind"], r["title"], r["content"], r["origin"],
                  r["metadata"], r["author"], r["created_at"])


class SourcesMixin(ServiceBase):
    def add_source(self, project: str, kind: str, title: str, content: str, origin: str,
                   metadata: dict | None = None, agent_run_id=None) -> Source:
        if kind not in SOURCE_KINDS:
            raise Invalid(f"source kind must be one of {list(SOURCE_KINDS)}")
        if not title or not origin:
            raise Invalid("a source needs a title and an origin")
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            run_id, session_id = self._provenance(conn, pid, agent_run_id)
            sid = conn.execute("""insert into sources (project_id, kind, title, content, origin, metadata, author_id,
                                                      session_id, agent_run_id)
                                  values (%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
                               (pid, kind, title, content, origin, Jsonb(metadata or {}), self.actor.id,
                                session_id, run_id)).fetchone()["id"]
            return _source(conn.execute(SOURCE_SELECT + " where s.id = %s", (sid,)).fetchone())

    def get_source(self, id) -> Source:
        sid = self._uuid(id, "source id")
        with self.db.connect() as conn:
            row = conn.execute(SOURCE_SELECT + " where s.id = %s", (sid,)).fetchone()
        if not row:
            raise NotFound(f"source {sid} does not exist")
        return _source(row)

    def find_sources(self, project: str, origin: str) -> list[Source]:
        with self.db.connect() as conn:
            rows = conn.execute(SOURCE_SELECT + " where p.key = %s and s.origin = %s order by s.created_at",
                                (project, origin)).fetchall()
        return [_source(r) for r in rows]

    def search(self, project: str, query: str, limit: int = 20) -> list[SearchHit]:
        if not query.strip():
            raise Invalid("search query is empty")
        sql = """
        with q as (select websearch_to_tsquery('simple', %(q)s) as q),
        cur as (
          select r.* from knowledge_current r
          join knowledge_items i on i.id = r.item_id join projects p on p.id = i.project_id
          where p.key = %(p)s)
        select 'source' as kind, s.id, s.title, left(s.content, 200) as snippet, ts_rank(s.tsv, q.q) as rank
          from sources s join projects p on p.id = s.project_id, q
          where p.key = %(p)s and s.tsv @@ q.q
            and s.kind <> 'tm_snapshot'  -- what a test-management tool answered is not product knowledge
        union all
        select 'knowledge', cur.item_id, cur.title, left(cur.body, 200),
               ts_rank(cur.tsv || to_tsvector('simple', cur.structured::text), q.q)
          from cur, q where (cur.tsv || to_tsvector('simple', cur.structured::text)) @@ q.q
        order by rank desc, title limit %(n)s"""
        with self.db.connect() as conn:
            self._project_row(conn, project)
            rows = conn.execute(sql, {"q": query, "p": project, "n": limit}).fetchall()
        return [SearchHit(r["kind"], r["id"], r["title"], r["snippet"], float(r["rank"])) for r in rows]
