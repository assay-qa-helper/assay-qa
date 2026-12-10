"""Pair marks: a flag on a pair of knowledge items (or tests) for a human to resolve, "possible duplicate" or "possible
contradiction". A mark never changes either item. One row per pair, ever: a pair that has a row in any status (a
dismissed one included) is never recorded again. Dismissing and closing are user decisions (the gate list holds them)."""
from __future__ import annotations

import re

from assay.errors import Invalid, NotFound
from assay.service.base import ServiceBase

SUBJECT_KINDS = ("knowledge", "test")
LABELS = ("possible_duplicate", "possible_contradiction")
STATUSES = ("open", "dismissed", "closed")
ORIGINS = ("kb_check", "import", "agent", "user")

_TITLE_SQL = {
    "knowledge": """select title from knowledge_revisions where item_id = %s order by pending, version desc limit 1""",
    "test": "select title from test_versions where test_id = %s order by version desc limit 1",
}


# Double and typographic quotes are exact. A single quote opens after a non-word character and closes at the first
# quote not followed by a word character, so an inner apostrophe ("can't", "the user's") stays inside the passage.
_QUOTE_RE = re.compile(r"\"([^\"]+)\"|“([^”]+)”|(?<![\w'])'([^\n]+?)'(?![\w'])|‘([^’]+)’")
MIN_QUOTE = 4  # shorter passages ("80") prove nothing and are not counted


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _quoted_passages(reason: str) -> list[str]:
    """The distinct quoted passages of a reason, whitespace collapsed, in order."""
    out: list[str] = []
    for m in _QUOTE_RE.finditer(reason or ""):
        p = _collapse(next(g for g in m.groups() if g is not None))
        if len(p) >= MIN_QUOTE and p not in out:
            out.append(p)
    return out


def open_marks_of(conn, kind: str, item_id) -> list[dict]:
    """The open marks on one item: [{id, label, other, reason}], oldest first."""
    rows = conn.execute("""select id, label, reason, case when a_id = %(i)s then b_id else a_id end as other
                           from pair_marks where subject_kind = %(k)s and status = 'open'
                           and (a_id = %(i)s or b_id = %(i)s) order by created_at, id""",
                        {"i": item_id, "k": kind}).fetchall()
    return [{"id": str(r["id"]), "label": r["label"], "other": str(r["other"]), "reason": r["reason"]} for r in rows]


def close_marks_of_knowledge(conn, item_id, decided_by, note: str) -> int:
    """Close the open marks on a knowledge item (it was retired); the number closed."""
    return conn.execute("""update pair_marks set status = 'closed', decided_by = %s, decided_at = now(),
                           decision_note = %s where subject_kind = 'knowledge' and status = 'open'
                           and (a_id = %s or b_id = %s)""", (decided_by, note, item_id, item_id)).rowcount


class PairMarksMixin(ServiceBase):
    def _record_pair_mark(self, conn, project_id, subject_kind, a, b, *, label="possible_duplicate", score=None,
                          method=None, origin, import_id=None) -> bool:
        """Record a mark on the pair (a, b) inside the caller's transaction. Orders the pair itself. Returns False and
        changes nothing when the pair already has a row in any status, a `duplicates` ref links it, or a knowledge
        item of it is retired."""
        if subject_kind not in SUBJECT_KINDS:
            raise Invalid(f"a mark is on knowledge or tests, not '{subject_kind}'")
        if label not in LABELS:
            raise Invalid(f"a mark label is one of {list(LABELS)}")
        if origin not in ORIGINS:
            raise Invalid(f"a mark origin is one of {list(ORIGINS)}")
        a, b = sorted((self._uuid(a), self._uuid(b)))
        if a == b:
            raise Invalid("a mark needs two different items, not one item twice")
        if subject_kind == "knowledge" and self._any_retired(conn, (a, b)):
            return False
        if conn.execute("""select 1 from refs where project_id = %(p)s and rel = 'duplicates'
                           and from_kind = %(k)s and to_kind = %(k)s
                           and ((from_id = %(a)s and to_id = %(b)s) or (from_id = %(b)s and to_id = %(a)s)) limit 1""",
                        {"p": project_id, "k": subject_kind, "a": a, "b": b}).fetchone():
            return False
        row = conn.execute("""insert into pair_marks (project_id, subject_kind, a_id, b_id, label, score, method, origin,
                                                      created_by, import_id)
                              values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                              on conflict (subject_kind, a_id, b_id) do nothing returning id""",
                           (project_id, subject_kind, a, b, label, score, method, origin, self.actor.id,
                            import_id)).fetchone()
        return row is not None

    @staticmethod
    def _any_retired(conn, item_ids) -> bool:
        return conn.execute("select 1 from knowledge_items where id = any(%s) and retired_at is not null limit 1",
                            (list(item_ids),)).fetchone() is not None

    def _mark_dict(self, conn, r) -> dict:
        def title(i):
            t = conn.execute(_TITLE_SQL[r["subject_kind"]], (i,)).fetchone()
            return t["title"] if t else None

        return {"id": str(r["id"]), "kind": r["subject_kind"], "a": str(r["a_id"]), "b": str(r["b_id"]),
                "a_title": title(r["a_id"]), "b_title": title(r["b_id"]), "label": r["label"],
                "score": r["score"], "method": r["method"], "reason": r["reason"], "origin": r["origin"],
                "status": r["status"], "created_at": r["created_at"].isoformat(), "decision_note": r["decision_note"]}

    def _mark_row(self, conn, mark_id, lock: bool = False):
        mid = self._uuid(mark_id, "mark id")
        row = conn.execute("select * from pair_marks where id = %s" + (" for update" if lock else ""), (mid,)).fetchone()
        if not row:
            raise NotFound(f"mark {mid} does not exist")
        return row

    def list_pair_marks(self, project: str, label: str | None = None, status: str | None = "open",
                        kind: str | None = None) -> list[dict]:
        for value, allowed, what in ((label, LABELS, "label"), (status, STATUSES, "status"),
                                     (kind, SUBJECT_KINDS, "kind")):
            if value is not None and value not in allowed:
                raise Invalid(f"mark {what} must be one of {list(allowed)}")
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            rows = conn.execute("""select * from pair_marks where project_id = %s
                                   and (%s::text is null or label = %s) and (%s::text is null or status = %s)
                                   and (%s::text is null or subject_kind = %s) order by created_at, id""",
                                (pid, label, label, status, status, kind, kind)).fetchall()
            return [self._mark_dict(conn, r) for r in rows]

    def show_pair_mark(self, mark_id) -> dict:
        """The mark with both items' current bodies (a_body, b_body): the text a reason must quote."""
        with self.db.connect() as conn:
            row = self._mark_row(conn, mark_id)
            out = self._mark_dict(conn, row)
            out["a_body"] = self._item_body(conn, row["subject_kind"], row["a_id"])
            out["b_body"] = self._item_body(conn, row["subject_kind"], row["b_id"])
            return out

    def _item_id(self, conn, project_id, kind: str, ref):
        """The id of a knowledge item (an id) or a test (a key or an id) of the project."""
        if kind == "test" and not re.fullmatch(r"[0-9a-fA-F-]{32,36}", str(ref)):
            return self._resolve_key(conn, "test", str(ref), project_id, f"test {ref} does not exist in this project")["id"]
        iid = self._uuid(ref, f"{kind} id")
        table = "knowledge_items" if kind == "knowledge" else "tests"
        row = conn.execute(f"select project_id from {table} where id = %s", (iid,)).fetchone()
        if not row or row["project_id"] != project_id:
            raise NotFound(f"{kind} {ref} does not exist in this project")
        return iid

    def add_pair_mark(self, project: str, kind: str, a, b, note: str) -> dict:
        """A person flags two items as possible duplicates (user decision; the note says why)."""
        if kind not in SUBJECT_KINDS:
            raise Invalid(f"a mark is on knowledge or tests, not '{kind}'")
        if not note or not note.strip():
            raise Invalid("a mark added by hand needs a note: say why the two look alike")
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            ia, ib = self._item_id(conn, pid, kind, a), self._item_id(conn, pid, kind, b)
            if ia == ib:
                raise Invalid("a mark needs two different items, not an item with itself")
            if kind == "knowledge" and self._any_retired(conn, (ia, ib)):
                raise Invalid("a retired knowledge item takes no new marks")
            if not self._record_pair_mark(conn, pid, kind, ia, ib, origin="user"):
                raise Invalid("these two already have a mark or a duplicates link: a pair is marked once")
            lo, hi = sorted((ia, ib))
            conn.execute("""update pair_marks set reason = %s where subject_kind = %s and a_id = %s and b_id = %s""",
                         (note.strip(), kind, lo, hi))
            row = conn.execute("select * from pair_marks where subject_kind = %s and a_id = %s and b_id = %s",
                               (kind, lo, hi)).fetchone()
            return self._mark_dict(conn, row)

    def _decide_pair_mark(self, mark_id, status: str, note: str) -> dict:
        if not note or not note.strip():
            raise Invalid(f"{'dismissing' if status == 'dismissed' else 'closing'} a mark needs a note: say why")
        with self.db.connect() as conn:
            row = self._mark_row(conn, mark_id, lock=True)
            if row["status"] != "open":
                raise Invalid(f"mark {row['id']} is not open (it is {row['status']})")
            conn.execute("""update pair_marks set status = %s, decided_by = %s, decided_at = now(), decision_note = %s
                            where id = %s""", (status, self.actor.id, note.strip(), row["id"]))
            return self._mark_dict(conn, self._mark_row(conn, row["id"]))

    def dismiss_pair_mark(self, mark_id, note: str) -> dict:
        """Not the same, or no conflict. The pair is never raised again."""
        return self._decide_pair_mark(mark_id, "dismissed", note)

    def close_pair_mark(self, mark_id, note: str) -> dict:
        """The pair was dealt with by other means (a revision, say)."""
        return self._decide_pair_mark(mark_id, "closed", note)

    @staticmethod
    def _item_body(conn, kind: str, item_id) -> str:
        """The current body of an item as plain text: the rule's body (knowledge) or the steps (test), whitespace
        collapsed. Titles are not part of it: a quote must come from the rule itself."""
        if kind == "knowledge":
            r = conn.execute("""select body from knowledge_revisions where item_id = %s
                                order by pending, version desc limit 1""", (item_id,)).fetchone()
            return _collapse(r["body"]) if r else ""
        r = conn.execute("select steps from test_versions where test_id = %s order by version desc limit 1",
                         (item_id,)).fetchone()
        return _collapse(" ".join(f"{s.get('action', '')} {s.get('expected', '')}" for s in r["steps"])) if r else ""

    def _check_reason_quotes(self, conn, row, reason: str) -> None:
        """The reason must quote both items: two passages, each verbatim in A's or B's text, one from each."""
        passages = _quoted_passages(reason)
        if len(passages) < 2:
            raise Invalid("the reason must quote both rules: two passages in quotes ('…' or \"…\"), one from each "
                          f"item's body, copied exactly, each at least {MIN_QUOTE} characters, e.g. "
                          "'at most 80 characters' (shorter quotes such as '80' are not counted)")
        text_a = self._item_body(conn, row["subject_kind"], row["a_id"])
        text_b = self._item_body(conn, row["subject_kind"], row["b_id"])
        missing = [p for p in passages if p not in text_a and p not in text_b]
        if missing:
            raise Invalid("quoted text not found verbatim in either item's body (titles do not count; case-sensitive, whitespace collapsed): "
                          + "; ".join(f"'{p}'" for p in missing))
        in_a = [p for p in passages if p in text_a]
        in_b = [p for p in passages if p in text_b]
        if not any(p != q for p in in_a for q in in_b):
            raise Invalid("the reason must quote both items: need one passage found in item A and a different one "
                          f"found in item B; found in A: {len(in_a)}, in B: {len(in_b)}")

    def relabel_pair_mark(self, mark_id, reason: str, agent_run_id=None) -> dict:
        """Say the pair conflicts rather than repeats. The reason must quote both items verbatim. An agent run's id
        and session are recorded."""
        if not reason or not reason.strip():
            raise Invalid("relabelling a mark as a possible contradiction needs a reason: say how the two conflict")
        with self.db.connect() as conn:
            row = self._mark_row(conn, mark_id, lock=True)
            if row["status"] != "open":
                raise Invalid(f"mark {row['id']} is not open (it is {row['status']})")
            self._check_reason_quotes(conn, row, reason)
            run_id, session_id = self._provenance(conn, row["project_id"], agent_run_id)
            conn.execute("""update pair_marks set label = 'possible_contradiction', reason = %s, relabelled_by = %s,
                            relabelled_at = now(), agent_run_id = coalesce(%s, agent_run_id),
                            session_id = coalesce(%s, session_id) where id = %s""",
                         (reason.strip(), self.actor.id, run_id, session_id, row["id"]))
            return self._mark_dict(conn, self._mark_row(conn, row["id"]))
