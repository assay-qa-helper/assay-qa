from __future__ import annotations

import copy
import re
import shlex
from datetime import datetime, timedelta, timezone

from psycopg.types.json import Jsonb

from assay.errors import Conflict, Invalid, NotFound
from assay.models import GateApproval, Session
from assay.service.base import ServiceBase, resolve_key_row

GATE_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*-W\d+$")
STATUSES = ("Running", "Waiting", "Ongoing", "Done", "Cancelled")
PHASES = ("analysis", "grooming", "challenge", "tech_analysis", "test_design", "test_review", "exploration",
          "execution", "triage", "knowledge")
S_SELECT = """select s.*, p.key as project_key, u.name as updated_by_name, cu.name as created_by_name,
                     coalesce(q.n, 0) as open_questions, coalesce(k.n, 0) as proposed_knowledge,
                     coalesce(a.runs, '[]'::jsonb) as running_agents, ar.by_kind as artifact_view,
                     case when s.lifecycle = 'cancelled' then 'Cancelled'
                          when s.lifecycle = 'closed' then 'Done'
                          when jsonb_array_length(coalesce(a.runs, '[]'::jsonb)) > 0 then 'Running'
                          when coalesce(q.n, 0) + coalesce(k.n, 0) > 0 then 'Waiting'
                          else 'Ongoing' end as display_status
              from sessions s join projects p on p.id = s.project_id
              join users u on u.id = s.updated_by join users cu on cu.id = s.created_by
              left join lateral (select count(*) as n from questions where session_id = s.id and status = 'open') q on true
              left join lateral (select (select count(*) from knowledge_current kc
                                         where kc.item_id in (select item_id from knowledge_revisions where session_id = s.id)
                                           and kc.status = 'proposed')
                                        + (select count(*) from knowledge_revisions kp
                                           where kp.session_id = s.id and kp.pending and kp.decided_at is null) as n) k on true
              left join lateral (select jsonb_agg(jsonb_build_object('agent', r.agent, 'item', r.item, 'id', r.id,
                                                                     'started_by', su.name)
                                                  order by r.started_at) as runs
                                 from agent_runs r left join users su on su.id = r.started_by
                                 where r.session_id = s.id and r.status = 'running') a on true
              left join lateral (select jsonb_object_agg(kind, key) as by_kind
                                 from (select distinct on (kind) kind, key from artifacts
                                       where session_id = s.id order by kind, seq desc) newest) ar on true"""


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
    state = r["state"]
    if r["artifact_view"]:
        # read view: the newest artifact per kind overrides the legacy value; it is never stored
        state = {**state, "artifacts": {**(state.get("artifacts") or {}), **r["artifact_view"]}}
    return Session(r["id"], r["project_key"], r["subject_ref"], r["version"], state, r["updated_by_name"],
                   r["updated_at"], r["key"], r["subject_kind"], r["subject_ref"], r["title"], r["lifecycle"],
                   r["created_by_name"], r["created_at"], r["display_status"],
                   {"open_questions": r["open_questions"], "proposed_knowledge": r["proposed_knowledge"]},
                   r["running_agents"])


def _not_found(ref: str) -> NotFound:
    return NotFound(f"no session for {ref}; start one with: assay session init {shlex.quote(ref)} --flow A --mode analysis")


def resolve_session(conn, ref: str, project: str | None = None, lock: bool = False, kind: str | None = None):
    """The session row for a key (ACME-W3) or a subject (newest open one, else newest overall). With `kind`, a
    subject resolves only to sessions of that subject kind; a key ignores `kind`."""
    where, params = "", [ref]
    if project:
        where, params = " and p.key = %s", [ref, project]
    if kind:
        where, params = where + " and s.subject_kind = %s", params + [kind]
    if KEY_RE.match(ref):
        prow = conn.execute("select id from projects where key = %s", (project,)).fetchone() if project else None
        if project and not prow:
            raise _not_found(ref)
        pid = prow["id"] if prow else None
        try:
            found, _ = resolve_key_row(conn, "session", ref, pid)
        except NotFound:
            raise _not_found(ref) from None
        row = conn.execute(S_SELECT + " where s.id = %s", (found["id"],)).fetchone()
    else:
        rows = conn.execute(S_SELECT + " where s.subject_ref = %s" + where
                            + " order by (s.lifecycle = 'open') desc, s.created_at desc, s.seq desc", params).fetchall()
        if not rows:
            raise _not_found(ref)
        # Prefer projects where the subject has an open session; several projects tie only then.
        pool = [r for r in rows if r["lifecycle"] == "open"] or rows
        projects = list(dict.fromkeys(r["project_key"] for r in pool))
        if len(projects) > 1:
            raise Invalid(f"{ref} is in several projects: {', '.join(sorted(projects))}; pass --project")
        row = pool[0]
    if lock:
        conn.execute("select 1 from sessions where id = %s for update", (row["id"],))
        row = conn.execute(S_SELECT + " where s.id = %s", (row["id"],)).fetchone()
    return row


class SessionsMixin(ServiceBase):
    def _session_row(self, conn, ref: str, project: str | None = None, lock: bool = False,
                     kind: str | None = None):
        """`resolve_session`, noting in `alias_hits` a session key that was an old one."""
        row = resolve_session(conn, ref, project, lock, kind)
        if KEY_RE.match(ref) and row["key"] != ref and (ref, row["key"]) not in self.alias_hits:
            self.alias_hits.append((ref, row["key"]))
        return row

    def open_session(self, project: str, subject_ref: str, flow: str, mode: str, *, subject_kind: str = "story",
                     new: bool = False, title: str | None = None) -> Session:
        state = {"flow": flow, "mode": mode, "status": "active", "agents": {}, "artifacts": {}}
        with self.db.connect() as conn:
            # Lock the project row first, then look, then insert: concurrent inits make one session, and keys
            # are allocated one at a time.
            p = conn.execute("select * from projects where key = %s for update", (project,)).fetchone()
            if not p:
                self._project_row(conn, project)
            if not new:
                # A story keeps one session for its whole life: its latest one is reused, and reopened when closed
                # (a cancelled one is not). Other subjects reuse an open session only.
                row = conn.execute(S_SELECT + """ where s.project_id = %s and s.subject_kind = %s and s.subject_ref = %s
                                                 and s.merged_into is null
                                                 order by (s.lifecycle = 'open') desc, s.created_at desc, s.seq desc
                                                 limit 1""", (p["id"], subject_kind, subject_ref)).fetchone()
                if row and (row["lifecycle"] == "cancelled" or (row["lifecycle"] == "closed" and subject_kind != "story")):
                    row = None
                if row and row["lifecycle"] == "closed":
                    self._reopen(conn, row["id"])
                    row = conn.execute(S_SELECT + " where s.id = %s", (row["id"],)).fetchone()
                if row:
                    return _session(row)
            sid = conn.execute("""insert into sessions (project_id, story_key, state, updated_by, created_by, seq, key,
                                                        subject_kind, subject_ref, title)
                                  select %s, %s, %s, %s, %s, n.seq, %s || '-W' || n.seq, %s, %s, %s
                                  from (select coalesce(max(seq), 0) + 1 as seq from sessions where project_id = %s) n
                                  returning id""",
                               (p["id"], subject_ref, Jsonb(state), self.actor.id, self.actor.id, project, subject_kind,
                                subject_ref, title, p["id"])).fetchone()["id"]
            return _session(conn.execute(S_SELECT + " where s.id = %s", (sid,)).fetchone())

    def _reopen(self, conn, session_id) -> None:
        """Open a closed session again; the timeline shows who did it."""
        conn.execute("""update sessions set lifecycle = 'open', closed_at = null, updated_by = %s, updated_at = now(),
                        version = version + 1, state = jsonb_set(state, '{status}', '"active"')
                        where id = %s""", (self.actor.id, session_id))
        conn.execute("insert into session_events (session_id, kind, actor_id) values (%s, 'reopened', %s)",
                     (session_id, self.actor.id))

    def log_phase(self, ref: str, phase: str, *, step: str | None = None, done: bool = False, agent_run_id=None,
                  implicit: bool = False, project: str | None = None) -> dict | None:
        """Record that the caller (a person: actor plus agent run) entered `phase` in the session for `ref`.
        With `implicit`, nothing is logged (None) when that person's latest phase is already `phase`, when the
        ref has no session, or when the session is not open."""
        if phase not in PHASES:
            raise Invalid(f"unknown phase '{phase}'; phases: {', '.join(PHASES)}")
        with self.db.connect() as conn:
            try:
                s = self._session_row(conn, ref, project)
            except NotFound:
                if implicit:
                    return None
                raise
            if implicit and s["lifecycle"] != "open":
                return None  # the rail never logs into a closed or cancelled session
            run_id, _ = self._provenance(conn, s["project_id"], agent_run_id)
            if implicit:
                last = conn.execute("""select phase from session_events
                                       where session_id = %s and kind = 'phase' and actor_id = %s
                                         and agent_run_id is not distinct from %s
                                       order by created_at desc, id desc limit 1""",
                                    (s["id"], self.actor.id, run_id)).fetchone()
                if last and last["phase"] == phase:
                    return None
            r = conn.execute("""insert into session_events (session_id, kind, actor_id, phase, step, agent_run_id, done, implicit)
                                values (%s, 'phase', %s, %s, %s, %s, %s, %s) returning created_at""",
                             (s["id"], self.actor.id, phase, step, run_id, done, implicit)).fetchone()
        return {"session": s["key"], "actor": self.actor.name, "agent_run_id": str(run_id) if run_id else None,
                "phase": phase, "step": step, "done": done, "implicit": implicit, "at": r["created_at"]}

    def session_now(self, session_id) -> list[dict]:
        """The latest phase event of each person (actor, agent run) in a session, newest first."""
        with self.db.connect() as conn:
            rows = conn.execute("""select distinct on (e.actor_id, e.agent_run_id) u.name as actor, e.agent_run_id,
                                          r.agent, e.phase, e.step, e.done, e.created_at as at
                                   from session_events e join users u on u.id = e.actor_id
                                   left join agent_runs r on r.id = e.agent_run_id
                                   where e.session_id = %s and e.kind = 'phase'
                                   order by e.actor_id, e.agent_run_id, e.created_at desc, e.id desc""",
                                (session_id,)).fetchall()
        out = [{"actor": r["actor"], "agent_run_id": str(r["agent_run_id"]) if r["agent_run_id"] else None,
                "agent": r["agent"], "phase": r["phase"], "step": r["step"], "done": r["done"], "at": r["at"]}
               for r in rows]
        return sorted(out, key=lambda n: n["at"], reverse=True)

    def update_session(self, ref: str, base_version: int, changes: dict, project: str | None = None) -> Session:
        with self.db.connect() as conn:
            row = self._session_row(conn, ref, project, lock=True)
            if row["version"] != base_version:
                raise Conflict(f"session {ref} is at version {row['version']}, not {base_version}",
                               current=_session(row).to_dict())
            conn.execute("""update sessions set state=%s, version=version+1, updated_by=%s, updated_at=now()
                            where id=%s""", (Jsonb(deep_merge(row["state"], changes)), self.actor.id, row["id"]))
            return _session(conn.execute(S_SELECT + " where s.id = %s", (row["id"],)).fetchone())

    def get_session(self, ref: str, project: str | None = None, kind: str | None = None) -> Session:
        with self.db.connect() as conn:
            return _session(self._session_row(conn, ref, project, kind=kind))

    def close_session(self, ref: str, project: str | None = None, cancel: bool = False,
                      aborted: list | None = None) -> Session:
        """Close or cancel a session. Cancelling aborts its running agent runs; their ids are appended to
        `aborted` when a list is given, so the caller can remove the runs' agent bindings."""
        with self.db.connect() as conn:
            row = self._session_row(conn, ref, project, lock=True)
            if row["lifecycle"] != "open":
                raise Invalid(f"session {row['key']} is already {row['lifecycle']}")
            conn.execute("""update sessions set lifecycle = %s, closed_at = now(), updated_by = %s, updated_at = now()
                            where id = %s""", ("cancelled" if cancel else "closed", self.actor.id, row["id"]))
            if cancel:
                ids = conn.execute("""update agent_runs set status = 'aborted', finished_at = now()
                                      where session_id = %s and status = 'running' returning id""",
                                   (row["id"],)).fetchall()
                if aborted is not None:
                    aborted.extend(str(r["id"]) for r in ids)
            return _session(conn.execute(S_SELECT + " where s.id = %s", (row["id"],)).fetchone())

    def list_sessions(self, project: str, days: int = 14, status: str | None = None,
                      subject_kind: str | None = None, statuses: list[str] | None = None,
                      person: str | None = None, include_merged: bool = False) -> list[Session]:
        """Sessions updated in the last `days`, newest activity first. `status` is one displayed status, `statuses` any
        of several (both case-insensitive); `person` is the user who started the session. Sessions merged into a
        story's session are left out unless `include_merged`."""
        since = datetime.now(timezone.utc) - timedelta(days=days)
        with self.db.connect() as conn:
            self._project_row(conn, project)
            rows = conn.execute(S_SELECT + " where p.key = %s and s.updated_at >= %s"
                                + ("" if include_merged else " and s.merged_into is null")
                                + " order by s.updated_at desc", (project, since)).fetchall()
        out = [_session(r) for r in rows]
        wanted = {x.lower() for x in ([status] if status else []) + list(statuses or [])}
        if wanted:
            out = [s for s in out if s.display_status.lower() in wanted]
        if subject_kind:
            out = [s for s in out if s.subject_kind == subject_kind]
        if person:
            out = [s for s in out if s.created_by == person]
        return out

    def approve_gate(self, ref: str, gate: str, note: str | None = None, project: str | None = None) -> GateApproval:
        if not GATE_RE.match(gate or ""):
            raise Invalid("gate names are lower-case letters, digits and underscores")
        with self.db.connect() as conn:
            s = self._session_row(conn, ref, project)
            row = conn.execute("""insert into gate_approvals (session_id, gate, approver_id, note) values (%s,%s,%s,%s)
                                  returning created_at""", (s["id"], gate, self.actor.id, note)).fetchone()
        return GateApproval(gate, self.actor.name, note, row["created_at"])

    def gate_status(self, ref: str, project: str | None = None, kind: str | None = None) -> dict[str, GateApproval]:
        with self.db.connect() as conn:
            s = self._session_row(conn, ref, project, kind=kind)
            rows = conn.execute("""select g.*, u.name from gate_approvals g join users u on u.id = g.approver_id
                                   where g.session_id = %s and g.cleared_at is null order by g.created_at""",
                                (s["id"],)).fetchall()
        return {r["gate"]: GateApproval(r["gate"], r["name"], r["note"], r["created_at"]) for r in rows}

    def clear_gate(self, ref: str, gate: str, project: str | None = None) -> bool:
        with self.db.connect() as conn:
            s = self._session_row(conn, ref, project)
            n = conn.execute("""update gate_approvals set cleared_at = now()
                                where session_id = %s and gate = %s and cleared_at is null""", (s["id"], gate)).rowcount
        return n > 0
