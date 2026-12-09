"""Executions: a round of runs over frozen items (test + pinned approved version) from tests, sets and plans."""
from __future__ import annotations

import re

from psycopg.types.json import Jsonb

from assay.errors import Invalid, NotFound
from assay.models import Execution, ExecutionItem
from assay.service.base import ServiceBase

EXEC_SELECT = """select e.*, p.key as project_key, u.name as author, pe.key as parent_key
                 from executions e join projects p on p.id = e.project_id join users u on u.id = e.created_by
                 left join executions pe on pe.id = e.parent_execution_id"""


def _verdict_of(item: str) -> str:
    """SQL for an item's verdict: its latest finished run's verdict, otherwise not_run."""
    return f"""coalesce((select r.verdict from runs r where r.execution_item_id = {item}.id and r.status = 'finished' and r.voided_at is null
                         order by r.finished_at desc, r.created_at desc limit 1), 'not_run')"""


ITEM_VERDICT = _verdict_of("i")
# A top-level item's final verdict: its verdict in the latest sub-execution that has a finished run of the test,
# otherwise its own. A rerun created but not yet run leaves it unchanged.
FINAL_VERDICT = f"""coalesce((select r.verdict from execution_items si
                              join executions se on se.id = si.execution_id
                              join runs r on r.execution_item_id = si.id and r.status = 'finished' and r.voided_at is null
                              where se.parent_execution_id = i.execution_id and si.test_id = i.test_id
                              order by se.created_at desc, se.seq desc, r.finished_at desc, r.created_at desc
                              limit 1), {ITEM_VERDICT})"""
RERUN_DEFAULT = ("fail", "blocked", "data_issue")  # a data issue reruns: the data may have been fixed
ITEM_RUN_IDS = """coalesce((select array_agg(r.id::text order by r.created_at, r.id) from runs r
                             where r.execution_item_id = i.id), '{}')"""
EXEC_STATUSES = ("open", "finished")
KEY_RE = re.compile(r"^(?P<project>.+)-(?P<kind>[TSP])\d+$")


class ExecutionsMixin(ServiceBase):
    # ---- reading ----

    def _execution_view(self, conn, row) -> Execution:
        """A top-level execution's items carry first and final verdicts; a sub-execution's items carry
        version_changed when they pin another version than the parent's item."""
        top = row["parent_execution_id"] is None
        rows = conn.execute(f"""select i.position, t.key as test_key, v.version, pl.key as from_plan,
                                       {ITEM_VERDICT} as verdict, {ITEM_RUN_IDS} as run_ids,
                                       {FINAL_VERDICT if top else "null::text"} as final_verdict,
                                       i.needs_change,
                                       (select pv.version from execution_items pi
                                        join test_versions pv on pv.id = pi.test_version_id
                                        where pi.execution_id = %s and pi.test_id = i.test_id) as parent_version
                                from execution_items i join tests t on t.id = i.test_id
                                join test_versions v on v.id = i.test_version_id
                                left join test_plans pl on pl.id = i.from_plan_id
                                where i.execution_id = %s order by i.position""",
                            (row["parent_execution_id"], row["id"])).fetchall()
        items = [ExecutionItem(r["test_key"], r["version"], r["position"], r["from_plan"], r["verdict"],
                               list(r["run_ids"]),
                               first_verdict=r["verdict"] if top else None,
                               final_verdict=r["final_verdict"],
                               version_changed=({"from": r["parent_version"], "to": r["version"]}
                                                if r["parent_version"] not in (None, r["version"]) else None),
                               needs_change=r["needs_change"])
                 for r in rows]
        plans = [r["key"] for r in conn.execute(
            """select pl.key from execution_plans x join test_plans pl on pl.id = x.plan_id
               where x.execution_id = %s order by pl.seq""", (row["id"],))]
        subs = [r["key"] for r in conn.execute(
            "select key from executions where parent_execution_id = %s order by created_at, seq", (row["id"],))]
        return Execution(row["key"], row["project_key"], row["title"], row["environment"], row["status"],
                         row["parent_key"], plans, items, subs, row["author"], row["created_at"], row["finished_at"],
                         row["standalone"])

    def _execution_row(self, conn, key: str, lock: bool = False):
        row = conn.execute(EXEC_SELECT + " where e.key = %s" + (" for update of e" if lock else ""), (key,)).fetchone()
        if not row:
            raise NotFound(f"execution {key} does not exist")
        return row

    def get_execution(self, key: str) -> Execution:
        with self.db.connect() as conn:
            return self._execution_view(conn, self._execution_row(conn, key))

    def list_executions(self, project: str, plan: str | None = None, status: str | None = None) -> list[Execution]:
        if status is not None and status not in EXEC_STATUSES:
            raise Invalid(f"status must be one of {list(EXEC_STATUSES)}")
        with self.db.connect() as conn:
            self._project_row(conn, project)
            if plan is not None and not conn.execute("select 1 from test_plans where key = %s", (plan,)).fetchone():
                raise NotFound(f"plan {plan} does not exist")
            rows = conn.execute(EXEC_SELECT + """ where p.key = %s and (%s::text is null or e.status = %s)
                                and (%s::text is null or exists (
                                     select 1 from execution_plans x join test_plans pl on pl.id = x.plan_id
                                     where x.execution_id = e.id and pl.key = %s))
                                order by e.seq desc""", (project, status, status, plan, plan)).fetchall()
            return [self._execution_view(conn, r) for r in rows]

    def test_executions(self, test_key: str) -> list[dict]:
        """Every execution the test was an item of, newest first."""
        with self.db.connect() as conn:
            if not conn.execute("select 1 from tests where key = %s", (test_key,)).fetchone():
                raise NotFound(f"test {test_key} does not exist")
            rows = conn.execute(f"""select e.key as execution, pe.key as parent, v.version, e.created_at,
                                           {ITEM_VERDICT} as verdict, {ITEM_RUN_IDS} as run_ids
                                    from execution_items i join tests t on t.id = i.test_id
                                    join test_versions v on v.id = i.test_version_id
                                    join executions e on e.id = i.execution_id
                                    left join executions pe on pe.id = e.parent_execution_id
                                    where t.key = %s order by e.created_at desc, e.seq desc""",
                                (test_key,)).fetchall()
        return [{"execution": r["execution"], "parent": r["parent"], "version": r["version"], "verdict": r["verdict"],
                 "run_ids": list(r["run_ids"]), "created_at": r["created_at"]} for r in rows]

    # ---- writing ----

    def _resolve_named(self, conn, project_row, keys: list[str]) -> tuple[list[tuple[dict, object]], list]:
        """Steps 1-2: expand sets and plans, dedup by test keeping the first position. Returns
        ([(test row, first plan id it came through)], [named plan ids]). Checks every key before returning."""
        order: list[dict] = []
        first_plan: dict = {}
        plan_ids: list = []

        def add(test_row, plan_id=None):
            tid = test_row["test_id"]
            if tid not in first_plan:
                order.append(test_row)
                first_plan[tid] = plan_id
            elif first_plan[tid] is None and plan_id is not None:
                first_plan[tid] = plan_id

        for key in dict.fromkeys(keys):
            m = KEY_RE.match(key or "")
            if not m:
                raise Invalid(f"{key} is not a test, set or plan key")
            kind, table = {"T": ("test", "tests"), "S": ("set", "test_sets"), "P": ("plan", "test_plans")}[m["kind"]]
            row = conn.execute(f"select * from {table} where key = %s", (key,)).fetchone()
            if not row:
                raise NotFound(f"{kind} {key} does not exist")
            if row["project_id"] != project_row["id"]:
                raise Invalid(f"{kind} {key} belongs to another project than {project_row['key']}")
            if kind != "test" and row["archived_at"] is not None:
                raise Invalid(f"{kind} {key} is archived")
            if kind == "test":
                add({"test_id": row["id"], "test_key": row["key"]})
            elif kind == "set":
                for t in conn.execute("""select t.id as test_id, t.key as test_key from test_set_members m
                                         join tests t on t.id = m.test_id where m.set_id = %s order by t.seq""",
                                      (row["id"],)):
                    add(t)
            else:
                plan_ids.append(row["id"])
                for t in self._plan_test_rows(conn, row["id"]):
                    add(t, row["id"])
        return [(t, first_plan[t["test_id"]]) for t in order], plan_ids

    @staticmethod
    def _pin(conn, test_id):
        """Step 3: the latest approved version, or (None, reason) when the test has none to run."""
        mark = conn.execute("select obsolete_at, needs_change_note, needs_change_at from tests where id = %s",
                            (test_id,)).fetchone()
        if mark["obsolete_at"] is not None:
            return None, "obsolete"
        latest = conn.execute("select status from test_versions where test_id = %s order by version desc limit 1",
                              (test_id,)).fetchone()
        if latest["status"] == "retired":
            return None, "retired"
        v = conn.execute("""select id, version from test_versions where test_id = %s and status = 'approved'
                            order by version desc limit 1""", (test_id,)).fetchone()
        if not v:
            return None, "no approved version (draft only)"
        nc = ({"note": mark["needs_change_note"], "at": mark["needs_change_at"].isoformat()}
              if mark["needs_change_at"] is not None else None)
        return {**v, "needs_change": nc}, None

    def _new_execution(self, conn, project_row, title: str, environment: str, parent_id=None,
                       standalone: bool = False):
        conn.execute("select id from projects where id = %s for update", (project_row["id"],))
        seq = conn.execute("select coalesce(max(seq), 0) + 1 as n from executions where project_id = %s",
                           (project_row["id"],)).fetchone()["n"]
        key = f"{project_row['key']}-E{seq}"
        eid = conn.execute("""insert into executions (project_id, key, seq, title, environment, parent_execution_id,
                                                      created_by, standalone)
                              values (%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
                           (project_row["id"], key, seq, title, environment, parent_id, self.actor.id,
                            standalone)).fetchone()["id"]
        return eid, key

    def start_execution(self, project: str, keys: list[str], environment: str, title: str | None = None) -> dict:
        keys = list(dict.fromkeys(k.strip() for k in keys or [] if k and k.strip()))
        if not keys:
            raise Invalid("an execution needs at least one test, set or plan")
        if not environment:
            raise Invalid("an execution needs an environment")
        self.environment_info(project, environment)  # unknown environment: refused before anything is written
        with self.db.connect() as conn:
            p = self._project_row(conn, project)
            tests, plan_ids = self._resolve_named(conn, p, keys)
            items, skipped = [], []
            for t, plan_id in tests:
                v, reason = self._pin(conn, t["test_id"])
                if v is None:
                    skipped.append({"test_key": t["test_key"], "reason": reason})
                else:
                    items.append((t, v, plan_id))
            if not items:
                detail = "; ".join(f"{s['test_key']}: {s['reason']}" for s in skipped) or "nothing to run"
                raise Invalid(f"{', '.join(keys)} resolve to no approved test ({detail})")
            eid, key = self._new_execution(conn, p, (title or "").strip() or ", ".join(keys), environment)
            for pid in plan_ids:
                conn.execute("insert into execution_plans (execution_id, plan_id) values (%s,%s)", (eid, pid))
            for pos, (t, v, plan_id) in enumerate(items, start=1):
                conn.execute("""insert into execution_items (execution_id, test_id, test_version_id, position,
                                                             from_plan_id, needs_change) values (%s,%s,%s,%s,%s,%s)""",
                             (eid, t["test_id"], v["id"], pos, plan_id, Jsonb(v["needs_change"]) if v["needs_change"] else None))
        # The execution key gets its own session, so the `execution` gate and the executor's dispatch key on it.
        self.open_session(project, key, flow="execution", mode="execution", subject_kind="execution")
        return {"execution": self.get_execution(key), "skipped": skipped}

    def finish_execution(self, key: str) -> Execution:
        with self.db.connect() as conn:
            row = self._execution_row(conn, key, lock=True)
            if row["status"] == "finished":
                raise Invalid(f"execution {key} is already finished")
            conn.execute("update executions set status = 'finished', finished_at = now() where id = %s", (row["id"],))
            return self._execution_view(conn, self._execution_row(conn, key))

    def rerun_execution(self, key: str, tests: list[str] | None = None, not_run: bool = False,
                        environment: str | None = None, title: str | None = None) -> dict:
        """A sub-execution of the round's top-level execution. Items default to the round's tests whose final verdict
        is fail or blocked; `not_run` picks those still not_run; `tests` names them (each must be an item of the
        round). Each pins the latest approved version at rerun start."""
        tests = list(dict.fromkeys(k.strip() for k in tests or [] if k and k.strip()))
        if tests and not_run:
            raise Invalid("choose the tests to rerun or --not-run, not both")
        with self.db.connect() as conn:
            parent = self._execution_row(conn, key)
            if parent["parent_execution_id"] is not None:
                parent = conn.execute(EXEC_SELECT + " where e.id = %s", (parent["parent_execution_id"],)).fetchone()
        environment = (environment or "").strip() or parent["environment"]
        self.environment_info(parent["project_key"], environment)  # unknown environment: refused before writing
        with self.db.connect() as conn:
            round_items = conn.execute(f"""select i.test_id, t.key as test_key, i.from_plan_id, {FINAL_VERDICT} as final
                                           from execution_items i join tests t on t.id = i.test_id
                                           where i.execution_id = %s order by i.position""",
                                       (parent["id"],)).fetchall()
            if tests:
                in_round = {r["test_key"] for r in round_items}
                missing = [k for k in tests if k not in in_round]
                if missing:
                    raise Invalid(f"not items of {parent['key']}: {', '.join(missing)}; a rerun takes only tests of "
                                  "its round")
                chosen = [r for r in round_items if r["test_key"] in tests]
            else:
                wanted = ("not_run",) if not_run else RERUN_DEFAULT
                chosen = [r for r in round_items if r["final"] in wanted]
            items, skipped = [], []
            for r in chosen:
                v, reason = self._pin(conn, r["test_id"])
                if v is None:
                    skipped.append({"test_key": r["test_key"], "reason": reason})
                else:
                    items.append((r, v))
            if not items:
                detail = "; ".join(f"{s['test_key']}: {s['reason']}" for s in skipped)
                raise Invalid(f"nothing to rerun in {parent['key']}" + (f" ({detail})" if detail else ""))
            p = {"id": parent["project_id"], "key": parent["project_key"]}
            eid, sub_key = self._new_execution(conn, p, (title or "").strip() or f"Rerun of {parent['key']}",
                                               environment, parent_id=parent["id"])
            for pos, (r, v) in enumerate(items, start=1):
                conn.execute("""insert into execution_items (execution_id, test_id, test_version_id, position,
                                                             from_plan_id, needs_change) values (%s,%s,%s,%s,%s,%s)""",
                             (eid, r["test_id"], v["id"], pos, r["from_plan_id"],
                              Jsonb(v["needs_change"]) if v["needs_change"] else None))
        # Like start_execution: its own session, so it needs its own `execution` gate approval.
        self.open_session(parent["project_key"], sub_key, flow="execution", mode="execution",
                          subject_kind="execution")
        return {"execution": self.get_execution(sub_key), "skipped": skipped}
