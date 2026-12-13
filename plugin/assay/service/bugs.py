"""Bugs found while testing. A draft waits for the user; filing it in the tracker is their decision (the CLI's
`bug create`, main session only), and so is linking an issue filed by hand or dismissing a draft. Each bug names the
runs and tests it came from."""
from __future__ import annotations

import re
from urllib.parse import urlparse

from psycopg.types.json import Jsonb

from assay.errors import Conflict, Invalid, NotFound
from assay.models import Bug
from assay.service.base import ServiceBase
from assay.trackers import DEFAULT_KEYS, context_for_settings, keys_for_settings
from assay.trackers.keys import KeyContext, KeyFormat

_ASSAY_KEY = re.compile(r"[A-Z][A-Z0-9_]*-B\d+")


def parse_bug_link(text: str, keys: KeyFormat = DEFAULT_KEYS, ctx: KeyContext = KeyContext()) -> tuple[str, str]:
    """A pasted bug link or key -> ("tracker", key) or ("assay", key). A tracker URL or bare key is read with the
    project's key format and key context (Jira: /browse/KEY, YouTrack: /issue/KEY[/title], a bare KEY-12; GitLab:
    an issue URL on the tracker's host); PROJECT-B3 is an Assay bug."""
    s = text.strip() if isinstance(text, str) else ""
    if _ASSAY_KEY.fullmatch(s):
        return "assay", s
    try:
        if (key := keys.parse(s, ctx)):
            return "tracker", key
        if re.match(r"https?://", s):
            if getattr(keys, "path_keys", False):  # a format that checks the host reads the whole URL
                key = keys.from_url(s, ctx)
            else:  # every other format reads the path alone, as before
                key = keys.from_url(urlparse(s).path)
            if key:
                return "tracker", key
    except Exception:  # a format that raises on pasted text reads it as unparsed
        pass
    raise Invalid(f"not a tracker link or key: {text!r}")


def parse_snapshot_title(title: str | None, keys: KeyFormat = DEFAULT_KEYS) -> tuple[str, str] | None:
    """An issue snapshot's title "KEY: summary" -> (key, summary), or None when it is not of that form."""
    head, sep, rest = (title or "").lstrip().partition(":")
    key = keys.parse(head.strip()) if sep else None
    rest = rest.strip()
    return (key, rest) if key and rest else None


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

    def _bug_row(self, conn, key: str, lock: bool = False, project_id=None):
        b = self._resolve_key(conn, "bug", key, project_id, f"bug {key} does not exist")
        return conn.execute(BUG_SELECT + " where b.id = %s" + (" for update of b" if lock else ""),
                            (b["id"],)).fetchone()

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
            t = self._resolve_in_project(conn, "test", key, project_id, f"test {key} does not exist",
                                         f"test {key} belongs to another project")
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
                pid = self._project_row(conn, project)["id"]
                conn.execute("update bugs set note = %s where key = %s and project_id = %s", (note, bug.key, pid))
                bug = self._bug(conn, self._bug_row(conn, bug.key, project_id=pid))
            return bug

    def dismiss_bug(self, key: str, note: str | None = None) -> Bug:
        with self.db.connect() as conn:
            row = self._bug_row(conn, key, lock=True)
            if row["status"] != "draft":
                raise Conflict(f"{key} is {row['status']}; only a draft is dismissed")
            conn.execute("""update bugs set status = 'dismissed', note = %s, decided_by = %s, decided_at = now()
                            where id = %s""", (note, self.actor.id, row["id"]))
            return self._bug(conn, self._bug_row(conn, key))

    def link_run_bugs(self, run_id, inputs: list[str], step: int | None = None, note: str | None = None,
                      lookup=None) -> list[dict]:
        """Link bugs to a run by hand, at any verdict (the run is never touched). Each input is a tracker link or key
        (a bug with that tracker key in the run's project, else a filed bug made now, summarised by `lookup(key)` or by
        the key) or an Assay bug key. Every input is checked before anything is written; duplicates link once."""
        if not isinstance(inputs, list) or not inputs or not all(isinstance(i, str) for i in inputs):
            raise Invalid("give one or more bug links or keys")
        parsed: dict[tuple[str, str], str] = {}
        with self.db.connect() as conn:
            run = self._run_row(conn, run_id)
            settings = conn.execute("select settings from projects where id = %s",
                                    (run["project_id"],)).fetchone()["settings"]
            keys, ctx = keys_for_settings(settings), context_for_settings(settings)
            for text in inputs:  # all of them first: one bad input refuses the call
                parsed.setdefault(parse_bug_link(text, keys, ctx), text)
            if step is not None:
                count = len(self._version_steps(conn, run))
                if isinstance(step, bool) or not isinstance(step, int) or not 1 <= step <= count:
                    raise Invalid(f"step must be between 1 and {count}")
            known: dict[tuple[str, str], str] = {}  # (kind, key) -> Assay bug key
            for (kind, key) in parsed:
                if kind == "assay":
                    row = self._resolve_in_project(conn, "bug", key, run["project_id"], f"bug {key} does not exist",
                                                   f"bug {key} belongs to another project")
                    known[(kind, key)] = row["key"]
                else:
                    row = conn.execute("select key from bugs where project_id = %s and tracker_key = %s order by seq",
                                       (run["project_id"], key)).fetchone()
                    if row:
                        known[(kind, key)] = row["key"]
            project = self.get_project(run["project_key"])
        summaries: dict[str, str] = {}
        for (kind, key) in parsed:  # the tracker is read outside any transaction
            if (kind, key) not in known:
                found = None
                try:
                    found = lookup(key) if lookup else None
                except Exception:
                    found = None
                summaries[key] = found.strip() if isinstance(found, str) and found.strip() else key
        from assay import connectors

        results = []
        with self.db.connect() as conn:
            # the project lock, then a re-check: someone else may have filed this tracker key while the tracker was read
            conn.execute("select id from projects where id = %s for update", (run["project_id"],))
            for (kind, key) in parsed:
                if kind != "assay" and (kind, key) not in known:
                    row = conn.execute("select key from bugs where project_id = %s and tracker_key = %s order by seq",
                                       (run["project_id"], key)).fetchone()
                    if row:
                        known[(kind, key)] = row["key"]
            for (kind, key), text in parsed.items():
                created = (kind, key) not in known
                if created:
                    bug = self._new_bug(conn, run["project_key"], summaries[key], "", None, (), [run["test_key"]],
                                        status="filed", tracker_key=key, tracker_url=connectors.issue_url(project, key))
                    bug_key = bug.key
                else:
                    bug_key = known[(kind, key)]
                bug_id = self._bug_row(conn, bug_key, project_id=run["project_id"])["id"]
                inserted = conn.execute(
                    """insert into bug_runs (bug_id, run_id, step, note, manual, linked_by)
                       values (%s,%s,%s,%s,true,%s) on conflict do nothing returning bug_id""",
                    (bug_id, run["id"], step, note, self.actor.id)).fetchone()
                conn.execute("""insert into bug_tests (bug_id, test_id)
                                select %s, v.test_id from test_versions v where v.id = %s on conflict do nothing""",
                             (bug_id, run["test_version_id"]))
                results.append({"input": text, "bug": bug_key, "created": created, "already_linked": not inserted})
        return results

    def unlink_run_bug(self, run_id, bug: str) -> bool:
        """Remove a bug's link to a run (an Assay key or a tracker key). The bug and its test link stay."""
        with self.db.connect() as conn:
            run = self._run_row(conn, run_id)
            if _ASSAY_KEY.fullmatch((bug or "").strip()):
                try:
                    ids = [self._resolve_key(conn, "bug", bug.strip(), run["project_id"])["id"]]
                except NotFound:
                    ids = []
            else:
                ids = [r["id"] for r in conn.execute(
                    "select id from bugs where tracker_key = %s and project_id = %s", ((bug or "").strip(),
                                                                                      run["project_id"]))]
            done = conn.execute("delete from bug_runs where run_id = %s and bug_id = any(%s) returning bug_id",
                                (run["id"], ids)).fetchall()
            return bool(done)

    def run_bugs(self, run_id) -> list[dict]:
        """The bugs linked to a run, with the step and note of each link."""
        with self.db.connect() as conn:
            run = self._run_row(conn, run_id)
            return [dict(r) for r in conn.execute(
                """select b.key, b.tracker_key, b.tracker_url, b.summary, b.status, br.step, br.note, br.manual
                   from bug_runs br join bugs b on b.id = br.bug_id where br.run_id = %s order by b.seq""",
                (run["id"],))]

    def get_bug(self, key: str) -> Bug:
        with self.db.connect() as conn:
            return self._bug(conn, self._bug_row(conn, key))

    def list_bugs(self, project: str, status: str | None = None, test_key: str | None = None,
                  run_id: str | None = None) -> list[Bug]:
        if status is not None and status not in BUG_STATUSES:
            raise Invalid(f"bug status must be one of {list(BUG_STATUSES)}")
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            if test_key:
                try:  # an old test key finds the bugs of the test it became; an unknown one finds none
                    test_key = self._resolve_key(conn, "test", test_key, pid)["key"]
                except NotFound:
                    pass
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
            fmt = keys_for_settings(p["settings"])
            for s in rows:
                m = parse_snapshot_title(s["title"], fmt)
                if not m or m[0] in known or not re.search(r"(?i)\bfound by\b", s["content"] or ""):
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
                                        where t.key = %s and t.project_id = %s
                                          and r.verdict in ('fail', 'blocked', 'mismatch', 'not_runnable')
                                          and r.voided_at is null
                                          and r.created_at <= %s order by r.created_at desc limit 1""",
                                     (k, p["id"], s["created_at"])).fetchone()
                    if r:
                        runs.append(str(r["id"]))
                found.append({"tracker_key": m[0], "summary": m[1], "tracker_url": s["origin"],
                              "tests": keys, "runs": runs})
                known.add(m[0])
        if dry_run:
            return found
        out = []
        for f in found:
            bug = self.record_filed_bug(project, f["tracker_key"], f["summary"], f["tracker_url"] or None, "",
                                        f["runs"], f["tests"])
            out.append({**f, "key": bug.key})
        return out
