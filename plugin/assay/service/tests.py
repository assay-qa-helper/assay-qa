from __future__ import annotations

from psycopg.types.json import Jsonb

from assay.errors import Conflict, Invalid, NotApproved, NotFound
from assay.models import Citation, Step, TestVersion, _plain
from assay.service.base import ServiceBase
from assay.service.pairmarks import open_marks_of

TV_SELECT = """select v.*, t.key, p.key as project_key, u.name as author,
                 ap.approver as approved_by, ap.created_at as approved_at
               , os.key as origin_session, v1.provenance as origin_provenance
               from test_versions v join tests t on t.id = v.test_id join projects p on p.id = t.project_id
               join users u on u.id = v.author_id
               left join test_versions v1 on v1.test_id = v.test_id and v1.version = 1
               left join sessions os on os.id = v1.session_id
               left join lateral (select au.name as approver, a.created_at from approvals a join users au on au.id = a.approver_id
                                  where a.subject_kind = 'test_version' and a.subject_id = v.id
                                  order by a.created_at limit 1) ap on true"""
FIELDS = ("title", "preconditions", "steps", "story_ref", "knowledge_revision_ids")
BASES = ("rule", "observed", "imported")  # imported: the step is the test-management tool's own text


STEP_FIELDS = ("action", "expected", "basis", "citation", "app")


def step_from(d: dict) -> Step:
    """A Step from stored or given JSON; keys a newer version may add are ignored rather than crashing."""
    return Step(**{k: d[k] for k in STEP_FIELDS if k in d})


def _steps(steps) -> list[Step]:
    out = []
    for s in steps or []:
        s = s if isinstance(s, Step) else step_from(s)
        if not s.action.strip() or not s.expected.strip():
            raise Invalid("every step needs an action and an expected result")
        if s.basis not in BASES:
            raise Invalid(f"step basis must be one of {list(BASES)}")
        if s.basis == "imported" and not s.citation:
            raise Invalid("an imported step cites the snapshot of the tool it came from (<source id>::<tool key>)")
        out.append(s)
    if not out:
        raise Invalid("a test needs at least one step")
    return out


class TestsMixin(ServiceBase):
    def _tv(self, conn, r) -> TestVersion:
        kids = [x["knowledge_revision_id"] for x in conn.execute(
            "select knowledge_revision_id from test_version_knowledge where test_version_id = %s order by ctid", (r["id"],))]
        return TestVersion(r["id"], r["key"], r["project_key"], r["version"], r["title"], r["preconditions"],
                           [step_from(s) for s in r["steps"]], r["story_ref"], r["status"], kids, r["author"],
                           r["approved_by"], r["approved_at"], r["created_at"], r.get("area_ref"), self._marks(conn, r["test_id"]),
                           [a["key"] for a in self._areas_of(conn, r["test_id"])],
                           r.get("origin_session"), r.get("origin_provenance"), r.get("agent_run_id"),
                           open_marks_of(conn, "test", r["test_id"]))

    # ---- areas: a membership beside the test; changing it makes no new version and needs no approval ----

    @staticmethod
    def _areas_of(conn, test_id) -> list[dict]:
        return [dict(r) for r in conn.execute(
            """select a.key, r.name, r.status from test_areas ta join areas a on a.id = ta.area_id
               join lateral (select name, status from area_revisions where area_id = a.id
                             order by version desc limit 1) r on true
               where ta.test_id = %s order by a.seq""", (test_id,))]

    @staticmethod
    def _project_areas(conn, project_id, area_keys) -> dict:
        """{key: area id} for the named areas, in the order given, duplicates dropped; every key must be an area of
        the project."""
        if not isinstance(area_keys, (list, tuple)) or not all(isinstance(k, str) and k for k in area_keys):
            raise Invalid("areas are a list of area keys")
        keys = list(dict.fromkeys(area_keys))
        found = {r["key"]: r for r in conn.execute(
            "select id, key, project_id from areas where key = any(%s) and project_id = %s", (keys, project_id))}
        for k in keys:
            if k not in found:
                raise Invalid(f"area {k} is not an area of this project")
        return {k: found[k]["id"] for k in keys}

    def _membership_change(self, conn, test_id, add=(), remove=()):
        for aid in remove:
            if conn.execute("delete from test_areas where test_id = %s and area_id = %s", (test_id, aid)).rowcount:
                conn.execute("insert into test_area_events (test_id, area_id, action, actor_id) values (%s,%s,'removed',%s)",
                             (test_id, aid, self.actor.id))
        for aid in add:
            if conn.execute("""insert into test_areas (test_id, area_id, added_by) values (%s,%s,%s)
                               on conflict do nothing""", (test_id, aid, self.actor.id)).rowcount:
                conn.execute("insert into test_area_events (test_id, area_id, action, actor_id) values (%s,%s,'added',%s)",
                             (test_id, aid, self.actor.id))

    def _member_ids(self, conn, test_id) -> set:
        return {r["area_id"] for r in conn.execute("select area_id from test_areas where test_id = %s", (test_id,))}

    def _add_test_areas(self, conn, key: str, area_keys) -> list[dict]:
        """Add memberships on the caller's connection (for bulk actions); the whole call is checked first."""
        t = self._test_row(conn, key)
        if not area_keys:
            raise Invalid("name at least one area")
        area_keys = [self._live_area_key(conn, k) if isinstance(k, str) else k for k in area_keys]
        ids = self._project_areas(conn, t["project_id"], area_keys)
        for k in ids:
            self._refuse_retired(conn, k)
        self._membership_change(conn, t["id"], add=list(ids.values()))
        return self._areas_of(conn, t["id"])

    def _remove_test_areas(self, conn, key: str, area_keys) -> list[dict]:
        t = self._test_row(conn, key)
        if not area_keys:
            raise Invalid("name at least one area")
        ids = self._project_areas(conn, t["project_id"], area_keys)
        have = self._member_ids(conn, t["id"])
        missing = [k for k, aid in ids.items() if aid not in have]
        if missing:
            raise Invalid(f"test {key} is not in area(s) {', '.join(missing)}")
        self._membership_change(conn, t["id"], remove=list(ids.values()))
        return self._areas_of(conn, t["id"])

    def _move_test_area(self, conn, key: str, from_area: str, to_area: str) -> list[dict]:
        t = self._test_row(conn, key)
        to_area = self._live_area_key(conn, to_area) if isinstance(to_area, str) else to_area
        ids = self._project_areas(conn, t["project_id"], [from_area, to_area])
        self._refuse_retired(conn, to_area)
        if from_area == to_area:
            raise Invalid("moving a test needs two different areas")
        if ids[from_area] not in self._member_ids(conn, t["id"]):
            raise Invalid(f"test {key} is not in area {from_area}")
        self._membership_change(conn, t["id"], add=[ids[to_area]], remove=[ids[from_area]])
        return self._areas_of(conn, t["id"])

    def test_area_changes(self, key: str) -> list[dict]:
        """Every membership change of a test, oldest first: who added or removed which area, and when."""
        with self.db.connect() as conn:
            t = self._resolve_key(conn, "test", key, missing=f"test {key} does not exist")
            return self._area_changes(conn, t["id"])

    @staticmethod
    def _area_changes(conn, test_id) -> list[dict]:
        return [_plain(dict(r)) for r in conn.execute(
            """select e.action, a.key as area, r.name as area_name, u.name as by, e.at
               from test_area_events e join areas a on a.id = e.area_id join users u on u.id = e.actor_id
               join lateral (select name from area_revisions where area_id = a.id order by version desc limit 1) r on true
               where e.test_id = %s order by e.at, e.id""", (test_id,))]

    def test_areas(self, key: str) -> list[dict]:
        with self.db.connect() as conn:
            t = self._resolve_key(conn, "test", key, missing=f"test {key} does not exist")
            return self._areas_of(conn, t["id"])

    def add_test_areas(self, key: str, area_keys: list[str]) -> list[dict]:
        with self.db.connect() as conn:
            return self._add_test_areas(conn, key, area_keys)

    def remove_test_areas(self, key: str, area_keys: list[str]) -> list[dict]:
        with self.db.connect() as conn:
            return self._remove_test_areas(conn, key, area_keys)

    def move_test_area(self, key: str, from_area: str, to_area: str) -> list[dict]:
        with self.db.connect() as conn:
            return self._move_test_area(conn, key, from_area, to_area)

    def _marks(self, conn, test_id) -> dict:
        t = conn.execute("""select t.obsolete_at, t.needs_change_note, t.needs_change_at, u.name as by
                              from tests t left join users u on u.id = t.needs_change_by where t.id = %s""",
                         (test_id,)).fetchone()
        return {"obsolete": t["obsolete_at"] is not None,
                "needs_change": ({"note": t["needs_change_note"], "at": t["needs_change_at"], "by": t["by"]}
                                 if t["needs_change_at"] is not None else None)}

    def _test_row(self, conn, key: str):
        return self._resolve_key(conn, "test", key, missing=f"test {key} does not exist", lock=True)

    def test_marks(self, key: str) -> dict:
        with self.db.connect() as conn:
            t = self._resolve_key(conn, "test", key, missing=f"test {key} does not exist")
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
                        agent_run_id=None):
        if not title or not title.strip():
            raise Invalid("a test needs a title")
        steps = _steps(steps)
        t = conn.execute("select project_id, origin from tests where id = %s", (test_id,)).fetchone()
        project_id = t["project_id"]
        named = sorted({s.app for s in steps if s.app is not None})
        if named:
            from assay import apps

            settings = conn.execute("select settings from projects where id = %s", (project_id,)).fetchone()["settings"]
            known = apps.apps_of(settings)
            unknown = [a for a in named if a not in known]
            if unknown:
                raise Invalid(f"no app {unknown[0]} in this project; steps can act on {', '.join(known)}")
        if t["origin"] == "exploration" and not story_ref:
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
        for s in steps:  # an imported step is the tool's own text: it cites the snapshot of what the tool said
            if s.basis == "imported":
                sid = self._uuid(s.citation.split("::", 1)[0].strip(), "source id")
                kind = conn.execute("select kind from sources where id = %s", (sid,)).fetchone()
                if not kind or kind["kind"] != "tm_snapshot":
                    raise Invalid("an imported step cites a snapshot of the test-management tool (written by "
                                  "assay tm import), not another source")
        run_id, session_id = self._provenance(conn, project_id, agent_run_id)
        # Version 1 always says where the test came from; a later version only when an agent run wrote it.
        provenance = "recorded" if run_id else ("unknown" if version == 1 else None)
        if not run_id and version == 1 and story_ref:
            # No agent run (the designer runs inline): the story's own session, as the 0024 backfill would say.
            srow = conn.execute("""select id from sessions where project_id = %s and subject_kind = 'story'
                                   and subject_ref = %s and merged_into is null and lifecycle <> 'cancelled'
                                   order by (lifecycle = 'open') desc, created_at desc, seq desc limit 1""",
                                (project_id, story_ref)).fetchone()
            if srow:
                session_id, provenance = srow["id"], "story"
        vid = conn.execute("""insert into test_versions (test_id, version, title, preconditions, steps, story_ref, status,
                                                         author_id, session_id, agent_run_id, provenance)
                              values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
                           (test_id, version, title, preconditions or "", Jsonb([s.to_dict() for s in steps]),
                            story_ref, status, self.actor.id, session_id, run_id, provenance)).fetchone()["id"]
        # A revision the test already cited stays (carried into a new version or a retire); only a new citation is checked.
        inherited = {r["knowledge_revision_id"] for r in conn.execute(
            """select k.knowledge_revision_id from test_version_knowledge k join test_versions v on v.id = k.test_version_id
               where v.test_id = %s and v.id <> %s""", (test_id, vid))}
        for kid in knowledge_ids or []:
            kid = self._uuid(kid, "knowledge revision id")
            kr = conn.execute("""select i.project_id, i.retired_at from knowledge_revisions r
                                 join knowledge_items i on i.id = r.item_id where r.id = %s""", (kid,)).fetchone()
            if not kr:
                raise Invalid(f"knowledge revision {kid} does not exist")
            if kid in inherited:
                pass
            elif kr["project_id"] != project_id:
                raise Invalid(f"knowledge revision {kid} belongs to another project")
            elif kr["retired_at"] is not None:
                raise Invalid(f"knowledge revision {kid} is of a retired knowledge item; cite its replacement")
            conn.execute("insert into test_version_knowledge values (%s,%s)", (vid, kid))
        return self._tv(conn, conn.execute(TV_SELECT + " where v.id = %s", (vid,)).fetchone())

    def _latest(self, conn, key: str, lock: bool = False):
        t = self._resolve_key(conn, "test", key, missing=f"test {key} does not exist", lock=lock)
        row = conn.execute(TV_SELECT + " where t.id = %s order by v.version desc limit 1", (t["id"],)).fetchone()
        return t, row

    def draft_test(self, project: str, title: str, preconditions: str, steps, story_ref=None,
                   knowledge_revision_ids=(), areas=(), area_ref=None, origin=None, agent_run_id=None) -> TestVersion:
        """`areas` become the test's memberships; a legacy `area_ref` is one more area. A test drafted with areas and
        no story came from exploration (`origin`), which is what the run rule reads. `origin="exploration"` says so
        for a draft with no areas (only the stricter value can be asked for)."""
        if origin is not None and origin not in ("exploration", "imported"):
            raise Invalid('origin can only be "exploration" (a test drafted from exploration) or "imported" (a test '
                          'that came from the test-management tool); leave it out otherwise')
        areas = () if areas is None else areas
        if not isinstance(areas, (list, tuple)) or not all(isinstance(k, str) and k for k in areas):
            raise Invalid("areas are a list of area keys")
        if area_ref is not None and not isinstance(area_ref, str):
            raise Invalid("area_ref is an area key")
        area_keys = list(dict.fromkeys([*(areas or ()), *([area_ref] if area_ref else [])]))
        if origin != "imported":  # an imported test keeps its origin whatever its areas: it runs like a story test
            origin = "exploration" if origin == "exploration" or (area_keys and not story_ref) else "story"
        with self.db.connect() as conn:
            proj = conn.execute("select * from projects where key = %s for update", (project,)).fetchone()
            if not proj:
                self._project_row(conn, project)
            self._project_areas(conn, proj["id"], area_keys)
            seq = conn.execute("select coalesce(max(seq), 0) + 1 as n from tests where project_id = %s",
                               (proj["id"],)).fetchone()["n"]
            key = f"{project}-T{seq}"
            tid = conn.execute("insert into tests (project_id, key, seq, origin) values (%s,%s,%s,%s) returning id",
                               (proj["id"], key, seq, origin)).fetchone()["id"]
            tv = self._insert_version(conn, tid, 1, title, preconditions, steps, story_ref, knowledge_revision_ids,
                                      agent_run_id=agent_run_id)
            if area_keys:
                self._add_test_areas(conn, key, area_keys)
                tv = self._tv(conn, conn.execute(TV_SELECT + " where v.id = %s", (tv.id,)).fetchone())
            return tv

    def revise_test(self, key: str, base_version: int, agent_run_id=None, **fields) -> TestVersion:
        if {"areas", "area_ref"} & set(fields):
            raise Invalid("areas are not part of a test version; change them with assay test area-add, area-remove "
                          "or area-move")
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
            # A step imported from the tool whose words were changed here is no longer the tool's text.
            was = {(s.action, s.expected) for s in current.steps if s.basis == "imported"}
            merged["steps"] = [
                Step(s.action, s.expected, "rule", s.citation, getattr(s, "app", None))
                if s.basis == "imported" and (s.action, s.expected) not in was else s
                for s in (x if isinstance(x, Step) else step_from(x) for x in merged["steps"])]
            return self._insert_version(conn, t["id"], current.version + 1, merged["title"], merged["preconditions"],
                                        merged["steps"], merged["story_ref"], merged["knowledge_revision_ids"],
                                        agent_run_id=agent_run_id)

    def set_test_origin(self, key: str, session_ref: str) -> TestVersion:
        """The user's correction of where a test came from: version 1's session, provenance `set_by_user`."""

        with self.db.connect() as conn:
            t, _ = self._latest(conn, key, lock=True)
            project = conn.execute("select key from projects where id = %s", (t["project_id"],)).fetchone()["key"]
            session = self._session_row(conn, session_ref, project)
            conn.execute("update test_versions set session_id = %s, provenance = 'set_by_user' "
                         "where test_id = %s and version = 1", (session["id"], t["id"]))
        return self.get_test(key)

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

    def approve_test_on_import(self, key: str, version: int, tool: str, tool_status: str | None) -> TestVersion:
        """Approve an imported test because the tool calls it ready, under the status mapping the user confirmed.
        The approval says so."""
        why = f'status "{tool_status}"' if tool_status else "no status in the tool; the user chose ready"
        return self.approve_test(key, version, note=f"approved on import: {tool} {why}")

    def retire_test(self, key: str, base_version: int) -> TestVersion:
        with self.db.connect() as conn:
            t, cur = self._latest(conn, key, lock=True)
            current = self._tv(conn, cur)
            if current.version != base_version:
                raise Conflict(f"test {key} is at version {current.version}, not {base_version}", current=current.to_dict())
            return self._insert_version(conn, t["id"], current.version + 1, current.title, current.preconditions,
                                        current.steps, current.story_ref, current.knowledge_revision_ids, status="retired")

    def get_test(self, key: str, version: int | None = None) -> TestVersion:
        with self.db.connect() as conn:
            if version is None:
                _, row = self._latest(conn, key)
            else:
                t = self._resolve_key(conn, "test", key, missing=f"test {key} does not exist")
                row = conn.execute(TV_SELECT + " where t.id = %s and v.version = %s", (t["id"], version)).fetchone()
                if not row:
                    raise NotFound(f"test {key} has no version {version}")
            return self._tv(conn, row)

    def list_tests(self, project: str, status: str | None = None, area: str | None = None,
                   marks: str | None = None) -> list[TestVersion]:
        if marks not in (None, "obsolete", "needs_change"):
            raise Invalid("marks must be obsolete or needs_change")
        with self.db.connect() as conn:
            area = self._area_filter_key(conn, self._project_row(conn, project)["id"], area)
            rows = conn.execute(f"""select * from (select distinct on (x.test_id) x.* from ({TV_SELECT}) x
                                    where x.project_key = %s order by x.test_id, x.version desc) cur
                                    where (%s::text is null or status = %s)
                                    and (%s::text is null
                                         or (%s = 'none' and not exists (select 1 from test_areas ta
                                                                         where ta.test_id = cur.test_id))
                                         or exists (select 1 from test_areas ta join areas a on a.id = ta.area_id
                                                    where ta.test_id = cur.test_id and a.key = %s
                                                      and a.project_id = (select project_id from tests
                                                                          where id = cur.test_id)))
                                    and (%s::text is null
                                         or (%s = 'obsolete' and exists (select 1 from tests m where m.id = cur.test_id
                                                                         and m.obsolete_at is not null))
                                         or (%s = 'needs_change' and exists (select 1 from tests m where m.id = cur.test_id
                                                                             and m.needs_change_at is not null)))
                                    order by (select seq from tests where id = cur.test_id)""",
                                (project, status, status, area, area, area, marks, marks, marks)).fetchall()
            return [self._tv(conn, r) for r in rows]

    def test_history(self, key: str) -> list[TestVersion]:
        with self.db.connect() as conn:
            t, _ = self._latest(conn, key)
            rows = conn.execute(TV_SELECT + " where t.id = %s order by v.version", (t["id"],)).fetchall()
            return [self._tv(conn, r) for r in rows]
