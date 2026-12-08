"""Bugs found while testing. A draft waits for the user; filing it in the tracker is their decision (the CLI's
`bug create`, main session only), and so is linking an issue filed by hand or dismissing a draft. Each bug names the
runs and tests it came from."""
from __future__ import annotations

from psycopg.types.json import Jsonb

from assay.errors import Conflict, Invalid, NotFound
from assay.models import Bug
from assay.service.base import ServiceBase

BUG_STATUSES = ("draft", "filed", "dismissed")
BUG_SELECT = """select b.*, p.key as project_key, u.name as created_by_name, d.name as decided_by_name
                from bugs b join projects p on p.id = b.project_id join users u on u.id = b.created_by
                left join users d on d.id = b.decided_by"""


class BugsMixin(ServiceBase):
    def _bug(self, conn, row) -> Bug:
        runs = [str(r["run_id"]) for r in conn.execute(
            "select run_id from bug_runs where bug_id = %s order by run_id", (row["id"],))]
        tests = [r["key"] for r in conn.execute(
            """select t.key from bug_tests bt join tests t on t.id = bt.test_id where bt.bug_id = %s order by t.seq""",
            (row["id"],))]
        return Bug(row["key"], row["project_key"], row["summary"], row["description"], dict(row["fields"] or {}),
                   row["status"], row["tracker_key"], row["tracker_url"], row["note"], runs, tests,
                   row["created_by_name"], row["created_at"], row["decided_by_name"], row["decided_at"])

    def _bug_row(self, conn, key: str, lock: bool = False):
        row = conn.execute(BUG_SELECT + " where b.key = %s" + (" for update of b" if lock else ""), (key,)).fetchone()
        if not row:
            raise NotFound(f"bug {key} does not exist")
        return row

    def _link_bug(self, conn, bug_id, project_id, run_ids, test_keys) -> None:
        tests = set()
        for rid in run_ids or ():
            run = conn.execute("""select r.id, t.id as test_id, t.project_id from runs r
                                  join test_versions v on v.id = r.test_version_id join tests t on t.id = v.test_id
                                  where r.id = %s""", (self._uuid(rid, "run id"),)).fetchone()
            if not run:
                raise NotFound(f"run {rid} does not exist")
            if run["project_id"] != project_id:
                raise Invalid(f"run {rid} belongs to another project")
            conn.execute("insert into bug_runs (bug_id, run_id) values (%s,%s) on conflict do nothing",
                         (bug_id, run["id"]))
            tests.add(run["test_id"])  # the test a run tried is the bug's test too
        for key in test_keys or ():
            t = conn.execute("select id, project_id from tests where key = %s", (key,)).fetchone()
            if not t:
                raise NotFound(f"test {key} does not exist")
            if t["project_id"] != project_id:
                raise Invalid(f"test {key} belongs to another project")
            tests.add(t["id"])
        for tid in tests:
            conn.execute("insert into bug_tests (bug_id, test_id) values (%s,%s) on conflict do nothing", (bug_id, tid))

    def _new_bug(self, conn, project, summary, description, fields, run_ids, test_keys, status="draft",
                 tracker_key=None, tracker_url=None, agent_run_id=None) -> Bug:
        if not summary or not summary.strip():
            raise Invalid("a bug needs a summary")
        if fields is not None and not isinstance(fields, dict):
            raise Invalid("bug fields must be an object")
        p = self._project_row(conn, project)
        conn.execute("select id from projects where id = %s for update", (p["id"],))
        seq = conn.execute("select coalesce(max(seq), 0) + 1 as n from bugs where project_id = %s",
                           (p["id"],)).fetchone()["n"]
        key = f"{project}-B{seq}"
        decided = status != "draft"
        run_ref, session_id = self._provenance(conn, p["id"], agent_run_id)
        bid = conn.execute("""insert into bugs (project_id, key, seq, summary, description, fields, status, tracker_key,
                                                tracker_url, created_by, decided_by, decided_at, session_id, agent_run_id)
                              values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, case when %s then now() end, %s, %s)
                              returning id""",
                           (p["id"], key, seq, summary.strip(), description or "", Jsonb(fields or {}), status,
                            tracker_key, tracker_url, self.actor.id, self.actor.id if decided else None,
                            decided, session_id, run_ref)).fetchone()["id"]
        self._link_bug(conn, bid, p["id"], run_ids, test_keys)
        return self._bug(conn, self._bug_row(conn, key))

    def draft_bug(self, project: str, summary: str, description: str = "", fields: dict | None = None,
                  run_ids=(), test_keys=(), agent_run_id=None) -> Bug:
        """A bug draft (any agent may write one); it waits for the user."""
        with self.db.connect() as conn:
            return self._new_bug(conn, project, summary, description, fields, run_ids, test_keys,
                                 agent_run_id=agent_run_id)

    def update_bug(self, key: str, summary: str | None = None, description: str | None = None,
                   fields: dict | None = None, run_ids=(), test_keys=()) -> Bug:
        """Change a draft's text or fields, or add the runs and tests it came from. Filed and dismissed bugs are
        settled: their text lives in the tracker."""
        with self.db.connect() as conn:
            row = self._bug_row(conn, key, lock=True)
            if row["status"] != "draft":
                raise Conflict(f"{key} is {row['status']}; only a draft changes here")
            if summary is not None and not summary.strip():
                raise Invalid("a bug needs a summary")
            if fields is not None and not isinstance(fields, dict):
                raise Invalid("bug fields must be an object")
            conn.execute("""update bugs set summary = coalesce(%s, summary), description = coalesce(%s, description),
                                            fields = coalesce(%s, fields) where id = %s""",
                         (summary.strip() if summary else None, description,
                          Jsonb(fields) if fields is not None else None, row["id"]))
            self._link_bug(conn, row["id"], row["project_id"], run_ids, test_keys)
            return self._bug(conn, self._bug_row(conn, key))

    def mark_bug_filed(self, key: str, tracker_key: str, tracker_url: str | None = None, note: str | None = None) -> Bug:
        """The draft is now a tracker issue (filed by `bug create`, or by hand and linked)."""
        if not tracker_key or not tracker_key.strip():
            raise Invalid("the tracker key is needed")
        with self.db.connect() as conn:
            row = self._bug_row(conn, key, lock=True)
            if row["status"] == "filed":
                raise Conflict(f"{key} is already filed as {row['tracker_key']}")
            conn.execute("""update bugs set status = 'filed', tracker_key = %s, tracker_url = %s, note = %s,
                                            decided_by = %s, decided_at = now() where id = %s""",
                         (tracker_key.strip(), tracker_url, note, self.actor.id, row["id"]))
            return self._bug(conn, self._bug_row(conn, key))

    def record_filed_bug(self, project: str, tracker_key: str, summary: str, tracker_url: str | None = None,
                         description: str = "", run_ids=(), test_keys=(), note: str | None = None,
                         agent_run_id=None) -> Bug:
        """A tracker issue filed outside a saved draft (by hand, or by `bug create --file`), kept with its runs and
        tests."""
        if not tracker_key or not tracker_key.strip():
            raise Invalid("the tracker key is needed")
        with self.db.connect() as conn:
            bug = self._new_bug(conn, project, summary, description, None, run_ids, test_keys, status="filed",
                                tracker_key=tracker_key.strip(), tracker_url=tracker_url, agent_run_id=agent_run_id)
            if note:
                conn.execute("update bugs set note = %s where key = %s", (note, bug.key))
                bug = self._bug(conn, self._bug_row(conn, bug.key))
            return bug

    def dismiss_bug(self, key: str, note: str | None = None) -> Bug:
        with self.db.connect() as conn:
            row = self._bug_row(conn, key, lock=True)
            if row["status"] != "draft":
                raise Conflict(f"{key} is {row['status']}; only a draft is dismissed")
            conn.execute("""update bugs set status = 'dismissed', note = %s, decided_by = %s, decided_at = now()
                            where id = %s""", (note, self.actor.id, row["id"]))
            return self._bug(conn, self._bug_row(conn, key))

    def get_bug(self, key: str) -> Bug:
        with self.db.connect() as conn:
            return self._bug(conn, self._bug_row(conn, key))

    def list_bugs(self, project: str, status: str | None = None, test_key: str | None = None,
                  run_id: str | None = None) -> list[Bug]:
        if status is not None and status not in BUG_STATUSES:
            raise Invalid(f"bug status must be one of {list(BUG_STATUSES)}")
        with self.db.connect() as conn:
            self._project_row(conn, project)
            rows = conn.execute(BUG_SELECT + """
                where p.key = %s and (%s::text is null or b.status = %s)
                  and (%s::text is null or exists (select 1 from bug_tests bt join tests t on t.id = bt.test_id
                                                   where bt.bug_id = b.id and t.key = %s))
                  and (%s::uuid is null or exists (select 1 from bug_runs br where br.bug_id = b.id and br.run_id = %s))
                order by b.seq desc""", (project, status, status, test_key, test_key,
                                         self._uuid(run_id, "run id") if run_id else None,
                                         self._uuid(run_id, "run id") if run_id else None)).fetchall()
            return [self._bug(conn, r) for r in rows]

    def import_filed_bugs(self, project: str, dry_run: bool = False) -> list[dict]:
        """Bugs filed before Assay kept them: tracker issues fetched as sources whose text says which tests found them
        ("Found by ACME-T5"). Each becomes a filed bug with those tests and each test's last failed or mismatched run
        before the issue was fetched. Issues already kept are skipped, so it is safe to run again."""
        import re

        found: list[dict] = []
        with self.db.connect() as conn:
            p = self._project_row(conn, project)
            known = {r["tracker_key"] for r in conn.execute(
                "select tracker_key from bugs where project_id = %s and tracker_key is not null", (p["id"],))}
            rows = conn.execute("""select title, origin, content, created_at from sources
                                   where project_id = %s and kind = 'issue_snapshot' order by created_at""",
                                (p["id"],)).fetchall()
            test_key = re.compile(rf"\b{re.escape(project)}-T\d+\b")
            for s in rows:
                m = re.match(r"^\s*([A-Z][A-Z0-9_]*-\d+)\s*:\s*(.+)$", s["title"] or "")
                if not m or m.group(1) in known or not re.search(r"(?i)\bfound by\b", s["content"] or ""):
                    continue
                keys = [k for k in dict.fromkeys(test_key.findall(s["content"]))
                        if conn.execute("select 1 from tests where key = %s and project_id = %s",
                                        (k, p["id"])).fetchone()]
                if not keys:
                    continue
                runs = []
                for k in keys:
                    r = conn.execute("""select r.id from runs r join test_versions v on v.id = r.test_version_id
                                        join tests t on t.id = v.test_id
                                        where t.key = %s and r.verdict in ('fail', 'blocked', 'mismatch', 'not_runnable')
                                          and r.created_at <= %s order by r.created_at desc limit 1""",
                                     (k, s["created_at"])).fetchone()
                    if r:
                        runs.append(str(r["id"]))
                found.append({"tracker_key": m.group(1), "summary": m.group(2).strip(), "tracker_url": s["origin"],
                              "tests": keys, "runs": runs})
                known.add(m.group(1))
        if dry_run:
            return found
        out = []
        for f in found:
            bug = self.record_filed_bug(project, f["tracker_key"], f["summary"], f["tracker_url"] or None, "",
                                        f["runs"], f["tests"])
            out.append({**f, "key": bug.key})
        return out
