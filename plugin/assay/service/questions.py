from __future__ import annotations

from datetime import date

from assay.errors import Conflict, Invalid, NotFound
from assay.models import Question, RefTarget
from assay.service.base import ServiceBase

Q_SELECT = """select q.*, p.key as project_key, a.name as author, rb.name as resolved_by_name, qs.key as session_key
              from questions q join projects p on p.id = q.project_id join users a on a.id = q.author_id
              left join users rb on rb.id = q.resolved_by left join sessions qs on qs.id = q.session_id"""


class QuestionsMixin(ServiceBase):
    def _question(self, conn, r) -> Question:
        links = conn.execute("select source_id, knowledge_item_id from question_links where question_id = %s order by ctid",
                             (r["id"],)).fetchall()
        return Question(r["id"], r["project_key"], r["text"], r["status"], r["resolution"],
                        [l["source_id"] for l in links if l["source_id"]],
                        [l["knowledge_item_id"] for l in links if l["knowledge_item_id"]],
                        r["author"], r["resolved_by_name"], r["resolved_revision_id"], r["created_at"],
                        r.get("resolution_note"), r.get("session_key"))

    def open_question(self, project: str, text: str, source_ids=(), knowledge_item_ids=(), refs=(),
                      agent_run_id=None, evidence_ids=(), session: str | None = None) -> Question:
        """`refs` are (RefTarget, rel) pairs; `agent_run_id` records which agent run (and session) asked;
        `evidence_ids` link evidence of the same project to the question (rel evidence). `session` (key or story)
        places a question asked outside an agent run in that session; an agent run's own session wins, as for
        knowledge."""
        if not text.strip():
            raise Invalid("question text is empty")
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            run_id, session_id = self._provenance(conn, pid, agent_run_id)
            if session_id is None and session:
                session_id = self._session_row(conn, session, project)["id"]
            qid = conn.execute("""insert into questions (project_id, text, author_id, session_id, agent_run_id)
                                  values (%s,%s,%s,%s,%s) returning id""",
                               (pid, text, self.actor.id, session_id, run_id)).fetchone()["id"]
            for sid in source_ids:
                s = conn.execute("select project_id from sources where id = %s", (self._uuid(sid),)).fetchone()
                if not s or s["project_id"] != pid:
                    raise Invalid(f"source {sid} is not in project {project}")
                conn.execute("insert into question_links (question_id, source_id) values (%s,%s)", (qid, self._uuid(sid)))
            for kid in knowledge_item_ids:
                k = conn.execute("select project_id from knowledge_items where id = %s", (self._uuid(kid),)).fetchone()
                if not k or k["project_id"] != pid:
                    raise Invalid(f"knowledge item {kid} is not in project {project}")
                conn.execute("insert into question_links (question_id, knowledge_item_id) values (%s,%s)",
                             (qid, self._uuid(kid)))
            for target, rel in refs:
                self._insert_ref(conn, pid, RefTarget("question", qid), rel, target)
            for eid in evidence_ids:
                self._insert_ref(conn, pid, RefTarget("question", qid), "evidence", RefTarget("evidence", eid))
            return self._question(conn, conn.execute(Q_SELECT + " where q.id = %s", (qid,)).fetchone())

    def resolve_question(self, question_id, resolution: str, knowledge_revision_id=None, note=None) -> Question:
        qid = self._uuid(question_id, "question id")
        if not resolution.strip():
            raise Invalid("a resolution is required")
        with self.db.connect() as conn:
            q = conn.execute("select * from questions where id = %s for update", (qid,)).fetchone()
            if not q:
                raise NotFound(f"question {qid} does not exist")
            if q["status"] != "open":
                raise Invalid(f"question {qid} is already resolved")
            rid = self._uuid(knowledge_revision_id, "revision id") if knowledge_revision_id else None
            if rid and not conn.execute("select 1 from knowledge_revisions where id = %s", (rid,)).fetchone():
                raise Invalid(f"knowledge revision {rid} does not exist")
            conn.execute("""update questions set status='resolved', resolution=%s, resolved_by=%s,
                            resolved_revision_id=%s, resolved_at=now(), resolution_note=%s where id=%s""",
                         (resolution, self.actor.id, rid, note, qid))
            return self._question(conn, conn.execute(Q_SELECT + " where q.id = %s", (qid,)).fetchone())

    def answer_question(self, question_id, answer: str, record_source: bool = True, note: str = "via: ui") -> Question:
        """Answer a question from the UI. Everything happens in one transaction under the question's lock: an already
        resolved question is refused (Conflict) before anything is written. With `record_source` the answer is kept
        as an `interview_answer` source, linked question -> evidence -> source, and then the question is resolved."""
        qid = self._uuid(question_id, "question id")
        if not answer.strip():
            raise Invalid("a resolution is required")
        with self.db.connect() as conn:
            q = conn.execute("select * from questions where id = %s for update", (qid,)).fetchone()
            if not q:
                raise NotFound(f"question {qid} does not exist")
            if q["status"] != "open":
                raise Conflict(f"question {qid} is already resolved")
            if record_source:
                sid = conn.execute(
                    """insert into sources (project_id, kind, title, content, origin, metadata, author_id, session_id)
                       values (%s,'interview_answer',%s,%s,%s,'{}'::jsonb,%s,%s) returning id""",
                    (q["project_id"], q["text"][:120], f"Q: {q['text']}\n\nA: {answer}",
                     f"ui: {self.actor.name}, {date.today().isoformat()}", self.actor.id, q["session_id"])
                ).fetchone()["id"]
                self._insert_ref(conn, q["project_id"], RefTarget("question", qid), "evidence", RefTarget("source", sid))
            conn.execute("""update questions set status='resolved', resolution=%s, resolved_by=%s,
                            resolved_at=now(), resolution_note=%s where id=%s""", (answer, self.actor.id, note, qid))
            return self._question(conn, conn.execute(Q_SELECT + " where q.id = %s", (qid,)).fetchone())

    def link_question_session(self, question_id, session: str) -> Question:
        """Place a question that has no session in `session` (key or story) of the question's own project. Linking it
        to the session it already has changes nothing; a question in a different session is refused (Conflict)."""
        qid = self._uuid(question_id, "question id")
        with self.db.connect() as conn:
            q = conn.execute("""select q.session_id, p.key as project_key from questions q
                                join projects p on p.id = q.project_id where q.id = %s for update of q""",
                             (qid,)).fetchone()
            if not q:
                raise NotFound(f"question {qid} does not exist")
            s = self._session_row(conn, session, q["project_key"])
            if q["session_id"] is None:
                conn.execute("update questions set session_id = %s where id = %s", (s["id"], qid))
            elif q["session_id"] != s["id"]:
                current = conn.execute("select key from sessions where id = %s", (q["session_id"],)).fetchone()["key"]
                raise Conflict(f"question {qid} is already in session {current}")
            return self._question(conn, conn.execute(Q_SELECT + " where q.id = %s", (qid,)).fetchone())

    def list_questions(self, project: str, status: str = "open") -> list[Question]:
        with self.db.connect() as conn:
            self._project_row(conn, project)
            rows = conn.execute(Q_SELECT + " where p.key = %s and (%s = 'all' or q.status = %s) order by q.created_at",
                                (project, status, status)).fetchall()
            return [self._question(conn, r) for r in rows]
