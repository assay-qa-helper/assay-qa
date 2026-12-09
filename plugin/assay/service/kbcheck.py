"""`assay kb check`: a read-only look at the project's knowledge for duplicates, evidence-backed contradictions,
outdated rules and planned revisions whose story looks shipped. It changes no knowledge; it only saves an artifact."""
from __future__ import annotations

import re
from datetime import date

from assay.errors import Invalid
from assay.service.knowledge import REV_SELECT
from assay.service.runs import FAILING

DUP_TRGM = 0.6
DUP_LEXEME = 0.6
DONE_STATUSES = ("done", "closed", "resolved", "released", "fixed")
STATUS_LINE = re.compile(r"^Status:\s*(.+?)\s*$", re.M)


def _trgm_installed(conn) -> bool:
    return bool(conn.execute("select 1 from pg_extension where extname = 'pg_trgm'").fetchone())


def _snapshot_done(src) -> bool:
    """Whether a story's snapshot says the story is finished: a done-like status, or a resolution recorded."""
    meta = src["metadata"] or {}
    status = meta.get("status")
    if not status:
        m = STATUS_LINE.search(src["content"] or "")
        status = m.group(1) if m else None
    if status and str(status).strip().lower() in DONE_STATUSES:
        return True
    return bool(meta.get("resolution") or meta.get("resolved"))


class KbCheckMixin:
    def _kb_duplicates(self, conn, pid, method: str) -> list[dict]:
        if method == "trgm":
            sim, floor = "similarity(a.title || ' ' || a.body, b.title || ' ' || b.body)", DUP_TRGM
        else:
            a_, b_ = "tsvector_to_array(a.tsv)", "tsvector_to_array(b.tsv)"
            sim = (f"(cardinality(array(select unnest({a_}) intersect select unnest({b_})))::float8"
                   f" / nullif(cardinality(array(select unnest({a_}) union select unnest({b_}))), 0))")
            floor = DUP_LEXEME
        rows = conn.execute(f"""
            with cur as (select c.item_id, c.title, c.body, c.tsv, i.type, i.area_id
                         from knowledge_current c join knowledge_items i on i.id = c.item_id
                         where i.project_id = %s and c.status <> 'disputed')
            select a.item_id as a, b.item_id as b, a.type, ar.key as area, {sim}::float8 as similarity
            from cur a join cur b on a.item_id < b.item_id and a.type = b.type and a.area_id is not distinct from b.area_id
                 left join areas ar on ar.id = a.area_id
            where {sim} >= %s order by similarity desc, a.item_id, b.item_id""", (pid, floor)).fetchall()
        out = []
        for r in rows:
            linked = conn.execute("""select 1 from refs where rel = 'duplicates' and from_kind = 'knowledge'
                                       and to_kind = 'knowledge' and project_id = %s
                                       and ((from_id = %s and to_id = %s) or (from_id = %s and to_id = %s))""",
                                  (pid, r["a"], r["b"], r["b"], r["a"])).fetchone()
            out.append({"a": str(r["a"]), "b": str(r["b"]), "type": r["type"], "area": r["area"],
                        "similarity": round(r["similarity"], 3), "already_linked": bool(linked)})
        return out

    def _approved_planned(self, conn, pid) -> list[dict]:
        """Approved planned revisions that still matter: pending, planned for a story, confirmed, not stale and not
        activated yet."""
        out = []
        for p in conn.execute(REV_SELECT + " where i.project_id = %s and r.pending and r.planned_for is not null"
                              " and r.status = 'confirmed' and not exists"
                              " (select 1 from knowledge_revisions n where n.supersedes = r.id)"
                              " order by r.item_id, r.version", (pid,)).fetchall():
            cur = conn.execute("select * from knowledge_current where item_id = %s", (p["item_id"],)).fetchone()
            if cur is not None and not self._is_stale(conn, p, cur):
                out.append(p)
        return out

    def _kb_run_contradictions(self, conn, pid, planned) -> tuple[list[dict], list[dict]]:
        """(contradictions, seen_in_run): rule steps that failed in a test's latest finished official run, for the
        knowledge the test is linked to. A failure inside the session of the story that plans the item's change is
        the planned change showing: it is returned in the second list instead."""
        runs = conn.execute("""
            select distinct on (t.id) t.id as test_id, t.key as test_key, r.id as run_id, r.verdict, r.session_id,
                   v.steps, s.subject_ref, s.story_key
            from runs r join test_versions v on v.id = r.test_version_id join tests t on t.id = v.test_id
                 left join sessions s on s.id = r.session_id
            where t.project_id = %s and r.kind = 'official' and r.status = 'finished' and r.verdict is not null
                  and r.voided_at is null
            order by t.id, r.created_at desc""", (pid,)).fetchall()
        plans: dict = {}
        for p in planned:
            plans.setdefault(p["item_id"], []).append(p)
        contradictions, seen = [], []
        for run in runs:
            if run["verdict"] != "fail":
                continue
            steps = run["steps"] or []
            bad = []
            for st in conn.execute("select step, status from run_steps where run_id = %s order by step",
                                   (run["run_id"],)):
                if st["status"] in FAILING and 1 <= st["step"] <= len(steps) \
                        and (steps[st["step"] - 1].get("basis") or "rule") == "rule":
                    bad.append(st["step"])
            if not bad:
                continue
            items = [r["item_id"] for r in conn.execute("""
                select distinct kr.item_id from test_version_knowledge k
                  join test_versions tv on tv.id = k.test_version_id
                  join knowledge_revisions kr on kr.id = k.knowledge_revision_id
                  join knowledge_current c on c.item_id = kr.item_id
                where tv.test_id = %s and c.status <> 'disputed' order by kr.item_id""", (run["test_id"],))]
            stories = {run["subject_ref"], run["story_key"]} - {None}
            for item in items:
                for step in bad:
                    entry = {"item": str(item), "kind": "run", "test": run["test_key"], "run": str(run["run_id"]),
                             "step": step, "ref": None}
                    own = [p for p in plans.get(item, []) if p["planned_for"] in stories]
                    if own:
                        p = own[0]
                        seen.append({"item": str(item), "version": p["version"], "planned_for": p["planned_for"],
                                     "flag": p["planned_flag"], "signal": "seen_in_run", "test": run["test_key"],
                                     "run": str(run["run_id"]), "step": step})
                    else:
                        contradictions.append(entry)
        return contradictions, seen

    def _kb_ref_contradictions(self, conn, pid) -> list[dict]:
        rows = conn.execute("""select r.from_kind, r.from_id, r.to_id from refs r
                               join knowledge_items i on i.id = r.to_id and i.project_id = %s
                               where r.project_id = %s and r.rel = 'contradicts' and r.to_kind = 'knowledge'
                               order by r.created_at, r.id""", (pid, pid)).fetchall()
        return [{"item": str(r["to_id"]), "kind": "ref", "test": None, "run": None, "step": None,
                 "ref": f"{r['from_kind']}:{r['from_id']}"} for r in rows]

    def _kb_outdated(self, conn, pid) -> list[dict]:
        out = []
        rows = conn.execute("""
            select distinct on (c.item_id) c.item_id, s.id as source, n.id as newer
            from knowledge_current c join knowledge_items i on i.id = c.item_id
                 join citations ci on ci.revision_id = c.id
                 join sources s on s.id = ci.source_id
                 join sources n on n.project_id = s.project_id and n.origin = s.origin and n.id <> s.id
                                   and n.created_at > s.created_at
            where i.project_id = %s and c.status = 'confirmed' and s.origin <> ''
            order by c.item_id, n.created_at desc, s.created_at""", (pid,)).fetchall()
        flagged = set()
        for r in rows:
            flagged.add(r["item_id"])
            out.append({"item": str(r["item_id"]), "reason": "newer_source", "source": str(r["source"]),
                        "newer_source": str(r["newer"])})
        retired = conn.execute("""
            select c.item_id from knowledge_current c join knowledge_items i on i.id = c.item_id
            where i.project_id = %s and c.status = 'confirmed'
              and exists (select 1 from test_version_knowledge k join knowledge_revisions kr on kr.id = k.knowledge_revision_id
                          where kr.item_id = c.item_id)
              and not exists (
                select 1 from test_version_knowledge k join knowledge_revisions kr on kr.id = k.knowledge_revision_id
                  join test_versions tv on tv.id = k.test_version_id
                where kr.item_id = c.item_id
                  and (select l.status from test_versions l where l.test_id = tv.test_id
                       order by l.version desc limit 1) <> 'retired')
            order by c.item_id""", (pid,)).fetchall()
        for r in retired:
            out.append({"item": str(r["item_id"]), "reason": "tests_retired", "source": None, "newer_source": None})
        return out

    def _kb_story_done(self, conn, pid, story_key: str) -> bool:
        src = conn.execute("""select metadata, content from sources where project_id = %s and kind = 'issue_snapshot'
                              and (metadata->>'key' = %s or title like %s) order by created_at desc, id desc limit 1""",
                           (pid, story_key, story_key + ":%")).fetchone()
        return bool(src) and _snapshot_done(src)

    def kb_check(self, project: str, *, session: str | None = None, agent_run_id=None,
                 use_trgm: bool | None = None) -> dict:
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            installed = _trgm_installed(conn)
            if use_trgm and not installed:
                raise Invalid("the pg_trgm extension is not installed in this database; run without --trgm")
            method = "trgm" if (installed if use_trgm is None else use_trgm) else "lexeme"
            planned = self._approved_planned(conn, pid)
            run_found, seen = self._kb_run_contradictions(conn, pid, planned)
            planned_ready = [{"item": str(p["item_id"]), "version": p["version"], "planned_for": p["planned_for"],
                              "flag": p["planned_flag"], "signal": "story_done"}
                             for p in planned if self._kb_story_done(conn, pid, p["planned_for"])]
            result = {"duplicates": self._kb_duplicates(conn, pid, method),
                      "contradictions": run_found + self._kb_ref_contradictions(conn, pid),
                      "outdated": self._kb_outdated(conn, pid),
                      "planned_ready": planned_ready + seen,
                      "method": method}
            _, run_session = self._provenance(conn, pid, agent_run_id)
        result["artifact"] = None
        if session or run_session:
            data = {k: v for k, v in result.items() if k != "artifact"}
            art, _ = self.save_artifact(project, session=session, kind="kb_check",
                                        title=f"Knowledge check {date.today().isoformat()}",
                                        body_md=_body(data), data=data, agent_run_id=agent_run_id)
            result["artifact"] = art.key
        return result


def _body(data: dict) -> str:
    def lines(rows, fmt):
        return [fmt(r) for r in rows] or ["Nothing found."]

    parts = ["# Knowledge check", f"Duplicates were compared with the {data['method']} method.", "",
             "## Duplicates"]
    parts += lines(data["duplicates"], lambda d: f"- {d['a']} and {d['b']} ({d['type']}, similarity {d['similarity']})"
                   + (" - already linked" if d["already_linked"] else ""))
    parts += ["", "## Contradictions"]
    parts += lines(data["contradictions"],
                   lambda c: f"- {c['item']}: failed rule step {c['step']} of {c['test']} (run {c['run']})"
                   if c["kind"] == "run" else f"- {c['item']}: contradicted by {c['ref']}")
    parts += ["", "## Outdated"]
    parts += lines(data["outdated"],
                   lambda o: f"- {o['item']}: a newer source ({o['newer_source']}) replaces {o['source']}"
                   if o["reason"] == "newer_source" else f"- {o['item']}: every linked test is retired")
    if data["planned_ready"]:
        parts += ["", "## Planned knowledge"]
        parts += [f"- {p['item']} v{p['version']} planned for {p['planned_for']}"
                  + (f" (flag {p['flag']})" if p["flag"] else "") + f": {p['signal']}" for p in data["planned_ready"]]
    return "\n".join(parts) + "\n"
