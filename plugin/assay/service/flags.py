"""Feature flag state per environment: a recorded fact, declared by a person or observed in a run (the run is the
evidence). Assay never queries a flag system. Planned knowledge behind a flag follows this state."""
from __future__ import annotations

from assay.errors import Invalid
from assay.service.base import ServiceBase

FLAG_STATES = ("on", "off", "partial")
FLAG_STALE_DAYS = 14

_LATEST = """select distinct on (f.flag, f.environment) f.*, u.name as actor,
                    (f.effective_at < now() - make_interval(days => %(stale)s)) as stale
             from flag_states f left join users u on u.id = f.actor_id
             where f.project_id = %(pid)s and (%(flag)s::text is null or f.flag = %(flag)s)
             order by f.flag, f.environment, f.effective_at desc, f.created_at desc, f.id"""


def latest_flag_states(conn, pid, flag: str | None = None) -> dict:
    """{(flag, environment): row} of the latest state per flag and environment."""
    rows = conn.execute(_LATEST, {"pid": pid, "flag": flag, "stale": FLAG_STALE_DAYS}).fetchall()
    return {(r["flag"], r["environment"]): r for r in rows}


def flag_state_at(conn, pid, flag: str, environment: str, at) -> str | None:
    """The flag's state in an environment as it was recorded at or before `at` (a run's time), or None."""
    row = conn.execute("""select state from flag_states where project_id = %s and flag = %s and environment = %s
                          and effective_at <= %s order by effective_at desc, created_at desc, id limit 1""",
                       (pid, flag, environment, at)).fetchone()
    return row["state"] if row else None


class FlagsMixin(ServiceBase):
    def set_flag_state(self, project: str, flag: str, environment: str | None, state: str, *, note: str | None = None,
                       observed_run: str | None = None, agent_run_id=None) -> dict:
        """Record a flag state. A bound agent run (`agent_run_id`) may cite only a run of its own session as evidence."""
        flag = (flag or "").strip()
        if not flag:
            raise Invalid("a flag needs a name")
        if state not in FLAG_STATES:
            raise Invalid(f"a flag state is one of {list(FLAG_STATES)}")
        environment = (environment or "").strip() or None
        if agent_run_id and not observed_run:
            raise Invalid("an agent run records a flag state only from a run it observed (--observed-run)")
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            run_id, effective = None, None
            if observed_run:
                row = conn.execute("""select r.id, r.environment, r.voided_at, r.created_at, r.session_id, t.project_id
                                      from runs r
                                      join test_versions v on v.id = r.test_version_id join tests t on t.id = v.test_id
                                      where r.id = %s""", (self._uuid(observed_run, "run id"),)).fetchone()
                if row and row["voided_at"]:
                    raise Invalid(f"run {observed_run} is void: a void run is not evidence")
                if not row or row["project_id"] != pid:
                    raise Invalid(f"run {observed_run} is not a run of project {project}")
                if agent_run_id:
                    _, agent_session = self._provenance(conn, pid, agent_run_id)
                    if row["session_id"] is None or row["session_id"] != agent_session:
                        raise Invalid(f"run {observed_run} is not a run of this agent run's session: "
                                      "record only a state a run of your own session showed")
                if environment and environment != row["environment"]:
                    raise Invalid(f"run {observed_run} ran in {row['environment']}, not {environment}")
                environment, run_id, effective = row["environment"], row["id"], row["created_at"]
            if not environment:
                raise Invalid("a flag state needs an environment (--env), or a run that shows it (--observed-run)")
            new = conn.execute("""insert into flag_states (project_id, flag, environment, state, note, basis,
                                                           evidence_run_id, actor_id, effective_at)
                                  values (%s, %s, %s, %s, %s, %s, %s, %s, coalesce(%s, now())) returning id""",
                               (pid, flag, environment, state, (note or "").strip() or None,
                                "observed" if run_id else "declared", run_id, self.actor.id, effective)).fetchone()["id"]
            row = conn.execute("select f.*, u.name as actor, false as stale from flag_states f "
                               "left join users u on u.id = f.actor_id where f.id = %s", (new,)).fetchone()
        return self._flag_dict(row)

    def flag_states(self, project: str, flag: str | None = None) -> list[dict]:
        """The latest state per flag and environment (history stays in the table); `stale` when older than
        FLAG_STALE_DAYS."""
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            return [self._flag_dict(r) for r in latest_flag_states(conn, pid, flag).values()]

    @staticmethod
    def _flag_dict(r) -> dict:
        return {"flag": r["flag"], "environment": r["environment"], "state": r["state"], "note": r["note"],
                "basis": r["basis"], "evidence_run": str(r["evidence_run_id"]) if r["evidence_run_id"] else None,
                "actor": r["actor"], "at": r["created_at"], "effective_at": r["effective_at"], "stale": bool(r["stale"])}
