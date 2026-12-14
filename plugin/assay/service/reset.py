"""Forget what exploration produced in a project, keeping its settings and story work.

A user decision (main session only). Without confirm it runs every delete inside a transaction and rolls
it back, so the reported counts are exact and nothing changes."""
from __future__ import annotations

from assay.service.base import ServiceBase

APP_MAP_TYPES = ("page", "role", "entity")


class ResetMixin(ServiceBase):
    def reset_project_exploration(self, project: str, confirm: bool = False) -> dict:
        counts = {}
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            conn.execute("select id from projects where id = %s for update", (pid,))
            p = {"p": pid}

            def run(name, sql):
                counts[name] = counts.get(name, 0) + conn.execute(sql, p).rowcount

            # What goes: areas, explorations, frontier, knowledge in areas or of app-map types,
            # tests that came from exploration, and observations the frontier produced.
            conn.execute("""create temp table r_items on commit drop as
                select id from knowledge_items where project_id = %(p)s
                  and (area_id is not null or type = any(%(types)s))""", {**p, "types": list(APP_MAP_TYPES)})
            conn.execute("""create temp table r_revs on commit drop as
                select id from knowledge_revisions where item_id in (select id from r_items)""")
            conn.execute("""create temp table r_tests on commit drop as
                select t.id from tests t where t.project_id = %(p)s and t.origin = 'exploration'
                  and not exists (select 1 from test_versions v where v.test_id = t.id and v.story_ref is not null)""", p)
            conn.execute("""create temp table r_versions on commit drop as
                select id from test_versions where test_id in (select id from r_tests)""")
            conn.execute("""create temp table r_runs on commit drop as
                select id from runs where test_version_id in (select id from r_versions)""")
            conn.execute("""create temp table r_sources on commit drop as
                select distinct fs.source_id as id from frontier_sources fs
                join frontier_entries f on f.id = fs.entry_id where f.project_id = %(p)s""", p)
            # Keep an observation that knowledge we keep still cites.
            conn.execute("""delete from r_sources where id in (
                select c.source_id from citations c where c.revision_id not in (select id from r_revs))""")
            conn.execute("""create temp table r_questions on commit drop as
                select q.id from questions q where q.project_id = %(p)s
                  and exists (select 1 from question_links l where l.question_id = q.id)
                  and not exists (select 1 from question_links l where l.question_id = q.id
                                  and coalesce(l.knowledge_item_id not in (select id from r_items), false)
                                  and coalesce(l.source_id not in (select id from r_sources), true)
                                  and not (l.source_id is null and l.knowledge_item_id is null))""", p)

            # Bugs are findings (often already in the tracker): they stay, without the runs and tests that go.
            conn.execute("delete from bug_runs where run_id in (select id from r_runs)")
            conn.execute("delete from bug_tests where test_id in (select id from r_tests)")
            conn.execute("delete from trial_round_tests where test_id in (select id from r_tests)")
            conn.execute("delete from test_reviews where test_id in (select id from r_tests)")
            # an anomaly kept may point at a forgotten run's evidence: it loses that link
            conn.execute("""delete from anomaly_evidence where evidence_id in
                            (select id from evidence where run_id in (select id from r_runs))""")
            run("evidence", "delete from evidence where run_id in (select id from r_runs)")
            conn.execute("delete from run_steps where run_id in (select id from r_runs)")
            # a flag state keeps its history; one observed in a run that goes away becomes a declared one
            conn.execute("""update flag_states set basis = 'declared', evidence_run_id = null,
                            note = case when note is null then 'evidence run forgotten by reset'
                                        else note || '; evidence run forgotten by reset' end
                            where evidence_run_id in (select id from r_runs)""")
            run("runs", "delete from runs where id in (select id from r_runs)")
            run("approvals", """delete from approvals where subject_id in (select id from r_versions)
                                or subject_id in (select id from areas where project_id = %(p)s)""")
            conn.execute("delete from test_version_knowledge where test_version_id in (select id from r_versions)"
                         " or knowledge_revision_id in (select id from r_revs)")
            # The forgotten tests leave executions, sets and plans. An execution left without items is deleted only
            # when it is standalone (a plain run's own) and has no session, so no key with an approved gate is reused.
            run("execution_items", "delete from execution_items where test_id in (select id from r_tests)")
            run("executions", """delete from executions e where e.project_id = %(p)s
                                 and not exists (select 1 from execution_items i where i.execution_id = e.id)
                                 and not exists (select 1 from executions c where c.parent_execution_id = e.id)
                                 and e.standalone
                                 and not exists (select 1 from sessions s where s.subject_ref = e.key)""")
            conn.execute("delete from test_set_members where test_id in (select id from r_tests)")
            # Areas go, so every membership in them goes too (story tests stay, without those areas).
            conn.execute("""delete from area_suggestions where project_id = %(p)s""", p)
            conn.execute("""delete from test_area_events where test_id in (select id from r_tests)
                            or area_id in (select id from areas where project_id = %(p)s)""", p)
            conn.execute("""delete from test_areas where test_id in (select id from r_tests)
                            or area_id in (select id from areas where project_id = %(p)s)""", p)
            conn.execute("delete from test_plan_entries where kind = 'test' and ref_id in (select id from r_tests)")
            run("test_versions", "delete from test_versions where id in (select id from r_versions)")
            run("tests", "delete from tests where id in (select id from r_tests)")
            conn.execute("delete from question_links where question_id in (select id from r_questions)")
            conn.execute("delete from question_links where knowledge_item_id in (select id from r_items)"
                         " or source_id in (select id from r_sources)")
            conn.execute("update questions set resolved_revision_id = null where resolved_revision_id in (select id from r_revs)")
            run("questions", "delete from questions where id in (select id from r_questions)")
            conn.execute("delete from citations where revision_id in (select id from r_revs)")
            conn.execute("update knowledge_revisions set supersedes = null where id in (select id from r_revs)")
            run("knowledge_revisions", "delete from knowledge_revisions where id in (select id from r_revs)")
            run("knowledge_items", "delete from knowledge_items where id in (select id from r_items)")
            run("frontier_entries", """with gone as (delete from frontier_sources where entry_id in
                                         (select id from frontier_entries where project_id = %(p)s) returning 1)
                                       delete from frontier_entries where project_id = %(p)s""")
            # Anomalies found while exploring, or filed in an area, go with them (a bug drafted from one stays); one
            # recorded outside any exploration and area stays, without the observation that goes.
            conn.execute("""create temp table r_anomalies on commit drop as
                select id from anomalies where project_id = %(p)s
                  and (exploration_id is not null or area_id is not null)""", p)
            conn.execute("delete from anomaly_evidence where anomaly_id in (select id from r_anomalies)")
            run("anomalies", "delete from anomalies where id in (select id from r_anomalies)")
            conn.execute("update anomalies set source_id = null where source_id in (select id from r_sources)")
            run("sources", "delete from sources where id in (select id from r_sources)")
            run("gate_approvals", """delete from gate_approvals where exploration_id in
                                     (select id from explorations where project_id = %(p)s)""")
            # Rounds keep their goal and drafts left; they only lose the link to the forgotten exploration. A round
            # left with no drafts and no runs goes.
            conn.execute("""update trial_rounds set exploration_id = null where project_id = %(p)s""", p)
            run("trial_rounds", """delete from trial_rounds r where r.project_id = %(p)s
                                   and not exists (select 1 from trial_round_tests rt where rt.round_id = r.id)
                                   and not exists (select 1 from runs x where x.trial_round_id = r.id)""")
            run("explorations", "delete from explorations where project_id = %(p)s")
            conn.execute("delete from area_revisions where area_id in (select id from areas where project_id = %(p)s)", p)
            # Sets tied to a forgotten area lose the link; a set left with no members is archived.
            conn.execute("""update test_sets set area_id = null where area_id in
                            (select id from areas where project_id = %(p)s)""", p)
            conn.execute("""update test_sets s set archived_at = now() where s.project_id = %(p)s
                            and s.archived_at is null
                            and not exists (select 1 from test_set_members m where m.set_id = s.id)""", p)
            run("areas", "delete from areas where project_id = %(p)s")
            if not confirm:
                conn.rollback()
        return {"project": project, "deleted": confirm, "counts": counts,
                "kept": "project settings, roles and environments, story snapshots and analyses, story tests and their "
                        "runs, knowledge outside areas, bugs, saved browser sessions"}
