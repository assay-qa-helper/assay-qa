"""Test reviews: whether a draft was looked at before it is tried. A test is `reviewed` when a test-reviewer agent run
(not in pairs mode) recorded it and that run finished done; `skipped` when the user said to skip the review, recorded
by the main session; `unknown` otherwise. The state belongs to the test, not to a version: a draft revised after its
review stays reviewed. A trial round starts only for drafts that are reviewed or skipped (trials.py)."""
from __future__ import annotations

from assay.errors import Invalid
from assay.models import _plain
from assay.service.base import ServiceBase

REVIEW_STATES = ("reviewed", "skipped", "unknown")

_ROWS = """select t.key as test_key, r.state, r.agent_run_id, u.name as by, r.created_at as at, r.note
           from test_reviews r join tests t on t.id = r.test_id join users u on u.id = r.created_by"""


class TestReviewsMixin(ServiceBase):
    __test__ = False  # a mixin, not a pytest class

    def record_test_reviews(self, test_keys, agent_run_id: str) -> list[dict]:
        """Record that the running test-reviewer run `agent_run_id` reviewed these tests in full. Again by the same
        run: no second row."""
        keys = list(dict.fromkeys(test_keys or ()))
        if not keys:
            raise Invalid("name the tests that were reviewed")
        with self.db.connect() as conn:
            run = self._agent_run_row(conn, agent_run_id, lock=True)
            if run["agent"] != "test-reviewer" or run["mode"] == "pairs":
                raise Invalid("only a test-reviewer run that reviews tests records a review "
                              f"(agent run {run['id']} is {run['agent']}{' in pairs mode' if run['mode'] == 'pairs' else ''})")
            if run["status"] != "running":
                raise Invalid(f"agent run {run['id']} is {run['status']}, not running")
            tests = [self._resolve_key(conn, "test", k, run["project_id"],
                                       f"test {k} does not exist in {run['project_key']}") for k in keys]
            for t in tests:
                conn.execute("""insert into test_reviews (project_id, test_id, state, agent_run_id, session_id,
                                                          created_by)
                                values (%s, %s, 'reviewed', %s, %s, %s) on conflict (test_id, agent_run_id) do nothing""",
                             (run["project_id"], t["id"], run["id"], run["session_id"], self.actor.id))
            rows = conn.execute(_ROWS + " where r.agent_run_id = %s and r.test_id = any(%s)",
                                (run["id"], [t["id"] for t in tests])).fetchall()
            return self._review_dicts(rows, keys)

    def skip_test_reviews(self, test_keys, note: str | None = None, session_ref: str | None = None) -> list[dict]:
        """Record that the user said to skip the review of these tests (a user decision: main session only)."""
        keys = list(dict.fromkeys(test_keys or ()))
        if not keys:
            raise Invalid("name the tests whose review is skipped")
        with self.db.connect() as conn:
            tests = []
            for k in keys:
                found = self._resolve_key(conn, "test", k, missing=f"test {k} does not exist")
                tests.append(conn.execute("""select t.id, t.project_id, p.key as project_key from tests t
                                             join projects p on p.id = t.project_id where t.id = %s""",
                                          (found["id"],)).fetchone())
            session_id = None
            if session_ref:
                session_id = self._session_row(conn, session_ref, tests[0]["project_key"])["id"]
            ids = [conn.execute("""insert into test_reviews (project_id, test_id, state, session_id, note, created_by)
                                   values (%s, %s, 'skipped', %s, %s, %s) returning id""",
                                (t["project_id"], t["id"], session_id, (note or "").strip() or None,
                                 self.actor.id)).fetchone()["id"] for t in tests]
            rows = conn.execute(_ROWS + " where r.id = any(%s)", (ids,)).fetchall()
            return self._review_dicts(rows, keys)

    @staticmethod
    def _review_dicts(rows, keys: list[str]) -> list[dict]:
        by_key = {r["test_key"]: r for r in rows}
        return [_plain({"test_key": r["test_key"], "state": r["state"], "agent_run_id": r["agent_run_id"],
                        "by": r["by"], "at": r["at"], "note": r["note"]})
                for r in (by_key[k] for k in keys if k in by_key)]

    @staticmethod
    def _test_review_states(conn, test_ids) -> dict:
        """{test id: reviewed | skipped | unknown}. A reviewed row counts once its test-reviewer run finished done;
        reviewed wins over skipped."""
        ids = list(test_ids)
        states = {i: "unknown" for i in ids}
        if not ids:
            return states
        for r in conn.execute("""select r.test_id, r.state from test_reviews r
                                 left join agent_runs a on a.id = r.agent_run_id
                                 where r.test_id = any(%s)
                                   and (r.state = 'skipped' or (a.agent = 'test-reviewer' and a.status = 'done'
                                                                and a.mode is distinct from 'pairs'))""", (ids,)):
            if r["state"] == "reviewed" or states[r["test_id"]] == "unknown":
                states[r["test_id"]] = r["state"]
        return states
