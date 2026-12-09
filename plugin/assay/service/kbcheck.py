"""`assay kb check`: a read-only look at the project's knowledge for duplicates, evidence-backed contradictions,
outdated rules and planned revisions whose story looks shipped. It changes no knowledge; it only saves an artifact."""
from __future__ import annotations

import re
from datetime import date

import psycopg

from assay.service.flags import FLAG_STALE_DAYS, flag_state_at, latest_flag_states
from assay.service.knowledge import REV_SELECT

DUP_TRGM = 0.6
DUP_LEXEME = 0.6
# Across areas (same type, different area or one side with none) the bar is higher; Task 16 tunes these on real data.
DUP_TRGM_CROSS_AREA = 0.75
DUP_LEXEME_CROSS_AREA = 0.75
TEST_DUP = 0.7  # two active tests whose title + steps text is at least this similar are a possible duplicate
MAX_DUP_PAIRS = 200
# A (type, area) group with more current items than this is not compared pair by pair; the result names it.
DUP_GROUP_LIMIT = 500
# Step statuses that mean the rule's expectation was not met; blocked, error and the like say nothing about the rule.
RULE_FAILURE_STATUSES = ("assertion_failed", "mismatch")
FLAG_RUN_DAYS = 30  # an environment counts for a flag while it had runs in this many days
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


_CUR_ITEMS = """select c.item_id, c.title || ' ' || coalesce(c.body, '') as txt, tsvector_to_array(c.tsv) as lex,
                      i.type, i.area_id
               from knowledge_current c join knowledge_items i on i.id = c.item_id
               where i.project_id = %(pid)s and c.status <> 'disputed'"""


def _dup_sql(method: str, left_sql: str, right_sql: str, same_set: bool = True) -> str:
    """The pair query over two item sets. `left_sql` and `right_sql` are SQL giving item_id, txt, lex, type, area_id
    (they may use the caller's named parameters). Two items pair when they have the same type and their similarity
    reaches the floor for them: `floor_same` in one area (no area counts as one area), `floor_cross` across areas. When
    both sets are the same set (`same_set`), each pair appears once (a.item_id < b.item_id); otherwise every
    (left, right) pair is considered. Each item's text and lexemes are computed once; the similarity once per pair.
    (type, area) groups larger than `limit` are left out (see `_kb_skipped_groups`). Parameters: limit, floor_same,
    floor_cross, max."""
    if method == "trgm":
        sim, pre = "similarity(a.txt, b.txt)", "a.txt %% b.txt"  # %% is the literal % operator
    else:
        sim = ("cardinality(array(select unnest(a.lex) intersect select unnest(b.lex)))::float8"
               " / nullif(cardinality(array(select unnest(a.lex) union select unnest(b.lex))), 0)")
        pre = "a.lex && b.lex"
    order = "a.item_id < b.item_id and " if same_set else ""
    return f"""
        with lcur as ({left_sql}),
             rcur as ({right_sql}),
             l as (select * from (select lcur.*, count(*) over (partition by lcur.type, lcur.area_id) as n
                                  from lcur) x where n <= %(limit)s),
             r as (select * from (select rcur.*, count(*) over (partition by rcur.type, rcur.area_id) as n
                                  from rcur) x where n <= %(limit)s)
        select a.item_id as a, b.item_id as b, a.type, ara.key as area_a, arb.key as area_b, s.sim as similarity
        from l a join r b on {order}a.type = b.type and {pre}
             cross join lateral (select ({sim})::float8 as sim offset 0) s
             left join areas ara on ara.id = a.area_id
             left join areas arb on arb.id = b.area_id
        where s.sim >= case when a.area_id is not distinct from b.area_id then %(floor_same)s
                            else %(floor_cross)s end
        order by similarity desc, a.item_id, b.item_id limit %(max)s"""


def knowledge_floors(method: str) -> tuple[float, float]:
    """(floor in one area, floor across areas) for knowledge items under `method`."""
    return (DUP_TRGM, DUP_TRGM_CROSS_AREA) if method == "trgm" else (DUP_LEXEME, DUP_LEXEME_CROSS_AREA)


# Active tests of project %(pid)s (not obsolete, latest version not retired): item_id, key, txt (title + steps), type,
# area_id (the first membership). Unqualified table names: it runs on whichever schema the search_path names.
TESTS_SQL = """select t.id as item_id, t.key,
                      v.title || ' ' || coalesce((select string_agg(coalesce(s->>'action', '') || ' '
                            || coalesce(s->>'expected', ''), ' ' order by o)
                            from jsonb_array_elements(case when jsonb_typeof(v.steps) = 'array' then v.steps
                                                          else '[]'::jsonb end) with ordinality as x(s, o)), '') as txt,
                      'test'::text as type,
                      (select ta.area_id from test_areas ta where ta.test_id = t.id
                       order by ta.area_id limit 1) as area_id
               from tests t join test_versions v on v.test_id = t.id
               where t.project_id = %(pid)s and t.obsolete_at is null and v.status <> 'retired'
                     and v.version = (select max(version) from test_versions where test_id = t.id)"""


def items_of_tests(tests_sql: str = TESTS_SQL) -> str:
    """A test set as `dup_candidates` takes it (item_id, txt, lex, type, area_id)."""
    return f"""select item_id, txt, tsvector_to_array(to_tsvector('simple', txt)) as lex, type, area_id
               from ({tests_sql}) q"""


def dup_candidates(conn, left_sql: str, right_sql: str, method: str, floor_same: float, floor_cross: float,
                   params: dict | None = None, same_set: bool = True, max_pairs: int = MAX_DUP_PAIRS + 1,
                   group_limit: int | None = None) -> list[dict]:
    """Pairs of items with the same type whose text is similar: the shared core of `kb check` (one set against
    itself, `same_set=True`) and the importer (incoming against target). `method` is "trgm" or "lexeme". The pair
    dicts hold {a, b, type, area_a, area_b, similarity, method}, most similar first; at most `max_pairs`."""
    if method == "trgm":
        conn.execute("select set_config('pg_trgm.similarity_threshold', %s, true)",
                     (str(min(floor_same, floor_cross)),))
    sql = _dup_sql(method, left_sql, right_sql, same_set)
    limit = DUP_GROUP_LIMIT if group_limit is None else group_limit
    rows = conn.execute(sql, {**(params or {}), "limit": limit, "floor_same": floor_same,
                              "floor_cross": floor_cross, "max": max_pairs}).fetchall()
    return [{"a": r["a"], "b": r["b"], "type": r["type"], "area_a": r["area_a"], "area_b": r["area_b"],
             "similarity": r["similarity"], "method": method} for r in rows]


class KbCheckMixin:
    def _dup_candidates(self, conn, left_sql: str, right_sql: str, method: str, floor_same: float, floor_cross: float,
                        params: dict | None = None, same_set: bool = True, max_pairs: int = MAX_DUP_PAIRS + 1,
                        group_limit: int | None = None) -> list[dict]:
        """`dup_candidates`, kept as a method for the mixin's callers."""
        return dup_candidates(conn, left_sql, right_sql, method, floor_same, floor_cross, params, same_set,
                              max_pairs, group_limit)

    def _kb_duplicate_rows(self, conn, pid, method: str):
        return self._dup_candidates(conn, _CUR_ITEMS, _CUR_ITEMS, method, *knowledge_floors(method),
                                    params={"pid": pid}, max_pairs=MAX_DUP_PAIRS + 1)

    def _kb_skipped_groups(self, conn, pid) -> list[dict]:
        """(type, area) groups too large to compare pair by pair: they are not checked, and the result says so."""
        rows = conn.execute(f"""select cur.type, ar.key as area, count(*) as items from ({_CUR_ITEMS}) cur
                                left join areas ar on ar.id = cur.area_id
                                group by cur.type, ar.key having count(*) > %(limit)s order by cur.type, ar.key""",
                            {"pid": pid, "limit": DUP_GROUP_LIMIT}).fetchall()
        return [{"type": r["type"], "area": r["area"], "items": r["items"]} for r in rows]

    def _kb_duplicates(self, conn, pid, method: str) -> tuple[list[dict], bool, str]:
        """(pairs, truncated, method actually used). A database error in the trgm query (pg_trgm missing, say) falls
        back to the lexeme method."""
        rows = None
        if method == "trgm":
            try:
                with conn.transaction():
                    rows = self._kb_duplicate_rows(conn, pid, "trgm")
            except psycopg.Error as e:
                if e.sqlstate is None:  # raised by the client (a malformed query), not by the database: a bug
                    raise
                method = "lexeme"
        if rows is None:
            rows = self._kb_duplicate_rows(conn, pid, "lexeme")
        truncated = len(rows) > MAX_DUP_PAIRS
        rows = rows[:MAX_DUP_PAIRS]
        linked = set()
        if rows:
            ids = list({r[k] for r in rows for k in ("a", "b")})
            for x in conn.execute("""select from_id, to_id from refs where rel = 'duplicates' and from_kind = 'knowledge'
                                       and to_kind = 'knowledge' and project_id = %s
                                       and from_id = any(%s) and to_id = any(%s)""", (pid, ids, ids)):
                linked.add(frozenset((x["from_id"], x["to_id"])))
        out = [{"a": str(r["a"]), "b": str(r["b"]), "type": r["type"], "area": r["area_a"],
                "area_b": r["area_b"], "similarity": round(r["similarity"], 3), "already_linked": frozenset((r["a"], r["b"])) in linked}
               for r in rows]
        return out, truncated, method

    def _kb_test_duplicates(self, conn, pid, method: str) -> tuple[list[dict], bool, list[dict]]:
        """(pairs, truncated, skipped groups). Pairs of active tests (not obsolete, latest version not retired) in the
        same area whose latest version's title + steps text is the same (score 1.0, method `exact`) or at least
        TEST_DUP similar: {a, b} test ids, {a_key, b_key}. A test's area is its first membership (none = a group of its
        own); groups of more than DUP_GROUP_LIMIT tests are not compared and are reported, as for knowledge items.
        Pairs across areas are not compared. At most MAX_DUP_PAIRS pairs; `truncated` says more were found."""
        tests_sql = TESTS_SQL
        items = items_of_tests(tests_sql)
        limit = DUP_GROUP_LIMIT
        small = f"""select * from (select q.*, count(*) over (partition by q.area_id) as n from ({tests_sql}) q) x
                    where n <= %(limit)s"""
        exact = conn.execute(f"""select a.item_id as a, b.item_id as b from ({small}) a
                                 join ({small}) b on a.item_id < b.item_id and a.area_id is not distinct from b.area_id
                                 and md5(a.txt) = md5(b.txt) and a.txt = b.txt
                                 order by a.item_id, b.item_id limit %(max)s""",
                             {"pid": pid, "limit": limit, "max": MAX_DUP_PAIRS + 1}).fetchall()
        pairs = {(r["a"], r["b"]): {"a": r["a"], "b": r["b"], "similarity": 1.0, "method": "exact"} for r in exact}
        # floor_cross above any similarity: pairs across areas never qualify
        for c in self._dup_candidates(conn, items, items, method, TEST_DUP, 1.1, params={"pid": pid},
                                      max_pairs=MAX_DUP_PAIRS + 1):
            pairs.setdefault((c["a"], c["b"]), {"a": c["a"], "b": c["b"], "similarity": round(c["similarity"], 3),
                                                "method": method})
        truncated = len(pairs) > MAX_DUP_PAIRS
        ordered = sorted(pairs.values(), key=lambda p: (-p["similarity"], str(p["a"]), str(p["b"])))[:MAX_DUP_PAIRS]
        keys = {r["id"]: r["key"] for r in conn.execute("select id, key from tests where project_id = %s", (pid,))}
        skipped = conn.execute(f"""select ar.key as area, count(*) as items from ({tests_sql}) q
                                   left join areas ar on ar.id = q.area_id group by ar.key
                                   having count(*) > %(limit)s order by ar.key""",
                               {"pid": pid, "limit": limit}).fetchall()
        return ([{**p, "a": str(p["a"]), "b": str(p["b"]), "a_key": keys[p["a"]], "b_key": keys[p["b"]]}
                 for p in ordered], truncated, [{"area": r["area"], "items": r["items"]} for r in skipped])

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

    def _kb_run_contradictions(self, conn, pid, planned, states=None) -> tuple[list[dict], list[dict]]:
        """(contradictions, seen_in_run): rule steps that failed in a test's latest finished official run, for the
        knowledge the test is linked to. A failure inside the session of the story that plans the item's change, or
        in an environment where the planned revision's flag was on when the run happened, is the planned change showing: it is returned in
        the second list instead."""
        states = latest_flag_states(conn, pid) if states is None else states
        runs = conn.execute("""
            select distinct on (t.id) t.id as test_id, t.key as test_key, r.id as run_id, r.verdict, r.session_id,
                   r.test_version_id, r.created_at as run_at, r.environment,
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
                if st["status"] in RULE_FAILURE_STATUSES and 1 <= st["step"] <= len(steps) \
                        and (steps[st["step"] - 1].get("basis") or "rule") == "rule":
                    bad.append(st["step"])
            if not bad:
                continue
            items = [r["item_id"] for r in conn.execute("""
                select distinct kr.item_id from test_version_knowledge k
                  join knowledge_revisions kr on kr.id = k.knowledge_revision_id
                  join knowledge_current c on c.item_id = kr.item_id
                where k.test_version_id = %s and c.status <> 'disputed'
                  and c.created_at <= %s  -- a rule changed after the run is not contradicted by it
                order by kr.item_id""", (run["test_version_id"], run["run_at"]))]
            stories = {run["subject_ref"], run["story_key"]} - {None}
            for item in items:
                for step in bad:
                    own = [p for p in plans.get(item, []) if p["planned_for"] in stories or (
                        p["planned_flag"] and flag_state_at(conn, pid, p["planned_flag"], run["environment"],
                                                            run["run_at"]) == "on")]
                    if own:
                        p = own[0]
                        seen.append({"item": str(item), "version": p["version"], "planned_for": p["planned_for"],
                                     "flag": p["planned_flag"], "signal": "seen_in_run", "test": run["test_key"],
                                     "run": str(run["run_id"]), "step": step})
                    else:
                        contradictions.append({"item": str(item), "kind": "run", "test": run["test_key"],
                                               "run": str(run["run_id"]), "step": step, "ref": None})
        return contradictions, seen

    def _kb_ref_contradictions(self, conn, pid) -> list[dict]:
        """Agent-opened `contradicts` refs to a rule that is not disputed; one from a question counts while the question
        is open."""
        rows = conn.execute("""select r.from_kind, r.from_id, r.to_id from refs r
                               join knowledge_items i on i.id = r.to_id and i.project_id = %s
                               join knowledge_current c on c.item_id = r.to_id and c.status <> 'disputed'
                               left join questions q on r.from_kind = 'question' and q.id = r.from_id
                               where r.project_id = %s and r.rel = 'contradicts' and r.to_kind = 'knowledge'
                                 and (r.from_kind <> 'question' or q.status = 'open')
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
            where i.project_id = %s and c.status = 'confirmed' and coalesce(s.origin, '') <> ''
              and not exists (select 1 from sources n2 where n2.project_id = n.project_id and n2.origin = n.origin
                              and n2.created_at > n.created_at)
              and not exists (select 1 from citations c2 join sources s2 on s2.id = c2.source_id
                              where c2.revision_id = c.id and s2.origin = s.origin and s2.created_at >= n.created_at)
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
        # a test whose latest version cites a revision of a retired item: it needs to follow the item it moved to
        for r in conn.execute("""
            select distinct t.key, t.seq, i.id as item, i.retired_into
            from (select distinct on (test_id) id, test_id from test_versions order by test_id, version desc) lt
                 join tests t on t.id = lt.test_id
                 join test_version_knowledge k on k.test_version_id = lt.id
                 join knowledge_revisions kr on kr.id = k.knowledge_revision_id
                 join knowledge_items i on i.id = kr.item_id
            where t.project_id = %s and i.retired_at is not null
            order by t.seq, i.id""", (pid,)):
            out.append({"reason": "cites_retired", "test": r["key"], "item": str(r["item"]),
                        "into": str(r["retired_into"]) if r["retired_into"] else None})
        return out

    def _kb_story_done(self, conn, pid, story_key: str) -> bool:
        src = conn.execute("""select metadata, content from sources where project_id = %s and kind = 'issue_snapshot'
                              and (metadata->>'key' = %s or title like %s) order by created_at desc, id desc limit 1""",
                           (pid, story_key, story_key + ":%")).fetchone()
        return bool(src) and _snapshot_done(src)

    def _kb_flag_signals(self, conn, pid, planned, states) -> tuple[list[dict], list[dict]]:
        """(planned_ready entries, flags_unknown) for approved planned revisions behind a flag. Environments are those
        with official or trial runs in the last FLAG_RUN_DAYS days. `flag_on_everywhere`: the flag is `on` in every one
        of them (at least one). `flag_removed`: a code-analysis source (the real change, never a forecast) for the story says
        "flag removed: NAME". `flags_unknown`: an environment with runs and no recorded state for the flag."""
        flagged = [p for p in planned if p["planned_flag"]]
        if not flagged:
            return [], []
        envs = [r["environment"] for r in conn.execute(
            """select distinct r.environment from runs r join test_versions v on v.id = r.test_version_id
               join tests t on t.id = v.test_id
               where t.project_id = %s and r.voided_at is null and r.environment is not null
                 and r.created_at >= now() - make_interval(days => %s) order by r.environment""",
            (pid, FLAG_RUN_DAYS))]
        ready, unknown, seen_unknown = [], [], set()
        for p in flagged:
            flag = p["planned_flag"]
            base = {"item": str(p["item_id"]), "version": p["version"], "planned_for": p["planned_for"], "flag": flag}
            if envs and all((states.get((flag, e)) or {}).get("state") == "on"
                            and not (states.get((flag, e)) or {}).get("stale") for e in envs):
                ready.append({**base, "signal": "flag_on_everywhere", "environments": envs})
            for e in envs:
                if (flag, e) not in states and (flag, e) not in seen_unknown:
                    seen_unknown.add((flag, e))
                    unknown.append({"flag": flag, "environment": e, "item": str(p["item_id"])})
            needle = re.compile(rf"flag removed:\s*{re.escape(flag)}(?![\w-]|\.[\w-])", re.I)
            origins = [f"code-analysis:{p['planned_for']}"]  # a real change only: a forecast is not implemented yet
            if any(needle.search(s["content"] or "") for s in conn.execute(
                    "select content from sources where project_id = %s and origin = any(%s)", (pid, origins))):
                ready.append({**base, "signal": "flag_removed"})
        return ready, unknown

    def kb_check(self, project: str, *, session: str | None = None, agent_run_id=None,
                 use_trgm: bool | None = None) -> dict:
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            installed = _trgm_installed(conn)
            method = "trgm" if (installed if use_trgm is None else use_trgm) else "lexeme"
            planned = self._approved_planned(conn, pid)
            states = latest_flag_states(conn, pid)
            run_found, seen = self._kb_run_contradictions(conn, pid, planned, states)
            flag_ready, flags_unknown = self._kb_flag_signals(conn, pid, planned, states)
            planned_ready = [{"item": str(p["item_id"]), "version": p["version"], "planned_for": p["planned_for"],
                              "flag": p["planned_flag"], "signal": "story_done"}
                             for p in planned if self._kb_story_done(conn, pid, p["planned_for"])]
            dups, truncated, method = self._kb_duplicates(conn, pid, method)
            test_dups, test_truncated, test_skipped = self._kb_test_duplicates(conn, pid, method)
            # An archived project refuses writes: the check still reads, and records no marks.
            archived = conn.execute("select archived_at from projects where id = %s", (pid,)).fetchone()[
                "archived_at"] is not None
            recorded = 0
            if not archived:
                for d in dups:
                    recorded += self._record_pair_mark(conn, pid, "knowledge", d["a"], d["b"], score=d["similarity"],
                                                       method=method, origin="kb_check")
                for d in test_dups:
                    recorded += self._record_pair_mark(conn, pid, "test", d["a"], d["b"], score=d["similarity"],
                                                       method=d["method"], origin="kb_check")
            result = {"duplicates": dups, "test_duplicates": test_dups, "marks_recorded": recorded,
                      "truncated": truncated, "test_truncated": test_truncated,
                      "test_skipped_groups": test_skipped,
                      "skipped_groups": self._kb_skipped_groups(conn, pid),
                      "contradictions": run_found + self._kb_ref_contradictions(conn, pid),
                      "outdated": self._kb_outdated(conn, pid),
                      "planned_ready": planned_ready + seen + flag_ready,
                      "flags_unknown": flags_unknown,
                      "method": method}
            _, run_session = self._provenance(conn, pid, agent_run_id)
        result["artifact"] = None
        if (session or run_session) and archived:
            result["artifact_skipped"] = "project is archived"
        elif session or run_session:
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
    if data.get("truncated"):
        parts.append(f"- Only the {MAX_DUP_PAIRS} most similar pairs are listed.")
    if data.get("test_truncated"):
        parts.append(f"- Only the {MAX_DUP_PAIRS} most similar test pairs are listed.")
    for g in data.get("test_skipped_groups") or []:
        parts.append(f"- Not compared: {g['items']} tests in {g['area'] or 'no area'} "
                     f"(more than {DUP_GROUP_LIMIT} in one group).")
    for g in data.get("skipped_groups") or []:
        parts.append(f"- Not compared: {g['items']} {g['type']} items in {g['area'] or 'no area'} "
                     f"(more than {DUP_GROUP_LIMIT} in one group).")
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
    if data.get("flags_unknown"):
        parts += ["", "## Flags with no recorded state"]
        parts += [f"- {u['flag']} in {u['environment']} ({u['item']})" for u in data["flags_unknown"]]
    return "\n".join(parts) + "\n"
