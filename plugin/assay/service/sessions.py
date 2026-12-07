from __future__ import annotations

import copy
import re
from datetime import datetime, timedelta, timezone

from psycopg.types.json import Jsonb

from assay.errors import Conflict, Invalid, NotFound
from assay.models import GateApproval, Session
from assay.service.base import ServiceBase

GATE_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
S_SELECT = """select s.*, p.key as project_key, u.name as updated_by_name
              from sessions s join projects p on p.id = s.project_id join users u on u.id = s.updated_by"""


def deep_merge(base: dict, changes: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in changes.items():
        if v is None:
            out.pop(k, None)
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _session(r) -> Session:
    return Session(r["id"], r["project_key"], r["story_key"], r["version"], r["state"], r["updated_by_name"], r["updated_at"])


class SessionsMixin(ServiceBase):
    def _session_row(self, conn, story_key, lock=False):
        if lock:
            conn.execute("select 1 from sessions where story_key = %s for update", (story_key,))
        row = conn.execute(S_SELECT + " where s.story_key = %s", (story_key,)).fetchone()
        if not row:
            raise NotFound(f"no session for {story_key}; start one with: assay session init {story_key} --flow A --mode analysis")
        return row

    def open_session(self, project: str, story_key: str, flow: str, mode: str) -> Session:
        state = {"flow": flow, "mode": mode, "status": "active", "agents": {}, "artifacts": {}}
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            # Interim keying until the sessions service owns this (migration 0015 made key/seq required).
            # Lock first, then check, then insert, so concurrent inits for one story make one session.
            conn.execute("select pg_advisory_xact_lock(hashtext(%s))", (str(pid),))
            if not conn.execute("select 1 from sessions where project_id = %s and story_key = %s",
                                (pid, story_key)).fetchone():
                kind = "execution" if conn.execute("select 1 from executions where key = %s",
                                                   (story_key,)).fetchone() else "story"
                conn.execute("""insert into sessions (project_id, story_key, state, updated_by, created_by, seq, key,
                                                      subject_kind, subject_ref)
                                select %s, %s, %s, %s, %s, n.seq, p.key || '-W' || n.seq, %s, %s
                                from projects p,
                                     (select coalesce(max(seq), 0) + 1 as seq from sessions where project_id = %s) n
                                where p.id = %s
                                on conflict do nothing""",
                             (pid, story_key, Jsonb(state), self.actor.id, self.actor.id, kind, story_key, pid, pid))
            return _session(self._session_row(conn, story_key))

    def update_session(self, story_key: str, base_version: int, changes: dict) -> Session:
        with self.db.connect() as conn:
            row = self._session_row(conn, story_key, lock=True)
            if row["version"] != base_version:
                raise Conflict(f"session {story_key} is at version {row['version']}, not {base_version}",
                               current=_session(row).to_dict())
            conn.execute("""update sessions set state=%s, version=version+1, updated_by=%s, updated_at=now()
                            where id=%s""", (Jsonb(deep_merge(row["state"], changes)), self.actor.id, row["id"]))
            return _session(self._session_row(conn, story_key))

    def get_session(self, story_key: str) -> Session:
        with self.db.connect() as conn:
            return _session(self._session_row(conn, story_key))

    def list_sessions(self, project: str, days: int = 14) -> list[Session]:
        since = datetime.now(timezone.utc) - timedelta(days=days)
        with self.db.connect() as conn:
            self._project_row(conn, project)
            rows = conn.execute(S_SELECT + " where p.key = %s and s.updated_at >= %s order by s.updated_at desc",
                                (project, since)).fetchall()
        return [_session(r) for r in rows]

    def approve_gate(self, story_key: str, gate: str, note: str | None = None) -> GateApproval:
        if not GATE_RE.match(gate or ""):
            raise Invalid("gate names are lower-case letters, digits and underscores")
        with self.db.connect() as conn:
            s = self._session_row(conn, story_key)
            row = conn.execute("""insert into gate_approvals (session_id, gate, approver_id, note) values (%s,%s,%s,%s)
                                  returning created_at""", (s["id"], gate, self.actor.id, note)).fetchone()
        return GateApproval(gate, self.actor.name, note, row["created_at"])

    def gate_status(self, story_key: str) -> dict[str, GateApproval]:
        with self.db.connect() as conn:
            s = self._session_row(conn, story_key)
            rows = conn.execute("""select g.*, u.name from gate_approvals g join users u on u.id = g.approver_id
                                   where g.session_id = %s and g.cleared_at is null order by g.created_at""",
                                (s["id"],)).fetchall()
        return {r["gate"]: GateApproval(r["gate"], r["name"], r["note"], r["created_at"]) for r in rows}

    def clear_gate(self, story_key: str, gate: str) -> bool:
        with self.db.connect() as conn:
            s = self._session_row(conn, story_key)
            n = conn.execute("""update gate_approvals set cleared_at = now()
                                where session_id = %s and gate = %s and cleared_at is null""", (s["id"], gate)).rowcount
        return n > 0
