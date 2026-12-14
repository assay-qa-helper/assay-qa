"""Trial rounds: a pass that tries draft tests before the user approves them ("explore and test"). A round names its
drafts, its environment, who started it and its goal; each trial run belongs to one. A round starts only for drafts
that were reviewed or whose review the user skipped (test_reviews.py); it shows each draft's review state."""
from __future__ import annotations

from assay.errors import Conflict, Invalid, NotFound
from assay.service.base import ServiceBase


class TrialsMixin(ServiceBase):
    def start_trial_round(self, project: str, environment: str, test_keys, goal: str | None = None,
                          exploration_id: str | None = None) -> dict:
        keys = list(dict.fromkeys(test_keys or ()))
        if not keys:
            raise Invalid("a trial round needs the draft tests it tries")
        if not environment:
            raise Invalid("a trial round needs an environment")
        env = self.environment_info(project, environment)
        if env["exploration"] == "forbidden":
            raise Invalid(f"environment {environment} is not open to exploration; trial runs need an environment "
                          "marked allowed or disposable")
        with self.db.connect() as conn:
            p = self._project_row(conn, project)
            exp_id = None
            if exploration_id:
                e = conn.execute("select id, project_id, goal from explorations where id = %s",
                                 (self._uuid(exploration_id, "exploration id"),)).fetchone()
                if not e or e["project_id"] != p["id"]:
                    raise NotFound(f"exploration {exploration_id} does not exist in {project}")
                exp_id, goal = e["id"], goal or e["goal"]
            tests = []
            for k in keys:
                t = self._resolve_key(conn, "test", k, p["id"], f"test {k} does not exist in {project}")
                status = conn.execute("select status from test_versions where test_id = %s order by version desc limit 1",
                                      (t["id"],)).fetchone()
                if not status:
                    raise NotFound(f"test {k} does not exist in {project}")
                if status["status"] != "draft":
                    raise Invalid(f"{k} is {status['status']}; a trial round tries drafts only")
                tests.append(t["id"])
            states = self._test_review_states(conn, tests)
            pending = " ".join(k for k, tid in zip(keys, tests) if states[tid] == "unknown")
            if pending:
                raise Invalid(f"review pending for {pending}: dispatch the test reviewer first, or, when the user "
                              f"said to skip the review, assay test review-skip {pending}", code="review_pending")
            conn.execute("select id from projects where id = %s for update", (p["id"],))
            seq = conn.execute("select coalesce(max(seq), 0) + 1 as n from trial_rounds where project_id = %s",
                               (p["id"],)).fetchone()["n"]
            key = f"{project}-R{seq}"
            rid = conn.execute("""insert into trial_rounds (project_id, key, seq, environment, goal, exploration_id,
                                                           started_by)
                                  values (%s,%s,%s,%s,%s,%s,%s) returning id""",
                               (p["id"], key, seq, environment, (goal or "").strip() or None, exp_id,
                                self.actor.id)).fetchone()["id"]
            for i, tid in enumerate(tests, 1):
                conn.execute("insert into trial_round_tests (round_id, test_id, position) values (%s,%s,%s)",
                             (rid, tid, i))
            return self._trial_round(conn, key)

    def finish_trial_round(self, key: str) -> dict:
        with self.db.connect() as conn:
            r = self._resolve_key(conn, "trial_round", key, missing=f"trial round {key} does not exist", lock=True)
            if r["status"] == "finished":
                raise Conflict(f"{key} is already finished")
            conn.execute("update trial_rounds set status = 'finished', finished_at = now() where id = %s", (r["id"],))
            return self._trial_round(conn, key)

    def get_trial_round(self, key: str) -> dict:
        with self.db.connect() as conn:
            return self._trial_round(conn, key)

    def _trial_round(self, conn, key: str) -> dict:
        found = self._resolve_key(conn, "trial_round", key, missing=f"trial round {key} does not exist")
        r = conn.execute("""select r.*, p.key as project_key, u.name as started_by_name from trial_rounds r
                            join projects p on p.id = r.project_id join users u on u.id = r.started_by
                            where r.id = %s""", (found["id"],)).fetchone()
        rows = conn.execute("""select t.id, t.key from trial_round_tests rt join tests t on t.id = rt.test_id
                               where rt.round_id = %s order by rt.position""", (r["id"],)).fetchall()
        tests = [x["key"] for x in rows]
        states = self._test_review_states(conn, [x["id"] for x in rows])
        runs = [str(x["id"]) for x in conn.execute(
            "select id from runs where trial_round_id = %s order by created_at", (r["id"],))]
        from assay.models import _plain

        return _plain({"key": r["key"], "project_key": r["project_key"], "environment": r["environment"],
                       "goal": r["goal"], "exploration_id": r["exploration_id"], "status": r["status"],
                       "started_by": r["started_by_name"], "created_at": r["created_at"],
                       "finished_at": r["finished_at"], "test_keys": tests, "run_ids": runs,
                       "reviews": {x["key"]: states[x["id"]] for x in rows}})

    def _round_for_run(self, conn, key: str, test_key: str, environment: str):
        found = self._resolve_key(conn, "trial_round", key, missing=f"trial round {key} does not exist")
        r = conn.execute("select id, status, environment, project_id from trial_rounds where id = %s for share",
                         (found["id"],)).fetchone()
        if r["status"] != "open":
            raise Conflict(f"{key} is finished; start a new trial round")
        if r["environment"] != environment:
            raise Invalid(f"{key} runs on {r['environment']}, not {environment}")
        if not conn.execute("""select 1 from trial_round_tests rt join tests t on t.id = rt.test_id
                               where rt.round_id = %s and t.key = %s and t.project_id = %s""",
                            (r["id"], test_key, r["project_id"])).fetchone():
            raise Invalid(f"{test_key} is not one of {key}'s drafts")
        return r["id"]
