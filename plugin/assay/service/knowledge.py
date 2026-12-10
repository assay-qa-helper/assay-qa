from __future__ import annotations

from psycopg.types.json import Jsonb

from assay.errors import Conflict, Invalid, NotFound
from assay.models import Citation, KnowledgeRevision, RefTarget, parse_ref
from assay.service.base import ServiceBase
from assay.service.pairmarks import close_marks_of_knowledge, open_marks_of

KNOWLEDGE_TYPES = ("heuristic", "flow", "locator", "check", "test_data", "environment", "help_doc", "domain_rule",
                   "page", "role", "entity")
# App-map types carry a small structured part next to the free-text body.
CONTROL_KINDS = ("choice", "dropdown", "toggle", "input", "editable_section", "switch", "button", "link", "list", "other")
STRUCTURED_KEYS = {"page": {"how_to_reach", "main_elements", "controls"}, "role": {"can", "cannot"},
                   "entity": {"states", "transitions"}}
STATUSES = ("proposed", "confirmed", "disputed")
UI_APPROVAL_NOTE = "via: ui"
BASES = ("documented", "answered", "observed", "inferred")
# The source kinds an explicit basis needs among the citations (`inferred` needs none).
BASIS_SOURCES = {"documented": ("document", "issue_snapshot", "code"), "answered": ("interview_answer",),
                 "observed": ("observation",)}

REV_SELECT = """select r.*, i.type, p.key as project_key, u.name as author, a.key as area_key,
                       du.name as decided_by_name, s.key as session_key, ar.agent as agent_name,
                       sr.version as supersedes_version, i.retired_at, i.retired_into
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
                                 row.get("planned_when"), row.get("planned_flag"), bool(row.get("planned_removal")),
                                 row.get("retired_at"), row.get("retired_into"),
                                 open_marks_of(conn, "knowledge", row["item_id"]))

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

    def _derive_basis(self, conn, citations, basis: str | None = None) -> str:
        """How a rule is known: an explicit basis wins; else the strongest kind of source it cites."""
        if basis is not None:
            if basis not in BASES:
                raise Invalid(f"basis must be one of {list(BASES)}")
            return basis
        kinds = {r["kind"] for r in conn.execute("select kind from sources where id = any(%s)",
                                                 ([self._uuid(c.source_id) for c in citations],))} if citations else set()
        if "interview_answer" in kinds:
            return "answered"
        if kinds & {"document", "issue_snapshot", "code"}:
            return "documented"
        if "observation" in kinds:
            return "observed"
        return "inferred"

    def _check_basis(self, conn, citations, basis: str | None) -> None:
        """A basis given explicitly may not claim more than the citations support: `documented` needs a cited
        document, issue snapshot or code; `answered` an interview answer; `observed` an observation. `inferred` is
        always allowed."""
        if basis is None:
            return
        if basis not in BASES:
            raise Invalid(f"basis must be one of {list(BASES)}")
        need = BASIS_SOURCES.get(basis)
        if not need:
            return
        kinds = {r["kind"] for r in conn.execute("select kind from sources where id = any(%s)",
                                                 ([self._uuid(c.source_id) for c in citations],))} if citations else set()
        if not kinds & set(need):
            raise Invalid(f"basis {basis} needs a cited {' or '.join(k.replace('_', ' ') for k in need)} source")

    def _insert_revision(self, conn, item_id, version, title, body, status, citations, supersedes=None, structured=None,
                         note=None, agent_run_id=None, *, basis=None, pending=False, decided=False, decision_note=None,
                         session=None, derived_from=(), planned_for=None, planned_when=None, planned_flag=None,
                         planned_removal=False):
        if status not in STATUSES:
            raise Invalid(f"status must be one of {list(STATUSES)}")
        if not title or body is None:
            raise Invalid("knowledge needs a title and a body")
        item = conn.execute("""select i.project_id, p.key from knowledge_items i join projects p on p.id = i.project_id
                               where i.id = %s""", (item_id,)).fetchone()
        run_id, session_id = self._provenance(conn, item["project_id"], agent_run_id)
        if session_id is None and session:

            session_id = self._session_row(conn, session, item["key"])["id"]
        basis = self._derive_basis(conn, citations, basis)
        actor = self.actor.id if decided else None
        rid = conn.execute("""insert into knowledge_revisions (item_id, version, title, body, status, author_id, supersedes,
                                                                structured, note, session_id, agent_run_id, basis, pending,
                                                                decided_by, decided_at, decision_note, planned_for,
                                                                planned_when, planned_flag, planned_removal)
                              values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                                      case when %s then now() end,%s,%s,%s,%s,%s) returning id""",
                           (item_id, version, title, body, status, self.actor.id, supersedes,
                            Jsonb(structured or {}), note, session_id, run_id, basis, pending, actor, decided,
                            decision_note, planned_for, planned_when, planned_flag, planned_removal)).fetchone()["id"]
        for c in citations:
            conn.execute("insert into citations (revision_id, source_id, quote) values (%s,%s,%s)",
                         (rid, self._uuid(c.source_id), c.quote))
        for text in derived_from:
            target, _ = parse_ref(text, lambda kind, key: self._resolve_ref_key(conn, item["project_id"], kind, key))
            self._insert_ref(conn, item["project_id"], RefTarget("knowledge", item_id, version), "derived_from", target)
        return self._revision(conn, conn.execute(REV_SELECT + " where r.id = %s", (rid,)).fetchone())

    def _current_row(self, conn, iid):
        """The item's current revision (latest that is not pending)."""
        return conn.execute(REV_SELECT + " where r.id = (select id from knowledge_current where item_id = %s)",
                            (iid,)).fetchone()

    def _area_id(self, conn, project_id, area: str | None):
        if not area:
            return None
        area = self._live_area_key(conn, area, project_id)  # a merged area's content lives in its target
        row = self._resolve_in_project(conn, "area", area, project_id, f"area {area} does not exist",
                                       f"area {area} belongs to another project")
        return row["id"]

    def propose_knowledge(self, project: str, type: str, title: str, body: str,
                          citations: list[Citation], area: str | None = None,
                          structured: dict | None = None, agent_run_id=None, basis: str | None = None,
                          session: str | None = None, derived_from=()) -> KnowledgeRevision:
        if type not in KNOWLEDGE_TYPES:
            raise Invalid(f"knowledge type must be one of {list(KNOWLEDGE_TYPES)}")
        structured = _check_structured(type, structured)
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            self._check_citations(conn, pid, citations)
            self._check_basis(conn, citations, basis)
            area_id = self._area_id(conn, pid, area)
            item_id = conn.execute("insert into knowledge_items (project_id, type, area_id) values (%s,%s,%s) returning id",
                                   (pid, type, area_id)).fetchone()["id"]
            return self._insert_revision(conn, item_id, 1, title, body, "proposed", citations, structured=structured,
                                         agent_run_id=agent_run_id, basis=basis, session=session,
                                         derived_from=derived_from)

    def revise_knowledge(self, item_id, base_version: int, *, title=None, body=None, status=None,
                         citations=None, structured=None, area=None, note=None,
                         agent_run_id=None, basis=None, session=None, derived_from=(), planned_for=None,
                         planned_when=None, planned_flag=None, planned_removal=False) -> KnowledgeRevision:
        with self.db.connect() as conn:
            return self._revise_in(conn, item_id, base_version, title=title, body=body, status=status,
                                   citations=citations, structured=structured, area=area, note=note,
                                   agent_run_id=agent_run_id, basis=basis, session=session, derived_from=derived_from,
                                   planned_for=planned_for, planned_when=planned_when, planned_flag=planned_flag,
                                   planned_removal=planned_removal)

    def _revise_in(self, conn, item_id, base_version: int, *, title=None, body=None, status=None, citations=None,
                   structured=None, area=None, note=None, agent_run_id=None, basis=None, session=None,
                   derived_from=(), planned_for=None, planned_when=None, planned_flag=None,
                   planned_removal=False) -> KnowledgeRevision:
        iid = self._uuid(item_id, "knowledge item id")
        if planned_flag and not planned_for:
            raise Invalid("a flag needs the story it is planned for: pass --planned-for KEY")
        if (planned_when or planned_removal) and not planned_for:
            raise Invalid("planned_when and planned_removal need the story it is planned for: pass --planned-for KEY")
        item = conn.execute("select * from knowledge_items where id = %s for update", (iid,)).fetchone()
        if not item:
            raise NotFound(f"knowledge item {iid} does not exist")
        self._refuse_retired_item(item)
        current = self._revision(conn, self._current_row(conn, iid))
        version = conn.execute("select max(version) as v from knowledge_revisions where item_id = %s",
                               (iid,)).fetchone()["v"] + 1
        if current.version != base_version:
            raise Conflict(f"knowledge item {iid} is at version {current.version}, not {base_version}",
                           current=current.to_dict())
        new_cites = current.citations if citations is None else list(citations)
        if citations is not None:
            self._check_citations(conn, item["project_id"], new_cites)
        self._check_basis(conn, new_cites, basis)
        new_structured = current.structured if structured is None else _check_structured(item["type"], structured)
        if area is not None:
            conn.execute("update knowledge_items set area_id = %s where id = %s",
                         (self._area_id(conn, item["project_id"], area), iid))
        if citations is not None and new_cites != current.citations:
            new_basis = self._derive_basis(conn, new_cites, basis)
        else:
            new_basis = basis or current.basis
        content_changed = ((title is not None and title != current.title)
                           or (body is not None and body != current.body)
                           or (citations is not None and new_cites != current.citations)
                           or new_structured != current.structured
                           or new_basis != current.basis)
        extra = dict(basis=new_basis, session=session, derived_from=derived_from)
        # What a rule says never changes under a user's decision (confirmed, or disputed / retired): the change waits
        # as a proposal until the user accepts it. The exception is the user's own edit saved as confirmed.
        if planned_for:
            extra.update(pending=True, planned_for=planned_for, planned_when=planned_when,
                         planned_flag=planned_flag, planned_removal=planned_removal)
            new_status = "proposed"
        elif current.status in ("confirmed", "disputed") and content_changed and status in (None, "proposed"):
            extra.update(pending=True)
            new_status = "proposed"
        elif status == "confirmed" and content_changed:
            extra.update(decided=True)
            new_status = "confirmed"
        else:
            new_status = status if status is not None else ("proposed" if content_changed else current.status)
        return self._insert_revision(conn, iid, version,
                                     current.title if title is None else title,
                                     current.body if body is None else body,
                                     new_status, new_cites, supersedes=current.id, structured=new_structured,
                                     note=note, agent_run_id=agent_run_id, **extra)

    def _refuse_retired_item(self, item) -> None:
        """A retired item takes no new revision and no decision (the database refuses too, with a terser message)."""
        if item["retired_at"] is None:
            return
        into = f" (merged into {item['retired_into']})" if item["retired_into"] else ""
        raise Invalid(f"knowledge item {item['id']} is retired{into}; unretire it with: assay kb unretire {item['id']}")

    def retire_knowledge(self, item_id, into: str | None, note: str) -> dict:
        """Retire an item: it leaves current knowledge and takes no new revision; its history stays readable. `into`
        names the item that replaces it. The item's open pair marks are closed (note "item retired"); their count is
        returned as `closed_marks`."""
        if not note or not note.strip():
            raise Invalid("retiring a knowledge item needs a note: say why")
        iid = self._uuid(item_id, "knowledge item id")
        into_id = self._uuid(into, "knowledge item id") if into else None
        with self.db.connect() as conn:
            self._lock_items(conn, [iid] + ([into_id] if into_id else []))
            item = conn.execute("select * from knowledge_items where id = %s", (iid,)).fetchone()
            if not item:
                raise NotFound(f"knowledge item {iid} does not exist")
            if item["retired_at"] is not None:
                raise Invalid(f"knowledge item {iid} is already retired")
            if into_id:
                if into_id == iid:
                    raise Invalid("an item cannot be retired into itself")
                target = conn.execute("select * from knowledge_items where id = %s", (into_id,)).fetchone()
                if not target:
                    raise NotFound(f"knowledge item {into_id} does not exist")
                if target["project_id"] != item["project_id"]:
                    raise Invalid(f"knowledge item {into_id} belongs to another project")
                if target["retired_at"] is not None:
                    raise Invalid(f"knowledge item {into_id} is retired: retire into a live item")
            conn.execute("""update knowledge_items set retired_at = now(), retired_by = %s, retired_into = %s,
                            retire_note = %s where id = %s""", (self.actor.id, into_id, note.strip(), iid))
            closed = close_marks_of_knowledge(conn, iid, self.actor.id, "item retired")
            return {"item": str(iid), "into": str(into_id) if into_id else None, "closed_marks": closed}

    def unretire_knowledge(self, item_id) -> dict:
        iid = self._uuid(item_id, "knowledge item id")
        with self.db.connect() as conn:
            item = conn.execute("select * from knowledge_items where id = %s for update", (iid,)).fetchone()
            if not item:
                raise NotFound(f"knowledge item {iid} does not exist")
            if item["retired_at"] is None:
                raise Invalid(f"knowledge item {iid} is not retired")
            conn.execute("""update knowledge_items set retired_at = null, retired_by = null, retired_into = null,
                            retire_note = null where id = %s""", (iid,))
            return {"item": str(iid)}

    def _pending_row(self, conn, item_id, version: int, what: str):
        """The item's revision `version`, which must be a pending proposal nobody decided yet."""
        iid = self._uuid(item_id, "knowledge item id")
        item = conn.execute("select * from knowledge_items where id = %s for update", (iid,)).fetchone()
        if not item:
            raise NotFound(f"knowledge item {iid} does not exist")
        self._refuse_retired_item(item)
        row = conn.execute(REV_SELECT + " where r.item_id = %s and r.version = %s", (iid, version)).fetchone()
        if not row:
            raise NotFound(f"knowledge item {iid} has no version {version}")
        if not row["pending"]:
            raise Invalid(f"version {version} is not a proposal; only a pending proposal can be {what}")
        return row

    def _content_of(self, conn, row) -> tuple:
        """What a revision says: title, body, structured part, citations and basis (not its area or status)."""
        cites = sorted((str(c["source_id"]), c["quote"]) for c in
                       conn.execute("select source_id, quote from citations where revision_id = %s", (row["id"],)))
        return (row["title"], row["body"], dict(row.get("structured") or {}), cites, row.get("basis"))

    def _is_stale(self, conn, proposal, current) -> bool:
        """A proposal is stale when the content it was based on differs from the current revision's content. A
        revision that only moved the item's area, or that restated the same content, leaves it open."""
        if proposal["supersedes"] is None or proposal["supersedes"] == current["id"]:
            return False
        base = conn.execute("select * from knowledge_revisions where id = %s", (proposal["supersedes"],)).fetchone()
        return self._content_of(conn, base) != self._content_of(conn, current)

    def _activated(self, conn, row) -> bool:
        """Whether a later revision was already written from this one."""
        return bool(conn.execute("select 1 from knowledge_revisions where supersedes = %s", (row["id"],)).fetchone())

    def _stale_check(self, conn, row) -> None:
        current = self._current_row(conn, row["item_id"])
        if self._is_stale(conn, row, current):
            raise Conflict(f"proposal v{row['version']} is based on v{row['supersedes_version']}, but current is "
                           f"v{current['version']}: review it again, or reject it",
                           current=self._revision(conn, current).to_dict())

    def accept_proposal(self, item_id, version: int, note: str | None = None, planned: bool = False) -> KnowledgeRevision:
        """Accept a pending proposal: a new confirmed revision with its content (or, planned, approve it for later)."""
        with self.db.connect() as conn:
            return self._accept_in(conn, item_id, version, note, planned)

    def _accept_in(self, conn, item_id, version: int, note: str | None, planned: bool) -> KnowledgeRevision:
        row = self._pending_row(conn, item_id, version, "accepted")
        if row["decided_at"]:
            raise Invalid(f"version {version} was already decided")
        if row["planned_for"] and not planned:
            raise Invalid(f"planned for {row['planned_for']}: accept --planned, or activate it when it ships")
        if planned and not row["planned_for"]:
            raise Invalid(f"version {version} is not a planned revision; accept it without --planned")
        if planned:
            conn.execute("""update knowledge_revisions set status = 'confirmed', decided_by = %s, decided_at = now(),
                            decision_note = %s where id = %s""", (self.actor.id, note, row["id"]))
            return self._revision(conn, conn.execute(REV_SELECT + " where r.id = %s", (row["id"],)).fetchone())
        self._stale_check(conn, row)
        return self._decide_into_current(conn, row, "confirmed", note, note)

    def _decide_into_current(self, conn, row, status, proposal_note, decision_note) -> KnowledgeRevision:
        """Record the decision on `row` (if still open) and write the new current revision with its content."""
        if not row["decided_at"]:
            conn.execute("update knowledge_revisions set decided_by = %s, decided_at = now(), decision_note = %s where id = %s",
                         (self.actor.id, proposal_note, row["id"]))
        rev = self._revision(conn, row)
        version = conn.execute("select max(version) as v from knowledge_revisions where item_id = %s",
                               (row["item_id"],)).fetchone()["v"] + 1
        return self._insert_revision(conn, row["item_id"], version, rev.title, rev.body, status, rev.citations,
                                     supersedes=row["id"], structured=rev.structured, basis=rev.basis, decided=True,
                                     decision_note=decision_note)

    def reject_proposal(self, item_id, version: int, reason: str) -> KnowledgeRevision:
        if not reason or not reason.strip():
            raise Invalid("rejecting a proposal needs a reason")
        with self.db.connect() as conn:
            row = self._pending_row(conn, item_id, version, "rejected")
            note = reason.strip()
            if row["decided_at"]:
                # an approved planned revision can still be withdrawn, until it was activated
                if not (row["planned_for"] and row["status"] == "confirmed" and not self._activated(conn, row)):
                    raise Invalid(f"version {version} was already decided")
                # the decision columns now hold the withdrawal; the note keeps who approved it, and when
                approved = (f"approved as planned by {row['decided_by_name']} at "
                            f"{row['decided_at'].isoformat(timespec='minutes')}"
                            + (f": {row['decision_note']}" if row["decision_note"] else ""))
                note = f"{approved}; withdrawn by {self.actor.name}: {note}"
            conn.execute("""update knowledge_revisions set status = 'disputed', decided_by = %s, decided_at = now(),
                            decision_note = %s where id = %s""", (self.actor.id, note, row["id"]))
            return self._revision(conn, conn.execute(REV_SELECT + " where r.id = %s", (row["id"],)).fetchone())

    def activate_planned(self, item_id, version: int, note: str | None = None) -> KnowledgeRevision:
        """Make an approved planned revision current (the story shipped). A planned removal retires the rule."""
        with self.db.connect() as conn:
            row = self._pending_row(conn, item_id, version, "activated")
            if not (row["planned_for"] and row["decided_at"] and row["status"] == "confirmed"):
                raise Invalid(f"version {version} is not an approved planned revision: "
                              f"accept it first with kb accept --planned")
            if self._activated(conn, row):
                raise Invalid(f"version {version} was already activated")
            self._stale_check(conn, row)
            if row["planned_removal"]:
                text = f"retired by {row['planned_for']}" + (f": {note}" if note else "")
                return self._decide_into_current(conn, row, "disputed", None, text)
            return self._decide_into_current(conn, row, "confirmed", None, note)

    def _lock_items(self, conn, ids) -> list:
        """Lock knowledge items in id order, so overlapping batches cannot deadlock each other. Returns the ids locked,
        in that order."""
        return [r["id"] for r in conn.execute("select id from knowledge_items where id = any(%s) order by id for update",
                                              (list(ids),))]

    def confirm_many(self, project: str, items: list[tuple[str, int]]) -> list[KnowledgeRevision]:
        """Decide many proposals at once, all or nothing (one transaction; one refusal undoes everything). Each
        (item, version) is a pending proposal (accepted) or the item's current proposed revision (confirmed).
        Planned revisions are decided one at a time."""
        if not items:
            raise Invalid("nothing to confirm")
        out = []
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            self._lock_items(conn, [self._uuid(i, "knowledge item id") for i, _ in items])
            for item_id, version in items:
                iid = self._uuid(item_id, "knowledge item id")
                owner = conn.execute("select project_id from knowledge_items where id = %s", (iid,)).fetchone()
                if owner and owner["project_id"] != pid:
                    raise Invalid(f"knowledge item {iid} is not in project {project}")
                row = conn.execute(REV_SELECT + " where r.item_id = %s and r.version = %s", (iid, version)).fetchone()
                if not row:
                    raise Conflict(f"{iid} has no version {version}")
                title = row["title"]
                if row["planned_for"]:
                    raise Conflict(f"'{title}' is planned for {row['planned_for']}: decide it on its own")
                if row["pending"]:
                    if row["decided_at"]:
                        raise Conflict(f"'{title}' v{version} was already decided")
                    try:
                        out.append(self._accept_in(conn, iid, version, UI_APPROVAL_NOTE, False))
                    except Conflict as e:
                        raise Conflict(f"'{title}': {e}", current=getattr(e, "current", None)) from e
                    continue
                current = self._current_row(conn, iid)
                if current["version"] != version or current["status"] != "proposed":
                    raise Conflict(f"'{title}' v{version} is not waiting for a decision")
                out.append(self._revise_in(conn, iid, version, status="confirmed", note=UI_APPROVAL_NOTE))
        return out

    def open_proposals(self, item_id) -> list[KnowledgeRevision]:
        """Pending proposals nobody decided yet, oldest first. `supersedes_version` tells whether one is stale."""
        iid = self._uuid(item_id, "knowledge item id")
        with self.db.connect() as conn:
            if not conn.execute("select 1 from knowledge_items where id = %s", (iid,)).fetchone():
                raise NotFound(f"knowledge item {iid} does not exist")
            rows = conn.execute(REV_SELECT + " where r.item_id = %s and r.pending and r.decided_at is null "
                                "order by r.version", (iid,)).fetchall()
            return [self._revision(conn, r) for r in rows]

    def _current_for_story(self, conn, project_id, story_key: str | None) -> dict:
        """{item_id: REV_SELECT row} of the project's current knowledge, each item's approved planned revision for
        `story_key` replacing its current revision. Approved planned = pending, planned for the story and confirmed;
        a planned revision whose `supersedes` is no longer the current revision is stale (or already activated)
        and is not used. An approved planned removal drops the item from the story's view.
        (A run's per-environment flag view is computed on the run's steps, not here.)"""
        cur = {r["item_id"]: r for r in conn.execute(
            REV_SELECT + " where i.project_id = %s and r.id in (select id from knowledge_current)",
            (project_id,)).fetchall()}
        current = dict(cur)
        if story_key:
            for p in conn.execute(
                    REV_SELECT + " where i.project_id = %s and r.pending and r.status = 'confirmed'"
                    " and r.planned_for = %s"
                    " and not exists (select 1 from knowledge_revisions n where n.supersedes = r.id)"
                    " order by r.version", (project_id, story_key)).fetchall():
                c = current.get(p["item_id"])
                if c is not None and not self._is_stale(conn, p, c):
                    if p["planned_removal"]:
                        del cur[p["item_id"]]
                    else:
                        cur[p["item_id"]] = p
        return cur

    def list_knowledge(self, project: str, type: str | None = None, status: str | None = None,
                       area: str | None = None, for_story: str | None = None) -> list[KnowledgeRevision]:
        """The project's current knowledge. With `for_story`, the planned knowledge approved for that story replaces
        the current revision of its items (the story's own view of the product)."""
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            area = self._area_filter_key(conn, pid, area)
            if for_story:
                rows = [r for r in self._current_for_story(conn, pid, for_story).values()
                        if (type is None or r["type"] == type) and (status is None or r["status"] == status)
                        and (area is None or r["area_key"] == area)]
                return [self._revision(conn, r) for r in sorted(rows, key=lambda r: r["title"])]
            rows = conn.execute(f"""select * from ({REV_SELECT} where r.id in (select id from knowledge_current)) cur
                                    where project_key = %s
                                      and (%s::text is null or type = %s) and (%s::text is null or status = %s)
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
