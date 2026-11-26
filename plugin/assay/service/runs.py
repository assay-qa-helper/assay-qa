from __future__ import annotations

import hashlib
import mimetypes
import os
import shutil
from pathlib import Path

from psycopg.types.json import Jsonb

from assay import paths
from assay.errors import Invalid, NotApproved, NotFound
from assay.models import Evidence, Run
from assay.service.base import ServiceBase

MAX_EVIDENCE_BYTES = 50 * 1024 * 1024
VERDICTS = ("pass", "fail", "blocked")
METHODS = ("agent_browser", "manual")

RUN_SELECT = """select r.*, t.key as test_key, v.version as test_version, u.name as author, p.key as project_key
                from runs r join test_versions v on v.id = r.test_version_id join tests t on t.id = v.test_id
                join projects p on p.id = t.project_id join users u on u.id = r.author_id"""


class RunsMixin(ServiceBase):
    def _run(self, conn, r) -> Run:
        ev = [Evidence(e["id"], e["run_id"], e["label"], e["sha256"], e["size_bytes"], e["media_type"], e["path"])
              for e in conn.execute("select * from evidence where run_id = %s order by created_at, ctid", (r["id"],))]
        return Run(r["id"], r["test_key"], r["test_version"], r["environment"], r["method"], r["driver"], r["status"],
                   r["actual"], r["verdict"], list(r["observations"]), ev, r["author"], r["created_at"], r["finished_at"])

    def _run_row(self, conn, run_id, lock=False):
        rid = self._uuid(run_id, "run id")
        if lock:
            conn.execute("select 1 from runs where id = %s for update", (rid,))
        row = conn.execute(RUN_SELECT + " where r.id = %s", (rid,)).fetchone()
        if not row:
            raise NotFound(f"run {rid} does not exist")
        return row

    def start_run(self, test_key: str, version: int, environment: str, method: str = "agent_browser",
                  driver: str | None = None) -> Run:
        if method not in METHODS:
            raise Invalid(f"method must be one of {list(METHODS)}")
        if driver not in (None, "mcp", "cli"):
            raise Invalid("driver must be mcp or cli")
        if not environment:
            raise Invalid("a run needs an environment")
        with self.db.connect() as conn:
            v = conn.execute("""select v.id, v.status from test_versions v join tests t on t.id = v.test_id
                                where t.key = %s and v.version = %s""", (test_key, version)).fetchone()
            if not v:
                raise NotFound(f"test {test_key} has no version {version}")
            if v["status"] != "approved":
                raise NotApproved(f"{test_key} v{version} is {v['status']}; only approved versions can be run")
            rid = conn.execute("""insert into runs (test_version_id, environment, method, driver, author_id)
                                  values (%s,%s,%s,%s,%s) returning id""",
                               (v["id"], environment, method, driver, self.actor.id)).fetchone()["id"]
            return self._run(conn, self._run_row(conn, rid))

    def add_evidence(self, run_id, file: Path, label: str) -> Evidence:
        file = Path(file)
        if not file.is_file():
            raise Invalid(f"evidence file not found: {file}")
        size = file.stat().st_size
        if size > MAX_EVIDENCE_BYTES:
            raise Invalid(f"evidence file is {size} bytes; the limit is {MAX_EVIDENCE_BYTES}")
        with self.db.connect() as conn:
            run = self._run_row(conn, run_id, lock=True)
            if run["status"] != "running":
                raise Invalid(f"run {run['id']} is finished; evidence can only be added while it runs")
            h = hashlib.sha256()
            with file.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            sha = h.hexdigest()
            dest = paths.evidence_dir() / sha[:2] / sha
            if not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_suffix(f".tmp{os.getpid()}")
                shutil.copyfile(file, tmp)
                os.replace(tmp, dest)
            media = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            row = conn.execute("""insert into evidence (run_id, label, sha256, path, size_bytes, media_type)
                                  values (%s,%s,%s,%s,%s,%s) returning *""",
                               (run["id"], label, sha, str(dest), size, media)).fetchone()
        return Evidence(row["id"], row["run_id"], row["label"], sha, size, media, str(dest))

    def finish_run(self, run_id, actual: str, verdict: str, observations=()) -> Run:
        if verdict not in VERDICTS:
            raise Invalid(f"verdict must be one of {list(VERDICTS)}")
        observations = [o for o in observations if o and o.strip()]
        if verdict == "pass" and observations:
            raise Invalid("a run with observations cannot pass; record fail or blocked, or open a question")
        with self.db.connect() as conn:
            run = self._run_row(conn, run_id, lock=True)
            if run["status"] != "running":
                raise Invalid(f"run {run['id']} is already finished")
            conn.execute("""update runs set status='finished', actual=%s, verdict=%s, observations=%s, finished_at=now()
                            where id=%s""", (actual, verdict, Jsonb(observations), run["id"]))
            return self._run(conn, self._run_row(conn, run["id"]))

    def get_run(self, run_id) -> Run:
        with self.db.connect() as conn:
            return self._run(conn, self._run_row(conn, run_id))

    def list_runs(self, test_key: str | None = None, project: str | None = None) -> list[Run]:
        with self.db.connect() as conn:
            rows = conn.execute(RUN_SELECT + """ where (%s::text is null or t.key = %s) and (%s::text is null or p.key = %s)
                                order by r.created_at desc""", (test_key, test_key, project, project)).fetchall()
            return [self._run(conn, r) for r in rows]
