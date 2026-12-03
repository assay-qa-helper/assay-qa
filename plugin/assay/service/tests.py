from __future__ import annotations

from psycopg.types.json import Jsonb

from assay.errors import Conflict, Invalid, NotApproved, NotFound
from assay.models import Citation, Step, TestVersion, _plain
from assay.service.base import ServiceBase

TV_SELECT = """select v.*, t.key, p.key as project_key, u.name as author,
                 ap.approver as approved_by, ap.created_at as approved_at
               from test_versions v join tests t on t.id = v.test_id join projects p on p.id = t.project_id
               join users u on u.id = v.author_id
               left join lateral (select au.name as approver, a.created_at from approvals a join users au on au.id = a.approver_id
                                  where a.subject_kind = 'test_version' and a.subject_id = v.id
                                  order by a.created_at limit 1) ap on true"""
FIELDS = ("title", "preconditions", "steps", "story_ref", "knowledge_revision_ids", "area_ref")
BASES = ("rule", "observed")


def _steps(steps) -> list[Step]:
    out = []
    for s in steps or []:
        s = s if isinstance(s, Step) else Step(**s)
        if not s.action.strip() or not s.expected.strip():
            raise Invalid("every step needs an action and an expected result")
        if s.basis not in BASES:
            raise Invalid(f"step basis must be one of {list(BASES)}")
        out.append(s)
    if not out:
        raise Invalid("a test needs at least one step")
    return out


class TestsMixin(ServiceBase):
    def _tv(self, conn, r) -> TestVersion:
        kids = [x["knowledge_revision_id"] for x in conn.execute(
            "select knowledge_revision_id from test_version_knowledge where test_version_id = %s order by ctid", (r["id"],))]
        return TestVersion(r["id"], r["key"], r["project_key"], r["version"], r["title"], r["preconditions"],
                           [Step(**s) for s in r["steps"]], r["story_ref"], r["status"], kids, r["author"],
                           r["approved_by"], r["approved_at"], r["created_at"], r.get("area_ref"), self._marks(conn, r["test_id"]))

    def _marks(self, conn, test_id) -> dict:
        t = conn.execute("""select t.obsolete_at, t.needs_change_note, t.needs_change_at, u.name as by
                              from tests t left join users u on u.id = t.needs_change_by where t.id = %s""",
                         (test_id,)).fetchone()
        return {"obsolete": t["obsolete_at"] is not None,
                "needs_change": ({"note": t["needs_change_note"], "at": t["needs_change_at"], "by": t["by"]}
                                 if t["needs_change_at"] is not None else None)}

    def _test_row(self, conn, key: str):
        t = conn.execute("select * from tests where key = %s for update", (key,)).fetchone()
        if not t:
            raise NotFound(f"test {key} does not exist")
        return t

    def test_marks(self, key: str) -> dict:
        with self.db.connect() as conn:
            t = conn.execute("select id from tests where key = %s", (key,)).fetchone()
            if not t:
                raise NotFound(f"test {key} does not exist")
            return _plain(self._marks(conn, t["id"]))

    def mark_obsolete(self, key: str) -> dict:
        return self.mark_many([key], "mark_obsolete")[key]

    def restore_test(self, key: str) -> dict:
        return self.mark_many([key], "restore")[key]

    def mark_needs_change(self, key: str, note: str) -> dict:
        return self.mark_many([key], "mark_needs_change", note)[key]

    def mark_many(self, keys: list[str], action: str, note: str | None = None) -> dict:
        """Mark several tests in one transaction; returns {key: marks}."""
        with self.db.connect() as conn:
            return self._apply_marks(conn, keys, action, note)

    def _apply_marks(self, conn, keys: list[str], action: str, note: str | None = None) -> dict:
        """The marks write, on the caller's connection, so a bulk action can run it inside its own transaction.
        All keys are checked before anything is written; any failure leaves nothing changed."""
        if action not in ("mark_obsolete", "restore", "mark_needs_change"):
            raise Invalid("a mark action is mark_obsolete, restore or mark_needs_change")
        if action == "mark_needs_change" and (not note or not note.strip()):
            raise Invalid("a needs-change mark needs a note saying what must change")
        tests = [self._test_row(conn, k) for k in dict.fromkeys(keys)]
        for t in tests:
            if action == "mark_obsolete":
                conn.execute("update tests set obsolete_at = coalesce(obsolete_at, now()), obsolete_by = coalesce(obsolete_by, %s) "
                             "where id = %s", (self.actor.id, t["id"]))
            elif action == "restore":
                conn.execute("update tests set obsolete_at = null, obsolete_by = null where id = %s", (t["id"],))
            else:
                conn.execute("update tests set needs_change_note = %s, needs_change_at = now(), needs_change_by = %s "
                             "where id = %s", (note.strip(), self.actor.id, t["id"]))
        return {t["key"]: _plain(self._marks(conn, t["id"])) for t in tests}

    def clear_needs_change(self, key: str) -> dict:
        with self.db.connect() as conn:
            t = self._test_row(conn, key)
            self._clear_needs_change(conn, t["id"])
            return _plain(self._marks(conn, t["id"]))

    @staticmethod
    def _clear_needs_change(conn, test_id):
        conn.execute("update tests set needs_change_note = null, needs_change_at = null, needs_change_by = null "
                     "where id = %s", (test_id,))

    def _insert_version(self, conn, test_id, version, title, preconditions, steps, story_ref, knowledge_ids, status="draft",
                        area_ref=None):
        if not title or not title.strip():
            raise Invalid("a test needs a title")
        steps = _steps(steps)
        project_id = conn.execute("select project_id from tests where id = %s", (test_id,)).fetchone()["project_id"]
        if area_ref:
            a = conn.execute("select project_id from areas where key = %s", (area_ref,)).fetchone()
            if not a or a["project_id"] != project_id:
                raise Invalid(f"area {area_ref} is not an area of this project")
        if area_ref and not story_ref:
            uncited = [i for i, s in enumerate(steps, 1) if s.basis == "rule" and not s.citation]
            if uncited:
                raise Invalid(f"step(s) {', '.join(map(str, uncited))} of a test without a story claim a rule but cite "
                              "nothing; cite the source (<source id>::<exact quote>) or mark the step observed")
        cites = []
        for s in steps:
            if s.citation:
                if "::" not in s.citation:
                    raise Invalid("a step citation is <source id>::<exact quote>")
                sid, quote = s.citation.split("::", 1)
                cites.append(Citation(sid.strip(), quote))
        if cites:
            self._check_citations(conn, project_id, cites)
        vid = conn.execute("""insert into test_versions (test_id, version, title, preconditions, steps, story_ref, status, author_id,
                                                         area_ref)
                              values (%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
                           (test_id, version, title, preconditions or "", Jsonb([s.to_dict() for s in steps]),
                            story_ref, status, self.actor.id, area_ref)).fetchone()["id"]
        for kid in knowledge_ids or []:
            kid = self._uuid(kid, "knowledge revision id")
            if not conn.execute("select 1 from knowledge_revisions where id = %s", (kid,)).fetchone():
                raise Invalid(f"knowledge revision {kid} does not exist")
            conn.execute("insert into test_version_knowledge values (%s,%s)", (vid, kid))
        return self._tv(conn, conn.execute(TV_SELECT + " where v.id = %s", (vid,)).fetchone())

    def _latest(self, conn, key: str, lock: bool = False):
        t = conn.execute("select * from tests where key = %s" + (" for update" if lock else ""), (key,)).fetchone()
        if not t:
            raise NotFound(f"test {key} does not exist")
        row = conn.execute(TV_SELECT + " where t.key = %s order by v.version desc limit 1", (key,)).fetchone()
        return t, row

    def draft_test(self, project: str, title: str, preconditions: str, steps, story_ref=None,
                   knowledge_revision_ids=(), area_ref=None) -> TestVersion:
        with self.db.connect() as conn:
            proj = conn.execute("select * from projects where key = %s for update", (project,)).fetchone()
            if not proj:
                self._project_row(conn, project)
            seq = conn.execute("select coalesce(max(seq), 0) + 1 as n from tests where project_id = %s",
                               (proj["id"],)).fetchone()["n"]
            tid = conn.execute("insert into tests (project_id, key, seq) values (%s,%s,%s) returning id",
                               (proj["id"], f"{project}-T{seq}", seq)).fetchone()["id"]
            return self._insert_version(conn, tid, 1, title, preconditions, steps, story_ref, knowledge_revision_ids,
                                        area_ref=area_ref)

    def revise_test(self, key: str, base_version: int, **fields) -> TestVersion:
        unknown = set(fields) - set(FIELDS)
        if unknown:
            raise Invalid(f"unknown test fields: {sorted(unknown)}")
        with self.db.connect() as conn:
            t, cur = self._latest(conn, key, lock=True)
            current = self._tv(conn, cur)
            if current.version != base_version:
                raise Conflict(f"test {key} is at version {current.version}, not {base_version}", current=current.to_dict())
            merged = {f: getattr(current, f) for f in FIELDS}
            merged.update({k: v for k, v in fields.items() if v is not None})
            return self._insert_version(conn, t["id"], current.version + 1, merged["title"], merged["preconditions"],
                                        merged["steps"], merged["story_ref"], merged["knowledge_revision_ids"],
                                        area_ref=merged["area_ref"])

    def approve_test(self, key: str, version: int, accept_observed: bool = False,
                     note: str | None = None) -> TestVersion:
        """`note` says where the approval came from (the web UI records "via: ui"); it is kept beside the
        accept_observed flag."""
        with self.db.connect() as conn:
            t, cur = self._latest(conn, key, lock=True)
            if cur["version"] != version:
                raise Invalid(f"only the latest version of {key} (v{cur['version']}) can be approved")
            if cur["status"] == "retired":
                raise Invalid(f"{key} v{version} is retired")
            observed = any((s.get("basis") or "rule") == "observed" for s in cur["steps"])
            if observed and not accept_observed and cur["status"] != "approved":
                raise NotApproved(f"{key} v{version} has steps that only describe current behaviour (observed), which "
                                  "may include bugs; approve with --accept-observed")
            if cur["status"] != "approved":
                conn.execute("update test_versions set status = 'approved' where id = %s", (cur["id"],))
                conn.execute("""insert into approvals (subject_kind, subject_id, approver_id, note)
                                values ('test_version', %s, %s, %s)""",
                             (cur["id"], self.actor.id,
                              "; ".join(x for x in (note, "accept_observed" if observed else None) if x) or None))
            # A version created after the mark answers it; approving an older version does not.
            conn.execute("""update tests set needs_change_note = null, needs_change_at = null, needs_change_by = null
                            where id = %s and needs_change_at is not null and needs_change_at < %s""",
                         (t["id"], cur["created_at"]))
            return self._tv(conn, conn.execute(TV_SELECT + " where v.id = %s", (cur["id"],)).fetchone())

    def retire_test(self, key: str, base_version: int) -> TestVersion:
        with self.db.connect() as conn:
            t, cur = self._latest(conn, key, lock=True)
            current = self._tv(conn, cur)
            if current.version != base_version:
                raise Conflict(f"test {key} is at version {current.version}, not {base_version}", current=current.to_dict())
            return self._insert_version(conn, t["id"], current.version + 1, current.title, current.preconditions,
                                        current.steps, current.story_ref, current.knowledge_revision_ids, status="retired",
                                        area_ref=current.area_ref)

    def get_test(self, key: str, version: int | None = None) -> TestVersion:
        with self.db.connect() as conn:
            if version is None:
                _, row = self._latest(conn, key)
            else:
                row = conn.execute(TV_SELECT + " where t.key = %s and v.version = %s", (key, version)).fetchone()
                if not row:
                    raise NotFound(f"test {key} has no version {version}")
            return self._tv(conn, row)

    def list_tests(self, project: str, status: str | None = None, area: str | None = None,
                   marks: str | None = None) -> list[TestVersion]:
        if marks not in (None, "obsolete", "needs_change"):
            raise Invalid("marks must be obsolete or needs_change")
        with self.db.connect() as conn:
            self._project_row(conn, project)
            rows = conn.execute(f"""select * from (select distinct on (x.test_id) x.* from ({TV_SELECT}) x
                                    where x.project_key = %s order by x.test_id, x.version desc) cur
                                    where (%s::text is null or status = %s) and (%s::text is null or area_ref = %s)
                                    and (%s::text is null
                                         or (%s = 'obsolete' and exists (select 1 from tests m where m.id = cur.test_id
                                                                         and m.obsolete_at is not null))
                                         or (%s = 'needs_change' and exists (select 1 from tests m where m.id = cur.test_id
                                                                             and m.needs_change_at is not null)))
                                    order by (select seq from tests where id = cur.test_id)""",
                                (project, status, status, area, area, marks, marks, marks)).fetchall()
            return [self._tv(conn, r) for r in rows]

    def test_history(self, key: str) -> list[TestVersion]:
        with self.db.connect() as conn:
            self._latest(conn, key)
            rows = conn.execute(TV_SELECT + " where t.key = %s order by v.version", (key,)).fetchall()
            return [self._tv(conn, r) for r in rows]
