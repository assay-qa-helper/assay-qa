"""Grouped review of an area: what exploration proposed, and confirming it in one user decision."""
from __future__ import annotations

from datetime import datetime

from assay.errors import Conflict, Invalid
from assay.service.areas import _area
from assay.service.base import ServiceBase
from assay.service.knowledge import REV_SELECT


def _as_time(value):
    return datetime.fromisoformat(value) if isinstance(value, str) else value


class ReviewMixin(ServiceBase):
    def _review_blocked(self, conn, area_id) -> dict[str, str]:
        """Proposed or disputed items of the area that a bulk confirm must skip, with the reason."""
        blocked = {}
        for r in conn.execute("""select r.item_id, r.status from knowledge_current r
                                 join knowledge_items i on i.id = r.item_id where i.area_id = %s""", (area_id,)):
            if r["status"] == "disputed":
                blocked[str(r["item_id"])] = "disputed"
        for r in conn.execute("""select distinct ql.knowledge_item_id from question_links ql
                                 join questions q on q.id = ql.question_id join knowledge_items i on i.id = ql.knowledge_item_id
                                 where q.status = 'open' and i.area_id = %s""", (area_id,)):
            blocked.setdefault(str(r["knowledge_item_id"]), "linked to an open question")
        # An item that cites a source an open question is about rests on contested evidence.
        for r in conn.execute("""select distinct cur.item_id from (
                                   select r.id, r.item_id from knowledge_current r
                                   join knowledge_items i on i.id = r.item_id where i.area_id = %s) cur
                                 join citations c on c.revision_id = cur.id
                                 join question_links ql on ql.source_id = c.source_id
                                 join questions q on q.id = ql.question_id where q.status = 'open'""", (area_id,)):
            blocked.setdefault(str(r["item_id"]), "cites a source an open question is about")
        return blocked

    def review_area(self, area_key: str, session: str | None = None) -> dict:
        """The area as a reviewer sees it. In a story's session (`session`), the knowledge planned and approved for
        that story stands in for the current revisions; anywhere else the review reads plain current knowledge."""
        area = self.get_area(area_key)
        area_key = area.key  # an old key resolved through an alias
        story = None
        if session:
            s = self.get_session(session)
            story = s.subject_ref if s.subject_kind == "story" else None
        with self.db.connect() as conn:
            reviewed_at = conn.execute("select clock_timestamp() as t").fetchone()["t"]
            area_id = self._resolve_key(conn, "area", area_key, self._project_row(conn, area.project_key)["id"])["id"]
            blocked = self._review_blocked(conn, area_id)
            last = conn.execute("""select max(created_at) as t from approvals
                                   where subject_kind = 'area_review' and subject_id = %s""", (area_id,)).fetchone()["t"]
            questions = conn.execute("""
                select distinct q.id, q.text from questions q join question_links ql on ql.question_id = q.id
                left join knowledge_items i on i.id = ql.knowledge_item_id
                left join frontier_sources fs on fs.source_id = ql.source_id
                left join frontier_entries f on f.id = fs.entry_id
                where q.status = 'open' and (i.area_id = %s or f.area_id = %s)""", (area_id, area_id)).fetchall()
        grouped, blocked_items = {}, []
        for k in self.list_knowledge(area.project_key, area=area_key, for_story=story):
            if k.status == "confirmed":
                continue
            item = {"id": str(k.item_id), "version": k.version, "title": k.title, "status": k.status,
                    "structured": k.structured}
            if str(k.item_id) in blocked:
                blocked_items.append({**item, "type": k.type, "reason": blocked[str(k.item_id)]})
            else:
                grouped.setdefault(k.type, []).append(item)
        frontier = self.list_frontier(area.project_key, area=area_key)
        counts = {}
        for e in frontier:
            counts[e.status] = counts.get(e.status, 0) + 1
        changed = [e.to_dict() for e in frontier if e.explored_at and (last is None or e.explored_at > last)]
        tests = []
        for t in self.list_tests(area.project_key, area=area_key):
            trials = self.list_runs(t.key, kind="trial")
            tests.append({"key": t.key, "version": t.version, "title": t.title, "status": t.status,
                          "bases": sorted({s.basis for s in t.steps}),
                          "latest_trial": trials[0].verdict if trials else None})
        return {"area": area.to_dict(), "reviewed_at": reviewed_at.isoformat(), "knowledge": grouped, "blocked": blocked_items,
                "questions": [{"id": str(q["id"]), "text": q["text"]} for q in questions],
                "frontier": {"counts": counts, "changed_since_last_review": changed}, "tests": tests}

    def confirm_area_review(self, area_key: str, base_version: int, except_items=(), reviewed_at=None) -> dict:
        """One user decision: confirm the area and its proposed knowledge, except blocked and excepted items.
        All or nothing: a stale area version changes nothing."""
        excepted = {str(self._uuid(i, "knowledge item id")) for i in except_items or ()}
        with self.db.connect() as conn:
            area_row, area_cur = self._area_row(conn, area_key, lock=True)
            area_key = area_row["key"]  # an old key resolved through an alias
            current = _area(area_cur)
            if current.version != base_version:
                raise Conflict(f"area {area_key} is at version {current.version}, not {base_version}",
                               current=current.to_dict())
            if current.status == "retired":
                raise Invalid(f"area {area_key} is retired; it takes no more changes")
            blocked = self._review_blocked(conn, area_row["id"])
            items = conn.execute("""select r.* from knowledge_current r
                                    join knowledge_items i on i.id = r.item_id where i.area_id = %s""",
                                 (area_row["id"],)).fetchall()
            confirmed, skipped = [], []
            for r in sorted(items, key=lambda x: x["created_at"]):
                iid = str(r["item_id"])
                if r["status"] == "confirmed":
                    continue
                if iid in blocked:
                    skipped.append({"id": iid, "reason": blocked[iid]})
                    continue
                if iid in excepted:
                    skipped.append({"id": iid, "reason": "excepted by the user"})
                    continue
                if reviewed_at is not None and r["created_at"] > _as_time(reviewed_at):
                    skipped.append({"id": iid, "reason": "added or changed after the review"})
                    continue
                conn.execute("select id from knowledge_items where id = %s for update", (r["item_id"],))
                rev = self._revision(conn, conn.execute(REV_SELECT + " where r.id = %s", (r["id"],)).fetchone())
                top = conn.execute("select max(version) as v from knowledge_revisions where item_id = %s",
                                   (r["item_id"],)).fetchone()["v"]
                self._insert_revision(conn, r["item_id"], top + 1, rev.title, rev.body, "confirmed",
                                      rev.citations, supersedes=rev.id, structured=rev.structured)
                confirmed.append(iid)
            if current.status != "confirmed":
                self._insert_area_revision(conn, area_row["id"], current.version + 1, current.name, current.description,
                                           self._area_row(conn, area_key)[1]["parent_area_id"], "confirmed",
                                           current.action_policy, current.exclusions)
            conn.execute("""insert into approvals (subject_kind, subject_id, approver_id, note)
                            values ('area_review', %s, %s, %s)""",
                         (area_row["id"], self.actor.id, f"confirmed {len(confirmed)}, skipped {len(skipped)}"))
        return {"confirmed": confirmed, "skipped": skipped}
