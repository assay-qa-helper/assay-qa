"""Agent runs: one database record per dispatched subagent. Any number can run at once."""
from __future__ import annotations

import socket

from assay.errors import Conflict, Invalid, NotFound
from assay.models import AgentRun
from assay.service.base import ServiceBase

FINISHED = ("done", "aborted", "failed")
SELECT = """select r.*, p.key as project_key, s.key as session_key, u.name as started_by_name,
                   (r.status = 'running' and r.started_at < now() - (%s::float8 * interval '1 hour')) as stale
            from agent_runs r join projects p on p.id = r.project_id join users u on u.id = r.started_by
            left join sessions s on s.id = r.session_id"""


def stale_hours() -> float:
    from assay import config

    try:
        return float((config.load().get("agents") or {}).get("stale_hours", 6))
    except (TypeError, ValueError):
        return 6.0


def _run(r) -> AgentRun:
    return AgentRun(r["id"], r["project_key"], r["session_key"], r["agent"], r["mode"], r["item"], r["status"],
                    r["browser"], r["claude_agent_id"], r["host"], r["started_by_name"], r["started_at"],
                    r["finished_at"], bool(r["stale"]), r["claude_session_id"])


class AgentRunsMixin(ServiceBase):
    def _agent_run_row(self, conn, run_id, lock: bool = False):
        rid = self._uuid(run_id, "agent run id")
        if lock:
            conn.execute("select 1 from agent_runs where id = %s for update", (rid,))
        row = conn.execute(SELECT + " where r.id = %s", (stale_hours(), rid)).fetchone()
        if not row:
            raise NotFound(f"no agent run {run_id}; list them with: assay dispatch list")
        return row

    def start_agent_run(self, project: str, agent: str, item: str, mode: str | None, session_ref: str | None,
                        browser: str | None, run_id=None) -> AgentRun:
        from assay.service.sessions import resolve_session

        with self.db.connect() as conn:
            p = self._project_row(conn, project)
            session_id = resolve_session(conn, session_ref, project)["id"] if session_ref else None
            rid = conn.execute("""insert into agent_runs (id, project_id, session_id, agent, mode, item, browser, host,
                                                          started_by)
                                  values (coalesce(%s, gen_random_uuid()), %s, %s, %s, %s, %s, %s, %s, %s) returning id""",
                               (run_id, p["id"], session_id, agent, mode, item, browser, socket.gethostname(),
                                self.actor.id)).fetchone()["id"]
            return _run(self._agent_run_row(conn, rid))

    def bind_agent_run(self, run_id, claude_agent_id: str, claude_session_id: str | None) -> AgentRun:
        if not claude_agent_id:
            raise Invalid("a Claude agent id is needed to bind an agent run")
        with self.db.connect() as conn:
            if claude_session_id:  # serialise binds in one Claude session: the MCP browser check below must not race
                conn.execute("select pg_advisory_xact_lock(hashtext(%s))", (claude_session_id,))
            row = self._agent_run_row(conn, run_id, lock=True)
            if row["claude_agent_id"] and row["claude_agent_id"] != claude_agent_id:
                raise Conflict(f"agent run {row['id']} is already bound to another agent")
            if row["status"] != "running":
                raise Invalid(f"agent run {row['id']} is {row['status']}, not running")
            other = conn.execute("select id from agent_runs where claude_agent_id = %s and id <> %s",
                                 (claude_agent_id, row["id"])).fetchone()
            if other:
                raise Conflict(f"this agent is already bound to run {other['id']}")
            if row["browser"] == "mcp" and claude_session_id:
                clash = conn.execute("""select id from agent_runs where status = 'running' and browser = 'mcp'
                                        and claude_session_id = %s and id <> %s limit 1""",
                                     (claude_session_id, row["id"])).fetchone()
                if clash:
                    raise Conflict("another browser agent uses the MCP browser in this Claude session; "
                                   "use the cli driver; if that agent crashed, abort its run: assay dispatch status, "
                                   "then assay dispatch abort <id>")
            conn.execute("""update agent_runs set claude_agent_id = %s, claude_session_id = %s,
                            bound_at = coalesce(bound_at, now()) where id = %s""",
                         (claude_agent_id, claude_session_id, row["id"]))
            return _run(self._agent_run_row(conn, row["id"]))

    def finish_agent_run(self, run_id, status: str, note: str | None = None) -> AgentRun:
        if status not in FINISHED:
            raise Invalid(f"status must be one of {', '.join(FINISHED)}")
        with self.db.connect() as conn:
            row = self._agent_run_row(conn, run_id, lock=True)
            if row["status"] != "running":
                raise Invalid(f"agent run {row['id']} is already {row['status']}")
            conn.execute("update agent_runs set status = %s, finished_at = now(), note = %s where id = %s",
                         (status, note, row["id"]))
            return _run(self._agent_run_row(conn, row["id"]))

    def get_agent_run(self, run_id) -> AgentRun:
        with self.db.connect() as conn:
            return _run(self._agent_run_row(conn, run_id))

    def list_agent_runs(self, project: str, status: str | None = "running") -> list[AgentRun]:
        with self.db.connect() as conn:
            self._project_row(conn, project)
            rows = conn.execute(SELECT + " where p.key = %s and (%s::text is null or r.status = %s) "
                                         "order by r.started_at", (stale_hours(), project, status, status)).fetchall()
        return [_run(r) for r in rows]

    def find_running(self, agent: str, item: str, project: str | None = None) -> list[AgentRun]:
        with self.db.connect() as conn:
            rows = conn.execute(SELECT + " where r.agent = %s and r.item = %s and r.status = 'running' "
                                         "and (%s::text is null or p.key = %s) order by r.started_at",
                                (stale_hours(), agent, item, project, project)).fetchall()
        return [_run(r) for r in rows]
